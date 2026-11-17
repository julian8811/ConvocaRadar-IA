"""Tests de los conectores europeos T8/T9/T10/T12 (S2, fuentes-directorio-mundial).

Offline total: cada conector se ejercita contra su fixture versionado en
``tests/fixtures/``. Cero red, cero escrituras DB (los pines de ``seed.py`` se
leen por AST, solo lectura).

Cobertura pedida por S2 para las cuatro fuentes:

* ``ted-search`` (T9): API documentada (``POST /v3/notices/search``), no HTML.
  El fixture es la forma exacta de la respuesta; se cubre fecha con offset,
  fecha en formato ``Z``, fallback de URL cuando no hay bloque ``html``, aviso
  sin deadline (``close_date=None`` + marca, nunca fecha inventada) y aviso sin
  título (ruido descartado).
* ``eit-opportunities`` (T8), ``een-partnering`` (T10) y
  ``eu-tourism-funding`` (T12): parsing de listado con fecha parseada, ruido de
  navegación/paginación descartado y ``official_url`` absoluta.
* EEN no publica cierre en el listado (solo antigüedad relativa): la fecha sale
  de la ficha (``Term of Validity``) y ese merge se cubre con su propio fixture.
"""

from __future__ import annotations

import ast
import json
from datetime import date
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PY = Path(__file__).parents[1] / "app" / "db" / "seed.py"

TED_FIXTURE = FIXTURES / "ted_search_notices.json"
EIT_FIXTURE = FIXTURES / "eit_opportunities.html"
EEN_LISTING_FIXTURE = FIXTURES / "een_partnering_listing.html"
EEN_DETAIL_FIXTURE = FIXTURES / "een_partnering_detail.html"
TOURISM_FIXTURE = FIXTURES / "eu_tourism_funding_guide.html"


# ── helpers ───────────────────────────────────────────────────────────────


def _seed_rows() -> dict[str, dict]:
    """Read the seed catalog without importing it (no DB, no side effects)."""
    tree = ast.parse(SEED_PY.read_text(encoding="utf-8"))
    rows: dict[str, dict] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        data: dict[str, object] = {}
        for key_node, value_node in zip(node.keys, node.values):
            if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
                continue
            try:
                data[key_node.value] = ast.literal_eval(value_node)
            except (ValueError, TypeError):
                continue
        key = data.get("key")
        if isinstance(key, str) and isinstance(data.get("base_url"), str):
            rows[key] = data
    return rows


def _by_url(items: list, needle: str):
    for item in items:
        if needle in item.official_url:
            return item
    raise AssertionError(f"no candidate for {needle}: {[i.official_url for i in items]}")


# ── T9 · ted-search (API documentada) ─────────────────────────────────────


@pytest.fixture()
def ted_payload() -> dict:
    return json.loads(TED_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture()
def ted_candidates(ted_payload: dict) -> list:
    from app.connectors.ted import TedSearchConnector

    return TedSearchConnector().parse_payload(ted_payload)


def test_ted_parse_keeps_deadline_and_publication(ted_candidates: list) -> None:
    """``deadline-receipt-tender-date-lot`` con offset → close_date real."""
    cand = _by_url(ted_candidates, "793001-2026")
    assert cand.title.startswith("Poland - Advertising and marketing services")
    assert cand.close_date is not None and cand.close_date.date() == date(2026, 11, 23)
    assert cand.open_date is not None and cand.open_date.date() == date(2026, 11, 16)
    assert cand.external_id == "793001-2026"
    assert cand.official_url == "https://ted.europa.eu/en/notice/-/detail/793001-2026"
    assert cand.official_url.startswith("https://")


def test_ted_parses_zulu_deadline(ted_candidates: list) -> None:
    """El deadline puede venir sin offset (``2026-12-14Z``)."""
    cand = _by_url(ted_candidates, "793002-2026")
    assert cand.close_date is not None and cand.close_date.date() == date(2026, 12, 14)


def test_ted_falls_back_to_canonical_notice_url(ted_candidates: list) -> None:
    """Sin bloque ``links.html`` la URL sale de la forma canónica del aviso."""
    cand = _by_url(ted_candidates, "793003-2026")
    assert cand.official_url == "https://ted.europa.eu/en/notice/793003-2026"


def test_ted_missing_deadline_is_none_and_marked(ted_candidates: list) -> None:
    """Sin deadline publicado no se inventa fecha: None + marca explícita."""
    from app.connectors.ted import CLOSE_DATE_UNKNOWN_TOPIC

    cand = _by_url(ted_candidates, "793004-2026")
    assert cand.close_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in cand.topics
    assert "unknown" in cand.summary.lower()


def test_ted_discards_notice_without_title(ted_candidates: list) -> None:
    """El aviso sin título en ningún idioma es ruido, no un candidato."""
    assert len(ted_candidates) == 4
    assert all("793005-2026" not in cand.official_url for cand in ted_candidates)


def test_ted_query_is_the_documented_expert_query() -> None:
    """La consulta usa sólo campos validados por el experto de TED."""
    from app.connectors.ted import build_query

    query = build_query(date(2026, 11, 17), window_days=3)
    assert "notice-type in (cn-standard, cn-social)" in query
    assert "publication-date>=20261114" in query
    assert "deadline-receipt-tender-date-lot>=20261117" in query
    assert "classification-cpv in (" in query


def test_ted_payload_requests_documented_fields() -> None:
    from app.connectors.ted import API_URL, build_payload

    payload = build_payload(date(2026, 11, 17))
    fields = payload["fields"]
    limit = payload["limit"]
    assert isinstance(fields, list) and isinstance(limit, int)
    assert payload["scope"] == "ACTIVE"
    assert limit <= 250
    # 6 campos x 100 avisos = 600 < 10k (límite de campos por página del API).
    assert len(fields) * limit <= 10_000
    assert "notice-title" in fields
    assert "deadline-receipt-tender-date-lot" in fields
    assert API_URL == "https://api.ted.europa.eu/v3/notices/search"


def test_ted_api_key_is_never_hardcoded(monkeypatch) -> None:
    """La clave (si algún día hace falta) sólo sale de connector_config/env."""
    from app.connectors import ted

    source = Path(ted.__file__).read_text(encoding="utf-8")
    assert "api_key" in source and "TED_API_KEY" in source

    monkeypatch.delenv("TED_API_KEY", raising=False)
    assert ted.resolve_api_key(None) is None
    assert ted.resolve_api_key({"api_key": "from-config"}) == "from-config"
    monkeypatch.setenv("TED_API_KEY", "from-env")
    assert ted.resolve_api_key({}) == "from-env"
    # connector_config gana sobre el entorno.
    assert ted.resolve_api_key({"api_key": "cfg"}) == "cfg"


def test_ted_validate_rejects_foreign_url(ted_candidates: list) -> None:
    import asyncio
    from dataclasses import replace

    from app.connectors.ted import TedSearchConnector

    connector = TedSearchConnector()
    ok = asyncio.run(connector.validate(_by_url(ted_candidates, "793001-2026")))
    assert ok.ok is True
    bad = asyncio.run(
        connector.validate(replace(ted_candidates[0], official_url="https://example.com/x"))
    )
    assert bad.ok is False


# ── T8 · eit-opportunities ────────────────────────────────────────────────


@pytest.fixture()
def eit_candidates() -> list:
    from app.connectors.eit import BASE_URL, EitOpportunitiesConnector

    html = EIT_FIXTURE.read_text(encoding="utf-8")
    return EitOpportunitiesConnector().parse_html(html, BASE_URL)


def test_eit_parses_open_and_close_from_card_dates(eit_candidates: list) -> None:
    """La tarjeta publica ``dd/mm/yyyy`` de apertura y cierre."""
    cand = _by_url(eit_candidates, "enhance-neb-open-call-2027")
    assert cand.title == "Enhance NEB - Open Call 2027"
    assert cand.close_date is not None and cand.close_date.date() == date(2026, 11, 17)
    assert cand.open_date is not None and cand.open_date.date() == date(2026, 9, 15)
    assert cand.official_url == (
        "https://www.eit.europa.eu/our-activities/opportunities/enhance-neb-open-call-2027/"
    )
    assert cand.external_id == "enhance-neb-open-call-2027"


def test_eit_parses_second_and_third_call_dates(eit_candidates: list) -> None:
    innovation = _by_url(eit_candidates, "innovation-validation-call-2027")
    assert innovation.close_date is not None
    assert innovation.close_date.date() == date(2027, 1, 13)
    assert innovation.open_date is not None
    assert innovation.open_date.date() == date(2026, 10, 14)
    seedbed = _by_url(eit_candidates, "seedbed-venture-catalyst-call-startups")
    assert seedbed.close_date is not None
    assert seedbed.close_date.date() == date(2027, 1, 27)


def test_eit_navigation_and_pseudo_listings_are_discarded(eit_candidates: list) -> None:
    """Menú, páginas hermanas del menú y filas vacías no son oportunidades."""
    assert len(eit_candidates) == 3, [c.official_url for c in eit_candidates]
    urls = {cand.official_url for cand in eit_candidates}
    for noise in (
        "about-eu-public-procurement",
        "invitations-designated-kics",
        "call-eit-knowledge-and-innovation-communities",
    ):
        assert all(noise not in url for url in urls)


def test_eit_urls_are_absolute_and_on_eit_host(eit_candidates: list) -> None:
    for cand in eit_candidates:
        assert cand.official_url.startswith(
            "https://www.eit.europa.eu/our-activities/opportunities/"
        )


# ── T10 · een-partnering ──────────────────────────────────────────────────


@pytest.fixture()
def een_candidates() -> list:
    from app.connectors.een import BASE_URL, EenPartneringConnector

    html = EEN_LISTING_FIXTURE.read_text(encoding="utf-8")
    return EenPartneringConnector().parse_listing_html(html, BASE_URL)


def test_een_listing_parses_cards(een_candidates: list) -> None:
    """Título, referencia POD, país y resumen salen de la tarjeta."""
    assert len(een_candidates) == 2, [c.official_url for c in een_candidates]
    spices = _by_url(een_candidates, "polish-producer-spices")
    assert spices.external_id == "BOPL20261116015"
    assert spices.country == "Poland"
    assert "spices, herbs and dried vegetables" in spices.title
    assert spices.official_url == (
        "https://een.ec.europa.eu/partnering-opportunities/"
        "polish-producer-spices-herbs-and-dried-vegetables-seeks-foreign/"
    )
    collagen = _by_url(een_candidates, "french-company-offering-ready-drink")
    assert collagen.external_id == "BOFR20261117026"
    assert collagen.country == "France"


def test_een_listing_has_no_close_date_and_says_so(een_candidates: list) -> None:
    """El listado sólo publica antigüedad relativa: None + marca, no una fecha."""
    from app.connectors.een import CLOSE_DATE_UNKNOWN_TOPIC

    for cand in een_candidates:
        assert cand.close_date is None
        assert CLOSE_DATE_UNKNOWN_TOPIC in cand.topics
        assert "unknown" in cand.summary.lower()


def test_een_pagination_is_not_a_candidate(een_candidates: list) -> None:
    urls = {cand.official_url for cand in een_candidates}
    assert all("?page=" not in url for url in urls)
    assert all(
        url.rstrip("/") != "https://een.ec.europa.eu/partnering-opportunities" for url in urls
    )


def test_een_detail_yields_validity_window() -> None:
    """La ficha publica ``Term of Validity <desde> - <hasta>``."""
    from app.connectors.een import EenPartneringConnector

    html = EEN_DETAIL_FIXTURE.read_text(encoding="utf-8")
    open_date, close_date = EenPartneringConnector().parse_detail_html(
        html, "https://een.ec.europa.eu/partnering-opportunities/polish-producer-spices"
    )
    assert open_date is not None and open_date.date() == date(2026, 11, 17)
    assert close_date is not None and close_date.date() == date(2027, 11, 17)


def test_een_detail_dates_merge_into_candidate(een_candidates: list) -> None:
    """Con la fecha de la ficha la marca de cierre desconocido desaparece."""
    from app.connectors.een import CLOSE_DATE_UNKNOWN_TOPIC, EenPartneringConnector

    connector = EenPartneringConnector()
    cand = _by_url(een_candidates, "polish-producer-spices")
    merged = connector.apply_detail_dates(cand, (date(2026, 11, 17), date(2027, 11, 17)))
    assert merged.close_date is not None and merged.close_date.date() == date(2027, 11, 17)
    assert merged.open_date is not None and merged.open_date.date() == date(2026, 11, 17)
    assert CLOSE_DATE_UNKNOWN_TOPIC not in merged.topics
    assert "term of validity" in merged.summary.lower()


def test_een_detail_without_validity_leaves_candidate_marked(een_candidates: list) -> None:
    from app.connectors.een import CLOSE_DATE_UNKNOWN_TOPIC, EenPartneringConnector

    connector = EenPartneringConnector()
    cand = _by_url(een_candidates, "polish-producer-spices")
    merged = connector.apply_detail_dates(cand, (None, None))
    assert merged.close_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in merged.topics


# ── T12 · eu-tourism-funding ──────────────────────────────────────────────


@pytest.fixture()
def tourism_candidates() -> list:
    from app.connectors.eu_tourism import BASE_URL, EuTourismFundingConnector

    html = TOURISM_FIXTURE.read_text(encoding="utf-8")
    return EuTourismFundingConnector().parse_html(html, BASE_URL)


def test_tourism_parses_dated_calls(tourism_candidates: list) -> None:
    """Los items con deadline en ``<strong>`` quedan con close_date real."""
    guidance = _by_url(tourism_candidates, "HORIZON-CL3-2026-01-BM-02")
    assert guidance.close_date is not None and guidance.close_date.date() == date(2026, 11, 5)
    assert guidance.title.startswith("Accessible and available travel facilitation")
    assert guidance.external_id == "HORIZON-CL3-2026-01-BM-02"

    tenders = _by_url(tourism_candidates, "a33e0b6e-d8d4-47ef-8d9b-76bc18adfce6")
    assert tenders.close_date is not None and tenders.close_date.date() == date(2026, 11, 18)
    assert "ECDC/2026/OP/0012" in tenders.title
    assert tenders.official_url.startswith("https://ec.europa.eu/")


def test_tourism_two_stage_call_keeps_latest_close(tourism_candidates: list) -> None:
    """``planned closing 4 May and 30 September 2027`` → cierre 2027-09-30."""
    cand = _by_url(tourism_candidates, "HORIZON-CL2-2027-02-HERITAGE-09-two-stage")
    assert cand.close_date is not None and cand.close_date.date() == date(2027, 9, 30)
    assert cand.open_date is not None and cand.open_date.date() == date(2027, 3, 2)


def test_tourism_open_ended_call_is_none_and_marked(tourism_candidates: list) -> None:
    from app.connectors.eu_tourism import CLOSE_DATE_UNKNOWN_TOPIC

    cand = _by_url(tourism_candidates, "city-to-city-exchanges")
    assert cand.close_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in cand.topics


def test_tourism_furniture_without_date_or_marker_is_discarded(
    tourism_candidates: list,
) -> None:
    """Enlaces de relleno (Erasmus+, Pact for Skills, TAIEX) no son convocatorias."""
    assert len(tourism_candidates) == 8, [c.title for c in tourism_candidates]
    titles = " ".join(cand.title for cand in tourism_candidates).lower()
    assert "pact for skills" not in titles
    assert "taiex" not in titles
    assert "erasmus+" not in titles


def test_tourism_urls_are_absolute(tourism_candidates: list) -> None:
    for cand in tourism_candidates:
        assert cand.official_url.startswith("https://")
    assert len({cand.official_url for cand in tourism_candidates}) == len(tourism_candidates)


# ── factory wiring ────────────────────────────────────────────────────────


def test_factory_builds_the_four_connectors() -> None:
    from app.connectors.eu_tourism import EuTourismFundingConnector
    from app.connectors.een import EenPartneringConnector
    from app.connectors.eit import EitOpportunitiesConnector
    from app.connectors.factory import connector_for
    from app.connectors.ted import TedSearchConnector

    assert isinstance(connector_for("ted-search", "https://ted.europa.eu/"), TedSearchConnector)
    assert isinstance(
        connector_for(
            "eit-opportunities", "https://www.eit.europa.eu/our-activities/opportunities"
        ),
        EitOpportunitiesConnector,
    )
    assert isinstance(
        connector_for("een-partnering", "https://een.ec.europa.eu/partnering-opportunities"),
        EenPartneringConnector,
    )
    assert isinstance(
        connector_for(
            "eu-tourism-funding",
            "https://transport.ec.europa.eu/tourism/eu-funding-and-businesses_en",
        ),
        EuTourismFundingConnector,
    )


def test_factory_passes_connector_config_to_ted() -> None:
    from app.connectors.factory import connector_for
    from app.connectors.ted import TedSearchConnector

    connector = connector_for(
        "ted-search",
        "https://ted.europa.eu/",
        connector_config={"window_days": 7, "api_key": "config-key"},
    )
    assert isinstance(connector, TedSearchConnector)
    assert connector.window_days == 7
    assert connector.api_key == "config-key"


def test_factory_still_resolves_existing_keys() -> None:
    """PRESERVE: las ramas preexistentes de ``connector_for`` no cambian."""
    from app.connectors.caf import CafConvocatoriasConnector
    from app.connectors.development_aid import DevelopmentAidConnector
    from app.connectors.factory import connector_for
    from app.connectors.registry import get_connector
    from app.connectors.rss import RssConnector

    # Rama hermana de la nueva (misma zona del if-elif): sigue igual.
    assert isinstance(
        connector_for("developmentaid-tenders", "https://www.developmentaid.org/"),
        DevelopmentAidConnector,
    )
    # Conector registrado que ya existía: se resuelve por el registry.
    assert isinstance(
        connector_for(
            "caf-convocatorias", "https://www.caf.com/es/trabaja-con-nosotros/convocatorias/"
        ),
        CafConvocatoriasConnector,
    )
    # La rama de feeds (*-rss) sigue ganando para keys que no registramos.
    assert isinstance(connector_for("some-feed-rss", None), RssConnector)
    # Las cuatro keys nuevas quedan registradas para introspección.
    for key in ("ted-search", "eit-opportunities", "een-partnering", "eu-tourism-funding"):
        assert get_connector(key, BASE_KEY_URLS[key]) is not None


BASE_KEY_URLS = {
    "ted-search": "https://ted.europa.eu/",
    "eit-opportunities": "https://www.eit.europa.eu/our-activities/opportunities",
    "een-partnering": "https://een.ec.europa.eu/partnering-opportunities",
    "eu-tourism-funding": "https://transport.ec.europa.eu/tourism/eu-funding-and-businesses_en",
}


# ── seed entries (catalog pins) ───────────────────────────────────────────


EXPECTED_SEEDS = {
    "ted-search": {
        "base_url": "https://ted.europa.eu/",
        "source_type": "api",
        "allowed_domains": ["ted.europa.eu", "api.ted.europa.eu"],
    },
    "eit-opportunities": {
        "base_url": "https://www.eit.europa.eu/our-activities/opportunities",
        "source_type": "html",
        "allowed_domains": ["eit.europa.eu", "www.eit.europa.eu"],
    },
    "een-partnering": {
        "base_url": "https://een.ec.europa.eu/partnering-opportunities",
        "source_type": "html",
        "allowed_domains": ["een.ec.europa.eu"],
    },
    "eu-tourism-funding": {
        "base_url": "https://transport.ec.europa.eu/tourism/eu-funding-and-businesses_en",
        "source_type": "html",
        "allowed_domains": ["transport.ec.europa.eu"],
    },
}


@pytest.mark.parametrize("key", sorted(EXPECTED_SEEDS))
def test_seed_entry_matches_measured_source(key: str) -> None:
    rows = _seed_rows()
    assert key in rows, f"{key} missing from seed.py"
    row = rows[key]
    expected = EXPECTED_SEEDS[key]
    assert row["base_url"] == expected["base_url"]
    assert row["source_type"] == expected["source_type"]
    assert row["allowed_domains"] == expected["allowed_domains"]
    # Sólo se enciende lo que se verificó en vivo; las cuatro fuentes lo están.
    assert row["enabled"] is True


def test_ted_seed_ships_no_api_key() -> None:
    row = _seed_rows()["ted-search"]
    config = row.get("connector_config")
    assert not config or "api_key" not in config
