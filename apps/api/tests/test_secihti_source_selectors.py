"""SECIHTI México must only emit real calls, never category/status pages.

The listing at ``/convocatoria_categoria/...`` uses ``/convocatoria/`` for a
single call, ``/convocatoria_categoria/`` for a category index and
``/estatus-convocatoria/`` for a status filter. The catalog config matched
``a[href*='convocatoria']``, which also matches both aggregator shapes, so 44 of
50 candidates per scrape were navigation pages — and the date extractor read a
date off an index page as if it belonged to that row.

This test pins the shipped ``connector_config`` in ``seed.py`` against a fixture
of that listing so the selector semantics cannot silently regress.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.connectors.base import RawSourceResult
from app.connectors.configurable_html import ConfigurableHtmlConnector


def _seed_definitions() -> list[dict]:
    """Read the shipped catalog straight out of ``seed.py`` (no DB needed)."""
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
                    return ast.literal_eval(stmt.value)
    raise AssertionError("source_definitions not found")


def _config(source_key: str = "secihti-mexico-ciencias") -> dict:
    for definition in _seed_definitions():
        if definition["key"] == source_key:
            config = definition.get("connector_config")
            assert config, f"{source_key} must ship a connector_config"
            return config
    raise AssertionError(f"{source_key} missing from the catalog")


def listing_html(category: str = "ciencias-y-humanidades") -> str:
    """Build the SECIHTI listing shape for one category slug.

    Mirrors the real page: a navigation block of category/status indexes, a
    ``CollectionPage`` JSON-LD block describing the page itself, and two real
    calls under ``/convocatoria/<category>/...``.
    """
    base = f"https://secihti.mx/convocatoria_categoria/{category}/"
    return f"""<html><head>
<script type="application/ld+json">
{{"@context": "https://schema.org", "@type": "CollectionPage",
 "name": "Ciencias y Humanidades archivos - SECIHTI",
 "url": "{base}"}}
</script>
</head><body>
<nav>
  <a href="{base}">Ciencias y Humanidades</a>
  <a href="https://secihti.mx/convocatoria_categoria/becas-al-extranjero/">Becas al extranjero</a>
  <a href="https://secihti.mx/estatus-convocatoria/finalizada/">Finalizada</a>
</nav>
<article>
  <h2><a href="https://secihti.mx/convocatoria/{category}/ecos-nord/convocatoria-ecos-nord-2026/">Convocatoria Ecos Nord 2026</a></h2>
  <p>Cierre: 01/06/2027</p>
</article>
<article>
  <h2><a href="https://secihti.mx/convocatoria/{category}/ciencia-basica-y-de-frontera/convocatoria-ciencia-basica-y-de-frontera-2027/">Convocatoria Ciencia Básica y de Frontera 2027</a></h2>
  <p>Cierre: 20/03/2027</p>
</article>
</body></html>"""


def _path(url: str) -> str:
    return url.split("://", 1)[-1].split("/", 1)[-1].join("/")


def _kind(url: str) -> str:
    marker = url.split("://", 1)[-1]
    marker = marker[marker.find("/") :] if "/" in marker else ""
    if marker.startswith("/convocatoria/"):
        return "ficha"
    if "convocatoria_categoria" in marker:
        return "categoria"
    if "estatus-convocatoria" in marker:
        return "estado"
    return "otra"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_key", "category"),
    [
        ("secihti-mexico-ciencias", "ciencias-y-humanidades"),
        ("secihti-mexico-becas-extranjero", "becas-al-extranjero"),
    ],
)
async def test_secihti_yields_only_real_calls(source_key: str, category: str) -> None:
    connector = ConfigurableHtmlConnector(
        source_key,
        f"https://secihti.mx/convocatoria_categoria/{category}/",
        _config(source_key),
        entity_name="SECIHTI",
        default_country="Mexico",
        default_categories=["convocatorias"],
    )
    base = f"https://secihti.mx/convocatoria_categoria/{category}/"
    raw = RawSourceResult(source_key=source_key, url=base, content=listing_html(category))

    candidates = await connector.parse(raw)

    assert candidates, "the fixture has two real calls, the connector found none"
    kinds = {c.official_url: _kind(c.official_url) for c in candidates}
    offenders = {url: kind for url, kind in kinds.items() if kind != "ficha"}
    assert not offenders, f"non-call pages emitted as opportunities: {offenders}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_key", "category"),
    [
        ("secihti-mexico-ciencias", "ciencias-y-humanidades"),
        ("secihti-mexico-becas-extranjero", "becas-al-extranjero"),
    ],
)
async def test_secihti_keeps_call_dates(source_key: str, category: str) -> None:
    """Rejecting aggregator pages must not throw away the real calls' dates."""
    base = f"https://secihti.mx/convocatoria_categoria/{category}/"
    connector = ConfigurableHtmlConnector(
        source_key,
        base,
        _config(source_key),
        entity_name="SECIHTI",
        default_country="Mexico",
        default_categories=["convocatorias"],
    )
    raw = RawSourceResult(source_key=source_key, url=base, content=listing_html(category))

    candidates = await connector.parse(raw)

    dated = [c for c in candidates if c.close_date is not None]
    assert len(dated) == len(candidates), (
        f"every real call in the fixture carries a deadline; "
        f"{len(candidates) - len(dated)} lost theirs"
    )
