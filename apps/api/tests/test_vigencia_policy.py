"""Política de vigencia revisada (T2, 2026-11-13).

Medido en prod: novo-nordisk-grants parseaba 140 candidatos y 137 (98%) se
descartaban por falta de ``close_date``. El hueco es del extractor, no de la
fuente, así que la convocatoria se acepta como **no verificada**.

Contrato fijado acá:
- fecha ausente o no parseable → se ACEPTA, con ``confidence_score`` degradado;
- fecha en el pasado → se RECHAZA (la fuente declara que venció);
- fecha futura → pasa intacta, sin tocar la confianza.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.scraper.runner import UNVERIFIED_CONFIDENCE, apply_vigencia_policy


def _candidate(close_date, confidence: float = 0.8) -> SimpleNamespace:
    return SimpleNamespace(close_date=close_date, confidence_score=confidence)


def test_missing_close_date_is_accepted_as_unverified():
    cand = _candidate(None)

    assert apply_vigencia_policy(cand) is None
    assert cand.confidence_score == UNVERIFIED_CONFIDENCE


def test_unparseable_close_date_is_treated_as_missing():
    cand = _candidate("no-parseable")

    assert apply_vigencia_policy(cand) is None
    assert cand.confidence_score == UNVERIFIED_CONFIDENCE


def test_past_close_date_is_still_rejected():
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    cand = _candidate(past)

    reason = apply_vigencia_policy(cand)

    assert reason is not None
    assert "pasada" in reason
    assert cand.confidence_score == 0.8, "una vencida no se degrada: se rechaza"


def test_future_close_date_passes_untouched():
    future = datetime.now(UTC).replace(tzinfo=None) + timedelta(days=10)
    cand = _candidate(future)

    assert apply_vigencia_policy(cand) is None
    assert cand.confidence_score == 0.8


def test_unverified_never_raises_confidence():
    cand = _candidate(None, confidence=0.05)

    assert apply_vigencia_policy(cand) is None
    assert cand.confidence_score == 0.05
