"""Archivo crudo inmutable de capturas (B2).

Guarda cada captura **nueva** como tripleta bajo
``raw/<source_key>/<YYYY-MM>/<sha8>/``:

- ``raw.html`` (o ``raw.json``) con el payload íntegro,
- ``texto.txt`` con el texto plano derivado,
- ``meta.json`` con url, fecha, sha256, content-type, bytes y hash de listado.

Por qué: sin captura archivada un bug de parser es pérdida permanente. Hoy hay
496 filas sin fecha esperando extracción de detalle: con el archivo se pueden
reprocesar sin volver a golpear las fuentes. También es la base para detectar
enmiendas (T7) comparando capturas.

Reglas:
- **best-effort**: nunca rompe la corrida (el llamador envuelve en try/except),
- dedupe natural por sha256 dentro del mes: el mismo contenido reusa la key,
- techo ``RAW_MAX_BYTES`` para no inflar el bucket con páginas gigantes
  (visto en prod: ascun ~23,9 MB por página),
- retención objetivo 90 días (la poda es B2b).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime

from app.core.storage import put_bytes

RAW_PREFIX = "raw"
RAW_MAX_BYTES = 8 * 1024 * 1024
RAW_EXTRACTOR_VERSION = "raw-archive-v1"
#: Tope del texto derivado: el archivo íntegro ya está en raw.*; el txt es
#: para búsqueda y diff, no para reconstruir.
_TEXT_LIMIT = 200_000

_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _to_text(data: bytes, *, is_json: bool) -> str:
    raw_text = data.decode("utf-8", errors="replace")
    if is_json:
        return raw_text[:_TEXT_LIMIT]
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw_text)
    cleaned = _TAG_RE.sub(" ", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned[:_TEXT_LIMIT]


def archive_raw(
    *,
    source_key: str,
    url: str | None,
    content: str | bytes,
    content_type: str = "",
    listing_hash: str | None = None,
) -> str | None:
    """Archiva la captura y devuelve la key base, o ``None`` si se omite."""
    if not source_key or not content:
        return None
    data = content.encode("utf-8") if isinstance(content, str) else content
    if not data or len(data) > RAW_MAX_BYTES:
        return None

    digest = hashlib.sha256(data).hexdigest()
    is_json = "json" in (content_type or "").lower()
    extension = "json" if is_json else "html"
    now = datetime.now(UTC)
    base = f"{RAW_PREFIX}/{source_key}/{now.strftime('%Y-%m')}/{digest[:8]}"

    put_bytes(
        f"{base}/raw.{extension}",
        data,
        content_type or ("application/json" if is_json else "text/html"),
    )
    put_bytes(
        f"{base}/texto.txt",
        _to_text(data, is_json=is_json).encode("utf-8"),
        "text/plain; charset=utf-8",
    )
    meta = {
        "url": url,
        "fetched_at": now.replace(tzinfo=UTC).isoformat(),
        "sha256": digest,
        "bytes": len(data),
        "content_type": content_type or None,
        "listing_hash": listing_hash,
        "extractor_version": RAW_EXTRACTOR_VERSION,
    }
    put_bytes(
        f"{base}/meta.json",
        json.dumps(meta, ensure_ascii=False).encode("utf-8"),
        "application/json",
    )
    return base
