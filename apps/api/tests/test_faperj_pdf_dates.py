"""FAPERJ: cronograma flattening + filtro de PDFs "Resultado" (T12).

Dos defectos reales del edital FAPERJ:
1. Su cronograma llega como tabla aplanada y usa ``13 de março / 2026`` — con
   barra antes del año —, que el extractor de fechas no reconocía.
2. El listado mezcla editais (convocatorias) con ``Resultado Preliminar`` y
   ``Resultado Final`` (listas de aprobados). Un resultado no es una
   convocatoria y no debe aportar fecha.
"""

from __future__ import annotations

import io
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.connectors import common

FAPERJ_SCHEDULE = (
    "Atividades Datas \n"
    "Lançamento do Programa 19 de Fevereiro /2027 \n"
    "Submissão de propostas on-line 19 de Fevereiro a 13 de março / 2027 \n"
    "Divulgação do resultado preliminar 16 de abril/ 2027 \n"
)


def test_faperj_schedule_year_with_slash_is_parsed() -> None:
    open_date, close_date = common.extract_dates(FAPERJ_SCHEDULE)

    assert close_date is not None, "el cronograma FAPERJ debe producir fecha de cierre"
    # Un cronograma aplanado no dice qué fecha es el cierre: el extractor toma
    # la más lejana del rango. Lo que importa para el gate es que haya fecha.
    assert close_date.year == 2027


def test_faperj_submission_line_resolves_to_its_own_deadline() -> None:
    _, close_date = common.extract_dates(
        "Submissão de propostas on-line 19 de Fevereiro a 13 de março / 2027"
    )

    assert close_date is not None
    assert (close_date.year, close_date.month, close_date.day) == (2027, 3, 13)


def test_slash_year_variant_does_not_break_plain_dates() -> None:
    _, close_date = common.extract_dates("Inscripciones hasta 15 de mayo de 2027")

    assert close_date is not None
    assert (close_date.year, close_date.month, close_date.day) == (2027, 5, 15)


def _pdf_bytes(lines: list[str]) -> bytes:
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    y = 800
    for line in lines:
        pdf.drawString(72, y, line)
        y -= 20
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_resultado_pdf_is_not_treated_as_convocatoria(monkeypatch) -> None:
    from app.connectors.configurable_html import (
        ConfigurableHtmlConnector,
        HtmlConnectorConfig,
    )

    raw = _pdf_bytes(
        [
            "Resultado Final : Edital FAPERJ N 01/2027 - Programa de Apoio",
            "Solicitante Instituicao Titulo",
            "Divulgacao 16 de abril de 2027",
        ]
    )
    async def fake_fetch(url, *, headers=None, method="GET", payload=None, retries=2, fallback_content_type="application/octet-stream"):
        # Firma real de common.fetch_httpx_bytes: un kwarg inventado debe fallar
        # acá y no en producción (pasó con timeout_seconds).
        return ("text/plain", raw, "application/pdf")

    monkeypatch.setattr(common, "fetch_httpx_bytes", fake_fetch)
    connector = ConfigurableHtmlConnector(
        source_key="faperj-brasil",
        base_url="https://www.faperj.br/",
        config=HtmlConnectorConfig(
            list_selectors=["a"],
            title_selectors=["a"],
            link_selectors=["a"],
            content_selectors=["main"],
            date_labels=["ate"],
        ),
    )

    result = await connector._enrich_from_pdf("https://www.faperj.br/x/Resultado_Final.pdf")

    assert result is None, "un PDF de resultado no debe aportar fecha de convocatoria"
