"""Tests de los 7 conectores de transferencia tecnológica e innovación abierta.

Cubre T14-T17 / S2 del feature `odd/tasks/fuentes-directorio-mundial.md`:
`inpart-campaigns`, `halo-science`, `wazoku-innocentive`, `herox`, `mit-solve`,
`devpost` y `yet2`.

Offline total: cada `parse` corre contra su fixture versionado en
`tests/fixtures/` (markup/JSON real capturado el 2026-11-17, ver la cabecera de
cada fixture). Cero red, cero escrituras DB (el pin de `seed.py` se lee por AST,
sólo lectura).

Lo que se afirma por fuente:
  (a) las tarjetas/items reales quedan parseados, con `close_date` cuando el
      sitio la publica y `close_date=None` + marca `close-date-unknown` cuando
      no (nunca una fecha inventada);
  (b) el ruido de navegación no produce candidatos;
  (c) `official_url` es absoluta y apunta a la ficha del propio host;
  (d) un challenge/anti-bot estructural devuelve `[]`, y el marcador solo (en la
      página buena) NO descarta nada — lección de L4.
"""

from __future__ import annotations

import ast
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.devpost import (
    DevpostConnector,
    parse_period,
)
from app.connectors.devpost import SOURCE_KEY as DEVPOST_KEY
from app.connectors.halo import HaloScienceConnector
from app.connectors.halo import SOURCE_KEY as HALO_KEY
from app.connectors.herox import HeroxConnector
from app.connectors.herox import SOURCE_KEY as HEROX_KEY
from app.connectors.inpart import InpartCampaignsConnector
from app.connectors.inpart import SOURCE_KEY as INPART_KEY
from app.connectors.mit_solve import (
    MitSolveConnector,
    build_update_body,
    extract_livewire_component,
    extract_livewire_html,
)
from app.connectors.mit_solve import SOURCE_KEY as MIT_KEY
from app.connectors.registry import get_connector
from app.connectors.wazoku import WazokuInnocentiveConnector
from app.connectors.wazoku import SOURCE_KEY as WAZOKU_KEY
from app.connectors.yet2 import Yet2Connector, unescape_markdown
from app.connectors.yet2 import SOURCE_KEY as YET2_KEY

FIXTURES = Path(__file__).parent / "fixtures"

INPART_HTML = (FIXTURES / "inpart_campaigns_listing.html").read_text(encoding="utf-8")
HALO_JSON = (FIXTURES / "halo_science_requests.json").read_text(encoding="utf-8")
WAZOKU_HTML = (FIXTURES / "wazoku_innocentive_listing.html").read_text(encoding="utf-8")
HEROX_JSON = (FIXTURES / "herox_challenge_search.json").read_text(encoding="utf-8")
MIT_HTML = (FIXTURES / "mit_solve_open_challenges_fragment.html").read_text(encoding="utf-8")
DEVPOST_JSON = (FIXTURES / "devpost_hackathons.json").read_text(encoding="utf-8")
YET2_TXT = (FIXTURES / "yet2_llms.txt").read_text(encoding="utf-8")

# Corte temporal de la medición: los fixtures se capturaron el 2026-11-17.
MEASURED_AT = datetime(2026, 11, 17, 12, 0, 0)

UNKNOWN_TOPIC = "close-date-unknown"


class _FrozenMeasuredAt(datetime):
    """``datetime`` congelado en ``MEASURED_AT`` para conectores que leen ``now``.

    ``HaloScienceConnector.parse`` (el protocolo genérico, sin parámetro de
    reloj) descarta los retos cuyo deadline ya pasó: contra el reloj real el
    fixture del 2026-11-17 se vacía en cuanto pasa noviembre. El protocolo se
    prueba con el reloj de la medición, no moviendo la expectativa.
    """

    @classmethod
    def now(cls, tz=None):  # noqa: ANN206
        return MEASURED_AT.replace(tzinfo=tz) if tz is not None else MEASURED_AT


def _by_url(candidates: list[OpportunityCandidate], needle: str) -> OpportunityCandidate:
    for candidate in candidates:
        if needle in candidate.official_url:
            return candidate
    raise AssertionError(f"no candidate for {needle}: {[c.official_url for c in candidates]}")


# ══════════════════════════════════════════════════════════════════════════
# in-part Connect campaigns (carril A: HTML servido por el servidor)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def inpart() -> InpartCampaignsConnector:
    return InpartCampaignsConnector()


@pytest.fixture()
def inpart_candidates(inpart: InpartCampaignsConnector) -> list[OpportunityCandidate]:
    return inpart.parse_html(INPART_HTML, inpart.BASE_URL)


def test_inpart_parses_real_close_dates(inpart_candidates) -> None:
    assert len(inpart_candidates) == 4
    masking = _by_url(inpart_candidates, "WYxk8mepXXeMyJNj")
    assert masking.title.startswith("Seeking Chemical Masking Platforms")
    assert masking.close_date is not None
    assert masking.close_date.date() == date(2026, 11, 23)
    assert UNKNOWN_TOPIC not in masking.topics
    foaming = _by_url(inpart_candidates, "QABWJxbo6kagwOL0")
    assert foaming.close_date is not None
    assert foaming.close_date.date() == date(2027, 1, 11)


def test_inpart_urls_are_absolute_and_campaign_ids(inpart_candidates) -> None:
    for candidate in inpart_candidates:
        assert candidate.official_url.startswith("https://www.inpart.io/network/campaigns/")
        assert candidate.external_id and candidate.external_id in candidate.official_url
        # El listado y sus anclas no son fichas.
        assert candidate.official_url.rstrip("/") != "https://www.inpart.io/network/campaigns"


def test_inpart_missing_date_is_none_and_marked(inpart: InpartCampaignsConnector) -> None:
    html = (
        '<html><body><ul><li class="justify-self-center">'
        '<h3><a href="/network/campaigns/AbCdEfGh12345678">'
        "Seeking a partner for a campaign without a published close date</a></h3>"
        "<span>Rolling applications</span></li></ul></body></html>"
    )
    candidates = inpart.parse_html(html, inpart.BASE_URL)
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert UNKNOWN_TOPIC in candidates[0].topics
    assert "close date unknown" in candidates[0].summary.lower()


def test_inpart_challenge_page_yields_nothing(inpart: InpartCampaignsConnector) -> None:
    shell = (
        '<html><head><script src="/cdn-cgi/challenge-platform/h/b/orchestrate.js">'
        "</script></head><body><title>Just a moment...</title></body></html>"
    )
    assert inpart.parse_html(shell, inpart.BASE_URL) == []


def test_inpart_waf_marker_on_real_listing_is_not_a_challenge(inpart) -> None:
    """Marcador + tarjetas = página buena (L4): no se descarta."""
    served = INPART_HTML.replace(
        "</head>", '<script src="/cdn-cgi/challenge-platform/h/b/x.js"></script></head>', 1
    )
    assert len(inpart.parse_html(served, inpart.BASE_URL)) == 4


@pytest.mark.asyncio
async def test_inpart_validate(inpart: InpartCampaignsConnector) -> None:
    good = inpart_candidate("https://www.inpart.io/network/campaigns/WYxk8mepXXeMyJNj")
    assert (await inpart.validate(good)).ok is True
    listing = inpart_candidate("https://www.inpart.io/network/campaigns")
    result = await inpart.validate(listing)
    assert result.ok is False and "campaign" in result.reason
    foreign = inpart_candidate("https://example.com/network/campaigns/WYxk8mepXXeMyJNj")
    assert (await inpart.validate(foreign)).ok is False


def inpart_candidate(url: str) -> OpportunityCandidate:
    return OpportunityCandidate(
        title="Seeking Chemical Masking Platforms",
        entity="in-part",
        country="International",
        official_url=url,
    )


# ══════════════════════════════════════════════════════════════════════════
# HALO (JSON propio del mismo host)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def halo() -> HaloScienceConnector:
    return HaloScienceConnector()


@pytest.fixture()
def halo_candidates(halo: HaloScienceConnector) -> list[OpportunityCandidate]:
    return halo.parse_payload(HALO_JSON, now=MEASURED_AT)


def test_halo_parses_iso_deadline_as_utc_naive(halo_candidates) -> None:
    assert len(halo_candidates) == 3
    first = _by_url(halo_candidates, "objective-fluid-overload-measurement-device")
    # 2026-11-20T15:55:06.289-05:00 → 20:55:06.289 UTC (columna DateTime naive).
    assert first.close_date == datetime(2026, 11, 20, 20, 55, 6, 289000)
    assert first.close_date is not None
    assert first.close_date.tzinfo is None
    assert first.open_date == datetime(2026, 11, 6, 20, 55, 6, 289000)
    assert UNKNOWN_TOPIC not in first.topics


def test_halo_urls_are_project_pages_on_own_host(halo_candidates) -> None:
    for candidate in halo_candidates:
        assert candidate.official_url.startswith("https://www.halo.science/request_for_solutions/")
        assert candidate.external_id


def test_halo_expired_requests_are_not_opportunities(halo: HaloScienceConnector) -> None:
    """El endpoint devuelve 611 requests con vencidos: no son convocatorias."""
    assert halo.parse_payload(HALO_JSON, now=datetime(2026, 12, 1)) == []


def test_halo_missing_deadline_is_none_and_marked(halo: HaloScienceConnector) -> None:
    payload = (
        '{"requests": [{"id": 9, "enabled": true, "slug": "no-deadline", '
        '"title": "Request without a published deadline", "requestable_type": "PulseCheck", '
        '"use_case": "TECHNOLOGY_SOURCING", "company": {"private_alias": "Open Co"}, '
        '"requestable": {"launch_date": null, "deadline": null}}]}'
    )
    candidates = halo.parse_payload(payload, now=MEASURED_AT)
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert UNKNOWN_TOPIC in candidates[0].topics
    assert "Open Co" in candidates[0].entity


def test_halo_html_shell_is_not_a_payload(halo: HaloScienceConnector) -> None:
    shell = "<!DOCTYPE html><html><title>Something went wrong (500)</title></html>"
    assert halo.parse_payload(shell, now=MEASURED_AT) == []


@pytest.mark.asyncio
async def test_halo_validate(halo: HaloScienceConnector) -> None:
    good = OpportunityCandidate(
        title="Objective fluid-overload measurement device",
        entity="HALO",
        country="International",
        official_url="https://www.halo.science/request_for_solutions/objective-fluid",
    )
    assert (await halo.validate(good)).ok is True
    bad = OpportunityCandidate(
        title="x",
        entity="HALO",
        country="International",
        official_url="https://www.halo.science/marketplace/requests",
    )
    result = await halo.validate(bad)
    assert result.ok is False and "request page" in result.reason


# ══════════════════════════════════════════════════════════════════════════
# Wazoku / InnoCentive (render-first: el sitio corta clientes HTTP pelados)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def wazoku() -> WazokuInnocentiveConnector:
    return WazokuInnocentiveConnector()


@pytest.fixture()
def wazoku_candidates(wazoku: WazokuInnocentiveConnector) -> list[OpportunityCandidate]:
    return wazoku.parse_html(WAZOKU_HTML)


def test_wazoku_parses_ordinal_closing_dates(wazoku_candidates) -> None:
    """``Closing date: 7th Dec 2026`` → 2026-12-07 (ordinal británico)."""
    assert len(wazoku_candidates) == 15
    on_demand = _by_url(wazoku_candidates, "on-demand-manufacturing-of-spare-parts")
    assert on_demand.close_date is not None
    assert on_demand.close_date.date() == date(2026, 12, 7)
    assert on_demand.funding_amount_raw == "$20,000"
    peptide = _by_url(wazoku_candidates, "enabling-oral-peptide-delivery")
    assert peptide.close_date is not None
    assert peptide.close_date.date() == date(2026, 12, 14)


def test_wazoku_cards_without_date_are_marked(wazoku_candidates) -> None:
    dated = [c for c in wazoku_candidates if c.close_date is not None]
    undated = [c for c in wazoku_candidates if c.close_date is None]
    assert len(dated) == 7
    assert len(undated) == 8
    for candidate in undated:
        assert UNKNOWN_TOPIC in candidate.topics
        assert "close date unknown" in candidate.summary.lower()


def test_wazoku_detail_links_exclude_listing_and_faq(wazoku_candidates) -> None:
    for candidate in wazoku_candidates:
        assert candidate.official_url.startswith("https://www.innocentive.com/challenges/")
        assert not candidate.official_url.rstrip("/").endswith(("/challenges", "/faq"))
        assert candidate.external_id and candidate.external_id not in {"page", "faq"}


def test_wazoku_challenge_page_yields_nothing(wazoku: WazokuInnocentiveConnector) -> None:
    shell = (
        "<html><head><title>Attention Required! | Cloudflare</title></head>"
        '<body><div class="cf-browser-verification"></div></body></html>'
    )
    assert wazoku.parse_html(shell) == []


def test_wazoku_waf_marker_on_real_listing_is_not_a_challenge(wazoku) -> None:
    served = WAZOKU_HTML.replace(
        "</head>", '<script src="/cdn-cgi/challenge-platform/h/b/x.js"></script></head>', 1
    )
    assert len(wazoku.parse_html(served)) == 15


@pytest.mark.asyncio
async def test_wazoku_validate(wazoku: WazokuInnocentiveConnector) -> None:
    good = OpportunityCandidate(
        title="On-Demand Manufacturing of Spare Parts",
        entity="InnoCentive",
        country="International",
        official_url="https://www.innocentive.com/challenges/on-demand-manufacturing-of-spare-parts/",
    )
    assert (await wazoku.validate(good)).ok is True
    listing = OpportunityCandidate(
        title="Challenges",
        entity="InnoCentive",
        country="International",
        official_url="https://www.innocentive.com/challenges/",
    )
    assert (await wazoku.validate(listing)).ok is False


@pytest.mark.asyncio
async def test_wazoku_fetch_degrades_to_empty_without_network(monkeypatch) -> None:
    """Ni HTTP plano ni navegador: ``[]`` y no una excepción que tumbe la corrida."""

    async def no_browser(url, **kwargs):
        raise RuntimeError("Playwright/Chromium not available")

    async def reset(url, **kwargs):
        raise RuntimeError("ConnectError: SSL_ERROR_SYSCALL")

    monkeypatch.setattr("app.connectors.wazoku.render_page_html", no_browser)
    monkeypatch.setattr("app.connectors.wazoku.fetch_httpx_text", reset)

    connector = WazokuInnocentiveConnector()
    raw = await connector.fetch()
    assert raw.content == ""
    assert await connector.parse(raw) == []


@pytest.mark.asyncio
async def test_wazoku_fetch_stops_when_the_site_repeats_a_page(monkeypatch) -> None:
    """``/page/2/`` por HTTP devuelve la página 1: no se duplica ni se gasta."""
    seen: list[str] = []

    async def same_page(url, **kwargs):
        seen.append(url)
        return url, WAZOKU_HTML, "text/html"

    monkeypatch.setattr("app.connectors.wazoku.fetch_httpx_text", same_page)

    connector = WazokuInnocentiveConnector()
    raw = await connector.fetch()
    assert seen == [
        "https://www.innocentive.com/challenges/",
        "https://www.innocentive.com/challenges/page/2/",
    ]
    assert raw.metadata["pages"] == 1
    assert len(await connector.parse(raw)) == 15


# ══════════════════════════════════════════════════════════════════════════
# HeroX (JSON propio del mismo host, detrás de AWS WAF)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def herox() -> HeroxConnector:
    return HeroxConnector()


@pytest.fixture()
def herox_candidates(herox: HeroxConnector) -> list[OpportunityCandidate]:
    return herox.parse_payload(HEROX_JSON)


def test_herox_parses_open_challenges(herox_candidates) -> None:
    assert len(herox_candidates) == 3
    kidney = _by_url(herox_candidates, "KidneyAI")
    assert kidney.title.startswith("Kidney Artificial Intelligence Discovery Challenge")
    assert kidney.entity == "NASA Tournament Lab"
    assert kidney.funding_amount_raw == "$100K"
    assert kidney.official_url == "https://www.herox.com/KidneyAI"


def test_herox_close_date_derived_from_days_left(herox_candidates) -> None:
    """`days_left` es dato explícito: se deriva la fecha y se marca."""
    today = datetime.now(UTC).date()
    kidney = _by_url(herox_candidates, "KidneyAI")
    assert kidney.close_date is not None
    assert kidney.close_date.date() == today + timedelta(days=164)
    assert "close-date-derived" in kidney.topics

    xtech = _by_url(herox_candidates, "xTechIdeaCompetition")
    assert xtech.close_date is not None
    assert xtech.close_date.date() == today + timedelta(days=27)

    gems = _by_url(herox_candidates, "GEMSPrize")
    assert gems.close_date is None
    assert UNKNOWN_TOPIC in gems.topics
    assert "close date unknown" in gems.summary.lower()


def test_herox_skips_non_open_stages(herox: HeroxConnector) -> None:
    payload = (
        '{"count": 1, "results": [{"id": 1, "title": "Won challenge", '
        '"url": "https://www.herox.com/WonChallenge", "stage_title": "Won", '
        '"days_left": null}]}'
    )
    assert herox.parse_payload(payload) == []


def test_herox_skips_site_navigation_urls(herox: HeroxConnector) -> None:
    payload = (
        '{"count": 2, "results": ['
        '{"id": 1, "title": "Explore Challenges", "url": "https://www.herox.com/crowdsourcing-projects", '
        '"stage_title": "Enter"},'
        '{"id": 2, "title": "Real challenge", "url": "https://www.herox.com/RealChallenge", '
        '"stage_title": "Enter"}]}'
    )
    candidates = herox.parse_payload(payload)
    assert [c.official_url for c in candidates] == ["https://www.herox.com/RealChallenge"]


def test_herox_waf_page_yields_nothing(herox: HeroxConnector) -> None:
    waf = (
        '<!DOCTYPE HTML><html><head><meta id="waf-config" data-enabled="true">'
        '<script src="https://56da68963540.us-west-2.sdk.awswaf.com/x/challenge.js">'
        "</script></head><body></body></html>"
    )
    assert herox.parse_payload(waf) == []


@pytest.mark.asyncio
async def test_herox_validate(herox: HeroxConnector) -> None:
    good = OpportunityCandidate(
        title="Kidney AI",
        entity="HeroX",
        country="International",
        official_url="https://www.herox.com/KidneyAI",
    )
    assert (await herox.validate(good)).ok is True
    nav = OpportunityCandidate(
        title="Blog",
        entity="HeroX",
        country="International",
        official_url="https://www.herox.com/blog",
    )
    assert (await herox.validate(nav)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# MIT Solve (Livewire: GET listado → POST /livewire/update)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def mit_solve() -> MitSolveConnector:
    return MitSolveConnector()


@pytest.fixture()
def mit_candidates(mit_solve: MitSolveConnector) -> list[OpportunityCandidate]:
    return mit_solve.parse_html(MIT_HTML)


def test_mit_solve_parses_deadline_tooltips(mit_candidates) -> None:
    assert len(mit_candidates) == 3
    future_health = _by_url(mit_candidates, "future-health-impact-challenge")
    assert future_health.title == "Future Health Impact Challenge"
    assert future_health.close_date is not None
    assert future_health.close_date.date() == date(2026, 12, 2)
    assert future_health.open_date is not None
    assert future_health.open_date.date() == date(2026, 12, 1)
    samsung = _by_url(mit_candidates, "samsung-solve-for-tomorrow-competition")
    assert samsung.close_date is not None
    assert samsung.close_date.date() == date(2026, 11, 23)


def test_mit_solve_urls_are_challenge_pages(mit_candidates) -> None:
    for candidate in mit_candidates:
        assert candidate.official_url.startswith("https://solve.mit.edu/challenges/")
        assert candidate.official_url not in {
            "https://solve.mit.edu/challenges",
            "https://solve.mit.edu/challenges/index",
        }
        assert candidate.external_id and "/" not in candidate.external_id


def test_mit_solve_picks_the_open_component_by_memo_name() -> None:
    """Dos componentes en el HTML: se elige `open-challenges`, no el primero."""
    listing = (
        '<div wire:snapshot="{&quot;data&quot;:{},&quot;memo&quot;:{&quot;name&quot;:'
        '&quot;challenges.past-challenges&quot;},&quot;checksum&quot;:&quot;x&quot;}" '
        'x-intersect="$wire.__lazyLoad(&#039;PASTPAYLOAD&#039;)"></div>'
        '<div wire:snapshot="{&quot;data&quot;:{},&quot;memo&quot;:{&quot;name&quot;:'
        '&quot;challenges.open-challenges&quot;},&quot;checksum&quot;:&quot;y&quot;}" '
        'x-intersect="$wire.__lazyLoad(&#039;OPENPAYLOAD&#039;)"></div>'
    )
    component = extract_livewire_component(listing)
    assert component is not None
    snapshot, payload = component
    assert payload == "OPENPAYLOAD"
    assert "challenges.open-challenges" in snapshot


def test_mit_solve_update_body_matches_measured_contract() -> None:
    body = build_update_body('{"data": {}}', "PAYLOAD")
    # Sin ``_token``: con el cuerpo llevando el valor cifrado de la cookie el
    # endpoint responde 419 Page Expired (medido); el CSRF va en el header.
    assert "_token" not in body
    component = body["components"][0]
    assert component["snapshot"] == '{"data": {}}'
    assert component["updates"] == {}
    assert component["calls"] == [{"path": "", "method": "__lazyLoad", "params": ["PAYLOAD"]}]


def test_mit_solve_extracts_rendered_html() -> None:
    response = '{"components": [{"effects": {"html": "<div>tarjetas</div>"}}]}'
    assert extract_livewire_html(response) == "<div>tarjetas</div>"
    assert extract_livewire_html("<html>Page Expired</html>") is None


def test_mit_solve_challenge_page_yields_nothing(mit_solve: MitSolveConnector) -> None:
    shell = "<html><head><title>Just a moment...</title></head><body></body></html>"
    assert mit_solve.parse_html(shell) == []


@pytest.mark.asyncio
async def test_mit_solve_validate(mit_solve: MitSolveConnector) -> None:
    good = OpportunityCandidate(
        title="Future Health Impact Challenge",
        entity="MIT Solve",
        country="International",
        official_url="https://solve.mit.edu/challenges/future-health-impact-challenge",
    )
    assert (await mit_solve.validate(good)).ok is True
    listing = OpportunityCandidate(
        title="Challenges",
        entity="MIT Solve",
        country="International",
        official_url="https://solve.mit.edu/challenges",
    )
    assert (await mit_solve.validate(listing)).ok is False


@pytest.mark.asyncio
async def test_mit_solve_fetch_posts_livewire_and_parses_fragment(monkeypatch) -> None:
    """GET listado → POST /livewire/update → fragmento con las tarjetas."""
    listing = (
        '<div wire:snapshot="{&quot;data&quot;:{},&quot;memo&quot;:{&quot;name&quot;:'
        '&quot;challenges.open-challenges&quot;},&quot;checksum&quot;:&quot;y&quot;}" '
        'x-intersect="$wire.__lazyLoad(&#039;PAYLOAD&#039;)"></div>'
    )
    calls: list[dict] = []

    async def fake_fetch(url, **kwargs):
        calls.append({"url": url, **kwargs})
        if kwargs.get("method") == "POST":
            cards = MIT_HTML
            return (
                "https://solve.mit.edu/livewire/update",
                '{"components": [{"effects": {"html": %s}}]}' % repr(cards).replace("'", '"'),
                "application/json",
            )
        return "https://solve.mit.edu/challenges", listing, "text/html"

    async def fake_token(self) -> str:
        return "TOKEN"

    monkeypatch.setattr("app.connectors.mit_solve.fetch_httpx_text", fake_fetch)
    monkeypatch.setattr(MitSolveConnector, "_csrf_token", fake_token)

    connector = MitSolveConnector()
    raw = await connector.fetch()

    assert calls[0]["url"] == "https://solve.mit.edu/challenges"
    assert calls[1]["url"] == "https://solve.mit.edu/livewire/update"
    assert calls[1]["method"] == "POST"
    assert calls[1]["headers"]["X-XSRF-TOKEN"] == "TOKEN"
    assert calls[1]["headers"]["X-Livewire"] == "1"
    assert calls[1]["payload"]["components"][0]["calls"][0]["method"] == "__lazyLoad"
    assert len(await connector.parse(raw)) == 3


# ══════════════════════════════════════════════════════════════════════════
# Devpost (API JSON pública del propio sitio)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def devpost() -> DevpostConnector:
    return DevpostConnector()


@pytest.fixture()
def devpost_candidates(devpost: DevpostConnector) -> list[OpportunityCandidate]:
    return devpost.parse_payload(DEVPOST_JSON)


def test_devpost_parses_submission_period_end_as_close(devpost_candidates) -> None:
    assert len(devpost_candidates) == 3
    kiroween = _by_url(devpost_candidates, "kiroween")
    assert kiroween.title == "Kiroween 2026"
    assert kiroween.close_date is not None
    assert kiroween.close_date.date() == date(2026, 12, 4)
    assert kiroween.open_date is not None
    assert kiroween.open_date.date() == date(2026, 10, 30)
    assert kiroween.funding_amount_raw == "$100,000"
    assert kiroween.entity == "Kiro"
    assert UNKNOWN_TOPIC not in kiroween.topics


def test_devpost_handles_period_variants() -> None:
    """Tres formatos medidos: año al final, mes sólo al inicio, año doble."""
    open_date, close_date = parse_period("Oct 30 - Dec 04, 2026")
    assert open_date is not None and close_date is not None
    assert (open_date.date(), close_date.date()) == (date(2026, 10, 30), date(2026, 12, 4))
    open_date, close_date = parse_period("Nov 11 - 30, 2026")
    assert open_date is not None and close_date is not None
    assert (open_date.date(), close_date.date()) == (date(2026, 11, 11), date(2026, 11, 30))
    open_date, close_date = parse_period("Nov 11, 2026 - Jan 11, 2027")
    assert open_date is not None and close_date is not None
    assert (open_date.date(), close_date.date()) == (date(2026, 11, 11), date(2027, 1, 11))


def test_devpost_skips_invite_only_hackathons(devpost: DevpostConnector) -> None:
    payload = (
        '{"hackathons": [{"id": 1, "title": "Private hackathon", '
        '"url": "https://private.devpost.com/", "invite_only": true, '
        '"submission_period_dates": "Nov 01 - Dec 01, 2026"}], "meta": {"total_count": 1}}'
    )
    assert devpost.parse_payload(payload) == []


def test_devpost_subdomains_are_own_host(devpost_candidates) -> None:
    for candidate in devpost_candidates:
        host = candidate.official_url.split("/")[2].lower()
        assert host == "devpost.com" or host.endswith(".devpost.com")


def test_devpost_challenge_page_yields_nothing(devpost: DevpostConnector) -> None:
    waf = "<!DOCTYPE html><html><title>Just a moment...</title></html>"
    assert devpost.parse_payload(waf) == []


@pytest.mark.asyncio
async def test_devpost_validate(devpost: DevpostConnector) -> None:
    good = OpportunityCandidate(
        title="Kiroween 2026",
        entity="Kiro",
        country="International",
        official_url="https://kiroween.devpost.com/",
    )
    assert (await devpost.validate(good)).ok is True
    foreign = OpportunityCandidate(
        title="Otra",
        entity="X",
        country="International",
        official_url="https://devpost.evil.example/",
    )
    assert (await devpost.validate(foreign)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# yet2 (llms.txt: el único canal servido a clientes máquina)
# ══════════════════════════════════════════════════════════════════════════


@pytest.fixture()
def yet2() -> Yet2Connector:
    return Yet2Connector()


@pytest.fixture()
def yet2_candidates(yet2: Yet2Connector) -> list[OpportunityCandidate]:
    return yet2.parse_text(YET2_TXT)


def test_yet2_parses_projects_section(yet2_candidates) -> None:
    assert len(yet2_candidates) == 4
    titles = {candidate.title for candidate in yet2_candidates}
    assert "NASA AMPERE (Advanced Mid-Power Electric Rocket) Challenge" in titles
    assert "CSL Seeking: Novel Approaches and Biotherapies for Hematology" in titles


def test_yet2_dedupes_bilingual_entries_by_url(yet2_candidates) -> None:
    """El mismo proyecto aparece en inglés y japonés con la misma URL."""
    urls = [candidate.official_url for candidate in yet2_candidates]
    assert len(urls) == len(set(urls))
    grid = _by_url(yet2_candidates, "grid-connected-power-conversion")
    assert grid.title.startswith("Development and Manufacture of a Grid-Connected")


def test_yet2_marks_every_candidate_without_date(yet2_candidates) -> None:
    for candidate in yet2_candidates:
        assert candidate.close_date is None
        assert UNKNOWN_TOPIC in candidate.topics
        assert "close date unknown" in candidate.summary.lower()


def test_yet2_ignores_other_sections(yet2: Yet2Connector) -> None:
    content = (
        "## Insights\n- [Post](https://www.yet2.com/insights/some-post/)\n\n"
        "## Projects\n- [Real project](https://www.yet2.com/active-projects/real-project/)\n"
    )
    candidates = yet2.parse_text(content)
    assert [c.official_url for c in candidates] == [
        "https://www.yet2.com/active-projects/real-project/"
    ]


def test_yet2_unescapes_markdown() -> None:
    assert unescape_markdown(r"NASA AMPERE \(Advanced\) \- Challenge") == (
        "NASA AMPERE (Advanced) - Challenge"
    )


def test_yet2_challenge_page_yields_nothing(yet2: Yet2Connector) -> None:
    challenge = (
        "<!DOCTYPE html><html><title>Attention Required! | Cloudflare</title>"
        '<body><div id="challenge-platform"></div></body></html>'
    )
    assert yet2.parse_text(challenge) == []


@pytest.mark.asyncio
async def test_yet2_validate(yet2: Yet2Connector) -> None:
    good = OpportunityCandidate(
        title="NASA AMPERE Challenge",
        entity="yet2",
        country="International",
        official_url="https://www.yet2.com/active-projects/nasa-ampere-advanced-mid-power-electric-rocket-challenge/",
    )
    assert (await yet2.validate(good)).ok is True
    insight = OpportunityCandidate(
        title="Post",
        entity="yet2",
        country="International",
        official_url="https://www.yet2.com/insights/some-post/",
    )
    assert (await yet2.validate(insight)).ok is False


# ══════════════════════════════════════════════════════════════════════════
# Registro, protocolo async y catálogo (seed)
# ══════════════════════════════════════════════════════════════════════════

REGISTERED = {
    INPART_KEY: InpartCampaignsConnector,
    HALO_KEY: HaloScienceConnector,
    WAZOKU_KEY: WazokuInnocentiveConnector,
    HEROX_KEY: HeroxConnector,
    MIT_KEY: MitSolveConnector,
    DEVPOST_KEY: DevpostConnector,
    YET2_KEY: Yet2Connector,
}


@pytest.mark.parametrize("key,cls", sorted(REGISTERED.items()))
def test_connectors_are_registered(key: str, cls: type) -> None:
    assert isinstance(get_connector(key), cls)


@pytest.mark.parametrize(
    "key,payload,content_type",
    [
        (INPART_KEY, INPART_HTML, "text/html"),
        (HALO_KEY, HALO_JSON, "application/json"),
        (WAZOKU_KEY, WAZOKU_HTML, "text/html"),
        (HEROX_KEY, HEROX_JSON, "application/json"),
        (MIT_KEY, MIT_HTML, "text/html"),
        (DEVPOST_KEY, DEVPOST_JSON, "application/json"),
        (YET2_KEY, YET2_TXT, "text/plain"),
    ],
)
@pytest.mark.asyncio
async def test_async_parse_protocol(
    key: str, payload: str, content_type: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if key == HALO_KEY:
        monkeypatch.setattr("app.connectors.halo.datetime", _FrozenMeasuredAt)
    connector = get_connector(key)
    raw = RawSourceResult(
        source_key=key, url=connector.BASE_URL, content=payload, content_type=content_type
    )
    candidates = await connector.parse(raw)
    assert candidates, f"{key} produced no candidates from its fixture"
    for candidate in candidates:
        assert candidate.title and candidate.official_url.startswith("http")


def _seed_definitions_by_key() -> dict[str, dict]:
    seed_path = Path(__file__).resolve().parents[1] / "app" / "db" / "seed.py"
    tree = ast.parse(seed_path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name != "seed_default_sources":
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "source_definitions":
                    return {item["key"]: item for item in ast.literal_eval(stmt.value)}
    raise AssertionError("source_definitions not found in seed.py")


# enabled=True exige fetch verificado en vivo y sin host de terceros.
EXPECTED_SEED = {
    INPART_KEY: {
        "base_url": "https://www.inpart.io/network/campaigns",
        "allowed_domains": ["inpart.io", "www.inpart.io"],
        "source_type": "html",
        "enabled": True,
    },
    HALO_KEY: {
        "base_url": "https://www.halo.science/",
        "allowed_domains": ["halo.science", "www.halo.science"],
        "source_type": "api",
        "enabled": True,
    },
    WAZOKU_KEY: {
        "base_url": "https://www.innocentive.com/challenges/",
        "allowed_domains": ["innocentive.com", "www.innocentive.com"],
        "source_type": "html",
        "enabled": True,
    },
    HEROX_KEY: {
        "base_url": "https://www.herox.com/",
        "allowed_domains": ["herox.com", "www.herox.com"],
        "source_type": "api",
        "enabled": True,
    },
    MIT_KEY: {
        "base_url": "https://solve.mit.edu/challenges",
        "allowed_domains": ["solve.mit.edu"],
        "source_type": "api",
        "enabled": True,
    },
    DEVPOST_KEY: {
        "base_url": "https://devpost.com/",
        "allowed_domains": ["devpost.com", "www.devpost.com"],
        "source_type": "api",
        "enabled": True,
    },
    # Apagada: el listado HTML está detrás de Cloudflare (403 a curl y a
    # Chromium headless) y llms.txt trae un subconjunto sin fecha.
    YET2_KEY: {
        "base_url": "https://www.yet2.com/",
        "allowed_domains": ["yet2.com", "www.yet2.com"],
        "source_type": "html",
        "enabled": False,
    },
}


@pytest.mark.parametrize("key", sorted(EXPECTED_SEED))
def test_seed_entry(key: str) -> None:
    definition = _seed_definitions_by_key()[key]
    expected = EXPECTED_SEED[key]
    assert definition["base_url"] == expected["base_url"]
    assert definition["allowed_domains"] == expected["allowed_domains"]
    assert definition["source_type"] == expected["source_type"]
    assert definition["scraping_frequency"] == "daily"
    assert definition["category"]
    assert definition["enabled"] is expected["enabled"], (
        f"{key}: enabled={definition['enabled']} in seed.py but the measurement "
        "recorded in this test says otherwise"
    )
