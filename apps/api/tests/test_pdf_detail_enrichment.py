"""Detail enrichment for PDF editais (T12: FAPERJ keeps the date in the PDF).

FAPERJ publishes one PDF per edital and the listing has no dates. The generic
connector used to fetch the PDF as if it were HTML, extract nothing, and leave
the candidate undated — which the vigencia gate now quarantines. These tests
pin the PDF text path end to end.
"""

from __future__ import annotations

import io
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from app.connectors import common
from app.connectors.configurable_html import HtmlConnectorConfig, _is_pdf_url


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


def test_pdf_url_detection() -> None:
    assert _is_pdf_url("https://www.faperj.br/rp/downloads/Edital_22.pdf") is True
    assert _is_pdf_url("https://x.org/a/Edital.PDF?x=1") is True
    assert _is_pdf_url("https://www.faperj.br/edital/22") is False


def test_pdf_bytes_to_text_reads_document() -> None:
    raw = _pdf_bytes(["Edital FAPERJ N 22/2026", "Encerramento: 15/03/2027"])
    text = common.pdf_bytes_to_text(raw)
    assert "Edital FAPERJ" in text
    assert "15/03/2027" in text


def test_pdf_bytes_to_text_survives_garbage() -> None:
    assert common.pdf_bytes_to_text(b"not a pdf at all") == ""
    assert common.pdf_bytes_to_text(b"") == ""


@pytest.mark.asyncio
async def test_enrich_from_pdf_returns_close_date(monkeypatch) -> None:
    from app.connectors.configurable_html import ConfigurableHtmlConnector

    raw = _pdf_bytes(
        [
            "Edital FAPERJ N 22/2026 - Programa de Apoio",
            "Submissao de propostas ate 15/03/2027",
        ]
    )
    monkeypatch.setattr(
        common,
        "fetch_httpx_bytes",
        AsyncMock(return_value=("text/plain", raw, "application/pdf")),
    )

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
    result = await connector._enrich_from_pdf("https://www.faperj.br/x/Edital_22.pdf")

    assert result is not None
    close = result.get("close_date")
    assert isinstance(close, datetime)
    assert close.year == 2027
    assert close.month == 3
