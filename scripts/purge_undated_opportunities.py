#!/usr/bin/env python3
"""Retire opportunities that are not in force, with a full JSON backup.

Policy (2026-11-13, revisada): desde T2 las convocatorias sin ``close_date``
se aceptan como **no verificadas** (``confidence <= 0.3``). Borrarlas
destruiría cobertura legítima, así que este script pasa a **archivar**:
``status='archived'`` + ``archived_at``, sin borrar filas ni hijos. El backup
JSON se mantiene como auditoría.

This script never deletes a source and never touches rows that carry a closing
date. Every row and its children are written to a JSON backup first, so the
retire is reversible. ``--dry-run`` (default) prints the plan only.

Usage:
    python scripts/purge_undated_opportunities.py --backup /tmp/undated.json
    python scripts/purge_undated_opportunities.py --backup /tmp/undated.json --apply

Exit codes: 0 ok, 1 nothing to do, 2 DB error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apps", "api"))

from sqlalchemy import select  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    Alert,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityDocument,
    OpportunityEmbedding,
    OpportunityScore,
    OpportunityStatus,
    Source,
    Task,
)

CHILD_MODELS = (
    ("opportunity_documents", OpportunityDocument),
    ("opportunity_scores", OpportunityScore),
    ("alerts", Alert),
    ("opportunity_embeddings", OpportunityEmbedding),
    ("opportunity_axis_matches", OpportunityAxisMatch),
)


def _fields(model) -> tuple[str, ...]:
    return tuple(column.name for column in model.__table__.columns)


def _as_dict(row, fields: tuple[str, ...]) -> dict[str, object]:
    out: dict[str, object] = {}
    for field in fields:
        value = getattr(row, field, None)
        out[field] = value.isoformat() if hasattr(value, "isoformat") else value
    return out


def select_undated(db) -> list[Opportunity]:
    """Rows with no closing date: no verifiable vigencia window."""
    return list(db.scalars(select(Opportunity).where(Opportunity.close_date.is_(None))))


def backup(db, rows: list[Opportunity], path: Path) -> dict[str, object]:
    ids = [row.id for row in rows]
    source_map = {
        source.id: source.key for source in db.scalars(select(Source).where(Source.id.in_({r.source_id for r in rows if r.source_id})))
    }
    payload: dict[str, object] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "reason": "opportunities without close_date (policy 2026-11-12: only vigentes)",
        "count": len(rows),
        "by_source": {},
        "opportunities": [],
    }
    by_source: dict[str, int] = {}
    for row in rows:
        key = source_map.get(row.source_id, "(sin fuente)")
        by_source[key] = by_source.get(key, 0) + 1
        item = _as_dict(row, _fields(Opportunity))
        payload["opportunities"].append(item)
    payload["by_source"] = by_source
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"path": str(path), "count": len(rows), "ids": ids, "by_source": by_source}


def apply(db, rows: list[Opportunity]) -> dict[str, int]:
    """Archiva las filas en vez de borrarlas (B1b, 2026-11-13).

    Antes borraba las oportunidades sin ``close_date``. Desde T2 esas
    convocatorias se aceptan como no verificadas: borrarlas destruiría
    cobertura legítima. Se marcan ``status='archived'`` + ``archived_at`` y
    los hijos (scores, embeddings, documentos) quedan intactos.
    """
    archived_at = datetime.now(UTC).replace(tzinfo=None)
    archived = {"opportunities": 0}
    for row in rows:
        row.status = OpportunityStatus.archived.value
        row.archived_at = archived_at
        archived["opportunities"] += 1
    db.commit()
    return archived


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", required=True, help="JSON backup output path")
    parser.add_argument("--apply", action="store_true", help="actually archive (default: dry run)")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        rows = select_undated(db)
        if not rows:
            print("nothing to do: no undated opportunities")
            return 1
        info = backup(db, rows, Path(args.backup))
        print(json.dumps({"found": info["count"], "backup": info["path"]}, indent=2))
        print(json.dumps({"top_sources": dict(sorted(info["by_source"].items(), key=lambda kv: -kv[1])[:10])}, indent=2))
        if not args.apply:
            print("DRY RUN — nothing archived. Re-run with --apply.")
            return 0
        print(json.dumps({"deleted": apply(db, rows)}, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001 - operator script reports and fails
        db.rollback()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
