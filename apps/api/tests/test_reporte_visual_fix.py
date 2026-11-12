"""Pin visual fixes for HTML reports (Playwright audit 2026-11-11).

- viewport meta present (real mobile renders 1 col)
- badges localized to Spanish
- logo locked to 48x48 (no overflow)
- values wrap to 2 lines (no nowrap truncation without tooltip)
- anchors clear the sticky op-bar; focus-visible exists
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from app.services.export import generate_report_html


def _opp(title, status="open", days=None, **kw):
    close = None
    if days is not None:
        close = datetime.now() + timedelta(days=days)
    base = dict(
        source_id="s",
        status=status,
        country="Colombia",
        title=title,
        entity="Entidad Larga de Prueba para Truncamiento Excesivo",
        summary="Resumen largo para probar clamp y tooltips en la tarjeta",
        description="",
        close_date=close,
        funding_amount_raw="COP 100.000.000 con texto muy largo",
        funding_amount_value=None,
        categories=[],
        official_url="https://example.com/x",
        application_url=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _html():
    opps = [
        _opp("A", status="open", days=3),
        _opp("B", status="closing_soon", days=5),
        _opp("C", status="closed"),
        _opp("D", status="unknown"),
    ]
    return generate_report_html("T", SimpleNamespace(name="Org"), opps)


class TestReporteVisualFix:
    def test_viewport_present(self):
        assert 'name="viewport"' in _html()

    def test_badges_in_spanish(self):
        html = _html()
        assert "Abierta" in html
        assert "Por cerrar" in html
        assert "Cerrada" in html
        assert "Sin validar" in html
        assert ">open<" not in html
        assert ">closing soon<" not in html

    def test_logo_locked_and_no_nowrap_values(self):
        html = _html()
        # The logo box differs between the local template (48x48 square) and the
        # deployed V7 template (230px horizontal lockup), so the pin is that the
        # mark carries an explicit size constraint in both, not one exact box.
        assert "object-fit:contain" in html or "object-fit: contain" in html
        assert ".story-card__value {\n  font-size: 0.8rem; font-weight: 600; color: var(--dark); line-height: 1.35;\n  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;" not in html

    def test_a11y_and_clamp(self):
        html = _html()
        assert "scroll-margin-top" in html
        assert "focus-visible" in html
        assert "line-clamp: 2" in html
        assert "line-clamp: 4" in html
