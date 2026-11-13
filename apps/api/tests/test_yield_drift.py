"""Alerta de deriva de rendimiento (C1, 2026-11-13).

Antes solo se detectaba el **cero**: cinco corridas vacías y la fuente se
pausaba. Una fuente que seguía viva pero caía de 100 a 3 ítems por corrida
pasaba invisible, igual que un portal que cambió de diseño.

Contrato:
- base = mediana de ``items_found`` en las últimas corridas **con** ítems,
- con menos de 3 corridas o base < 5 no se evalúa (es ruido),
- alerta si la corrida cae >= 80% contra la base,
- el cero no entra acá: ya lo cubren ``consecutive_empty_runs`` y
  ``selector_failures``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


def test_drop_detected_at_eighty_percent_loss():
    from app.scraper.runner import yield_drop_detected

    assert yield_drop_detected(100.0, 20) is True
    assert yield_drop_detected(100.0, 10) is True


def test_no_drop_below_threshold():
    from app.scraper.runner import yield_drop_detected

    assert yield_drop_detected(100.0, 21) is False
    assert yield_drop_detected(100.0, 90) is False


def test_zero_is_not_a_drift_signal():
    from app.scraper.runner import yield_drop_detected

    assert yield_drop_detected(100.0, 0) is False


def test_small_baseline_is_not_evaluated():
    from app.scraper.runner import yield_drop_detected

    assert yield_drop_detected(4.0, 1) is False
    assert yield_drop_detected(None, 1) is False


def test_baseline_is_the_median_of_recent_runs_with_items():
    from app.scraper import runner

    db = MagicMock()
    db.scalars.return_value.all.return_value = [100, 90, 80]

    assert runner._yield_baseline(db, "src-1") == 90.0


def test_baseline_needs_at_least_three_runs():
    from app.scraper import runner

    db = MagicMock()
    db.scalars.return_value.all.return_value = [100, 90]

    assert runner._yield_baseline(db, "src-1") is None


def test_baseline_empty_history_is_none():
    from app.scraper import runner

    db = MagicMock()
    db.scalars.return_value.all.return_value = []

    assert runner._yield_baseline(db, "src-1") is None
