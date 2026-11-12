#!/usr/bin/env python3
"""Remove sources that do not publish calls, with a full JSON backup.

Policy (2026-11-12): ``sources`` may only hold platforms or pages that publish
convocatorias. Institutional sites, news portals and social-media feeds are
out even when their connector works, because what they publish is not a call
for proposals.

Deleting a source requires clearing its children first: ``source_runs`` and
``opportunities`` are ``NO ACTION`` foreign keys, and every opportunity has
five more children (documents, scores, alerts, embeddings, axis matches).

Safety: every row that will be deleted is written to a JSON backup before the
transaction touches anything. ``--dry-run`` (default) prints the plan only.

Usage:
    python scripts/purge_sources.py --keys a,b,c --backup /backups/purge.json
    python scripts/purge_sources.py --keys a,b,c --backup /backups/purge.json --apply

Exit codes: 0 ok, 1 nothing to do / invalid input, 2 DB error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apps", "api"))

from sqlalchemy import delete, select, update  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    Alert,
    Task,
    Opportunity,
    OpportunityAxisMatch,
    OpportunityDocument,
    OpportunityEmbedding,
    OpportunityScore,
    Source,
    SourceRun,
)

CHILD_MODELS = (
    ("opportunity_documents", OpportunityDocument),
    ("opportunity_scores", OpportunityScore),
    ("alerts", Alert),
    ("opportunity_embeddings", OpportunityEmbedding),
    ("opportunity_axis_matches", OpportunityAxisMatch),
)

_SOURCE_FIELDS = (
    "id",
    "key",
    "name",
    "base_url",
    "country",
    "region",
    "source_type",
    "category",
    "enabled",
    "tier",
    "last_run_at",
    "last_success_at",
    "last_error",
    "last_item_count",
    "consecutive_empty_runs",
    "auto_paused",
    "created_at",
    "updated_at",
)


def _as_dict(row: object, fields: tuple[str, ...]) -> dict[str, object]:
    out: dict[str, object] = {}
    for field in fields:
        value = getattr(row, field, None)
        out[field] = value.isoformat() if hasattr(value, "isoformat") else value
    return out


def _opportunity_fields() -> tuple[str, ...]:
    return tuple(column.name for column in Opportunity.__table__.columns)


def plan(db, keys: list[str]) -> tuple[list[Source], dict[str, int]]:
    """Return the sources to delete and the child-row counts per table."""
    sources = list(db.scalars(select(Source).where(Source.key.in_(keys))))
    found = {source.key for source in sources}
    missing = [key for key in keys if key not in found]
    if missing:
        raise SystemExit(f"unknown source keys: {', '.join(missing)}")

    ids = [source.id for source in sources]
    opp_ids = list(db.scalars(select(Opportunity.id).where(Opportunity.source_id.in_(ids))))
    run_ids = list(db.scalars(select(SourceRun.id).where(SourceRun.source_id.in_(ids))))
    task_ids = list(
        db.scalars(select(Task.id).where(Task.source_run_id.in_(run_ids)))
    )
    counts = {
        "sources": len(sources),
        "opportunities": len(opp_ids),
        "source_runs": len(run_ids),
        "tasks_unlinked": len(task_ids),
    }
    return sources, counts


def backup(db, sources: list[Source], path: Path) -> dict[str, object]:
    ids = [source.id for source in sources]
    run_ids = list(db.scalars(select(SourceRun.id).where(SourceRun.source_id.in_(ids))))
    opportunities = list(db.scalars(select(Opportunity).where(Opportunity.source_id.in_(ids))))
    opp_ids = [opportunity.id for opportunity in opportunities]

    payload: dict[str, object] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "reason": "sources that do not publish convocatorias (policy 2026-11-12)",
        "sources": [_as_dict(source, _SOURCE_FIELDS) for source in sources],
        "opportunities": [_as_dict(item, _opportunity_fields()) for item in opportunities],
        "source_runs": [
            {
                "id": str(run.id),
                "source_id": run.source_id,
                "status": run.status,
                "started_at": run.started_at.isoformat() if run.started_at else None,
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                "items_found": getattr(run, "items_found", None),
            }
            for run in db.scalars(select(SourceRun).where(SourceRun.source_id.in_(ids)))
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    payload["tasks_unlinked"] = [
        {"id": str(task.id), "source_run_id": str(task.source_run_id)}
        for task in db.scalars(select(Task).where(Task.source_run_id.in_(run_ids)))
    ]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "path": str(path),
        "sources": len(payload["sources"]),
        "opportunities": len(payload["opportunities"]),
        "source_runs": len(payload["source_runs"]),
        "tasks_unlinked": len(payload["tasks_unlinked"]),
        "opportunity_ids": opp_ids,
        "run_ids": run_ids,
    }


def apply(
    db, sources: list[Source], opp_ids: list[str], run_ids: list[str]
) -> dict[str, int]:
    deleted: dict[str, int] = {}
    for label, model in CHILD_MODELS:
        result = db.execute(delete(model).where(model.opportunity_id.in_(opp_ids)))
        deleted[label] = int(result.rowcount or 0)
    result = db.execute(delete(Opportunity).where(Opportunity.id.in_(opp_ids)))
    deleted["opportunities"] = int(result.rowcount or 0)
    source_ids = [source.id for source in sources]
    # tasks.source_run_id is nullable: keep the operator history, drop the link.
    result = db.execute(
        update(Task).where(Task.source_run_id.in_(run_ids)).values(source_run_id=None)
    )
    deleted["tasks_unlinked"] = int(result.rowcount or 0)
    result = db.execute(delete(SourceRun).where(SourceRun.source_id.in_(source_ids)))
    deleted["source_runs"] = int(result.rowcount or 0)
    result = db.execute(delete(Source).where(Source.id.in_(source_ids)))
    deleted["sources"] = int(result.rowcount or 0)
    db.commit()
    return deleted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keys", required=True, help="comma-separated source keys")
    parser.add_argument("--backup", required=True, help="JSON backup output path")
    parser.add_argument("--apply", action="store_true", help="actually delete (default: dry run)")
    args = parser.parse_args()

    keys = [key.strip() for key in args.keys.split(",") if key.strip()]
    if not keys:
        print("no keys given")
        return 1

    db = SessionLocal()
    try:
        sources, counts = plan(db, keys)
        print(json.dumps({"plan": counts, "keys": [s.key for s in sources]}, indent=2))
        if not sources:
            print("nothing to do")
            return 1

        info = backup(db, sources, Path(args.backup))
        print(
            json.dumps(
                {
                    "backup": {
                        k: v
                        for k, v in info.items()
                        if k not in ("opportunity_ids", "run_ids")
                    },
                },
                indent=2,
            )
        )

        if not args.apply:
            print("DRY RUN — nothing deleted. Re-run with --apply.")
            return 0

        deleted = apply(
            db, sources, list(info["opportunity_ids"]), list(info["run_ids"])
        )
        print(json.dumps({"deleted": deleted}, indent=2))
        return 0
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - operator script reports and fails
        db.rollback()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
