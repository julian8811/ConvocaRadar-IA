"""Idartes / CultuRed API connector (T12).

The portafolio page is a SPA: no data in the HTML, detail client-rendered. The
JSON behind it carries the schedule, so the closing date is finally readable.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from app.connectors.base import RawSourceResult
from app.connectors.cultured_api import CulturedConvocatoriasConnector, extract_window

PAYLOAD = {
    "error": 0,
    "respuesta": [
        {
            "id": 700,
            "estado": "Abierta",
            "entidad": "SCRD",
            "anio": 2027,
            "nombre": "Beca LEP de Circulación Teatral 2027",
            "tipo_programa": "Becas LEP",
            "link": "https://cultured.gov.co/detalle/convocatorias/700",
            "cronograma": [
                {"tipo_evento": "Publicación de la convocatoria", "fecha_inicio": "2027-01-10"},
                {"tipo_evento": "Apertura de la convocatoria", "fecha_inicio": "2027-01-20"},
                {
                    "tipo_evento": "Inicio registro de entidades e Inscripción de proyectos",
                    "fecha_inicio": "2027-01-20",
                },
                {
                    "tipo_evento": "Cierre registro de entidades e Inscripción de proyectos",
                    "fecha_inicio": "2027-03-15",
                },
                {"tipo_evento": "Publicación del listado de elegibles", "fecha_inicio": "2027-06-01"},
            ],
        },
        {
            "id": 595,
            "estado": "Finalizada",
            "entidad": "SCRD",
            "anio": 2025,
            "nombre": "Programa Distrital de Apoyos Concertados 2025",
            "tipo_programa": "Apoyos concertados",
            "link": None,
            "cronograma": [
                {"tipo_evento": "Apertura de la convocatoria", "fecha_inicio": "2024-10-04"},
                {
                    "tipo_evento": "Cierre registro de entidades e Inscripción de proyectos",
                    "fecha_inicio": "2024-11-28",
                },
            ],
        },
    ],
}


def _raw(payload: object) -> RawSourceResult:
    return RawSourceResult(
        source_key="idartes-pde-portafolio-2026",
        url="https://fomento.cultured.gov.co/api/convocatorias_publicadas",
        content=json.dumps(payload),
        content_type="application/json",
    )


def test_window_uses_registration_close_not_the_last_event() -> None:
    open_date, close_date = extract_window(PAYLOAD["respuesta"][0]["cronograma"])

    assert open_date == datetime(2027, 1, 20)
    assert close_date == datetime(2027, 3, 15), "el cierre es la inscripción, no la publicación de elegibles"


def test_window_ignores_schedule_without_close_event() -> None:
    cronograma = [{"tipo_evento": "Publicación del listado", "fecha_inicio": "2027-06-01"}]

    assert extract_window(cronograma) == (None, None)


@pytest.mark.asyncio
async def test_parse_maps_titles_dates_and_ids() -> None:
    connector = CulturedConvocatoriasConnector()
    candidates = await connector.parse(_raw(PAYLOAD))

    assert len(candidates) == 2
    first = candidates[0]
    assert first.title.startswith("Beca LEP de Circulación")
    assert first.close_date == datetime(2027, 3, 15)
    assert first.open_date == datetime(2027, 1, 20)
    assert first.external_id == "idartes-700-2027"
    assert first.official_url == "https://cultured.gov.co/detalle/convocatorias/700"
    assert first.country == "Colombia"


@pytest.mark.asyncio
async def test_parse_skips_items_without_close_date() -> None:
    payload = {
        "respuesta": [
            {
                "id": 1,
                "nombre": "Convocatoria sin cronograma",
                "cronograma": [{"tipo_evento": "Publicación", "fecha_inicio": "2027-01-01"}],
            }
        ]
    }
    connector = CulturedConvocatoriasConnector()

    assert await connector.parse(_raw(payload)) == []


@pytest.mark.asyncio
async def test_parse_survives_a_non_json_body() -> None:
    connector = CulturedConvocatoriasConnector()
    raw = RawSourceResult(
        source_key="idartes-pde-portafolio-2026",
        url="https://fomento.cultured.gov.co/api/convocatorias_publicadas",
        content="<html>gateway error</html>",
        content_type="text/html",
    )

    assert await connector.parse(raw) == []
