"""The disabled-source contract lives in one place and cannot drift.

`DISABLED_SOURCE_KEYS` in `app/db/seed.py` is what the catalog tests compare
against. This test keeps the constant and the per-definition `enabled` flags in
sync, so retiring or reactivating a source touches both sides or fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.db.seed import DISABLED_SOURCE_KEYS


def _seed_definitions() -> list[dict]:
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


def test_disabled_source_keys_match_flags() -> None:
    actual = {d["key"] for d in _seed_definitions() if d.get("enabled", True) is False}
    assert actual == set(DISABLED_SOURCE_KEYS)
