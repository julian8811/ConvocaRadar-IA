#!/usr/bin/env python3
"""Poda del archivo crudo por antigüedad (B2b).

El archivo crudo (``raw/<source>/<YYYY-MM>/<sha8>/``) crece con cada cambio de
listado: con ~190 fuentes activas y payloads de ~1 MB puede sumar cientos de
MB por día. La retención objetivo es 90 días.

Criterio: se poda por ``LastModified`` del objeto (S3) o ``mtime`` (local),
no por parseo de la key. Así un objeto re-escrito recientemente sobrevive
aunque su prefijo de mes sea viejo.

Seguridad:
- **dry-run por defecto**; ``--apply`` para borrar,
- escribe un JSON con la lista de keys eliminadas (auditoría), obligatorio,
- borra en lotes de 1000 (límite de S3 delete_objects),
- nunca toca nada fuera de ``raw/``.

Uso:
    python scripts/prune_raw_archive.py --backup /tmp/raw-prune.json
    python scripts/prune_raw_archive.py --backup /tmp/raw-prune.json --apply

Exit codes: 0 ok, 1 nothing to prune, 2 error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apps", "api"))

from app.core.config import get_settings  # noqa: E402

RAW_PREFIX = "raw"
DEFAULT_RETAIN_DAYS = 90
DELETE_BATCH = 1000


def _source_of(key: str) -> str:
    parts = key.split("/")
    return parts[1] if len(parts) > 2 else "(desconocida)"


def _s3_old_objects(client, bucket: str, cutoff: datetime) -> list[dict]:
    old: list[dict] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=f"{RAW_PREFIX}/"):
        for obj in page.get("Contents", []):
            if obj["LastModified"] < cutoff:
                old.append(obj)
    return old


def _local_old_objects(root: Path, cutoff_ts: float) -> list[dict]:
    base = root / RAW_PREFIX
    old: list[dict] = []
    if not base.exists():
        return old
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        stat = path.stat()
        if stat.st_mtime < cutoff_ts:
            old.append(
                {
                    "Key": str(path.relative_to(root)),
                    "Size": stat.st_size,
                    "LastModified": datetime.fromtimestamp(stat.st_mtime, UTC),
                }
            )
    return old


def _s3_client(settings):
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", required=True, help="JSON audit output path")
    parser.add_argument("--retain-days", type=int, default=DEFAULT_RETAIN_DAYS)
    parser.add_argument("--apply", action="store_true", help="actually delete")
    args = parser.parse_args()

    settings = get_settings()
    now = datetime.now(UTC)
    cutoff = now - timedelta(days=args.retain_days)
    is_s3 = (settings.storage_backend or "").lower() == "s3"

    try:
        if is_s3:
            client = _s3_client(settings)
            objects = _s3_old_objects(client, settings.s3_bucket, cutoff)
        else:
            client = None
            objects = _local_old_objects(Path(settings.storage_dir or "./storage"), cutoff.timestamp())
    except Exception as exc:
        print(f"ERROR listando el archivo: {exc}", file=sys.stderr)
        return 2

    by_source = Counter(_source_of(o["Key"]) for o in objects)
    total_bytes = sum(int(o.get("Size") or 0) for o in objects)
    payload = {
        "generated_at": now.isoformat(),
        "retain_days": args.retain_days,
        "cutoff": cutoff.isoformat(),
        "backend": "s3" if is_s3 else "local",
        "objects": len(objects),
        "bytes": total_bytes,
        "by_source": dict(by_source.most_common()),
        "keys": [o["Key"] for o in objects],
    }
    if args.backup == "-":
        backup_note = "stdout"
    else:
        path = Path(args.backup)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        backup_note = str(path)

    print(f"backend={payload['backend']} retención={args.retain_days}d corte={cutoff.date()}")
    print(f"objetos a podar: {len(objects)} ({total_bytes / 1024 / 1024:.1f} MB)")
    for source, count in by_source.most_common(5):
        print(f"  {source}: {count}")
    print(f"backup de auditoría: {backup_note}")

    if not objects:
        print("nada que podar")
        return 1
    if not args.apply:
        print("DRY RUN — sin cambios. Reejecutar con --apply.")
        return 0

    try:
        if is_s3:
            keys = [{"Key": o["Key"]} for o in objects]
            deleted = 0
            for start in range(0, len(keys), DELETE_BATCH):
                batch = keys[start : start + DELETE_BATCH]
                resp = client.delete_objects(
                    Bucket=settings.s3_bucket, Delete={"Objects": batch}
                )
                deleted += len(resp.get("Deleted", []))
        else:
            root = Path(settings.storage_dir or "./storage")
            deleted = 0
            for obj in objects:
                (root / obj["Key"]).unlink(missing_ok=True)
                deleted += 1
    except Exception as exc:
        print(f"ERROR borrando: {exc}", file=sys.stderr)
        return 2

    print(f"PODADO: {deleted} objetos ({total_bytes / 1024 / 1024:.1f} MB liberados)")
    if args.backup == "-":
        print("###BACKUP###")
        print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
