#!/usr/bin/env python3
"""Reactiva fuentes pausadas por política, no por portal muerto.

Contexto (medido 2026-11-13): el gate de vigencia rechazaba ~98% de los
candidatos, dejaba ``opportunities = 0`` y eso incrementaba
``selector_failures``; a las 5 corridas la fuente se auto-pausaba y la
migración 0023 la parkeaba. Resultado: 202/202 fuentes pausadas y el monitor
sin capturar nada (0 corridas, ``due: 0`` en el sweep).

Criterio de reactivación (acotado y medible):
    auto_paused AND coalesce(last_item_count, 0) > 0

Es decir: la fuente **parsea candidatos** y producía cero por política, no
porque el portal esté vacío. Las fuentes con ``last_item_count = 0`` quedan
parkeadas: ésas sí están secas o bloqueadas.

Se resetean ``consecutive_empty_runs`` y ``selector_failures`` y se limpia
``auto_paused``. Cada fila afectada se escribe a un JSON de backup antes de
tocar nada, con los valores previos, para poder revertir.

Uso:
    python scripts/reactivate_policy_suppressed_sources.py --backup /tmp/react.json
    python scripts/reactivate_policy_suppressed_sources.py --backup /tmp/react.json --apply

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
from app.models import Source  # noqa: E402

CRITERION = "auto_paused AND coalesce(last_item_count, 0) > 0"


def select_candidates(db) -> list[Source]:
    return list(
        db.scalars(
            select(Source)
            .where(Source.auto_paused.is_(True))
            .where(Source.last_item_count.is_not(None))
            .where(Source.last_item_count > 0)
            .order_by(Source.key)
        ).all()
    )


def snapshot(row: Source) -> dict[str, object]:
    return {
        "id": row.id,
        "key": row.key,
        "auto_paused": bool(row.auto_paused),
        "consecutive_empty_runs": int(row.consecutive_empty_runs or 0),
        "selector_failures": int(row.selector_failures or 0),
        "last_item_count": int(row.last_item_count or 0),
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", required=True, help="JSON backup output path")
    parser.add_argument("--apply", action="store_true", help="actually mutate (default: dry run)")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        rows = select_candidates(db)
        paused_total = len(
            db.scalars(select(Source).where(Source.auto_paused.is_(True))).all()
        )

        entries = [snapshot(r) for r in rows]
        payload = {
            "generated_at": datetime.now(UTC).isoformat(),
            "criterion": CRITERION,
            "paused_total_before": paused_total,
            "affected": len(entries),
            "sources": entries,
        }
        if args.backup == "-":
            backup_note = "stdout (###BACKUP###)"
        else:
            path = Path(args.backup)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            backup_note = str(path)

        print(f"criterio: {CRITERION}")
        print(f"pausadas antes: {paused_total} | afectadas: {len(entries)} | quedan parkeadas: {paused_total - len(entries)}")
        print(f"backup: {backup_note}")
        for entry in entries[:5]:
            print(
                "  - {key}: empty_runs={consecutive_empty_runs} selector_failures={selector_failures} "
                "last_item_count={last_item_count}".format(**entry)
            )
        if len(entries) > 5:
            print(f"  … y {len(entries) - 5} más")

        if not entries:
            print("nada que hacer")
            return 1

        if not args.apply:
            print("\nDRY RUN — sin cambios. Reejecutar con --apply.")
            return 0

        for row in rows:
            row.auto_paused = False
            row.consecutive_empty_runs = 0
            row.selector_failures = 0
        db.commit()

        remaining = len(db.scalars(select(Source).where(Source.auto_paused.is_(True))).all())
        print(f"\nAPLICADO: {len(rows)} fuentes reactivadas | siguen pausadas: {remaining}")
        if args.backup == "-":
            print("###BACKUP###")
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # pragma: no cover
        db.rollback()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
