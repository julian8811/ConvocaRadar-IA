#!/usr/bin/env python3
"""Consolida fuentes duplicadas de forma exacta (C3 follow-up).

Criterio duro: **misma ``base_url``** entre fuentes habilitadas. Compartir host
NO alcanza — medido 2026-11-13: de 19 familias con 2+ fuentes en el mismo
host, solo un par solapaba URLs (5%), porque son programas distintos del mismo
portal. Consolidar por host destruiría cobertura real.

Qué hace por grupo:
1. elige superviviente = la fuente con más oportunidades (desempate alfabético),
2. reasigna las oportunidades de las demás al superviviente,
3. deshabilita las demás (``enabled = False``), sin borrar nada.

``--apply`` para ejecutar; por defecto dry-run.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apps", "api"))

from sqlalchemy import func, select  # noqa: E402

from app.db.session import SessionLocal  # noqa: E402
from app.models import Opportunity, Source  # noqa: E402


def find_groups(db) -> list[tuple[str, list[Source]]]:
    """Agrupa por base_url + connector_config.

    Compartir solo la URL no basta: dos conectores pueden apuntar al mismo
    portal con filtros distintos (connector_config distinto) y extraer cosas
    distintas. El duplicado exacto exige ambos iguales.
    """
    grouped: dict[str, list[Source]] = defaultdict(list)
    for source in db.scalars(select(Source).where(Source.enabled)).all():
        url = (source.base_url or "").strip()
        if not url:
            continue
        import json

        config = json.dumps(source.connector_config or {}, sort_keys=True, default=str)
        grouped[f"{url}|{config}"].append(source)
    return [(key.split("|", 1)[0], group) for key, group in grouped.items() if len(group) > 1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="actually consolidate")
    parser.add_argument(
        "--only",
        help="consolida solo el grupo cuyo perdedor coincide con esta clave (protección)",
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        groups = find_groups(db)
        if not groups:
            print("no hay duplicados exactos de base_url")
            return 1

        total = 0
        for url, group in groups:
            counts = {
                s.id: int(
                    db.scalar(
                        select(func.count())
                        .select_from(Opportunity)
                        .where(Opportunity.source_id == s.id)
                    )
                    or 0
                )
                for s in group
            }
            survivor = sorted(group, key=lambda s: (-counts[s.id], s.key))[0]
            losers = [s for s in group if s.id != survivor.id]
            print(f"\n== {url}")
            print(f"   superviviente: {survivor.key} ({counts[survivor.id]} oportunidades)")
            for loser in losers:
                print(
                    f"   consolida: {loser.key} ({counts[loser.id]} oportunidades, "
                    f"{int(loser.last_item_count or 0)} ítems parseados) -> {survivor.key}"
                )
            if args.only:
                losers = [s for s in losers if s.key == args.only]
                if not losers:
                    continue
            total += len(losers)

            if args.apply:
                for loser in losers:
                    if counts[loser.id]:
                        db.execute(
                            Opportunity.__table__.update()
                            .where(Opportunity.source_id == loser.id)
                            .values(source_id=survivor.id)
                        )
                    loser.enabled = False
                db.flush()

        if not args.apply:
            print(f"\nDRY RUN — {total} fuentes se consolidarían. Reejecutar con --apply.")
            return 0

        db.commit()
        print(f"\nAPLICADO: {total} fuentes consolidadas")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
