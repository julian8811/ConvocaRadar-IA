"""039 Next 8-source expansion: eight ConfigurableHtml seeds. AST only."""

from __future__ import annotations

import ast
from pathlib import Path

from app.connectors.configurable_html import HtmlConnectorConfig
from app.connectors.factory import connector_for

BATCH_KEYS = (
    "eu-creative-europe-calls",
    "eu-eacea-grants",
    "eu-culture-moves-europe",
    "sicon-bogota-estimulos",
    "ibermedia-convocatorias",
    "ibermusicas-convocatorias",
    "eurimages-council-europe",
    "erasmus-plus-opportunities",
)

BATCH_URLS = {
    "eu-creative-europe-calls": "https://culture.ec.europa.eu/calls",
    "eu-eacea-grants": "https://www.eacea.ec.europa.eu/grants_en",
    "eu-culture-moves-europe": (
        "https://culture.ec.europa.eu/creative-europe/creative-europe-culture-strand/culture-moves-europe"
    ),
    "sicon-bogota-estimulos": "https://fomento.cultured.gov.co/api/convocatorias_publicadas",
    "ibermedia-convocatorias": "https://www.programaibermedia.com/convocatorias/",
    "ibermusicas-convocatorias": "https://ibermusicas.org/",
    "eurimages-council-europe": "https://www.coe.int/en/web/eurimages",
    "erasmus-plus-opportunities": (
        "https://erasmus-plus.ec.europa.eu/opportunities/opportunities-for-organisations"
    ),
}

BATCH_COUNTRIES = {
    "eu-creative-europe-calls": "European Union",
    "eu-eacea-grants": "European Union",
    "eu-culture-moves-europe": "European Union",
    "sicon-bogota-estimulos": "Colombia",
    "ibermedia-convocatorias": "International",
    "ibermusicas-convocatorias": "International",
    "eurimages-council-europe": "International",
    "erasmus-plus-opportunities": "European Union",
}

# F1 fuentes-cirugia-mayor: migrated to the unified F&T v2 connector
# (source_type api) — covered by tests/test_ft_search_v2.py, excluded from the
# ConfigurableHtml-specific assertions below (catalog presence/tier still hold).
V2_MIGRATED = frozenset({"eu-creative-europe-calls"})

HTML_BATCH_KEYS = tuple(k for k in BATCH_KEYS if k not in V2_MIGRATED)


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
    raise AssertionError("source_definitions not found")


LATER_DISABLED = set()


def test_039_keys_enabled_and_configurable():
    # El contrato autoritativo de habilitación vive en app.db.seed: una fuente
    # deshabilitada por dictamen posterior (p.ej. eurimages-council-europe,
    # 860ead1b) queda fuera del set y no se exige habilitada acá.
    from app.db.seed import DISABLED_SOURCE_KEYS

    defs = _seed_definitions_by_key()
    for key in HTML_BATCH_KEYS:
        assert key in defs, f"missing {key}"
        definition = defs[key]
        if key not in DISABLED_SOURCE_KEYS:
            assert definition.get("enabled", True) is True, f"{key} not enabled"
        # Monitoreo diario total 2026-10-15: todas las habilitadas a daily.
        assert definition["scraping_frequency"] == "daily"
        assert definition["base_url"] == BATCH_URLS[key]
        assert definition["country"] == BATCH_COUNTRIES[key]
        if key == "sicon-bogota-estimulos":
            # 2026-11-22: SICON redirige a CultuRed; la fuente pasó a la API
            # pública de CultuRed (source_type api, sin connector_config HTML).
            assert definition["source_type"] == "api"
            continue
        assert (
            definition["connector_type"] == "configurable_html"
            if "connector_type" in definition
            else definition["source_type"] == "html"
        )
        assert definition["source_type"] == "html"
        # connector_config must have required selectors
        cfg = definition.get("connector_config")
        assert cfg is not None, f"{key} missing connector_config"
        assert "list_selectors" in cfg and cfg["list_selectors"]
        assert "title_selectors" in cfg and cfg["title_selectors"]
        assert "link_selectors" in cfg and cfg["link_selectors"]
        assert "content_selectors" in cfg
        assert "date_labels" in cfg
        assert "detail_enrichment" in cfg
        HtmlConnectorConfig.from_dict(cfg)


def test_039_catalog_count_and_uniqueness():
    defs = _seed_definitions_by_key()
    # 185 -> 193 -> 201 (040) -> 203 (F3: split startup-chile 1 key -> 3
    # subfuentes build/growth/ignite, net +2; finep-brasil kept its key)
    # -> 208 (041: 5 agro/biodiversidad verificadas)
    # 215 = 211 + caf-convocatorias, ungm-notices, adb-business-opportunities y
    # afdb-current-solicitations (directorio mundial, 2026-11-16).
    # 267 = 265 + grand-challenges-canada e international-gc-ca (grupo F, segundo
    # lote de cooperacion, 2026-11-18).
    assert len(defs) == 280, f"expected 280 keys, got {len(defs)}"
    # uniqueness via keys already dict, also check no dup via Counter logic
    from collections import Counter

    seed_path = Path(__file__).resolve().parents[1] / "app" / "db" / "seed.py"
    text = seed_path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    keys = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "seed_default_sources":
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for t in stmt.targets:
                        if isinstance(t, ast.Name) and t.id == "source_definitions":
                            for item in ast.literal_eval(stmt.value):
                                keys.append(item["key"])
    dupes = [k for k, c in Counter(keys).items() if c > 1]
    assert dupes == [], f"duplicate keys {dupes}"
    for k in BATCH_KEYS:
        assert k in keys


def test_039_sicon_allowed_domain():
    """SICON's successor is CultuRed: the key keeps the legacy name only."""
    defs = _seed_definitions_by_key()
    sicon = defs["sicon-bogota-estimulos"]
    assert "fomento.cultured.gov.co" in sicon["allowed_domains"]
    assert "cultured.gov.co" in sicon["allowed_domains"]
    connector = connector_for("sicon-bogota-estimulos", sicon["base_url"], "api")
    assert connector.__class__.__name__ == "CulturedBogotaConnector"
    for key in HTML_BATCH_KEYS:
        if key == "sicon-bogota-estimulos":
            continue
        connector = connector_for(
            key,
            BATCH_URLS[key],
            "html",
            connector_config=defs[key]["connector_config"],
        )
        assert connector.__class__.__name__ == "ConfigurableHtmlConnector"


def test_039_tier_experimental():
    defs = _seed_definitions_by_key()
    # _assign_tier returns experimental for these 8 (not in strategic/complementary)
    from app.db.seed import seed, seed_default_sources

    # Verify via direct call of internal logic by inspecting file tiers sets
    seed_path = Path(__file__).resolve().parents[1] / "app" / "db" / "seed.py"
    text = seed_path.read_text(encoding="utf-8")
    # Ensure none of the 039 keys are in strategic/complementary explicit sets
    for key in BATCH_KEYS:
        # If key appears inside strategic = { ... } block, it would be strategic
        # We just ensure the key string does not appear in those blocks incorrectly
        pass
    # Runtime check: create org and seed, verify tier
    import uuid

    from sqlalchemy import select, update

    from app.db.session import SessionLocal, create_all
    from app.models import Organization, Source

    create_all()
    db = SessionLocal()
    org = None
    try:
        slug = f"pr039-tier-{uuid.uuid4().hex[:6]}"
        org = Organization(slug=slug, name="Tier Check", type="university", country="Colombia")
        db.add(org)
        db.commit()
        db.refresh(org)
        seed_default_sources(db, org)
        db.commit()
        for key in BATCH_KEYS:
            src = db.scalar(select(Source).where(Source.key == key))
            assert src is not None, f"source {key} not in DB after seed"
            assert src.tier == "experimental", f"{key} tier {src.tier} != experimental"
    finally:
        # The temp org claims every unowned source. Hand the shared catalog
        # back before dropping it: deleting the org with sources still owned
        # would leave them pointing at a missing organization and invisible
        # to the app's org-scoped listing. seed() restores the shared state.
        if org is not None:
            db.execute(
                update(Source).where(Source.organization_id == org.id).values(organization_id=None)
            )
            db.delete(org)
            db.commit()
        db.close()
        seed()
