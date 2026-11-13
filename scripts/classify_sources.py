#!/usr/bin/env python3
"""Clasificación auditable de fuentes (C3).

Convierte el criterio manual de reactivación/parqueo (que aplicamos a mano el
2026-11-13) en un reporte repetible. **Solo propone**: no muta la base.

Clases:
- ``sin_evidencia``    — menos de 20 corridas en 30 días: no se decide.
- ``retirar_candidata``— 0 altas históricas, >=20 corridas y 0 candidatos
  parseados (``last_item_count == 0``): el portal está vacío o bloqueado.
- ``reparar``          — 0 altas históricas pero **sí** parsea candidatos:
  el problema es el parser/extractor, no la fuente.
- ``mantener``         — al menos un alta histórica.
- ``pausada_revisar``  — pausada sin encajar en lo anterior.

Uso:
    python scripts/classify_sources.py
    python scripts/classify_sources.py --json

Corre en el contenedor (necesita las dependencias de la app).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apps", "api"))

from sqlalchemy import func, select  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.models import Source, SourceRun  # noqa: E402

WINDOW_DAYS = 30
MIN_RUNS_FOR_DECISION = 20


def classify(
    *,
    runs: int,
    created_total: int,
    created_window: int,
    last_item_count: int,
    auto_paused: bool,
) -> str:
    if runs < MIN_RUNS_FOR_DECISION:
        return "sin_evidencia"
    if created_total == 0:
        if (last_item_count or 0) == 0:
            return "retirar_candidata"
        return "reparar"
    if auto_paused and created_window == 0:
        return "pausada_revisar"
    return "mantener"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="salida JSON")
    args = parser.parse_args()

    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=WINDOW_DAYS)
    db = SessionLocal()
    try:
        window = {
            row.source_id: row
            for row in db.execute(
                select(
                    SourceRun.source_id,
                    func.count().label("runs"),
                    func.coalesce(func.sum(SourceRun.items_created), 0).label("created"),
                    func.coalesce(func.sum(SourceRun.items_found), 0).label("found"),
                    func.count().filter(SourceRun.status.in_(("failed", "degraded"))).label("bad"),
                )
                .where(SourceRun.started_at > cutoff)
                .group_by(SourceRun.source_id)
            ).all()
        }
        lifetime = {
            row.source_id: int(row.created or 0)
            for row in db.execute(
                select(
                    SourceRun.source_id,
                    func.coalesce(func.sum(SourceRun.items_created), 0).label("created"),
                ).group_by(SourceRun.source_id)
            ).all()
        }
        sources = db.scalars(select(Source).where(Source.enabled)).all()

        rows = []
        for source in sources:
            agg = window.get(source.id)
            runs = int(getattr(agg, "runs", 0) or 0) if agg else 0
            created_window = int(getattr(agg, "created", 0) or 0) if agg else 0
            found_window = int(getattr(agg, "found", 0) or 0) if agg else 0
            created_total = lifetime.get(source.id, 0)
            klass = classify(
                runs=runs,
                created_total=created_total,
                created_window=created_window,
                last_item_count=int(source.last_item_count or 0),
                auto_paused=bool(source.auto_paused),
            )
            rows.append(
                {
                    "key": source.key,
                    "class": klass,
                    "runs_30d": runs,
                    "created_30d": created_window,
                    "created_total": created_total,
                    "found_30d": found_window,
                    "auto_paused": bool(source.auto_paused),
                }
            )

        order = {
            "retirar_candidata": 0,
            "reparar": 1,
            "pausada_revisar": 2,
            "sin_evidencia": 3,
            "mantener": 4,
        }
        rows.sort(key=lambda r: (order.get(r["class"], 9), -r["found_30d"]))

        if args.json:
            print(json.dumps({"generated_at": datetime.now(UTC).isoformat(), "sources": rows}, ensure_ascii=False, indent=2))
            return 0

        counts: dict[str, int] = {}
        for r in rows:
            counts[r["class"]] = counts.get(r["class"], 0) + 1
        print(f"# Clasificación de fuentes · {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}")
        print(f"ventana {WINDOW_DAYS}d · mínimo {MIN_RUNS_FOR_DECISION} corridas para decidir\n")
        print("## Resumen\n")
        print("| Clase | Fuentes |")
        print("|---|---|")
        for klass in order:
            print(f"| {klass} | {counts.get(klass, 0)} |")
        print("\n## Detalle (las que requieren acción primero)\n")
        print("| Fuente | Clase | Corridas | Altas 30d | Altas total | Ítems 30d | Pausada |")
        print("|---|---|---|---|---|---|---|")
        for r in rows:
            if r["class"] == "mantener":
                continue
            print(
                f"| {r['key']} | {r['class']} | {r['runs_30d']} | {r['created_30d']} | "
                f"{r['created_total']} | {r['found_30d']} | {'sí' if r['auto_paused'] else 'no'} |"
            )
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
