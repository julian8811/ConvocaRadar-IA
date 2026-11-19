"""Conectores del directorio mundial — grupo G (transferencia y programas europeos).

Cobertura de S2 para las seis fuentes del grupo con listado propio servido en
HTML: `climate-kic`, `eismea`, `eit-food`, `era-learn`, `turismo-espana` y
`proinnovate-startup`.

Offline total: cada parse corre contra el fixture versionado en
`tests/fixtures/` (markup real capturado el 2026-11-18 y recortado al listado;
ver la cabecera de cada archivo). Cero red.

Cada fuente cubre lo pedido por S2:

  (a) una convocatoria con cierre publicado queda con `close_date` real;
  (b) el ruido (navegación, ordenación, enlaces sociales) no produce candidatos;
  (c) `official_url` es absoluta y del dominio de la fuente;
  (d) fecha no reconocida -> `close_date=None` + marca explícita
      `close-date-unknown` (nunca una fecha inventada).

Además, por fuente, el **guard de la fecha autoritativa**: `thin_fill_candidates`
se sustituye por un doble que inyecta fechas falsas y la fecha real tiene que
sobrevivir. Es la prueba que falla si se borra la restauración posterior a
`thin_fill_candidates`.

Fuentes del grupo sin conector, con la medición que lo decide (no se integran):
`eit-manufacturing` (el host redirige a www.eit.europa.eu), `enterprise-ireland`
(17 supports permanentes, 0 fechas de cierre), `gob-mx` (503 "no available
server" en todas las rutas), `proinnovate-innovasuyu` (el listado es el menú de
regiones: ruido y convocatoria comparten el DOM, sin estado ni fechas),
`interreg-eu` (el listado de 25 calls se sirve por un índice Algolia de
terceros) y `turismo-emprende-pe` (sitio estático con bases en PDF, sin listado
de convocatorias con fechas).
"""

from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path

import pytest

from app.connectors.base import OpportunityCandidate, RawSourceResult
from app.connectors.climate_kic import SOURCE_KEY as CK_KEY
from app.connectors.climate_kic import ClimateKicConnector
from app.connectors.eismea import SOURCE_KEY as EISMEA_KEY
from app.connectors.eismea import EismeaCallsConnector
from app.connectors.eit_food import SOURCE_KEY as EF_KEY
from app.connectors.eit_food import EitFoodOpenCallsConnector
from app.connectors.era_learn import SOURCE_KEY as EL_KEY
from app.connectors.era_learn import EraLearnCallCalendarConnector
from app.connectors.factory import connector_for
from app.connectors.proinnovate_startup import SOURCE_KEY as PS_KEY
from app.connectors.proinnovate_startup import ProinnovateStartupConnector, is_closed_card
from app.connectors.turismo_espana import SOURCE_KEY as TE_KEY
from app.connectors.turismo_espana import TurismoEspanaConnector

FIXTURES = Path(__file__).parent / "fixtures"
SEED_PATH = Path(__file__).resolve().parents[1] / "app" / "db" / "seed.py"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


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


def _bogus_thin_fill(candidates: list[OpportunityCandidate]) -> list[OpportunityCandidate]:
    """Doble de `thin_fill_candidates` que inyecta fechas falsas."""
    for candidate in candidates:
        candidate.close_date = datetime(2030, 1, 1)
        candidate.open_date = datetime(2029, 12, 31)
    return candidates


def _by_slug(cands: list[OpportunityCandidate], slug: str) -> OpportunityCandidate:
    for cand in cands:
        if cand.official_url.rstrip("/").endswith(f"/{slug}"):
            return cand
    raise AssertionError(f"no candidate for {slug}: {[c.official_url for c in cands]}")


# ══════════════════════════════════════════════════════════════════════════
# climate-kic — tarjetas con etiqueta "Deadline" (HTML plano)
# ══════════════════════════════════════════════════════════════════════════

CK_BASE = "https://www.climate-kic.org/get-involved/open-calls/"


@pytest.fixture()
def ck_candidates() -> list[OpportunityCandidate]:
    return ClimateKicConnector().parse_html(_read("climate_kic_open_calls.html"), CK_BASE)


def test_climate_kic_keeps_the_card_deadline(ck_candidates) -> None:
    """'Deadline 2026-12-31 00:00: CET' -> 2026-12-31 (el horario no es fecha)."""
    assert len(ck_candidates) == 12
    desirmed = _by_slug(ck_candidates, "desirmed-climate-ambassador")
    assert desirmed.close_date == datetime(2026, 12, 31)
    assert _by_slug(ck_candidates, "eit-higher-education-initiative-eit-hei-2026").close_date == (
        datetime(2027, 1, 13)
    )
    assert _by_slug(ck_candidates, "women-techeu-2-eic").close_date == datetime(2027, 6, 14)
    assert sum(1 for cand in ck_candidates if cand.close_date) == 12


def test_climate_kic_preserves_the_real_past_deadline_of_the_archive(ck_candidates) -> None:
    """Archivo 2021-2022: la fecha real se conserva y la política la descarta.

    Sin ``allow_past`` el helper la descartaría por la ventana de extracción y la
    tarjeta entraría como fila sin fecha (44 de 118 en la medición en vivo).
    """
    assert _by_slug(ck_candidates, "innovation-call-2022").close_date == datetime(2021, 12, 28)
    assert _by_slug(ck_candidates, "pioneers-2022").close_date == datetime(2022, 1, 31)


def test_climate_kic_listing_has_no_navigation_candidates(ck_candidates) -> None:
    """El menú del sitio vive fuera de la tarjeta: 0 candidatos de navegación."""
    assert all("/open-call/" in cand.official_url for cand in ck_candidates)
    assert all(
        cand.official_url.startswith("https://www.climate-kic.org/") for cand in ck_candidates
    )
    assert len({cand.official_url for cand in ck_candidates}) == len(ck_candidates)
    assert not any(
        "/get-involved/" in cand.official_url or "/programmes/" in cand.official_url
        for cand in ck_candidates
    )


def test_climate_kic_guard_restores_the_authoritative_deadline(monkeypatch) -> None:
    """GUARD: sin la restauración, `thin_fill` deja 2030-01-01 como cierre."""
    from app.connectors import climate_kic as module

    monkeypatch.setattr(module, "thin_fill_candidates", _bogus_thin_fill)
    candidates = module.ClimateKicConnector().parse_html(
        _read("climate_kic_open_calls.html"), CK_BASE
    )
    desirmed = _by_slug(candidates, "desirmed-climate-ambassador")
    assert desirmed.close_date == datetime(2026, 12, 31)
    assert desirmed.open_date is None


def test_climate_kic_seed_entry_is_enabled_after_live_fetch() -> None:
    definition = _seed_definitions_by_key()[CK_KEY]
    assert definition["enabled"] is True
    assert definition["base_url"] == CK_BASE
    assert definition["allowed_domains"] == ["www.climate-kic.org", "climate-kic.org"]


# ══════════════════════════════════════════════════════════════════════════
# eismea — article.ecl-content-item con "Opening date" / "Deadline date"
# ══════════════════════════════════════════════════════════════════════════

EI_BASE = "https://eismea.ec.europa.eu/funding-opportunities/calls-proposals_en"


@pytest.fixture()
def eismea_candidates() -> list[OpportunityCandidate]:
    return EismeaCallsConnector().parse_html(_read("eismea_calls_proposals.html"), EI_BASE)


def test_eismea_reads_opening_and_deadline_terms(eismea_candidates) -> None:
    """4 fichas de las 5 `article`: el bloque de filtros no es convocatoria."""
    assert len(eismea_candidates) == 4
    systemeu = _by_slug(
        eismea_candidates,
        "systemeu-project-open-call-interregional-innovation-proposals-areas-digital-transformation_en",
    )
    assert systemeu.close_date == datetime(2026, 11, 23)
    assert systemeu.open_date == datetime(2026, 9, 15)
    assert sum(1 for cand in eismea_candidates if cand.close_date) == 3


def test_eismea_permanent_call_is_marked_unknown(eismea_candidates) -> None:
    """La convocatoria permanente del EIC no publica cierre: None + marca."""
    permanent = _by_slug(eismea_candidates, "european-innovation-council-permanent-calls_en")
    assert permanent.close_date is None
    assert permanent.open_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in permanent.topics


def test_eismea_listing_has_no_navigation_candidates(eismea_candidates) -> None:
    assert all(
        "/funding-opportunities/calls-proposals/" in cand.official_url for cand in eismea_candidates
    )
    assert not any(cand.official_url.endswith("/node/7/rss_en") for cand in eismea_candidates)


def test_eismea_guard_restores_the_authoritative_dates(monkeypatch) -> None:
    """GUARD: sin la restauración, `thin_fill` deja 2030-01-01 / 2029-12-31."""
    from app.connectors import eismea as module

    monkeypatch.setattr(module, "thin_fill_candidates", _bogus_thin_fill)
    candidates = module.EismeaCallsConnector().parse_html(
        _read("eismea_calls_proposals.html"), EI_BASE
    )
    unite = _by_slug(
        candidates,
        "unite-project-2nd-open-call-interregional-innovation-proposals-areas-digital-health_en",
    )
    assert unite.close_date == datetime(2026, 12, 10)
    assert unite.open_date == datetime(2026, 9, 10)


def test_eismea_seed_entry_is_enabled_after_live_fetch() -> None:
    definition = _seed_definitions_by_key()[EISMEA_KEY]
    assert definition["enabled"] is True
    assert definition["base_url"] == EI_BASE
    assert definition["allowed_domains"] == ["eismea.ec.europa.eu"]


# ══════════════════════════════════════════════════════════════════════════
# eit-food — 11 tarjetas, 9 convocatorias (2 "Highlighted" repetidas)
# ══════════════════════════════════════════════════════════════════════════

EF_BASE = "https://www.eitfood.eu/open-calls-overview"


@pytest.fixture()
def eitfood_candidates() -> list[OpportunityCandidate]:
    return EitFoodOpenCallsConnector().parse_html(_read("eit_food_open_calls.html"), EF_BASE)


def test_eit_food_dedupes_highlighted_cards_and_keeps_deadlines(eitfood_candidates) -> None:
    """11 tarjetas -> 9 URLs distintas; las 9 con 'Deadline: <Month DD, YYYY>'."""
    assert len(eitfood_candidates) == 9
    assert sum(1 for cand in eitfood_candidates if cand.close_date) == 9
    assert _by_slug(eitfood_candidates, "catalyse-neb-call-2027").close_date == (
        datetime(2027, 1, 15)
    )
    assert _by_slug(
        eitfood_candidates, "proof-of-concept-technology-validation-call"
    ).close_date == datetime(2027, 1, 18)
    assert _by_slug(
        eitfood_candidates, "seedbed-venture-catalyst-call-for-startups"
    ).close_date == datetime(2027, 1, 27)


def test_eit_food_listing_has_no_navigation_candidates(eitfood_candidates) -> None:
    assert all("/open-calls/" in cand.official_url for cand in eitfood_candidates)
    assert not any("past-open-calls" in cand.official_url for cand in eitfood_candidates)
    assert len({cand.official_url for cand in eitfood_candidates}) == len(eitfood_candidates)


def test_eit_food_guard_restores_the_authoritative_deadline(monkeypatch) -> None:
    """GUARD: sin la restauración, `thin_fill` deja 2030-01-01 como cierre."""
    from app.connectors import eit_food as module

    monkeypatch.setattr(module, "thin_fill_candidates", _bogus_thin_fill)
    candidates = module.EitFoodOpenCallsConnector().parse_html(
        _read("eit_food_open_calls.html"), EF_BASE
    )
    seedbed = _by_slug(candidates, "seedbed-venture-catalyst-call-for-startups")
    assert seedbed.close_date == datetime(2027, 1, 27)
    assert seedbed.open_date is None


def test_eit_food_seed_entry_is_enabled_after_live_fetch() -> None:
    definition = _seed_definitions_by_key()[EF_KEY]
    assert definition["enabled"] is True
    assert definition["base_url"] == EF_BASE
    assert definition["allowed_domains"] == ["www.eitfood.eu", "eitfood.eu"]


# ══════════════════════════════════════════════════════════════════════════
# era-learn — calendario de joint calls (21 convocatorias de 23 filas)
# ══════════════════════════════════════════════════════════════════════════

EL_BASE = "https://www.era-learn.eu/network-information/call-calendar"


@pytest.fixture()
def eralearn_candidates() -> list[OpportunityCandidate]:
    return EraLearnCallCalendarConnector().parse_html(
        _read("era_learn_call_calendar.html"), EL_BASE
    )


def test_era_learn_two_stage_call_closes_on_the_last_deadline(eralearn_candidates) -> None:
    """Dos submission deadlines -> la última (propuesta completa, 07/04/2027)."""
    assert len(eralearn_candidates) == 21
    assert sum(1 for cand in eralearn_candidates if cand.close_date) == 15
    biodiversa = _by_slug(
        eralearn_candidates,
        "novel-ecosystems-biodiversity-socio-ecological-consequences-and-future-trajectories",
    )
    assert biodiversa.close_date == datetime(2027, 4, 7)


def test_era_learn_evaluation_end_date_is_not_a_close_date(eralearn_candidates) -> None:
    """La fila publica 'Evaluation end date: 31/05/2027' y NO es el cierre."""
    cetp = _by_slug(eralearn_candidates, "the-cetpartnership-joint-call-2026")
    assert cetp.close_date == datetime(2027, 3, 11)


def test_era_learn_row_without_published_deadline_is_marked(eralearn_candidates) -> None:
    row = _by_slug(eralearn_candidates, "horizon-cl5-2027-05-batteries-and-energy")
    assert row.close_date is None
    assert row.open_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in row.topics


def test_era_learn_calendar_navigation_is_not_a_call(eralearn_candidates) -> None:
    """Las 3 filas de navegación del calendario (offset/today) no son candidatos."""
    assert all(
        "/network-information/networks/" in cand.official_url for cand in eralearn_candidates
    )
    assert not any("el.offset" in cand.official_url for cand in eralearn_candidates)


def test_era_learn_guard_restores_the_authoritative_close(monkeypatch) -> None:
    """GUARD: sin la restauración, `thin_fill` deja 2030-01-01 como cierre."""
    from app.connectors import era_learn as module

    monkeypatch.setattr(module, "thin_fill_candidates", _bogus_thin_fill)
    candidates = module.EraLearnCallCalendarConnector().parse_html(
        _read("era_learn_call_calendar.html"), EL_BASE
    )
    cetp = _by_slug(candidates, "the-cetpartnership-joint-call-2026")
    assert cetp.close_date == datetime(2027, 3, 11)
    assert cetp.open_date is None


def test_era_learn_seed_entry_is_enabled_after_live_fetch() -> None:
    definition = _seed_definitions_by_key()[EL_KEY]
    assert definition["enabled"] is True
    assert definition["base_url"] == EL_BASE
    assert definition["allowed_domains"] == ["www.era-learn.eu", "era-learn.eu"]


# ══════════════════════════════════════════════════════════════════════════
# turismo-espana — listado del Portal de Ayudas + ficha con el plazo
# ══════════════════════════════════════════════════════════════════════════

TE_BASE = "https://www.mintur.gob.es/PortalAyudas/Paginas/convocatorias-ayudas.aspx"
TE_DETAIL = "https://www.mintur.gob.es/PortalAyudas/EquiposHosteleria/"


@pytest.fixture()
def turismo_candidates() -> list[OpportunityCandidate]:
    return TurismoEspanaConnector().parse_listing_html(
        _read("turismo_espana_convocatorias.html"), TE_BASE
    )


def test_turismo_espana_keeps_only_the_tourism_centro_gestor(turismo_candidates) -> None:
    """10 items en el listado, 9 de Industria/SEPIDES: sólo 1 es de Turismo."""
    assert len(turismo_candidates) == 1
    assert turismo_candidates[0].official_url == TE_DETAIL
    assert "Secretaría de Estado de Turismo" in turismo_candidates[0].summary


def test_turismo_espana_social_and_sorting_links_are_not_candidates(turismo_candidates) -> None:
    assert all("mintur.gob.es/PortalAyudas/" in c.official_url for c in turismo_candidates)
    assert not any(
        marker in c.official_url
        for c in turismo_candidates
        for marker in ("facebook.com", "twitter.com", "mailto")
    )


def test_turismo_espana_detail_reads_the_application_window() -> None:
    """'Desde 05/08/2026 hasta 30/09/2026' -> apertura y cierre reales."""
    window = TurismoEspanaConnector().parse_detail_html(
        _read("turismo_espana_equipos_hosteleria.html"), TE_DETAIL
    )
    assert window == (datetime(2026, 8, 5), datetime(2026, 9, 30))


def test_turismo_espana_publication_date_is_not_the_close_date(
    turismo_candidates, monkeypatch
) -> None:
    """GUARD: sin la restauración, `thin_fill` fabrica cierre con la publicación."""
    from app.connectors import turismo_espana as module

    class _Raw(RawSourceResult):
        pass

    async def fake_detail_dates(urls):
        return {url: (datetime(2026, 8, 5), datetime(2026, 9, 30)) for url in urls}

    monkeypatch.setattr(module, "thin_fill_candidates", _bogus_thin_fill)
    connector = module.TurismoEspanaConnector()
    monkeypatch.setattr(connector, "_detail_dates", fake_detail_dates)
    import asyncio

    raw = _Raw(
        source_key=TE_KEY,
        url=TE_BASE,
        content=_read("turismo_espana_convocatorias.html"),
        content_type="text/html",
    )
    candidates = asyncio.run(connector.parse(raw))
    assert len(candidates) == 1
    assert candidates[0].close_date == datetime(2026, 9, 30)
    assert candidates[0].open_date == datetime(2026, 8, 5)


def test_turismo_espana_without_detail_dates_is_marked_unknown(
    turismo_candidates, monkeypatch
) -> None:
    """Sin ficha (o sin plazo) no se inventa cierre: None + marca explícita."""
    connector = TurismoEspanaConnector()
    restored = connector._restore(turismo_candidates, {})
    assert restored[0].close_date is None
    assert restored[0].open_date is None
    assert CLOSE_DATE_UNKNOWN_TOPIC in restored[0].topics


def test_turismo_espana_seed_entry_is_enabled_after_live_fetch() -> None:
    definition = _seed_definitions_by_key()[TE_KEY]
    assert definition["enabled"] is True
    assert definition["base_url"] == TE_BASE
    assert definition["allowed_domains"] == ["www.mintur.gob.es", "mintur.gob.es"]


# ══════════════════════════════════════════════════════════════════════════
# proinnovate-startup — 11 concursos, todos declarados CERRADO
# ══════════════════════════════════════════════════════════════════════════

PS_BASE = "https://startup.proinnovate.gob.pe/concursos/"


def test_proinnovate_startup_closed_cards_produce_no_candidates() -> None:
    """Medición 2026-11-18: los 11 concursos están declarados cerrados."""
    candidates = ProinnovateStartupConnector().parse_html(
        _read("proinnovate_startup_concursos.html"), PS_BASE
    )
    assert candidates == []


def test_proinnovate_startup_closed_marker_uses_the_site_vocabulary() -> None:
    """Texto real de las tarjetas (sin maquetar nada nuevo)."""
    assert is_closed_card(
        "EMPRENDIMIENTOS INNOVADORES Cofinanciamiento: Hasta S/ 67,000 "
        "Personas naturales o empresas jóvenes CERRADO Más información"
    )
    assert is_closed_card("Emprendimientos Innovadores Convocatoria Cerrada")
    assert not is_closed_card(
        "EMPRENDIMIENTOS INNOVADORES Cofinanciamiento: Hasta S/ 67,000 En proceso"
    )
    assert not is_closed_card("")


def test_proinnovate_startup_seed_entry_documents_zero_open_calls() -> None:
    definition = _seed_definitions_by_key()[PS_KEY]
    assert definition["enabled"] is True
    assert definition["base_url"] == PS_BASE
    assert definition["allowed_domains"] == ["startup.proinnovate.gob.pe"]


# ══════════════════════════════════════════════════════════════════════════
# Registro y fábrica
# ══════════════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    ("source_key", "connector_class"),
    [
        (CK_KEY, ClimateKicConnector),
        (EISMEA_KEY, EismeaCallsConnector),
        (EF_KEY, EitFoodOpenCallsConnector),
        (EL_KEY, EraLearnCallCalendarConnector),
        (TE_KEY, TurismoEspanaConnector),
        (PS_KEY, ProinnovateStartupConnector),
    ],
)
def test_group_g_connectors_are_registered(source_key: str, connector_class: type) -> None:
    connector = connector_for(source_key, None)
    assert isinstance(connector, connector_class)
    assert connector.source_key == source_key
