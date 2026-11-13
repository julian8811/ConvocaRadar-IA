"""Enmiendas sobre convocatorias (B3, 2026-11-13).

Antes ``_update_opportunity`` era backfill-only: si la fuente prorrogaba el
plazo, el valor guardado no cambiaba. El sistema capturaba convocatorias pero
no sus cambios.

Contrato:
- ``close_date`` / ``open_date`` se aplican si el valor entrante difiere,
- cada cambio queda registrado en ``opportunity_revisions`` (campo, antes,
  después) para avisar y auditar,
- un valor entrante ``None`` **nunca** borra el guardado.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.models import OpportunityRevision
from app.schemas import OpportunityCreate


def _opportunity(**kw):
    base = dict(
        id="opp-1",
        title="Viejo",
        entity="Entidad",
        country="Colombia",
        region=None,
        language="es",
        categories=[],
        topics=[],
        description="",
        summary="",
        raw_text="",
        official_url=None,
        application_url=None,
        funding_amount_value=None,
        funding_amount_currency=None,
        funding_amount_raw=None,
        open_date=None,
        close_date=datetime(2026, 12, 1),
        requirements=[],
        documents_required=[],
        evaluation_criteria=[],
        restrictions=[],
        risk_flags=[],
        confidence_score=0.5,
        status="open",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _data(**kw):
    base = dict(
        title="Nuevo título",
        entity="Entidad",
        country="Colombia",
        official_url="https://example.com/c/1",
        summary="Resumen con contenido real",
        raw_text="texto",
        close_date=datetime(2026, 12, 1),
    )
    base.update(kw)
    return OpportunityCreate(**base)


def _revisions(db) -> list[OpportunityRevision]:
    return [
        call.args[0]
        for call in db.add.call_args_list
        if isinstance(call.args[0], OpportunityRevision)
    ]


def test_deadline_extension_is_applied_and_recorded():
    from app.services.opportunity import _update_opportunity

    db = MagicMock()
    opp = _opportunity()
    new_close = datetime(2027, 1, 15)

    _update_opportunity(opp, _data(close_date=new_close), "Nuevo título", db=db)

    assert opp.close_date == new_close, "la prórroga se aplica"
    revs = _revisions(db)
    assert len(revs) == 1
    assert revs[0].field == "close_date"
    assert revs[0].old_value == "2026-12-01T00:00:00"
    assert revs[0].new_value == "2027-01-15T00:00:00"


def test_same_deadline_records_nothing():
    from app.services.opportunity import _update_opportunity

    db = MagicMock()
    opp = _opportunity()

    _update_opportunity(opp, _data(close_date=datetime(2026, 12, 1)), "X", db=db)

    assert _revisions(db) == []


def test_missing_incoming_deadline_does_not_erase():
    from app.services.opportunity import _update_opportunity

    db = MagicMock()
    opp = _opportunity()

    _update_opportunity(opp, _data(close_date=None), "X", db=db)

    assert opp.close_date == datetime(2026, 12, 1)
    assert _revisions(db) == []


def test_open_date_change_is_recorded():
    from app.services.opportunity import _update_opportunity

    db = MagicMock()
    opp = _opportunity(open_date=datetime(2026, 10, 1))

    _update_opportunity(opp, _data(open_date=datetime(2026, 10, 5)), "X", db=db)

    revs = _revisions(db)
    assert len(revs) == 1 and revs[0].field == "open_date"
    assert opp.open_date == datetime(2026, 10, 5)
