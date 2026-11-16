"""T2/S2: opt-out *por fuente* de la verificación de reachability de URLs.

``create_opportunity`` nullifica ``official_url`` cuando el probe HTTP dice
"inalcanzable". Para fuentes servidas detrás de un WAF (Imperva/Incapsula) el
probe recibe el shell del challenge, se interpreta como link muerto y se borra
una URL válida. Medido en producción: las 5 oportunidades de
``caf-convocatorias`` con ``close_date`` quedaron con ``official_url = NULL``.

Contrato que fijan estos tests:

- fuente declarada como "verificación no confiable" -> la URL del conector se
  conserva y no se gasta un probe contra el WAF;
- cualquier otra fuente -> mismo comportamiento que antes (se nullifica).

Sin red real: el probe está monkeypatcheado. DB in-memory aislada (mismo
patrón que ``test_quarantine_cohort.py``), así que no toca la DB compartida.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import Base
from app.models import Opportunity, Source
from app.schemas import OpportunityCreate
from app.services.opportunity import clear_bulk_cache, create_opportunity

#: Ficha real de caf.com (host detrás de Imperva): el conector la extrae bien.
CAF_URL = "https://www.caf.com/es/conocimiento/tematicas/investigacion/convocatorias/re-set-2026/"
#: Fuente sin WAF: el probe sigue mandando.
PLAIN_URL = "https://grants.example.gov/opportunity/123"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture()
def db() -> Iterator[Session]:
    """Isolated in-memory session — hermetic by design."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
        clear_bulk_cache()


@pytest.fixture()
def probed_urls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Force the reachability probe answer to False and record its calls."""
    calls: list[str] = []

    async def _unreachable(url: str) -> bool:
        calls.append(url)
        return False

    monkeypatch.setattr("app.services.opportunity.async_url_is_reachable", _unreachable)
    return calls


def _source(db: Session, key: str) -> Source:
    source = Source(name=key, key=key, base_url="https://example.com/convocatorias")
    db.add(source)
    db.flush()
    return source


async def _persist(db: Session, source: Source | None, official_url: str) -> Opportunity:
    opportunity = await create_opportunity(
        db,
        OpportunityCreate(
            source_id=source.id if source is not None else None,
            external_id=f"optout-{_now().timestamp()}-{official_url[-12:]}",
            title="Convocatoria RE-SET turismo",
            entity="CAF",
            country="Colombia",
            categories=["turismo"],
            summary="Convocatoria de turismo sostenible.",
            raw_text="Convocatoria RE-SET para proyectos de turismo sostenible. " * 4,
            official_url=official_url,
            close_date=_now() + timedelta(days=30),
        ),
    )
    db.flush()
    return opportunity


class TestUrlReachabilityOptOut:
    async def test_declared_source_keeps_official_url_when_probe_says_unreachable(
        self, db: Session, probed_urls: list[str]
    ) -> None:
        """`caf-convocatorias` (WAF): la URL del conector sobrevive al probe."""
        source = _source(db, "caf-convocatorias")

        opportunity = await _persist(db, source, CAF_URL)

        assert opportunity.official_url == CAF_URL
        # No gastamos un probe (ni 5s de timeout) contra el WAF: la respuesta es
        # conocida de antemano para esta fuente.
        assert CAF_URL not in probed_urls

    async def test_undeclared_source_nulls_official_url_as_before(
        self, db: Session, probed_urls: list[str]
    ) -> None:
        """Fuente no declarada: comportamiento byte-idéntico al actual."""
        source = _source(db, "grants-gov")

        opportunity = await _persist(db, source, PLAIN_URL)

        assert opportunity.official_url is None
        assert PLAIN_URL in probed_urls

    async def test_opportunity_without_source_row_still_nulls_official_url(
        self, db: Session, probed_urls: list[str]
    ) -> None:
        """PRESERVE: sin fila de `sources` no hay key — el probe sigue mandando."""
        opportunity = await _persist(db, None, PLAIN_URL)

        assert opportunity.official_url is None
        assert PLAIN_URL in probed_urls
