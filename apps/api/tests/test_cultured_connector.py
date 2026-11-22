"""SICON → CultuRed: the legacy key now reads the CultuRed public API.

The heavy lifting lives in ``CulturedConvocatoriasConnector`` (Idartes); the
SICON key is a subclass that keeps the API but changes the prefix and default
entity. These tests pin the key wiring and the mapping on a real-shaped payload.
"""

from __future__ import annotations

import json

import pytest

from app.connectors.base import RawSourceResult
from app.connectors.cultured_api import CulturedBogotaConnector
from app.connectors.registry import get_connector

API_URL = "https://fomento.cultured.gov.co/api/convocatorias_publicadas"

PAYLOAD = {
    "error": 0,
    "total_registro": 2,
    "respuesta": [
        {
            "id": 595,
            "estado": "Finalizada",
            "nombre": "Programa Distrital de Apoyos Concertados 2025",
            "entidad": "SCRD",
            "tipo_programa": "Programa distrital de apoyos concertados",
            "cronograma": [
                {
                    "tipo_evento": "Cierre registro de entidades e Inscripción de proyectos",
                    "fecha_inicio": "2024-11-28",
                }
            ],
        },
        {
            "id": 601,
            "estado": "Abierta",
            "nombre": "Programa Distrital de Estímulos 2027",
            "entidad": "Secretaría Distrital de Cultura, Recreación y Deporte",
            "tipo_programa": "Programa distrital de estímulos",
            "cronograma": [
                {"tipo_evento": "Apertura de la convocatoria", "fecha_inicio": "2026-12-01"},
                {
                    "tipo_evento": "Inicio registro de entidades e Inscripción de proyectos",
                    "fecha_inicio": "2026-12-01",
                },
                {
                    "tipo_evento": "Cierre registro de entidades e Inscripción de proyectos",
                    "fecha_inicio": "2027-01-15",
                },
                {
                    "tipo_evento": "Cierre verificación de documentación",
                    "fecha_inicio": "2027-02-01",
                },
            ],
        },
    ],
}


def _raw() -> RawSourceResult:
    return RawSourceResult(
        source_key="sicon-bogota-estimulos",
        url=API_URL,
        content=json.dumps(PAYLOAD),
        content_type="application/json",
    )


def test_registered_as_sicon_key() -> None:
    connector = get_connector("sicon-bogota-estimulos")
    assert isinstance(connector, CulturedBogotaConnector)
    assert connector.source_key == "sicon-bogota-estimulos"


@pytest.mark.asyncio
async def test_parse_maps_window_and_prefix() -> None:
    candidates = {c.title: c for c in await CulturedBogotaConnector().parse(_raw())}

    opened = candidates["Programa Distrital de Estímulos 2027"]
    assert opened.external_id == "cultured-601"
    assert opened.open_date is not None
    assert opened.open_date.date().isoformat() == "2026-12-01"
    assert opened.close_date is not None
    assert opened.close_date.date().isoformat() == "2027-01-15"
    assert opened.official_url == API_URL  # no per-record link in this payload
    assert opened.summary == "Programa distrital de estímulos"

    closed = candidates["Programa Distrital de Apoyos Concertados 2025"]
    assert closed.close_date is not None and closed.close_date.date().isoformat() == "2024-11-28"


@pytest.mark.asyncio
async def test_validate_rejects_a_call_without_close_date() -> None:
    from app.connectors.base import OpportunityCandidate

    connector = CulturedBogotaConnector()
    no_date = OpportunityCandidate(
        title="Sin fecha", entity="SCRD", country="Colombia", official_url=API_URL
    )
    assert (await connector.validate(no_date)).ok is False
