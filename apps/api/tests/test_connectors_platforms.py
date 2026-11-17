"""Plataformas del directorio mundial — T13 (segunda mitad), spec S2.

Cinco agregadores que son **plataformas**, no páginas institucionales, así que
el transporte no se adivina: se mide (carril A/B de
``docs/ingenieria-inversa-runbook.md``).

Resultado de la medición en vivo (2026-11-17), que es lo que este archivo fija:

| Fuente | Transporte medido | Veredicto |
|---|---|---|
| ``funding-radar`` | JSON propio ``/data/soon.json`` (200, 582 KB, 224 filas) | se integra |
| ``grantbite`` | HTML SSR del listado + ``?page=N`` (200 con ``curl``; 403 al cliente del repo) | conector escrito, ``enabled: False`` |
| ``vc4a-programs`` | HTML WordPress (200, 69 KB, 9+5 tarjetas) | se integra |
| ``proposia`` | JSON ``/api/open-calls`` — robots.txt prohíbe ``/api/`` | NO se integra |
| ``f6s-programs`` | 405 + challenge de captcha al navegador real | NO se integra |

Offline total: cada parse corre contra el fixture versionado en
``tests/fixtures/`` (respuestas reales, sanitizadas) o contra un payload
mínimo inline cuando se prueba una rama negativa del contrato. Cero red.

Lo que se verifica por fuente, además de S2:
  (a) una convocatoria con cierre publicado queda con ``close_date`` real;
  (b) cierre no publicado → ``close_date=None`` + marca ``close-date-unknown``,
      nunca una fecha inventada;
  (c) ``official_url`` es absoluta y del dominio de la fuente (para
      ``funding-radar`` es la página del financiador, porque sus filas son
      hechos y el enlace al financiador es el dato);
  (d) detector anti-bot ESTRUCTURAL (marcador de WAF **y** cero tarjetas),
      nunca por marcador solo — lección de L4;
  (e) el ``enabled`` del seed coincide con lo medido en vivo (L9).
"""

from __future__ import annotations

import ast
import json
from datetime import date, datetime
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.factory import connector_for
from app.connectors.funding_radar import (
    MAX_CANDIDATES as FR_MAX_CANDIDATES,
)
from app.connectors.funding_radar import (
    SOURCE_KEY as FR_KEY,
)
from app.connectors.funding_radar import (
    FundingRadarConnector,
    is_challenge_page as fr_is_challenge,
)
from app.connectors.grantbite import MAX_PAGES as GB_MAX_PAGES
from app.connectors.grantbite import (
    SOURCE_KEY as GB_KEY,
)
from app.connectors.grantbite import (
    GrantbiteConnector,
    is_challenge_page as gb_is_challenge,
    list_page_url as gb_list_page_url,
)
from app.connectors.registry import get_connector, registered_keys
from app.connectors.vc4a import MAX_PAGES as VC4A_MAX_PAGES
from app.connectors.vc4a import (
    SOURCE_KEY as VC4A_KEY,
)
from app.connectors.vc4a import (
    Vc4aProgramsConnector,
    is_challenge_page as vc4a_is_challenge,
    programs_page_url as vc4a_page_url,
)

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).resolve().parents[1] / "app" / "db" / "seed.py"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _by_url(cands: list[OpportunityCandidate], needle: str) -> OpportunityCandidate:
    for cand in cands:
        if needle in cand.official_url:
            return cand
    raise AssertionError(f"no candidate for {needle}: {[c.official_url for c in cands]}")


def _by_title(cands: list[OpportunityCandidate], needle: str) -> OpportunityCandidate:
    for cand in cands:
        if needle.lower() in cand.title.lower():
            return cand
    raise AssertionError(f"no candidate titled {needle}: {[c.title for c in cands]}")


def _seed_definitions_by_key() -> dict[str, dict]:
    """Lee `source_definitions` del seed por AST (solo lectura, sin DB)."""
    tree = ast.parse(SEED_PATH.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "seed_default_sources":
            for stmt in node.body:
                if not isinstance(stmt, ast.Assign):
                    continue
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and target.id == "source_definitions":
                        return {item["key"]: item for item in ast.literal_eval(stmt.value)}
    raise AssertionError("source_definitions not found in seed_default_sources")


# ══════════════════════════════════════════════════════════════════════════
# funding-radar — API propia de datos en bloque (JSON, primer host)
# ══════════════════════════════════════════════════════════════════════════


def test_funding_radar_uses_its_own_bulk_json_endpoint() -> None:
    """El contrato es un fichero JSON propio, no el HTML de la SPA.

    Medido: ``GET /data/soon.json`` → 200 ``application/json``, 582.583 bytes,
    ``count: 224``, todas las filas con ``deadline``. ``/data/open.json``
    (5.475 KB, 1.194 filas) existe con el mismo esquema y se reserva para el
    backfill: la corrida diaria usa la rebanada de 30 días.
    """
    connector = FundingRadarConnector()
    assert connector.base_url == "https://fundingradar.eu/data/soon.json"
    assert connector.DATA_URL.endswith("/data/soon.json")
    assert 0 < FR_MAX_CANDIDATES <= 300


def test_funding_radar_parse_keeps_facts_and_real_close_date() -> None:
    cands = FundingRadarConnector().parse_payload(_read("funding_radar_soon.json"))
    assert len(cands) == 6, [c.title for c in cands]

    topic = _by_url(cands, "HORIZON-JU-EUROHPC-2026-SPT-10-01")
    assert topic.title == "Superconducting Platform Technologies"
    assert topic.entity == "European Commission"
    assert topic.close_date == datetime(2026, 11, 17)
    assert topic.open_date == datetime(2026, 8, 13)
    assert topic.external_id == "HORIZON-JU-EUROHPC-2026-SPT-10-01"
    assert FR_KEY in topic.topics
    assert "eu" in topic.topics

    grants_gov = _by_url(cands, "grants.gov/search-results-detail/357205")
    assert grants_gov.close_date == datetime(2026, 11, 17)
    assert grants_gov.external_id == "PAR-25-096"


def test_funding_radar_only_copies_text_the_row_allows_to_redistribute() -> None:
    """Cada fila declara su licencia: ``text_included`` manda.

    Las filas con ``text_included: true`` traen el texto del financiador y se
    conserva; las demás son *hechos* (título, financiador, fechas, URL) y el
    conector no inventa ni copia texto.
    """
    cands = FundingRadarConnector().parse_payload(_read("funding_radar_soon.json"))
    with_text = _by_url(cands, "HORIZON-JU-EUROHPC-2026-SPT-10-01")
    assert "Expected Outcome" in with_text.raw_text

    facts_only = _by_url(cands, "ncn.gov.pl/ogloszenia/konkursy/flamenco")
    assert facts_only.title == "FLAMENCO"
    assert "FLAMENCO" in facts_only.summary
    assert "Expected Outcome" not in facts_only.raw_text
    assert facts_only.close_date == datetime(2026, 11, 24)


def test_funding_radar_ignores_text_on_rows_that_do_not_allow_redistribution() -> None:
    """Guarda activa: si una fila ``text_included: false`` trae texto, no se copia."""
    payload = json.dumps(
        {
            "count": 2,
            "calls": [
                {
                    "id": 1,
                    "source": "ukri",
                    "source_ref": "ukri-ref",
                    "title": "Call sin permiso de redistribucion",
                    "funder": "UK Research and Innovation",
                    "programme": "UKRI",
                    "status": "open",
                    "opens_on": "2026-11-01",
                    "deadline": "2026-12-15",
                    "url": "https://www.ukri.org/opportunity/ejemplo/",
                    "summary": "PARAFRASIS-PROHIBIDA del resumen",
                    "scope": "ALCANCE-PROHIBIDO del alcance",
                    "text_included": False,
                },
                {
                    "id": 2,
                    "source": "eu",
                    "source_ref": "sin-url",
                    "title": "Fila sin enlace al financiador",
                    "funder": "European Commission",
                    "status": "open",
                    "deadline": "2026-12-16",
                    "url": None,
                    "text_included": True,
                },
            ],
        }
    )
    cands = FundingRadarConnector().parse_payload(payload)
    assert len(cands) == 1
    kept = cands[0]
    assert "PARAFRASIS-PROHIBIDA" not in kept.summary
    assert "PARAFRASIS-PROHIBIDA" not in kept.raw_text
    assert "ALCANCE-PROHIBIDO" not in kept.raw_text
    assert kept.close_date == datetime(2026, 12, 15)


def test_funding_radar_marks_unknown_close_date_instead_of_inventing_one() -> None:
    """La rebanada de 30 días siempre cierra, pero el esquema admite ``null``."""
    cands = FundingRadarConnector().parse_payload(_read("funding_radar_soon.json"))
    undated = [
        cand
        for cand in cands
        if cand.title.startswith("Strengthening the capacities of the National")
    ]
    assert len(undated) == 1
    cand = undated[0]
    assert cand.close_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in cand.topics
    assert "close date unknown" in cand.summary.lower()
    assert cand.open_date is None


def test_funding_radar_links_to_the_funder_never_to_itself() -> None:
    cands = FundingRadarConnector().parse_payload(_read("funding_radar_soon.json"))
    for cand in cands:
        assert cand.official_url.startswith("https://")
        assert "fundingradar.eu" not in cand.official_url


@pytest.mark.asyncio
async def test_funding_radar_discards_non_json_and_challenge_shells() -> None:
    connector = FundingRadarConnector()
    shell = _read("fundsforngos_cloudflare_challenge.html")
    assert fr_is_challenge(shell) is True
    for content in (shell, "", "<html><body>403</body></html>", "{not json"):
        raw = RawSourceResult(
            source_key=FR_KEY,
            url=connector.base_url,
            content=content,
            content_type="text/html",
        )
        assert await connector.parse(raw) == []


@pytest.mark.asyncio
async def test_funding_radar_validate_rejects_self_links_and_missing_urls() -> None:
    connector = FundingRadarConnector()
    good = OpportunityCandidate(
        title="Superconducting Platform Technologies",
        entity="European Commission",
        country="International",
        official_url="https://ec.europa.eu/info/funding-tenders/x",
    )
    self_link = OpportunityCandidate(
        title="Superconducting Platform Technologies",
        entity="European Commission",
        country="International",
        official_url="https://fundingradar.eu/calls",
    )
    no_url = OpportunityCandidate(
        title="Superconducting Platform Technologies",
        entity="European Commission",
        country="International",
        official_url="",
    )
    assert (await connector.validate(good)).ok is True
    assert (await connector.validate(self_link)).ok is False
    assert (await connector.validate(no_url)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# grantbite — Next.js con SSR del listado + paginación por query
# ══════════════════════════════════════════════════════════════════════════


def test_grantbite_paginates_the_server_rendered_listing() -> None:
    """El listado se sirve como HTML SSR con ``?page=N`` (contrato medido).

    ``GET /en/funding`` → 200 text/html 253.560 bytes con 5
    ``data-test="funding-card"``; ``?page=2`` y ``?page=3`` devuelven 5 tarjetas
    distintas, también desde el servidor. El conector está apagado en el seed
    porque ese 200 lo consigue ``curl``, no el cliente del repo: ``httpx``
    recibe 403 de Cloudflare (y el navegador también) — L9. El parse se fija
    igual contra la captura real.
    """
    assert GB_MAX_PAGES == 6
    assert gb_list_page_url(1) == "https://www.grantbite.com/en/funding"
    assert gb_list_page_url(2) == "https://www.grantbite.com/en/funding?page=2"


def test_grantbite_parse_keeps_real_close_date_and_funding_amount() -> None:
    cands = GrantbiteConnector().parse_html(
        _read("grantbite_funding_listing.html"), "https://www.grantbite.com/en/funding"
    )
    assert len(cands) == 4, [c.title for c in cands]

    agri = _by_url(cands, "eu-sustainable-agriculture-animal-welfare-funding")
    assert agri.title == "Secure EU Funding for Sustainable Agriculture & Animal Welfare"
    assert agri.close_date == datetime(2027, 12, 31)
    assert agri.entity == "European Commission"
    assert agri.country == "European Union"
    assert agri.official_url == (
        "https://www.grantbite.com/en/funding/eu-sustainable-agriculture-animal-welfare-funding"
    )
    assert "grant" in agri.categories

    rentenbank = _by_url(cands, "innovation-funding-agri-startups-rentenbank")
    assert rentenbank.entity == "Federal Ministry of Food and Agriculture (BMEL)"
    assert rentenbank.country == "Germany"
    assert rentenbank.funding_amount_raw is not None
    assert "800,000" in rentenbank.funding_amount_raw


def test_grantbite_marks_unknown_close_date_instead_of_inventing_one() -> None:
    """Tarjeta con badge ``data-availability="unknown"``: sin fecha, con marca."""
    cands = GrantbiteConnector().parse_html(
        _read("grantbite_funding_listing.html"), "https://www.grantbite.com/en/funding"
    )
    unknown = _by_url(cands, "innovation-funding-agri-startups-rentenbank")
    assert unknown.close_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in unknown.topics
    assert "close date unknown" in unknown.summary.lower()


def test_grantbite_parse_keeps_official_url_on_its_own_host() -> None:
    cands = GrantbiteConnector().parse_html(
        _read("grantbite_funding_listing.html"), "https://www.grantbite.com/en/funding"
    )
    for cand in cands:
        assert cand.official_url.startswith("https://www.grantbite.com/en/funding/")
        assert cand.language == "en"


@pytest.mark.asyncio
async def test_grantbite_discards_waf_challenge_and_empty_pages() -> None:
    connector = GrantbiteConnector()
    shell = _read("fundsforngos_cloudflare_challenge.html")
    assert gb_is_challenge(shell) is True
    for content in (shell, "", "<html><body>no cards</body></html>"):
        raw = RawSourceResult(
            source_key=GB_KEY,
            url=connector.base_url,
            content=content,
            content_type="text/html",
        )
        assert await connector.parse(raw) == []


@pytest.mark.asyncio
async def test_grantbite_validate_requires_own_detail_url() -> None:
    connector = GrantbiteConnector()
    good = OpportunityCandidate(
        title="Space Weather Research",
        entity="European Commission",
        country="European Union",
        official_url="https://www.grantbite.com/en/funding/space-weather-eu-funding-horizon",
    )
    foreign = OpportunityCandidate(
        title="Space Weather Research",
        entity="European Commission",
        country="European Union",
        official_url="https://example.com/en/funding/space-weather-eu-funding-horizon",
    )
    assert (await connector.validate(good)).ok is True
    assert (await connector.validate(foreign)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# vc4a-programs — WordPress, listado HTML servido
# ══════════════════════════════════════════════════════════════════════════


def test_vc4a_paginates_the_wordpress_listing() -> None:
    """9 tarjetas en la portada del listado y 5 en ``/programs/page/2/``."""
    assert VC4A_MAX_PAGES == 2
    assert vc4a_page_url(1) == "https://vc4a.com/programs/"
    assert vc4a_page_url(2) == "https://vc4a.com/programs/page/2/"


def test_vc4a_parse_keeps_real_close_date_and_organiser() -> None:
    cands = Vc4aProgramsConnector().parse_html(
        _read("vc4a_programs_listing.html"), "https://vc4a.com/programs/"
    )
    assert len(cands) == 3, [c.title for c in cands]

    passr = _by_url(cands, "incubivoir/passrelles")
    assert passr.title == "PASSR’ELLES"
    assert passr.entity == "Incub’Ivoir"
    assert passr.close_date == datetime(2026, 11, 20)
    assert passr.official_url == "https://vc4a.com/incubivoir/passrelles/"
    assert "Acceleration Program" in passr.categories
    assert "Votre produit plaît ici" in passr.summary

    summit = _by_url(cands, "appsafrica/africa-tech-summit-nairobi-2027-investment-showcase")
    assert summit.close_date == datetime(2026, 12, 18)
    assert summit.entity == "AppsAfrica"


def test_vc4a_parse_keeps_official_url_on_its_own_host() -> None:
    cands = Vc4aProgramsConnector().parse_html(
        _read("vc4a_programs_listing.html"), "https://vc4a.com/programs/"
    )
    for cand in cands:
        assert cand.official_url.startswith("https://vc4a.com/")
        assert cand.close_date is not None
        assert cand.country == "International"


@pytest.mark.asyncio
async def test_vc4a_discards_waf_challenge_and_navigation_only_pages() -> None:
    connector = Vc4aProgramsConnector()
    shell = _read("fundsforngos_cloudflare_challenge.html")
    assert vc4a_is_challenge(shell) is True
    for content in (shell, "", "<html><body><nav><a href='/about/'>about</a></nav></body></html>"):
        raw = RawSourceResult(
            source_key=VC4A_KEY,
            url=connector.base_url,
            content=content,
            content_type="text/html",
        )
        assert await connector.parse(raw) == []


@pytest.mark.asyncio
async def test_vc4a_validate_requires_own_program_url() -> None:
    connector = Vc4aProgramsConnector()
    good = OpportunityCandidate(
        title="PASSR’ELLES",
        entity="Incub’Ivoir",
        country="International",
        official_url="https://vc4a.com/incubivoir/passrelles/",
    )
    listing = OpportunityCandidate(
        title="PASSR’ELLES",
        entity="Incub’Ivoir",
        country="International",
        official_url="https://vc4a.com/programs/",
    )
    assert (await connector.validate(good)).ok is True
    assert (await connector.validate(listing)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# Plataformas medidas y NO integradas (proposia, f6s)
# ══════════════════════════════════════════════════════════════════════════


def test_blocked_platforms_have_no_connector_registered() -> None:
    """Una fuente apagada por política o por anti-bot no se cablea.

    ``proposia``: el único endpoint que trae el listado
    (``GET /api/open-calls?status=all&page=1&page_size=500`` → 200
    ``application/json``, 519.838 bytes, ``total_count`` 4.205) está bajo
    ``Disallow: /api/`` de su robots.txt.
    ``f6s-programs``: 405 al documento + challenge ``v2-captcha`` también con
    navegador real detrás de mitmproxy (HAR: 1×405 y 0 peticiones de datos).
    """
    keys = set(registered_keys())
    assert "proposia" not in keys
    assert "f6s-programs" not in keys
    assert "f6s" not in keys


def test_blocked_platforms_stay_disabled_in_the_seed() -> None:
    defs = _seed_definitions_by_key()
    for key in ("proposia", "f6s-programs"):
        assert key in defs, f"{key} missing from seed"
        assert defs[key]["enabled"] is False, key


# ══════════════════════════════════════════════════════════════════════════
# Seed + dispatch (PRESERVE de lo ya integrado)
# ══════════════════════════════════════════════════════════════════════════

EXPECTED_SEED = {
    # Deshabilitada a propósito: licencia CC BY-NC + cláusula de reutilización
    # sistemática pendiente de permiso. Ver el comentario en seed.py.
    "funding-radar": {
        "enabled": False,
        "hosts": {"fundingradar.eu", "www.fundingradar.eu"},
        "base_url": "https://fundingradar.eu/data/soon.json",
        "source_type": "api",
    },
    "grantbite": {
        "enabled": False,
        "hosts": {"grantbite.com", "www.grantbite.com"},
        "base_url": "https://www.grantbite.com/en/funding",
        "source_type": "html",
    },
    "vc4a-programs": {
        "enabled": True,
        "hosts": {"vc4a.com", "www.vc4a.com"},
        "base_url": "https://vc4a.com/programs/",
        "source_type": "html",
    },
    "proposia": {
        "enabled": False,
        "hosts": {"proposia.ai"},
        "base_url": "https://proposia.ai/open-calls",
        "source_type": "html",
    },
    "f6s-programs": {
        "enabled": False,
        "hosts": {"f6s.com", "www.f6s.com"},
        "base_url": "https://www.f6s.com/programs",
        "source_type": "html",
    },
}


def test_seed_has_the_five_platforms_with_measured_enabled_flag() -> None:
    defs = _seed_definitions_by_key()
    for key, expected in EXPECTED_SEED.items():
        assert key in defs, f"{key} missing from seed"
        definition = defs[key]
        assert definition.get("enabled", True) is expected["enabled"], key
        assert definition["base_url"] == expected["base_url"], key
        assert definition["scraping_frequency"] == "daily", key
        assert definition["source_type"] == expected["source_type"], key
        assert expected["hosts"].issubset(set(definition["allowed_domains"])), key


def test_seed_keys_are_unique_after_adding_the_five_platforms() -> None:
    tree = ast.parse(SEED_PATH.read_text(encoding="utf-8"))
    keys: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "seed_default_sources":
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name) and target.id == "source_definitions":
                            keys = [item["key"] for item in ast.literal_eval(stmt.value)]
    assert len(keys) == len(set(keys))


def test_platform_connectors_resolve_through_the_registry() -> None:
    assert isinstance(get_connector(FR_KEY), FundingRadarConnector)
    assert isinstance(get_connector(GB_KEY), GrantbiteConnector)
    assert isinstance(get_connector(VC4A_KEY), Vc4aProgramsConnector)
    assert isinstance(connector_for("funding-radar"), FundingRadarConnector)
    assert isinstance(connector_for("grantbite"), GrantbiteConnector)
    assert isinstance(connector_for("vc4a-programs"), Vc4aProgramsConnector)


# PRESERVE: las fuentes de la primera mitad de T13 siguen resolviendo igual
# después de registrar los tres conectores nuevos.
def test_existing_aggregator_dispatch_still_resolves() -> None:
    from app.connectors.fundsforngos import FundsForNgosConnector
    from app.connectors.opportunity_desk import OpportunityDeskConnector
    from app.connectors.terra_viva import TerraVivaGrantsConnector

    assert isinstance(connector_for("terra-viva-grants"), TerraVivaGrantsConnector)
    assert isinstance(connector_for("opportunity-desk"), OpportunityDeskConnector)
    assert isinstance(connector_for("fundsforngos"), FundsForNgosConnector)


# PRESERVE: el catálogo de fuentes genéricas sigue construyendo el conector
# genérico para una clave que no tiene conector dedicado.
def test_generic_dispatch_still_works_for_unknown_keys() -> None:
    from app.connectors.generic_html import GenericHtmlConnector

    assert isinstance(connector_for("fuente-sin-conector"), GenericHtmlConnector)


def test_unknown_platform_urls_are_not_in_the_seed_by_accident() -> None:
    """S1: una fuente nueva es una entrada explícita, nunca un subdominio suelto."""
    defs = _seed_definitions_by_key()
    hosts = {
        "fundingradar.eu",
        "www.fundingradar.eu",
        "grantbite.com",
        "www.grantbite.com",
        "vc4a.com",
        "www.vc4a.com",
        "proposia.ai",
        "f6s.com",
        "www.f6s.com",
    }
    for key, definition in defs.items():
        if key in EXPECTED_SEED:
            continue
        assert not (hosts & set(definition["allowed_domains"])), key


def test_fixture_files_are_sanitized_snapshots() -> None:
    """Los fixtures son respuestas reales, no HTML escrito a mano."""
    import re

    vc4a = _read("vc4a_programs_listing.html")
    assert vc4a.count('class="opportunity-info-card') >= 3
    assert "scripts" in vc4a[:900], "header comment expected"
    assert "<script" not in vc4a.lower()

    grantbite = _read("grantbite_funding_listing.html")
    assert grantbite.count('data-test="funding-card"') == 4
    assert "<script" not in grantbite.lower()

    radar = json.loads(_read("funding_radar_soon.json"))
    assert radar["count"] > len(radar["calls"])
    assert {"terms", "count", "omitted_no_source_url", "calls"} == set(radar)
    assert all(
        row["deadline"] is None or re.match(r"^\d{4}-\d{2}-\d{2}$", row["deadline"])
        for row in radar["calls"]
    )
    assert {r["text_included"] for r in radar["calls"]} == {True, False}
    assert any(r["deadline"] is None for r in radar["calls"])
    assert date(2026, 11, 17).isoformat() in {r["deadline"] for r in radar["calls"]}
