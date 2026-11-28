"""Tests de los conectores del lote B (agencias científicas y nacionales).

Cobertura por fuente (S2 del feature `fuentes-directorio-mundial`):
transporte, `allowed_domains`, parse offline contra el fixture versionado,
`close_date`/`open_date` reales o `None` + marca `close-date-unknown` (nunca una
fecha inventada), `validate` rechazando hosts ajenos y la entrada de catálogo en
`seed.py` (leída por AST, sólo lectura).

Cero red: cada `parse` corre contra un fixture derivado del markup real (ver la
cabecera de cada fixture para su procedencia).
"""

from __future__ import annotations

import ast
from datetime import date
from pathlib import Path

import pytest

from app.connectors.aka import SOURCE_KEY as AKA_KEY
from app.connectors.aka import AkaFinlandConnector
from app.connectors.anr import SOURCE_KEY as ANR_KEY
from app.connectors.anr import AnrFranceConnector, window_dates
from app.connectors.arc import SOURCE_KEY as ARC_KEY
from app.connectors.arc import ArcAustraliaConnector, round_code
from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.cihr import SOURCE_KEY as CIHR_KEY
from app.connectors.cihr import CihrCanadaConnector
from app.connectors.fct import SOURCE_KEY as FCT_KEY
from app.connectors.fct import FctPortugalConnector
from app.connectors.fct import timeline_dates as fct_timeline_dates
from app.connectors.ncn import SOURCE_KEY as NCN_KEY
from app.connectors.ncn import NcnPolandConnector
from app.connectors.nwo import SOURCE_KEY as NWO_KEY
from app.connectors.nwo import NwoNetherlandsConnector
from app.connectors.registry import get_connector
from app.connectors.snf import SOURCE_KEY as SNF_KEY
from app.connectors.snf import SnfSwitzerlandConnector, is_shell
from app.connectors.tubitak import SOURCE_KEY as TUBITAK_KEY
from app.connectors.tubitak import (
    TubitakTurkeyConnector,
    normalize_turkish_date,
)
from app.connectors.tubitak import deadline_segment as tubitak_deadline_segment

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).parents[1] / "app" / "db" / "seed.py"

BASE = {
    ANR_KEY: "https://anr.fr/fr/appels/",
    ARC_KEY: "https://www.arc.gov.au/funding-research/ARC_scheme-calendar",
    CIHR_KEY: "https://cihr-irsc.gc.ca/e/51605.html",
    NWO_KEY: "https://www.nwo.nl/en/calls",
    FCT_KEY: "https://www.fct.pt/concursos/?tab=open",
    AKA_KEY: "https://www.aka.fi/en/research-funding/apply-for-funding/calls-for-applications/",
    TUBITAK_KEY: "https://tubitak.gov.tr/tr/rss.xml",
    SNF_KEY: "https://www.snf.ch/en/LlLsqrrZVo4EqWui/page/open-calls",
    NCN_KEY: "https://ncn.gov.pl/",
}

CONNECTOR_CLASSES = {
    ANR_KEY: AnrFranceConnector,
    ARC_KEY: ArcAustraliaConnector,
    CIHR_KEY: CihrCanadaConnector,
    NWO_KEY: NwoNetherlandsConnector,
    FCT_KEY: FctPortugalConnector,
    AKA_KEY: AkaFinlandConnector,
    TUBITAK_KEY: TubitakTurkeyConnector,
    SNF_KEY: SnfSwitzerlandConnector,
    NCN_KEY: NcnPolandConnector,
}


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def seed_entries() -> dict[str, dict[str, object]]:
    """Read ``source_definitions`` from seed.py without importing the app."""
    tree = ast.parse(SEED_PATH.read_text(encoding="utf-8"))
    entries: dict[str, dict[str, object]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "source_definitions" not in targets:
            continue
        for element in getattr(node.value, "elts", []):
            try:
                value = ast.literal_eval(element)
            except ValueError:
                continue
            if isinstance(value, dict) and "key" in value:
                entries[str(value["key"])] = value
    return entries


# ── registro y catálogo ───────────────────────────────────────────────────


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_connector_is_registered(source_key: str) -> None:
    assert isinstance(get_connector(source_key), CONNECTOR_CLASSES[source_key])


@pytest.mark.parametrize("source_key", sorted(CONNECTOR_CLASSES))
def test_seed_entry_matches_connector(source_key: str) -> None:
    """Cada conector tiene entrada de seed con su base_url y dominios propios."""
    entry = seed_entries()[source_key]
    assert entry["base_url"] == BASE[source_key]
    assert entry["scraping_frequency"] == "daily"
    domains = entry["allowed_domains"]
    assert isinstance(domains, list) and domains
    host = BASE[source_key].split("/")[2]
    assert host in domains, (host, domains)


def test_arc_source_enabled_after_measured_bypass() -> None:
    """ARC quedó habilitada por medición (af0786b3), no por el transporte plano.

    El ReadTimeout histórico era del httpx plano: curl_cffi con fingerprint de
    Chrome recibe 200 y el parser devuelve 10 rondas con close_date (medido
    desde el host de producción, 2026-11-22). Como el probe de reachability
    sigue sin poder decidir sobre el WAF de Akamai, la clave está en
    ``URL_CHECK_UNTRUSTED_SOURCE_KEYS``: el veredicto del probe no anula sus
    ``official_url``.
    """
    from app.services.validation import URL_CHECK_UNTRUSTED_SOURCE_KEYS

    entries = seed_entries()
    assert entries[ARC_KEY]["enabled"] is True
    assert ARC_KEY in URL_CHECK_UNTRUSTED_SOURCE_KEYS


def test_verified_sources_are_enabled() -> None:
    entries = seed_entries()
    for key in (ANR_KEY, CIHR_KEY, NWO_KEY, FCT_KEY, AKA_KEY, TUBITAK_KEY, SNF_KEY, NCN_KEY):
        assert entries[key]["enabled"] is True, key


# ── ANR ───────────────────────────────────────────────────────────────────


def test_anr_parse_keeps_real_window() -> None:
    connector = AnrFranceConnector()
    candidates = connector.parse_html(fixture("anr_appels_listing.html"), BASE[ANR_KEY])
    assert len(candidates) == 4
    dated = [c for c in candidates if c.close_date is not None]
    assert len(dated) == 2, [(c.title, c.close_date) for c in candidates]
    ep_permed = next(c for c in dated if "EP PerMed" in c.title)
    assert ep_permed.open_date is not None and ep_permed.open_date.date() == date(2026, 11, 16)
    assert ep_permed.close_date is not None and ep_permed.close_date.date() == date(2027, 5, 25)
    assert ep_permed.official_url.startswith("https://anr.fr/fr/detail/call/")
    assert ep_permed.external_id and ep_permed.external_id in ep_permed.official_url


def test_anr_month_window_is_not_a_date() -> None:
    """Una ventana mes-a-mes no produce fecha: None + marca explícita."""
    connector = AnrFranceConnector()
    candidates = connector.parse_html(fixture("anr_appels_listing.html"), BASE[ANR_KEY])
    preannounce = [c for c in candidates if c.title.startswith("Pré-annonce")]
    assert preannounce
    for candidate in preannounce:
        assert candidate.close_date is None
        assert candidate.open_date is None
        assert "close-date-unknown" in candidate.topics
        assert "desconocido" in candidate.summary.lower()


def test_anr_window_dates_needs_two_numeric_dates() -> None:
    assert window_dates("Décembre 2026 - Février 2027") == (None, None)
    open_date, close_date = window_dates("16/11/2026 - 25/05/2027")
    assert open_date is not None and close_date is not None
    assert open_date.date() == date(2026, 11, 16)
    assert close_date.date() == date(2027, 5, 25)


@pytest.mark.asyncio
async def test_anr_validate_and_protocol() -> None:
    connector = AnrFranceConnector()
    raw = RawSourceResult(
        source_key=ANR_KEY,
        url=BASE[ANR_KEY],
        content=fixture("anr_appels_listing.html"),
        content_type="text/html",
    )
    parsed = await connector.parse(raw)
    assert len(parsed) == 4
    good = parsed[0]
    assert (await connector.validate(good)).ok is True
    foreign = OpportunityCandidate(
        title="Otra cosa",
        entity="ANR",
        country="France",
        official_url="https://example.com/fr/detail/call/algo/",
    )
    assert (await connector.validate(foreign)).ok is False
    listing = OpportunityCandidate(
        title="Appels à projets",
        entity="ANR",
        country="France",
        official_url=BASE[ANR_KEY],
    )
    assert (await connector.validate(listing)).ok is False


# ── AKA ───────────────────────────────────────────────────────────────────


def test_aka_parse_dates() -> None:
    connector = AkaFinlandConnector()
    candidates = connector.parse_html(fixture("aka_calls_for_applications.html"), BASE[AKA_KEY])
    assert len(candidates) == 4
    dated = [c for c in candidates if c.close_date is not None]
    assert len(dated) == 3, [(c.title, c.close_date) for c in candidates]
    wellbeing = next(c for c in dated if c.title.startswith("2027 Call to strengthen"))
    assert wellbeing.close_date is not None and wellbeing.close_date.date() == date(2026, 11, 18)
    assert wellbeing.open_date is not None and wellbeing.open_date.date() == date(2026, 10, 21)
    assert wellbeing.official_url.startswith(
        "https://www.aka.fi/en/research-funding/apply-for-funding/calls-for-applications/"
    )


def test_aka_undated_close_is_marked() -> None:
    connector = AkaFinlandConnector()
    candidates = connector.parse_html(fixture("aka_calls_for_applications.html"), BASE[AKA_KEY])
    novel = next(c for c in candidates if c.title.startswith("Novel ecosystems"))
    assert novel.close_date is None
    assert "close-date-unknown" in novel.topics


@pytest.mark.asyncio
async def test_aka_validate_rejects_foreign_host() -> None:
    connector = AkaFinlandConnector()
    ok = OpportunityCandidate(
        title="2027 SRC Programme",
        entity="AKA",
        country="Finland",
        official_url=(
            "https://www.aka.fi/en/research-funding/apply-for-funding/"
            "calls-for-applications/src-2027/"
        ),
    )
    assert (await connector.validate(ok)).ok is True
    bad = OpportunityCandidate(
        title="Otra",
        entity="AKA",
        country="Finland",
        official_url="https://example.org/en/research-funding/apply-for-funding/calls/x/",
    )
    assert (await connector.validate(bad)).ok is False


# ── CIHR ──────────────────────────────────────────────────────────────────


def test_cihr_parse_notices_without_invented_dates() -> None:
    connector = CihrCanadaConnector()
    candidates = connector.parse_html(
        fixture("cihr_upcoming_funding_opportunities.html"), BASE[CIHR_KEY]
    )
    assert len(candidates) == 5
    for candidate in candidates:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics
        assert candidate.official_url.startswith("https://cihr-irsc.gc.ca/e/")
        assert candidate.external_id and candidate.external_id.isdigit()


@pytest.mark.asyncio
async def test_cihr_validate() -> None:
    connector = CihrCanadaConnector()
    good = OpportunityCandidate(
        title="Notice of Upcoming Funding Opportunity: Pan-Canadian 2S/LGBTQI+ Hub",
        entity="CIHR",
        country="Canada",
        official_url="https://cihr-irsc.gc.ca/e/54836.html",
    )
    assert (await connector.validate(good)).ok is True
    foreign = OpportunityCandidate(
        title="ResearchNet listing",
        entity="CIHR",
        country="Canada",
        official_url="https://www.researchnet-recherchenet.ca/rnr16/search.do",
    )
    assert (await connector.validate(foreign)).ok is False


# ── NCN ───────────────────────────────────────────────────────────────────


def test_ncn_parse_close_dates_from_time_element() -> None:
    connector = NcnPolandConnector()
    candidates = connector.parse_html(fixture("ncn_open_calls_home.html"), BASE[NCN_KEY])
    assert len(candidates) == 4
    opus = next(c for c in candidates if c.title.startswith("OPUS 32"))
    assert opus.close_date is not None and opus.close_date.date() == date(2026, 12, 15)
    assert opus.official_url == "https://ncn.gov.pl/ogloszenia/konkursy/opus32"
    assert all(c.close_date is not None for c in candidates)


def test_ncn_missing_time_is_marked() -> None:
    connector = NcnPolandConnector()
    html = (
        '<html><body><ul class="calls__list">'
        '<li class="call cell"><div class="views-field-field-konkurs-nazwa">'
        '<div class="field-content"><a href="/ogloszenia/konkursy/preludium23">PRE LUDIUM 23</a>'
        "</div></div></li></ul></body></html>"
    )
    candidates = connector.parse_html(html, BASE[NCN_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


@pytest.mark.asyncio
async def test_ncn_validate() -> None:
    connector = NcnPolandConnector()
    good = OpportunityCandidate(
        title="OPUS 32 LAP/Weave",
        entity="NCN",
        country="Poland",
        official_url="https://ncn.gov.pl/ogloszenia/konkursy/opus32",
    )
    assert (await connector.validate(good)).ok is True
    news = OpportunityCandidate(
        title="Ogłoszenie wyników",
        entity="NCN",
        country="Poland",
        official_url="https://ncn.gov.pl/aktualnosci/2026-11-17-wyniki",
    )
    assert (await connector.validate(news)).ok is False


# ── FCT ───────────────────────────────────────────────────────────────────


def test_fct_listing_with_detail_timeline() -> None:
    connector = FctPortugalConnector()
    detail = fixture("fct_concurso_detail.html")
    listing = fixture("fct_concursos_open.html")
    detail_urls = [
        "https://www.fct.pt/concursos/concurso-de-2027-da-parceria-europeia-ep-permed",
        "https://www.fct.pt/concursos/concurso-de-projetos-de-computacao-avancada-7-ed-a0-a1-lote-b-",
    ]
    candidates = connector.parse_html(
        listing,
        BASE[FCT_KEY],
        detail_pages={url: detail for url in detail_urls},
    )
    assert len(candidates) == 3
    ep_permed = next(c for c in candidates if "EP PerMed" in c.title)
    assert ep_permed.close_date is not None and ep_permed.close_date.date() == date(2027, 1, 20)
    assert ep_permed.open_date is not None and ep_permed.open_date.date() == date(2026, 11, 4)


def test_fct_listing_alone_never_invents_close_date() -> None:
    connector = FctPortugalConnector()
    candidates = connector.parse_html(fixture("fct_concursos_open.html"), BASE[FCT_KEY])
    assert len(candidates) == 3
    for candidate in candidates:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics


def test_fct_timeline_dates_reads_labels() -> None:
    open_date, close_date = fct_timeline_dates(fixture("fct_concurso_detail.html"))
    assert open_date is not None and open_date.date() == date(2026, 11, 4)
    assert close_date is not None and close_date.date() == date(2027, 1, 20)


@pytest.mark.asyncio
async def test_fct_parse_uses_metadata_detail_pages() -> None:
    connector = FctPortugalConnector()
    detail = fixture("fct_concurso_detail.html")
    raw = RawSourceResult(
        source_key=FCT_KEY,
        url=BASE[FCT_KEY],
        content=fixture("fct_concursos_open.html"),
        content_type="text/html",
        metadata={
            "detail_pages": {
                "https://www.fct.pt/concursos/concurso-de-2027-da-parceria-europeia-ep-permed": detail
            }
        },
    )
    candidates = await connector.parse(raw)
    ep_permed = next(c for c in candidates if "EP PerMed" in c.title)
    assert ep_permed.close_date is not None
    assert ep_permed.close_date.date() == date(2027, 1, 20)


@pytest.mark.asyncio
async def test_fct_validate() -> None:
    connector = FctPortugalConnector()
    good = OpportunityCandidate(
        title="Concurso de 2027 da Parceria Europeia EP PerMed",
        entity="FCT",
        country="Portugal",
        official_url="https://www.fct.pt/concursos/concurso-de-2027-da-parceria-europeia-ep-permed",
    )
    assert (await connector.validate(good)).ok is True
    listing = OpportunityCandidate(
        title="Concursos",
        entity="FCT",
        country="Portugal",
        official_url="https://www.fct.pt/concursos/",
    )
    assert (await connector.validate(listing)).ok is False


# ── TÜBİTAK ───────────────────────────────────────────────────────────────


def test_tubitak_feed_plus_detail_dates() -> None:
    connector = TubitakTurkeyConnector()
    detail = fixture("tubitak_duyuru_detail.html")
    feed = fixture("tubitak_duyurular.xml")
    detail_url = (
        "https://tubitak.gov.tr/tr/duyuru/"
        "kisisellestirilmis-tip-avrupa-ortakligi-2027-yili-cagrisi-acildi"
    )
    candidates = connector.parse_feed(feed, BASE[TUBITAK_KEY], {detail_url: detail})
    assert len(candidates) == 3
    ep_permed = next(c for c in candidates if "Kişiselleştirilmiş" in c.title)
    # Primer "Son Tarih" del bloque Çağrı Takvimi (propuestas internacionales
    # cortas, 20 Ocak 2027): el plazo más próximo publicado por la ficha.
    assert ep_permed.close_date is not None and ep_permed.close_date.date() == date(2027, 1, 20)
    assert ep_permed.open_date is not None and ep_permed.open_date.date() == date(2026, 11, 10)


def test_tubitak_item_without_detail_is_marked() -> None:
    connector = TubitakTurkeyConnector()
    candidates = connector.parse_feed(fixture("tubitak_duyurular.xml"), BASE[TUBITAK_KEY])
    assert len(candidates) == 3
    for candidate in candidates:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics


def test_tubitak_turkish_normalisation() -> None:
    assert normalize_turkish_date("27 Ocak 2027") == "2027-01-27"
    assert normalize_turkish_date("25 Mayıs 2027") == "2027-05-25"
    assert normalize_turkish_date("27 Foo 2027") == "27 Foo 2027"
    segment = tubitak_deadline_segment(
        "Çağrı Takvimi: Ulusal Başvurusu için Son Tarih: 27 Ocak 2027 (23.59, TSİ)"
    )
    assert segment == "Deadline: 2027-01-27"


@pytest.mark.asyncio
async def test_tubitak_validate() -> None:
    connector = TubitakTurkeyConnector()
    good = OpportunityCandidate(
        title="2244–Sanayi Doktora Programı 2026 Yılı Çağrısı Açıldı",
        entity="TÜBİTAK",
        country="Türkiye",
        official_url="https://tubitak.gov.tr/tr/duyuru/2244-sanayi-doktora-programi-2026-yili-cagrisi-acildi-0",
    )
    assert (await connector.validate(good)).ok is True
    feed_url = OpportunityCandidate(
        title="Feed",
        entity="TÜBİTAK",
        country="Türkiye",
        official_url=BASE[TUBITAK_KEY],
    )
    assert (await connector.validate(feed_url)).ok is False


# ── SNF ───────────────────────────────────────────────────────────────────


def test_snf_parse_open_calls() -> None:
    connector = SnfSwitzerlandConnector()
    candidates = connector.parse_html(fixture("snf_open_calls.html"), BASE[SNF_KEY])
    assert len(candidates) == 4
    titles = {c.title for c in candidates}
    assert "Scientific Exchanges" in titles
    for candidate in candidates:
        # Los calls abiertos del SNF son rolling ("Submission deadline: Anytime").
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics
        assert candidate.official_url.startswith("https://www.snf.ch/en/")
        assert "/funding/" in candidate.official_url


def test_snf_plain_html_shell_yields_no_candidates() -> None:
    """El HTML plano del SPA no trae tarjetas: 0 candidatos, nunca basura."""
    shell = "<html><body><div id='__nuxt'></div></body></html>"
    assert is_shell(shell) is True
    connector = SnfSwitzerlandConnector()
    assert connector.parse_html(shell, BASE[SNF_KEY]) == []


def test_snf_dated_footer_is_parsed() -> None:
    html = (
        '<html><body><article class="topic-teaser has-footer">'
        '<a class="topic-teaser__link" href="/en/AbC123/funding/programmes/sinergia">'
        '<p class="topic-teaser__title">Sinergia</p>'
        '<p class="topic-teaser__footer">Submission deadline: 15 March 2027</p>'
        "</a></article></body></html>"
    )
    connector = SnfSwitzerlandConnector()
    candidates = connector.parse_html(html, BASE[SNF_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is not None
    assert candidates[0].close_date.date() == date(2027, 3, 15)


@pytest.mark.asyncio
async def test_snf_validate() -> None:
    connector = SnfSwitzerlandConnector()
    good = OpportunityCandidate(
        title="Scientific Exchanges",
        entity="SNSF",
        country="Switzerland",
        official_url="https://www.snf.ch/en/wSd33rwrhn7Q16jI/funding/science-communication",
    )
    assert (await connector.validate(good)).ok is True
    bad = OpportunityCandidate(
        title="Open calls",
        entity="SNSF",
        country="Switzerland",
        official_url=BASE[SNF_KEY],
    )
    assert (await connector.validate(bad)).ok is False


# ── ARC ───────────────────────────────────────────────────────────────────


def test_arc_scheme_calendar_rows() -> None:
    connector = ArcAustraliaConnector()
    candidates = connector.parse_html(fixture("arc_scheme_calendar.html"), BASE[ARC_KEY])
    assert len(candidates) == 2
    future = next(c for c in candidates if "Future Fellowships" in c.title)
    assert future.external_id == "FT26"
    assert future.open_date is not None and future.open_date.date() == date(2025, 9, 24)
    assert future.close_date is not None and future.close_date.date() == date(2025, 11, 5)
    assert future.official_url.startswith("https://www.arc.gov.au/funding-research/")
    assert future.official_url.endswith("#FT26")


def test_arc_round_code() -> None:
    assert round_code("Future Fellowships (FT26)") == "FT26"
    assert round_code("Discovery Projects Expression of Interest (DP26 EOI)") == "DP26 EOI"
    assert round_code("Industrial Transformation Research Program (IC26 & IH26)") == ("IC26 & IH26")
    assert round_code("Sin código") == ""


@pytest.mark.asyncio
async def test_arc_validate_rejects_foreign_host() -> None:
    connector = ArcAustraliaConnector()
    good = OpportunityCandidate(
        title="Future Fellowships (FT26)",
        entity="ARC",
        country="Australia",
        official_url=f"{BASE[ARC_KEY]}#FT26",
    )
    assert (await connector.validate(good)).ok is True
    foreign = OpportunityCandidate(
        title="Future Fellowships",
        entity="ARC",
        country="Australia",
        official_url="https://www.grants.gov.au/Go/List",
    )
    assert (await connector.validate(foreign)).ok is False


# ── NWO ───────────────────────────────────────────────────────────────────


def test_nwo_parse_calls_skips_closed_cards() -> None:
    """El listado vivo no publica plazo y marca las cerradas: se descartan."""
    connector = NwoNetherlandsConnector()
    candidates = connector.parse_html(fixture("nwo_calls_listing.html"), BASE[NWO_KEY])
    titles = {c.title for c in candidates}
    assert len(candidates) == 2
    assert "NWO Talent Programme" in titles
    assert "KIEM Arbeidsbesparende AI" not in titles  # div.status--closed
    for candidate in candidates:
        assert candidate.close_date is None
        assert "close-date-unknown" in candidate.topics
        assert candidate.official_url.startswith("https://www.nwo.nl/en/calls/")
    talent = next(c for c in candidates if c.title == "NWO Talent Programme")
    assert talent.external_id == "nwo-talent-programme"


def test_nwo_deadline_subtitle_is_parsed() -> None:
    """La etiqueta de plazo del listado archivado sigue soportada."""
    html = (
        '<html><body><ul class="listing listing-cards"><li class="list-item">'
        '<div class="card"><div class="card__info">'
        '<h3 class="card__title"><a href="/en/calls/scientific-meetings-2026">'
        "Scientific Meetings and Consultations 2026</a></h3>"
        "<p>Support for scientific meetings.</p>"
        '<div class="highlight"><ul class="listing"><li>'
        '<span class="card__subtitle">Upcoming submission date</span><br>'
        " 5 December 2026 14:00 hrs. </li></ul></div>"
        "</div></div></li></ul></body></html>"
    )
    connector = NwoNetherlandsConnector()
    candidates = connector.parse_html(html, BASE[NWO_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is not None
    assert candidates[0].close_date.date() == date(2026, 12, 5)
    assert "close-date-unknown" not in candidates[0].topics


def test_nwo_missing_deadline_is_marked() -> None:
    connector = NwoNetherlandsConnector()
    html = (
        '<html><body><ul class="listing listing-cards"><li class="list-item">'
        '<div class="card"><div class="card__info">'
        '<h3 class="card__title"><a href="/en/calls/sin-fecha">Sin fecha</a></h3>'
        "<p>Un call sin plazo publicado.</p>"
        "</div></div></li></ul></body></html>"
    )
    candidates = connector.parse_html(html, BASE[NWO_KEY])
    assert len(candidates) == 1
    assert candidates[0].close_date is None
    assert "close-date-unknown" in candidates[0].topics


@pytest.mark.asyncio
async def test_nwo_validate() -> None:
    connector = NwoNetherlandsConnector()
    good = OpportunityCandidate(
        title="Scientific Meetings and Consultations 2026",
        entity="NWO",
        country="Netherlands",
        official_url="https://www.nwo.nl/en/calls/scientific-meetings-and-consultations-2026",
    )
    assert (await connector.validate(good)).ok is True
    listing = OpportunityCandidate(
        title="Calls",
        entity="NWO",
        country="Netherlands",
        official_url=BASE[NWO_KEY],
    )
    assert (await connector.validate(listing)).ok is False
