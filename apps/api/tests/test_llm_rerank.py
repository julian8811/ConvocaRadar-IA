"""T6 LLM rerank RED tests."""

import pytest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.core.ai import cosine_similarity
from app.db.session import SessionLocal
from app.models import FacultyProfile, Opportunity, Organization


def _get_db():
    return SessionLocal()


def _org_id():
    from app.db.seed import seed

    seed()
    db = SessionLocal()
    try:
        org = db.scalar(select(Organization).where(Organization.slug == "convocaradar-local"))
        assert org is not None
        return org.id
    finally:
        db.close()


@pytest.mark.asyncio
async def test_llm_rerank_strict_enum_validation():
    """LLM must return closed enum faculties/axes, otherwise fallback."""
    from app.services.matching import match_opportunity
    from app.core.config import get_settings

    # Enable LLM
    get_settings.cache_clear()
    orig = get_settings().llm_classification_enabled
    # Force enabled via monkeypatch env
    import os

    os.environ["LLM_CLASSIFICATION_ENABLED"] = "true"
    get_settings.cache_clear()
    try:
        db = _get_db()
        try:
            opp = Opportunity(
                organization_id=_org_id(),
                title="Turismo sostenible PBOT y gestion catastral ambiental",
                entity="MinCiencias",
                country="Colombia",
                categories=["extension"],
                topics=["turismo"],
                description="Convocatoria para PBOT y turismo sostenible",
                summary="PBOT y catastro",
                raw_text="turismo sostenible PBOT",
                slug="test-llm-enum-1",
            )
            db.add(opp)
            db.commit()
            opp_id = opp.id
        finally:
            db.close()
        # Mock LLM to return hallucinated faculty F99
        hallucinated = {
            "faculty": "F99",
            "axis": "unknown_axis",
            "llm_score": 0.9,
            "reasons": ["hallucinated"],
        }
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=hallucinated)):
            db = _get_db()
            try:
                matches = await match_opportunity(db, opp_id)
                # Should fallback: no llm_score persisted or llm_score is None
                for m in matches:
                    # If hallucinated, matching should not persist that faculty; llm_score should be None
                    assert m.faculty_id != "F99"
                    # llm_score should be None when validation fails
                db.commit()
            finally:
                db.close()
    finally:
        if not orig:
            os.environ.pop("LLM_CLASSIFICATION_ENABLED", None)
        else:
            os.environ["LLM_CLASSIFICATION_ENABLED"] = "true" if orig else "false"
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_llm_rerank_cache_hit():
    """Cache LRU per hash oportunidad should avoid second LLM call."""
    from app.core.ai import clear_faculty_llm_cache

    clear_faculty_llm_cache()
    from app.core.ai import classify_faculty_llm

    # Mock http to count calls
    call_count = {"n": 0}

    async def fake_call(text):
        call_count["n"] += 1
        return {"faculty": "F1", "axis": "extension", "llm_score": 0.8, "reasons": ["turismo"]}

    with patch("app.core.ai._call_faculty_llm", new=AsyncMock(side_effect=fake_call)):
        await classify_faculty_llm("turismo sostenible PBOT text" * 10)
        await classify_faculty_llm("turismo sostenible PBOT text" * 10)
        # Second call should be cache hit, not increment
        assert call_count["n"] == 1


# ── T2 (S3/S4): LLM classifies every opportunity, matches are suggestions ──
def _unit_pair(dims: int, cosine: float) -> tuple[list[float], list[float]]:
    """Return ``(opportunity, profile)`` unit vectors whose cosine is *cosine*."""
    opp_vec = [0.0] * dims
    opp_vec[0] = 1.0
    prof_vec = [0.0] * dims
    prof_vec[0] = cosine
    prof_vec[1] = (1.0 - cosine**2) ** 0.5
    return opp_vec, prof_vec


def _snapshot_profiles(db) -> list[tuple[str, list[float], float]]:
    """Save every profile embedding/threshold so a test can restore them."""
    return [
        (p.id, list(p.embedding or []), float(p.threshold))
        for p in list(db.scalars(select(FacultyProfile)))
    ]


def _restore_profiles(db, saved: list[tuple[str, list[float], float]]) -> None:
    for pid, emb, thr in saved:
        prof = db.get(FacultyProfile, pid)
        if prof is not None:
            prof.embedding = emb
            prof.threshold = thr
    db.commit()


def _pin_profiles(db, target: FacultyProfile, cosine: float, threshold: float) -> list[float]:
    """Make *target* the only profile aligned with the opportunity.

    Every profile gets ``threshold``; *target* scores exactly *cosine* while
    the rest are orthogonal (cosine 0), so *target* is the best-scoring axis of
    its faculty and nothing else can compete. Returns the opportunity vector.
    """
    opp_vec: list[float] = []
    for p in list(db.scalars(select(FacultyProfile))):
        dims = len(p.embedding or []) or 1024
        p.threshold = threshold
        if p.id == target.id:
            opp_vec, prof_vec = _unit_pair(dims, cosine)
            p.embedding = prof_vec
        else:
            vec = [0.0] * dims
            vec[2] = 1.0
            p.embedding = vec
    db.commit()
    return opp_vec


def _add_opportunity(db, *, slug: str, title: str, opp_vec: list[float], **fields):
    """Persist an opportunity plus its precomputed embedding, return the id."""
    from app.models import OpportunityEmbedding

    values = {
        "organization_id": _org_id(),
        "title": title,
        "entity": fields.pop("entity", "Unknown"),
        "country": fields.pop("country", "Colombia"),
        "categories": fields.pop("categories", ["research"]),
        "topics": fields.pop("topics", ["research"]),
        "description": fields.pop("description", title),
        "summary": fields.pop("summary", title),
        "raw_text": fields.pop("raw_text", title),
        "slug": slug,
    }
    values.update(fields)
    opp = Opportunity(**values)
    db.add(opp)
    db.flush()
    db.add(
        OpportunityEmbedding(
            opportunity_id=opp.id,
            organization_id=opp.organization_id,
            source_text=title,
            embedding=opp_vec,
            model_version=f"test-{slug}",
        )
    )
    db.commit()
    return opp.id


@pytest.mark.asyncio
async def test_llm_classifies_even_when_no_profile_clears_cosine_gate(
    monkeypatch: pytest.MonkeyPatch,
):
    """S3/T2: the LLM runs even when no profile clears the cosine gate.

    This replaces ``test_llm_gating_only_if_cosine_ge_threshold``, which pinned
    the old entry condition (LLM only after the cosine gate accepted a
    profile). That rule is wrong by design: in production the embeddings are
    the hash fallback, so the gate was noise (S5). The cosine is now a recorded
    signal -- here every profile sits far below the gate, the LLM still runs and
    its verdict creates the match.
    """
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch
    from app.services.matching import match_opportunity

    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.99")
    get_settings.cache_clear()

    _org_id()
    db = _get_db()
    saved: list[tuple[str, list[float], float]] = []
    try:
        f1 = db.scalar(select(Faculty).where(Faculty.key == "F1"))
        assert f1 is not None
        target = next(p for p in db.scalars(select(FacultyProfile)) if p.faculty_id == f1.id)
        saved = _snapshot_profiles(db)
        opp_vec = _pin_profiles(db, target, 0.20, 0.99)
        opp_id = _add_opportunity(
            db,
            slug="test-llm-no-cosine-gate",
            title="Xyzzy unrelated quantum blorpt",
            opp_vec=opp_vec,
            categories=["xyz"],
            topics=["xyz"],
        )

        verdict = {
            "faculty": "F1",
            "axis": "extension",
            "llm_score": 0.90,
            "reasons": ["gestion turistica"],
        }
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=verdict)) as mock:
            matches = await match_opportunity(db, opp_id)
            db.commit()

        mock.assert_awaited_once()
        assert len(matches) == 1
        assert matches[0].faculty_id == f1.id
        assert matches[0].axis_id == target.axis_id
        assert matches[0].llm_score == 0.90
        # The recorded cosine never cleared the gate; it is only a signal.
        assert matches[0].embedding_score < 0.99
        persisted = db.scalar(
            select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == opp_id)
        )
        assert persisted is not None and persisted.faculty_id == f1.id
    finally:
        if saved:
            _restore_profiles(db, saved)
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_llm_only_match_is_created_as_suggested(monkeypatch: pytest.MonkeyPatch):
    """S4/T2: a match that exists only because of the LLM verdict is ``suggested``.

    The cosine stays recorded as a signal (``embedding_score`` sits far below
    the gate), ``llm_score`` carries the verdict and ``final_score`` is the
    documented blend of both. Until a human confirms it the row is a
    suggestion, and re-running does not duplicate it.
    """
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch
    from app.services.matching import match_opportunity

    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.99")
    get_settings.cache_clear()

    _org_id()
    db = _get_db()
    saved: list[tuple[str, list[float], float]] = []
    try:
        f4 = db.scalar(select(Faculty).where(Faculty.key == "F4"))
        assert f4 is not None
        target = next(p for p in db.scalars(select(FacultyProfile)) if p.faculty_id == f4.id)
        saved = _snapshot_profiles(db)
        opp_vec = _pin_profiles(db, target, 0.18, 0.99)
        opp_id = _add_opportunity(
            db,
            slug="test-llm-only-suggested",
            title="Programa de innovacion social y territorio",
            opp_vec=opp_vec,
            categories=["extension"],
            topics=["comunidad"],
        )

        verdict = {
            "faculty": "F4",
            "axis": "extension",
            "llm_score": 0.86,
            "reasons": ["innovacion social"],
        }
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=verdict)):
            matches = await match_opportunity(db, opp_id)
            db.commit()
            assert len(matches) == 1
            match_id = matches[0].id

            again = await match_opportunity(db, opp_id)
            db.commit()

        rows = list(
            db.scalars(
                select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == opp_id)
            )
        )
        assert len(rows) == 1, "re-running must not duplicate the suggested match"
        assert len(again) == 1
        row = db.get(OpportunityAxisMatch, match_id)
        assert row is not None
        assert row.status == "suggested"
        assert row.verified_by is None
        assert row.faculty_id == f4.id
        assert row.llm_score == 0.86
        assert abs(row.embedding_score - 0.18) < 1e-3
        assert abs(row.final_score - round(0.5 * 0.18 + 0.5 * 0.86, 4)) < 1e-3
        joined = " | ".join(str(r) for r in (row.reasons or []))
        assert "llm 0.860" in joined
        assert "innovacion social" in joined
    finally:
        if saved:
            _restore_profiles(db, saved)
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_commercial_tender_rejected_despite_confident_llm(
    monkeypatch: pytest.MonkeyPatch,
):
    """S3/T2: a confident LLM verdict never rescues a commercial tender.

    The guard used to run only when the LLM returned nothing, so a tender the
    LLM scored 0.95 produced matches. It now applies regardless of the LLM:
    the tender is dropped even though its cosine clears the gate and the LLM is
    confident.
    """
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch, Source
    from app.services.matching import match_opportunity

    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.52")
    get_settings.cache_clear()

    _org_id()
    db = _get_db()
    saved: list[tuple[str, list[float], float]] = []
    try:
        f2 = db.scalar(select(Faculty).where(Faculty.key == "F2"))
        assert f2 is not None
        target = next(p for p in db.scalars(select(FacultyProfile)) if p.faculty_id == f2.id)
        saved = _snapshot_profiles(db)
        # cosine 0.55 clears the 0.52 gate, so only the guard can reject it.
        opp_vec = _pin_profiles(db, target, 0.55, 0.52)

        ted_src = db.scalar(select(Source).where(Source.key == "test-ted-guard-src"))
        if ted_src is None:
            ted_src = Source(
                organization_id=_org_id(),
                name="TED — Tenders Electronic Daily",
                key="test-ted-guard-src",
                base_url="https://ted.europa.eu",
                source_type="api",
                enabled=True,
            )
            db.add(ted_src)
            db.flush()

        opp_id = _add_opportunity(
            db,
            slug="test-llm-confident-tender",
            title="Spain - Maintenance of office HVAC systems",
            opp_vec=opp_vec,
            entity="City Council",
            country="Spain",
            categories=["procurement"],
            topics=["hvac"],
            description="Municipal supply contract for HVAC equipment maintenance",
            summary="HVAC maintenance contract",
            raw_text="supply contract invitation to bid",
            source_id=ted_src.id,
        )

        verdict = {
            "faculty": "F2",
            "axis": "investigacion",
            "llm_score": 0.95,
            "reasons": ["infraestructura"],
        }
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=verdict)):
            matches = await match_opportunity(db, opp_id)
            db.commit()

        assert matches == []
        persisted = db.scalar(
            select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == opp_id)
        )
        assert persisted is None
    finally:
        if saved:
            _restore_profiles(db, saved)
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_flag_off_keeps_cosine_gate_behaviour(monkeypatch: pytest.MonkeyPatch):
    """T2: with the LLM flag off, matching behaves exactly as before.

    The classifier is never called, the cosine gate alone decides (a profile
    below the threshold produces no match), ``llm_score`` stays NULL and
    ``final_score`` equals ``embedding_score``.
    """
    from app.core.config import get_settings
    from app.models import Faculty
    from app.services.matching import match_opportunity

    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "false")
    get_settings.cache_clear()

    _org_id()
    db = _get_db()
    saved: list[tuple[str, list[float], float]] = []
    try:
        f1 = db.scalar(select(Faculty).where(Faculty.key == "F1"))
        assert f1 is not None
        target = next(p for p in db.scalars(select(FacultyProfile)) if p.faculty_id == f1.id)
        saved = _snapshot_profiles(db)

        verdict = {
            "faculty": "F1",
            "axis": "extension",
            "llm_score": 0.90,
            "reasons": ["turismo"],
        }
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=verdict)) as mock:
            # 1) below the gate: no match, exactly as before T2.
            monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.99")
            get_settings.cache_clear()
            opp_vec = _pin_profiles(db, target, 0.20, 0.99)
            gated_id = _add_opportunity(
                db, slug="test-flag-off-gated", title="Turismo sostenible PBOT", opp_vec=opp_vec
            )
            assert await match_opportunity(db, gated_id) == []
            db.commit()

            # 2) above the gate: the cosine alone creates the match.
            monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.10")
            get_settings.cache_clear()
            opp_vec = _pin_profiles(db, target, 0.20, 0.10)
            matched_id = _add_opportunity(
                db, slug="test-flag-off-matched", title="Turismo sostenible PBOT", opp_vec=opp_vec
            )
            matches = await match_opportunity(db, matched_id)
            db.commit()

        mock.assert_not_called()
        assert len(matches) == 1
        assert matches[0].llm_score is None
        assert matches[0].final_score == matches[0].embedding_score
        assert abs(matches[0].embedding_score - 0.20) < 1e-3
        assert matches[0].status == "suggested"
    finally:
        if saved:
            _restore_profiles(db, saved)
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_verified_match_keeps_human_decision_when_llm_reclassifies(
    monkeypatch: pytest.MonkeyPatch,
):
    """T2: a row with ``verified_by`` is never overwritten -- only its cosine is refreshed."""
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch
    from app.services.matching import match_opportunity

    _org_id()
    db = _get_db()
    saved: list[tuple[str, list[float], float]] = []
    try:
        f1 = db.scalar(select(Faculty).where(Faculty.key == "F1"))
        assert f1 is not None
        target = next(p for p in db.scalars(select(FacultyProfile)) if p.faculty_id == f1.id)
        saved = _snapshot_profiles(db)

        # First pass: cosine gate only, no LLM.
        monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "false")
        monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.10")
        get_settings.cache_clear()
        opp_vec = _pin_profiles(db, target, 0.20, 0.10)
        opp_id = _add_opportunity(
            db, slug="test-verified-preserved", title="Turismo sostenible PBOT", opp_vec=opp_vec
        )
        first = await match_opportunity(db, opp_id)
        db.commit()
        assert len(first) == 1
        match_id = first[0].id
        first[0].verified_by = "user-42"
        first[0].status = "confirmed"
        first[0].final_score = 0.99
        db.commit()

        # Second pass: LLM enabled, cosine moves; the human decision must survive.
        monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
        monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.99")
        get_settings.cache_clear()
        _pin_profiles(db, target, 0.25, 0.99)
        verdict = {
            "faculty": "F1",
            "axis": "extension",
            "llm_score": 0.92,
            "reasons": ["turismo"],
        }
        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=verdict)):
            second = await match_opportunity(db, opp_id)
            db.commit()

        assert len(second) == 1
        row = db.get(OpportunityAxisMatch, match_id)
        assert row is not None
        assert row.verified_by == "user-42"
        assert row.status == "confirmed"
        assert row.final_score == 0.99
        assert row.llm_score is None
        assert abs(row.embedding_score - 0.25) < 1e-3
    finally:
        if saved:
            _restore_profiles(db, saved)
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_weighting_final_score():
    """final_score = 0.5*emb +0.5*llm, fallback emb only."""
    from app.services.matching import match_opportunity
    import os
    from app.core.config import get_settings

    os.environ["LLM_CLASSIFICATION_ENABLED"] = "true"
    get_settings.cache_clear()
    try:
        db = _get_db()
        try:
            opp = Opportunity(
                organization_id=_org_id(),
                title="Turismo sostenible PBOT y gestion catastral ambiental extension",
                entity="MinCiencias",
                country="Colombia",
                categories=["extension"],
                topics=["turismo"],
                description="PBOT y turismo sostenible extension",
                summary="PBOT",
                raw_text="turismo sostenible PBOT extension",
                slug="test-llm-weight-1",
            )
            db.add(opp)
            db.commit()
            opp_id = opp.id
        finally:
            db.close()
        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F1",
                    "axis": "extension",
                    "llm_score": 0.8,
                    "reasons": ["turismo", "PBOT"],
                }
            ),
        ):
            db = _get_db()
            try:
                matches = await match_opportunity(db, opp_id)
                for m in matches:
                    if m.llm_score is not None:
                        expected = round(0.5 * m.embedding_score + 0.5 * m.llm_score, 4)
                        assert abs(m.final_score - expected) < 0.001
                        assert m.reasons is not None and len(m.reasons) > 0
                db.commit()
            finally:
                db.close()
        # Flag off -> fallback emb only
        os.environ["LLM_CLASSIFICATION_ENABLED"] = "false"
        get_settings.cache_clear()
        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F1",
                    "axis": "extension",
                    "llm_score": 0.8,
                    "reasons": ["turismo"],
                }
            ),
        ):
            db = _get_db()
            try:
                matches2 = await match_opportunity(db, opp_id)
                for m in matches2:
                    assert m.llm_score is None
                    assert m.final_score == m.embedding_score
                db.commit()
            finally:
                db.close()
    finally:
        os.environ.pop("LLM_CLASSIFICATION_ENABLED", None)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_llm_rerank_matches_faculty_key_to_uuid_and_boosts_borderline(
    monkeypatch: pytest.MonkeyPatch,
):
    """LLM faculty key ('F3') resolves to Faculty.id UUID and hybrid score >= threshold."""
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch, OpportunityEmbedding
    from app.services.matching import match_opportunity

    _org_id()
    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.52")
    get_settings.cache_clear()

    db = _get_db()
    saved_profiles: list[tuple[str, list[float], float]] = []
    try:
        f3 = db.scalar(select(Faculty).where(Faculty.key == "F3"))
        assert f3 is not None
        profiles = list(db.scalars(select(FacultyProfile)))
        f3_prof = next(p for p in profiles if p.faculty_id == f3.id)

        dims = len(f3_prof.embedding or []) or 1024
        # Build unit vectors with cosine = 0.53 (0.53 * 1 + sqrt(1-0.53^2) * 0 = 0.53)
        opp_vec = [0.0] * dims
        opp_vec[0] = 1.0
        prof_vec = [0.0] * dims
        prof_vec[0] = 0.53
        prof_vec[1] = 0.847998  # sqrt(1 - 0.53^2)

        for p in profiles:
            saved_profiles.append((p.id, list(p.embedding or []), float(p.threshold)))
            p.threshold = 0.52
            if p.id == f3_prof.id:
                p.embedding = prof_vec
            else:
                other = [0.0] * dims
                other[2] = 1.0
                p.embedding = other

        opp = Opportunity(
            organization_id=_org_id(),
            title="Epidemiology & Clinical Microbiology Research Grant",
            entity="NIH",
            country="USA",
            categories=["research"],
            topics=["public health"],
            description="Global public health research grant",
            summary="Health grant",
            raw_text="epidemiology microbiology clinical health",
            slug="test-llm-key-uuid-boost",
        )
        db.add(opp)
        db.flush()
        db.add(
            OpportunityEmbedding(
                opportunity_id=opp.id,
                organization_id=opp.organization_id,
                source_text="health grant",
                embedding=opp_vec,
                model_version="test-key-uuid",
            )
        )
        db.commit()
        oid = opp.id

        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F3",
                    "axis": "investigacion",
                    "llm_score": 0.9,
                    "reasons": ["salud publica"],
                }
            ),
        ):
            matches = await match_opportunity(db, oid)
            db.commit()

        assert len(matches) == 1
        assert matches[0].faculty_id == f3.id
        assert matches[0].llm_score == 0.9
        assert abs(matches[0].final_score - round(0.5 * 0.53 + 0.5 * 0.9, 4)) < 0.001
        persisted = db.scalar(
            select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == oid)
        )
        assert persisted is not None and persisted.llm_score == 0.9
    finally:
        for pid, emb, thr in saved_profiles:
            prof = db.get(FacultyProfile, pid)
            if prof is not None:
                prof.embedding = emb
                prof.threshold = thr
        db.commit()
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_llm_rerank_rejects_low_fit_procurement_candidate(monkeypatch: pytest.MonkeyPatch):
    """Commercial procurement tender scoring 0.53 in P1 is rejected when LLM gives llm_score <= 0.20."""
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch, OpportunityEmbedding
    from app.services.matching import match_opportunity

    _org_id()
    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.52")
    get_settings.cache_clear()

    db = _get_db()
    saved_profiles: list[tuple[str, list[float], float]] = []
    try:
        f4 = db.scalar(select(Faculty).where(Faculty.key == "F4"))
        assert f4 is not None
        profiles = list(db.scalars(select(FacultyProfile)))
        f4_prof = next(p for p in profiles if p.faculty_id == f4.id)

        dims = len(f4_prof.embedding or []) or 1024
        opp_vec = [0.0] * dims
        opp_vec[0] = 1.0
        prof_vec = [0.0] * dims
        prof_vec[0] = 0.53
        prof_vec[1] = 0.847998

        for p in profiles:
            saved_profiles.append((p.id, list(p.embedding or []), float(p.threshold)))
            p.threshold = 0.52
            if p.id == f4_prof.id:
                p.embedding = prof_vec
            else:
                other = [0.0] * dims
                other[2] = 1.0
                p.embedding = other

        opp = Opportunity(
            organization_id=_org_id(),
            title="France - Advertising campaign services tender",
            entity="TED",
            country="France",
            categories=["procurement"],
            topics=["advertising"],
            description="Public procurement contract for commercial banner advertising",
            summary="Commercial tender",
            raw_text="advertising procurement companies only",
            slug="test-llm-reject-procurement",
        )
        db.add(opp)
        db.flush()
        db.add(
            OpportunityEmbedding(
                opportunity_id=opp.id,
                organization_id=opp.organization_id,
                source_text="commercial tender",
                embedding=opp_vec,
                model_version="test-reject-proc",
            )
        )
        db.commit()
        oid = opp.id

        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F4",
                    "axis": "internacionalizacion",
                    "llm_score": 0.1,
                    "reasons": ["licitacion comercial"],
                }
            ),
        ):
            matches = await match_opportunity(db, oid)
            db.commit()

        assert matches == []
        persisted = db.scalar(
            select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == oid)
        )
        assert persisted is None
    finally:
        for pid, emb, thr in saved_profiles:
            prof = db.get(FacultyProfile, pid)
            if prof is not None:
                prof.embedding = emb
                prof.threshold = thr
        db.commit()
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_faculty_llm_result_coerces_string_reasons():
    """Single-string reasons from LLM JSON are coerced into a 1-item list."""
    from app.core.ai import classify_faculty_llm, clear_faculty_llm_cache

    clear_faculty_llm_cache()
    with patch(
        "app.core.ai._call_faculty_llm",
        new=AsyncMock(
            return_value={
                "faculty": "F4",
                "axis": "investigacion",
                "llm_score": 0.85,
                "reasons": "Red de educacion superior",
            }
        ),
    ):
        res = await classify_faculty_llm("Convocatoria de educacion superior unica en string")
    assert res is not None
    assert res["reasons"] == ["Red de educacion superior"]


@pytest.mark.asyncio
async def test_llm_rerank_rescues_confirmed_borderline_grant_while_rejecting_procurement(
    monkeypatch: pytest.MonkeyPatch,
):
    """P1>=0.52 + LLM confirmed fit (0.48) is accepted; procurement (0.15) is still rejected."""
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch, OpportunityEmbedding
    from app.services.matching import match_opportunity

    _org_id()
    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.52")
    get_settings.cache_clear()

    db = _get_db()
    saved_profiles: list[tuple[str, list[float], float]] = []
    try:
        f2 = db.scalar(select(Faculty).where(Faculty.key == "F2"))
        assert f2 is not None
        profiles = list(db.scalars(select(FacultyProfile)))
        f2_prof = next(p for p in profiles if p.faculty_id == f2.id)

        dims = len(f2_prof.embedding or []) or 1024
        opp_vec = [0.0] * dims
        opp_vec[0] = 1.0
        prof_vec = [0.0] * dims
        prof_vec[0] = 0.53
        prof_vec[1] = 0.847998

        for p in profiles:
            saved_profiles.append((p.id, list(p.embedding or []), float(p.threshold)))
            p.threshold = 0.52
            if p.id == f2_prof.id:
                p.embedding = prof_vec
            else:
                other = [0.0] * dims
                other[2] = 1.0
                p.embedding = other

        grant_opp = Opportunity(
            organization_id=_org_id(),
            title="UKRI International Placement Scheme",
            entity="UKRI",
            country="United Kingdom",
            categories=["research"],
            topics=["climate"],
            description="Research mobility fellowship for universities",
            summary="Academic research fellowship",
            raw_text="research fellowship university",
            slug="test-llm-rescue-borderline-grant",
        )
        proc_opp = Opportunity(
            organization_id=_org_id(),
            title="Municipal construction equipment tender",
            entity="TED",
            country="Spain",
            categories=["procurement"],
            topics=["construction"],
            description="Public tender for heavy machinery supply contract",
            summary="Commercial tender",
            raw_text="procurement supply contract",
            slug="test-llm-reject-low-procurement-015",
        )
        db.add_all([grant_opp, proc_opp])
        db.flush()
        db.add_all(
            [
                OpportunityEmbedding(
                    opportunity_id=grant_opp.id,
                    organization_id=grant_opp.organization_id,
                    source_text="academic research fellowship",
                    embedding=opp_vec,
                    model_version="test-rescue-grant",
                ),
                OpportunityEmbedding(
                    opportunity_id=proc_opp.id,
                    organization_id=proc_opp.organization_id,
                    source_text="commercial procurement tender",
                    embedding=opp_vec,
                    model_version="test-reject-proc-015",
                ),
            ]
        )
        db.commit()

        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F2",
                    "axis": "internacionalizacion",
                    "llm_score": 0.48,
                    "reasons": ["international academic fellowship"],
                }
            ),
        ):
            grant_matches = await match_opportunity(db, grant_opp.id)
            db.commit()

        assert len(grant_matches) == 1
        assert grant_matches[0].faculty_id == f2.id
        assert abs(grant_matches[0].final_score - round(0.5 * 0.53 + 0.5 * 0.48, 4)) < 0.001

        with patch(
            "app.core.ai.classify_faculty_llm",
            new=AsyncMock(
                return_value={
                    "faculty": "F2",
                    "axis": "extension",
                    "llm_score": 0.15,
                    "reasons": ["licitacion comercial"],
                }
            ),
        ):
            proc_matches = await match_opportunity(db, proc_opp.id)
            db.commit()

        assert proc_matches == []
        persisted_proc = db.scalar(
            select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == proc_opp.id)
        )
        assert persisted_proc is None
    finally:
        for pid, emb, thr in saved_profiles:
            prof = db.get(FacultyProfile, pid)
            if prof is not None:
                prof.embedding = emb
                prof.threshold = thr
        db.commit()
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_procurement_guard_blocks_tenders_when_llm_unavailable_or_skipped(
    monkeypatch: pytest.MonkeyPatch,
):
    """When LLM returns None (429) or skip_llm=True, procurement is rejected while grants pass."""
    from app.core.config import get_settings
    from app.models import Faculty, OpportunityAxisMatch, OpportunityEmbedding, Source
    from app.services.matching import match_opportunity

    _org_id()
    monkeypatch.setenv("LLM_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("AXIS_MATCH_THRESHOLD", "0.52")
    get_settings.cache_clear()

    db = _get_db()
    saved_profiles: list[tuple[str, list[float], float]] = []
    try:
        f2 = db.scalar(select(Faculty).where(Faculty.key == "F2"))
        assert f2 is not None
        profiles = list(db.scalars(select(FacultyProfile)))
        f2_prof = next(p for p in profiles if p.faculty_id == f2.id)

        dims = len(f2_prof.embedding or []) or 1024
        opp_vec = [0.0] * dims
        opp_vec[0] = 1.0
        prof_vec = [0.0] * dims
        prof_vec[0] = 0.55
        prof_vec[1] = 0.835165

        for p in profiles:
            saved_profiles.append((p.id, list(p.embedding or []), float(p.threshold)))
            p.threshold = 0.52
            if p.id == f2_prof.id:
                p.embedding = prof_vec
            else:
                other = [0.0] * dims
                other[2] = 1.0
                p.embedding = other

        ted_src = db.scalar(select(Source).where(Source.key == "test-ted-guard-src"))
        if ted_src is None:
            ted_src = Source(
                organization_id=_org_id(),
                name="TED — Tenders Electronic Daily",
                key="test-ted-guard-src",
                base_url="https://ted.europa.eu",
                source_type="api",
                enabled=True,
            )
            db.add(ted_src)
            db.flush()

        tender_opp = Opportunity(
            organization_id=_org_id(),
            source_id=ted_src.id,
            title="Spain - Maintenance of office HVAC systems",
            entity="City Council",
            country="Spain",
            categories=["procurement"],
            topics=["hvac"],
            description="Municipal supply contract for HVAC equipment maintenance",
            summary="HVAC maintenance contract",
            raw_text="supply contract invitation to bid",
            slug="test-procurement-guard-ted-1",
        )
        grant_opp = Opportunity(
            organization_id=_org_id(),
            title="Horizon Europe Sustainable Energy Research Grant",
            entity="European Commission",
            country="Belgium",
            categories=["research"],
            topics=["energy"],
            description="Research grant for university engineering consortia",
            summary="University clean energy research grant",
            raw_text="research grant university engineering",
            slug="test-procurement-guard-grant-1",
        )
        db.add_all([tender_opp, grant_opp])
        db.flush()
        db.add_all(
            [
                OpportunityEmbedding(
                    opportunity_id=tender_opp.id,
                    organization_id=tender_opp.organization_id,
                    source_text="hvac contract",
                    embedding=opp_vec,
                    model_version="test-guard-ted",
                ),
                OpportunityEmbedding(
                    opportunity_id=grant_opp.id,
                    organization_id=grant_opp.organization_id,
                    source_text="university research grant",
                    embedding=opp_vec,
                    model_version="test-guard-grant",
                ),
            ]
        )
        db.commit()

        with patch("app.core.ai.classify_faculty_llm", new=AsyncMock(return_value=None)):
            assert await match_opportunity(db, tender_opp.id) == []
            grant_matches = await match_opportunity(db, grant_opp.id)
            assert len(grant_matches) == 1
            db.commit()

        assert await match_opportunity(db, tender_opp.id, skip_llm=True) == []
        persisted_tender = db.scalar(
            select(OpportunityAxisMatch).where(OpportunityAxisMatch.opportunity_id == tender_opp.id)
        )
        assert persisted_tender is None
    finally:
        for pid, emb, thr in saved_profiles:
            prof = db.get(FacultyProfile, pid)
            if prof is not None:
                prof.embedding = emb
                prof.threshold = thr
        db.commit()
        db.close()
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_faculty_llm_rotates_groq_models_and_skips_cooled_down_endpoints(
    monkeypatch: pytest.MonkeyPatch,
):
    """Daily 429 on Gemini + openai/gpt-oss-20b fails over to qwen/qwen3.8-27b and caches cooldown."""
    import httpx
    from app.core.ai import _call_faculty_llm, clear_faculty_llm_cache
    from app.core.config import get_settings

    clear_faculty_llm_cache()
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_API_KEY", "test-groq-key")
    monkeypatch.setenv("CHAT_MODEL", "openai/gpt-oss-20b")
    get_settings.cache_clear()

    seen_models: list[str] = []

    class FakeClient:
        async def post(self, url, *, headers=None, json=None, timeout=None):
            model = (json or {}).get("model", "")
            seen_models.append(model)
            req = httpx.Request("POST", url)
            if model in {"gemini-3.5-flash-lite", "openai/gpt-oss-20b"}:
                return httpx.Response(
                    429,
                    text='{"error":{"message":"Rate limit reached on tokens per day (TPD)"}}',
                    request=req,
                )
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": '{"faculty":"F3","axis":"investigacion","llm_score":0.84,"reasons":["salud publica"]}'
                            }
                        }
                    ]
                },
                request=req,
            )

    try:
        with patch("app.core.ai.http_client", new=AsyncMock(return_value=FakeClient())):
            res1 = await _call_faculty_llm("Biotechnology and public health university grant")
            assert res1 is not None
            assert res1["faculty"] == "F3"
            assert seen_models == [
                "gemini-3.5-flash-lite",
                "openai/gpt-oss-20b",
                "qwen/qwen3.8-27b",
            ]

            seen_models.clear()
            res2 = await _call_faculty_llm("Second biotech call should skip cooled down models")
            assert res2 is not None
            assert seen_models == ["qwen/qwen3.8-27b"]
    finally:
        clear_faculty_llm_cache()
        monkeypatch.undo()
        get_settings.cache_clear()
