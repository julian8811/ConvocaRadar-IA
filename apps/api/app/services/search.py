"""Search and query-building for opportunities.

Extracted from ``app/services.py`` (Change 3 — Architecture Refactor).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, Select, and_, func as sa_func, or_, select
from sqlalchemy.orm import Session

from app.core.ai import build_embedding, cosine_similarity
from app.models import Opportunity, OpportunityEmbedding, OpportunityStatus

#: Piso de confianza de una convocatoria no verificada (T2). D1 excluye del
#: listado por defecto todo lo que esté por debajo o sin plazo conocido.
UNVERIFIED_CONFIDENCE_THRESHOLD = 0.3


def _unaccent_sql(col: ColumnElement) -> ColumnElement:
    """Apply accent-insensitive SQL transform using nested ``sa_func.replace`` calls.

    Strips acute accents and ñ/Ñ from ``col`` so subsequent ``.ilike()`` matches
    unaccented text (e.g. ``minciencias`` matches ``Minciencias``).
    """
    _accents = [
        ("á", "a"),
        ("é", "e"),
        ("í", "i"),
        ("ó", "o"),
        ("ú", "u"),
        ("ñ", "n"),
        ("Á", "A"),
        ("É", "E"),
        ("Í", "I"),
        ("Ó", "O"),
        ("Ú", "U"),
        ("Ñ", "N"),
    ]
    result = col
    for a, b in _accents:
        result = sa_func.replace(result, a, b)
    return result


def build_opportunity_query(
    organization_id: str,
    *,
    country: str | None = None,
    category: str | None = None,
    status: str | None = None,
    source_id: str | None = None,
    priority: str | None = None,
    search: str | None = None,
    close_date_from: str | None = None,
    close_date_to: str | None = None,
    min_amount: float | None = None,
    max_amount: float | None = None,
    exclude_closed: bool = True,
    exclude_no_url: bool = False,
    faculty: str | None = None,
    axis: str | None = None,
    min_match_score: float | None = None,
    verified_only: bool = False,
    sector: str | None = None,
    user_status: str | None = None,
    assigned_to_user_id: str | None = None,
    only_favorites: bool = False,
    only_with_amount: bool = False,
    closing_within_days: int | None = None,
    sort_by: str | None = None,
) -> Select[tuple[Opportunity]]:
    """Build a SELECT query for opportunities with the given filters.

    By default, excludes:
    - Opportunities with ``close_date`` in a previous calendar day (closed by
      deadline, regardless of stored status) — unless ``exclude_closed=False``
      or ``status`` is explicitly provided.
    - Opportunities without an ``official_url`` (no link to view the
      convocatoria) — unless ``exclude_no_url=False``.

    Calendar-day comparisons use a naive UTC midnight boundary instead of a
    SQL ``CAST(... AS DATE)``. That keeps identical semantics on PostgreSQL and
    SQLite; SQLite's DATE cast can coerce ISO datetimes to a numeric year and
    incorrectly filter every dated opportunity.
    """
    from app.models import OpportunityScore

    stmt = select(Opportunity).where(
        or_(Opportunity.organization_id == organization_id, Opportunity.organization_id.is_(None))
    )
    if country:
        stmt = stmt.where(Opportunity.country == country)
    if category:
        stmt = stmt.where(Opportunity.categories.contains([category]))

    today_start = datetime.now(UTC).replace(
        hour=0, minute=0, second=0, microsecond=0, tzinfo=None
    )
    # D1: separa verificadas de candidatas. Verificada = plazo conocido y
    # confianza por encima del piso de "no verificada" (<= 0.3).
    if verified_only:
        stmt = stmt.where(
            Opportunity.close_date.is_not(None),
            Opportunity.confidence_score > UNVERIFIED_CONFIDENCE_THRESHOLD,
        )
    # Retención (B1): lo archivado no se lista salvo que se pida explícitamente.
    if status != OpportunityStatus.archived.value:
        stmt = stmt.where(Opportunity.status != OpportunityStatus.archived.value)
    if status == OpportunityStatus.open.value:
        # Vigencia policy (2026-11-12): an item without a closing date is only
        # open when the source declared it open. ``unknown`` used to be listed
        # here, which presented undated news and navigation pages as live
        # convocatorias (1688 rows in production for 204 real deadlines).
        stmt = stmt.where(
            or_(
                Opportunity.close_date >= today_start,
                and_(
                    Opportunity.close_date.is_(None),
                    Opportunity.status.in_(
                        [
                            OpportunityStatus.open.value,
                            OpportunityStatus.closing_soon.value,
                        ]
                    ),
                ),
            )
        )
    elif status == OpportunityStatus.closing_soon.value:
        stmt = stmt.where(
            Opportunity.status == OpportunityStatus.closing_soon.value,
            or_(Opportunity.close_date.is_(None), Opportunity.close_date >= today_start),
        )
    elif status == OpportunityStatus.closed.value:
        stmt = stmt.where(
            or_(
                Opportunity.status == OpportunityStatus.closed.value,
                and_(
                    Opportunity.close_date.is_not(None),
                    Opportunity.close_date < today_start,
                ),
            )
        )
    elif status:
        stmt = stmt.where(Opportunity.status == status)
    elif exclude_closed:
        # Filter by the calendar-day boundary regardless of stored status so
        # opportunities whose deadline passed on a previous day disappear
        # immediately, while opportunities closing at any time today remain.
        stmt = stmt.where(
            or_(Opportunity.close_date.is_(None), Opportunity.close_date >= today_start)
        )
    if exclude_no_url:
        stmt = stmt.where(Opportunity.official_url.is_not(None), Opportunity.official_url != "")
    if source_id:
        stmt = stmt.where(Opportunity.source_id == source_id)
    if search:
        like = f"%{search}%"
        stmt = stmt.where(
            or_(
                Opportunity.title.ilike(like),
                Opportunity.entity.ilike(like),
                Opportunity.summary.ilike(like),
                Opportunity.description.ilike(like),
                Opportunity.raw_text.ilike(like),
                Opportunity.official_url.ilike(like),
                Opportunity.application_url.ilike(like),
            )
        )
    stmt = stmt.where(~Opportunity.title.ilike("%@%"))
    stmt = stmt.where(~Opportunity.title.ilike("http%"))
    if close_date_from:
        try:
            from_date = datetime.strptime(close_date_from, "%Y-%m-%d")
            stmt = stmt.where(Opportunity.close_date >= from_date)
        except ValueError:
            pass
    if close_date_to:
        try:
            to_date = datetime.strptime(close_date_to, "%Y-%m-%d")
            stmt = stmt.where(
                Opportunity.close_date <= to_date.replace(hour=23, minute=59, second=59)
            )
        except ValueError:
            pass
    if min_amount is not None:
        stmt = stmt.where(
            Opportunity.funding_amount_value.isnot(None),
            Opportunity.funding_amount_value >= min_amount,
        )
    if max_amount is not None:
        stmt = stmt.where(
            Opportunity.funding_amount_value.isnot(None),
            Opportunity.funding_amount_value <= max_amount,
        )
    if sector:
        stmt = stmt.where(Opportunity.sector == sector)
    if user_status:
        stmt = stmt.where(Opportunity.user_status == user_status)
    if assigned_to_user_id:
        stmt = stmt.where(Opportunity.assigned_to_user_id == assigned_to_user_id)
    if only_favorites:
        stmt = stmt.where(Opportunity.is_favorite.is_(True))
    if only_with_amount:
        stmt = stmt.where(
            or_(
                Opportunity.funding_amount_value.is_not(None),
                and_(
                    Opportunity.funding_amount_raw.is_not(None),
                    Opportunity.funding_amount_raw != "",
                ),
            )
        )
    if closing_within_days is not None and closing_within_days >= 0:
        cutoff_close = today_start + timedelta(days=closing_within_days + 1)
        stmt = stmt.where(
            Opportunity.close_date.is_not(None),
            Opportunity.close_date >= today_start,
            Opportunity.close_date <= cutoff_close,
        )
    if priority:
        stmt = stmt.join(OpportunityScore, OpportunityScore.opportunity_id == Opportunity.id).where(
            OpportunityScore.organization_id == organization_id,
            OpportunityScore.priority == priority,
        )
    if faculty or axis or min_match_score is not None:
        from app.models import Faculty, InstitutionalAxis, OpportunityAxisMatch

        stmt = stmt.join(OpportunityAxisMatch, OpportunityAxisMatch.opportunity_id == Opportunity.id)
        stmt = stmt.where(OpportunityAxisMatch.organization_id == organization_id)
        if faculty:
            fac = None
            # need to resolve via subquery; join Faculty for filtering
            stmt = stmt.join(Faculty, Faculty.id == OpportunityAxisMatch.faculty_id).where(
                Faculty.organization_id == organization_id,
                (Faculty.key == faculty) | (Faculty.slug == faculty) | (Faculty.id == faculty),
            )
        if axis:
            stmt = stmt.join(InstitutionalAxis, InstitutionalAxis.id == OpportunityAxisMatch.axis_id).where(
                InstitutionalAxis.organization_id == organization_id,
                (InstitutionalAxis.key == axis) | (InstitutionalAxis.id == axis),
            )
        if min_match_score is not None:
            stmt = stmt.where(OpportunityAxisMatch.final_score >= min_match_score)
        stmt = stmt.distinct()
    stmt = stmt.where(
        ~Opportunity.title.ilike("%color:%"),
        ~Opportunity.title.ilike("%background-color:%"),
        ~Opportunity.title.ilike("%font-weight:%"),
        ~Opportunity.title.ilike("%display:%"),
        ~Opportunity.title.ilike("%justify-content:%"),
        ~Opportunity.title.ilike("%budgetYearsColumns%"),
        ~Opportunity.title.ilike("%plannedOpeningDate%"),
        ~Opportunity.title.ilike("%deadlineDate%"),
        ~Opportunity.title.ilike("%expectedGrants%"),
    )
    if sort_by == "close_desc":
        return stmt.order_by(Opportunity.close_date.desc().nullslast(), Opportunity.created_at.desc())
    if sort_by == "amount_desc":
        return stmt.order_by(
            Opportunity.funding_amount_value.desc().nullslast(),
            Opportunity.close_date.asc().nullslast(),
        )
    if sort_by == "title_asc":
        return stmt.order_by(Opportunity.title.asc())
    if sort_by == "recent":
        return stmt.order_by(Opportunity.created_at.desc())
    return stmt.order_by(Opportunity.close_date.asc().nullslast(), Opportunity.created_at.desc())


def _text_search_opportunities(
    db: Session,
    organization_id: str,
    query: str,
    *,
    limit: int = 10,
) -> list[tuple[Opportunity, float]]:
    """Full-text ILIKE search on title, entity, country, and summary.

    Searches on individual query tokens so partial and accented matches work
    (e.g. ``innovacion`` matches ``innovación``).
    """
    scope = or_(
        Opportunity.organization_id == organization_id, Opportunity.organization_id.is_(None)
    )
    _ACCENT_MAP = str.maketrans("áéíóúüñÁÉÍÓÚÜÑ", "aeiouunAEIOUUN")
    tokens = [
        t.translate(_ACCENT_MAP)
        for t in re.findall(r"[a-zA-ZáéíóúñüÁÉÍÓÚÑÜ]+", query)
        if len(t) >= 2
    ]
    if not tokens:
        return []
    stmt = select(Opportunity).where(scope)
    filters = []
    for token in tokens:
        like = f"%{token}%"
        filters.append(
            or_(
                _unaccent_sql(Opportunity.title).ilike(like),
                _unaccent_sql(Opportunity.entity).ilike(like),
                _unaccent_sql(Opportunity.country).ilike(like),
                _unaccent_sql(Opportunity.summary).ilike(like),
            )
        )
    stmt = stmt.where(and_(*filters))
    stmt = stmt.order_by(Opportunity.created_at.desc()).limit(limit)
    rows = list(db.scalars(stmt))
    return [(row, 1.0) for row in rows]


def _lexical_search_score(query_terms: set[str], opportunity: Opportunity) -> float:
    """Compute a lexical match score for an opportunity against query terms."""
    if not query_terms:
        return 0.0
    haystack_parts = [
        opportunity.title,
        opportunity.entity,
        opportunity.country,
        opportunity.summary,
        opportunity.description,
        opportunity.raw_text,
        " ".join(opportunity.categories or []),
        " ".join(opportunity.topics or []),
        " ".join(opportunity.requirements or []),
        opportunity.official_url or "",
        opportunity.application_url or "",
    ]
    haystack = " ".join(part for part in haystack_parts if part).lower()
    if not haystack.strip():
        return 0.0
    haystack_terms = set(re.findall(r"[a-z0-9]+", haystack))
    overlap = len(query_terms & haystack_terms)
    coverage = overlap / max(len(query_terms), 1)
    title_boost = 0.15 if any(term in opportunity.title.lower() for term in query_terms) else 0.0
    category_boost = (
        0.1
        if any(term in " ".join(opportunity.categories or []).lower() for term in query_terms)
        else 0.0
    )
    return round(min(1.0, coverage + title_boost + category_boost), 4)


async def semantic_search_opportunities(
    db: Session,
    organization_id: str,
    query: str,
    *,
    limit: int = 10,
) -> list[tuple[Opportunity, float]]:
    """Search opportunities by combining text ILIKE with embedding similarity.

    1. First runs a text ILIKE search on title, entity, country, summary.
    2. Then re-ranks results using embedding cosine similarity when available.
    """
    text_results = _text_search_opportunities(db, organization_id, query, limit=limit * 3)
    if not text_results:
        return []

    query_vector = await build_embedding(query)
    scored: list[tuple[Opportunity, float]] = []
    for opportunity, _ in text_results:
        embedding = db.scalar(
            select(OpportunityEmbedding).where(
                OpportunityEmbedding.opportunity_id == opportunity.id
            )
        )
        if embedding and embedding.embedding:
            similarity = cosine_similarity(query_vector, list(embedding.embedding))
        else:
            similarity = 0.0
        lexical = _lexical_search_score(
            {token for token in re.findall(r"[a-z0-9]+", query.lower()) if token},
            opportunity,
        )
        combined = round(min(1.0, (similarity * 0.6) + (lexical * 0.4)), 4)
        scored.append((opportunity, combined))
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:limit]
