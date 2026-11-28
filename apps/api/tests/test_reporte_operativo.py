"""Opcion B — operational priority layer (TDD).

Large reports (> 12 items) must prioritize: sticky priority bar with counts,
urgent closings as cards first, the rest in a dense 1-row-per-item table,
and the unvalidated backlog collapsed. Small reports keep the legacy
full-card layout (structural compat) and only gain the priority bar.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

from app.services.export import generate_report_html


def _opp(title, status="open", days=None, **kw):
    close = None
    if days is not None:
        close = datetime.now() + timedelta(days=days)  # naive; compared at date level
    base = dict(
        source_id="src-1",
        status=status,
        country="Colombia",
        title=title,
        entity="Test Entity",
        summary="Summary",
        description="",
        close_date=close,
        funding_amount_raw="",
        funding_amount_value=None,
        categories=[],
        official_url="",
        application_url=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _big(n=15):
    # NOTE: titles carry "-" (outside the base64 alphabet) so find() can't
    # match the embedded logo bytes in <head>.
    opps = [_opp("U-urgent-%d" % i, days=3) for i in range(3)]
    opps += [_opp("R-rest-%d" % i, days=60) for i in range(n - 5)]
    opps += [_opp("X-backlog-%d" % i, status="unknown") for i in range(2)]
    return opps


class TestOperationalLayer:
    def test_small_reports_keep_full_cards_and_gain_priority_bar(self):
        html = generate_report_html("R", SimpleNamespace(name="Org"), [_opp("A"), _opp("B")])
        assert "Todas las convocatorias" in html
        assert "story-grid" in html
        assert "op-bar" in html  # priority bar is always present

    def test_large_reports_prioritize_urgent_with_cards_and_annex(self):
        html = generate_report_html("R", SimpleNamespace(name="Org"), _big())
        assert "op-bar" in html
        assert "Por cerrar" in html
        assert "annex-table" in html
        assert "<details" not in html
        assert 'id="anexo"' in html
        assert 'id="indice"' in html
        assert "print-cover" in html
        assert "print-url" in html
        assert "inst-footer" in html
        assert html.find("U-urgent-0") < html.find("R-rest-0")  # urgent cards before rest cards

    def test_large_unsectorized_has_no_grouping_markup(self):
        html = generate_report_html("R", SimpleNamespace(name="Org"), _big())
        assert "sector-group" not in html

    def test_no_external_fonts_or_network(self):
        html = generate_report_html("R", SimpleNamespace(name="Org"), _big())
        assert "fonts.googleapis.com" not in html


class TestInstitutionalExports:
    def test_csv_bom_semicolon_spanish_headers(self):
        from app.services.export import export_csv

        text = export_csv([_opp("A-1"), _opp("B-2", status="unknown")])
        assert text.startswith("\ufeff")
        header = text.splitlines()[0]
        assert header.lstrip("\ufeff").split(";")[0] == "Titulo"
        assert "Monto_valor" in header and "URL_oficial" in header and "Sector" in header

    def test_xlsx_branded_header_filter_freeze(self):
        import io

        import openpyxl

        from app.services.export import export_xlsx

        data = export_xlsx([_opp("A-1"), _opp("B-2", status="unknown")])
        wb = openpyxl.load_workbook(io.BytesIO(data))
        ws = wb.active
        assert ws.title == "Convocatorias"
        assert ws["A1"].fill.fgColor.rgb == "00172139"
        assert ws.auto_filter.ref.startswith("A4:")
        assert ws.freeze_panes == "A5"
        assert ws["A4"].value == "Titulo"

    def test_editorial_cards_unescape_entities_localize_chips_and_clear_zero_amount(self):
        items = [
            _opp(
                "DOJ FY 2026 &ndash; Model Cities Initiative",
                days=5,
                categories=["grants", "federal funding"],
                funding_amount_raw="$0",
                funding_amount_value=0.0,
                sector="otros",
            ),
            _opp(
                "Segunda convocatoria sin categorias",
                days=25,
                categories=[],
                topics=["energía solar", "sostenibilidad"],
                funding_amount_raw="budget of the program is around 30 million",
                sector=None,
            ),
        ] + [_opp(f"Convocatoria {i}", days=30 + i) for i in range(12)]
        html = generate_report_html("R", SimpleNamespace(name="Org"), items)
        assert "&amp;ndash;" not in html
        assert "DOJ FY 2026 – Model Cities Initiative" in html
        assert "Financiación Federal" in html
        assert "Subvenciones" in html
        assert ">grants<" not in html
        assert ">federal funding<" not in html
        assert "Hasta 30 millones" in html
        assert "No monetario / Reconocimiento" in html
        assert "#energía solar" in html
        assert "Según publicación oficial" in html

    def test_noisy_css_js_and_stubs_filtered_from_summaries(self):
        from app.services.export import _is_noisy_summary_text

        assert _is_noisy_summary_text('window.dataLayer = window.dataLayer || []; function gtag(){}')
        assert _is_noisy_summary_text('.jet-listing-dynamic-post-7 .elementor-element-3332c75 {color:red}')
        assert _is_noisy_summary_text('G27AS00148 DOI-USGS1 posted')
        assert _is_noisy_summary_text('PRIMA — Evaluation periodEvaluation end date: 11/12/2026')
        assert _is_noisy_summary_text('Skip to content Secihti Ciencia y Humanidades')
        assert _is_noisy_summary_text('close Volver Arriba Cerrar EVENTOS INICIO INSTITUCIONAL')

        noisy_opp = _opp(
            "Ayudas Juan de la Cierva 2026",
            days=5,
            summary='window.dataLayer = window.dataLayer || []; function gtag(){}',
            description="Ayudas posdoctorales para incorporación de investigadores en centros españoles.",
        )
        html = generate_report_html("R", SimpleNamespace(name="Org"), [noisy_opp] + [_opp(f"X-{i}", days=30) for i in range(13)])
        assert "window.dataLayer" not in html
        assert "Ayudas posdoctorales para incorporación de investigadores" in html

    def test_multifaceted_filter_bar_and_card_attributes(self):
        opps = [
            _opp("Salud Colombia", country="Colombia", entity="Minciencias", sector="salud", days=5, funding_amount_raw="USD 50.000", funding_amount_value=50000.0),
            _opp("Ambiente Chile", country="Chile", entity="ANID", sector="ambiente", days=45),
        ] + [_opp(f"Extra-{i}", country="España", entity="AEI", sector="educación", days=20 + i) for i in range(12)]
        html = generate_report_html("R", SimpleNamespace(name="Org"), opps)
        for elem_id in (
            'id="cm-filter-search"',
            'id="cm-filter-country"',
            'id="cm-filter-sector"',
            'id="cm-filter-window"',
            'id="cm-filter-entity"',
            'id="cm-filter-sort"',
            'id="cm-filter-reset"',
            'id="cm-active-filters"',
            'id="cm-empty-state"',
            'id="cm-empty-reset"',
        ):
            assert elem_id in html
        for attr in ("data-country=", "data-sector=", "data-entity=", "data-days=", "data-amount-val=", "data-urgent=", "data-orig-idx="):
            assert attr in html
        assert '<option value="Colombia">Colombia (1)</option>' in html
        assert '<option value="salud">Salud (1)</option>' in html
        assert '<option value="Minciencias">Minciencias (1)</option>' in html
