"""Archivo crudo de capturas (B2, 2026-11-13).

Sin captura archivada un bug de parser es pérdida permanente: hoy hay 496
filas sin ``close_date`` que esperan extracción de detalle y no se pueden
reprocesar sin volver a golpear las fuentes.

Contrato:
- tripleta por captura: ``raw.<html|json>`` + ``texto.txt`` + ``meta.json``,
- key content-addressed: ``raw/<source>/<YYYY-MM>/<sha8>``,
- techo de tamaño: por encima de ``RAW_MAX_BYTES`` se omite (no se trunca),
- best-effort: devuelve ``None`` en vez de levantar.
"""

from __future__ import annotations

import json

import pytest


def _capture(monkeypatch):
    from app.services import raw_archive

    calls: list[tuple[str, bytes, str]] = []

    def _put(key, content, content_type):  # noqa: ANN001, ANN202
        calls.append((key, content, content_type))
        return None

    monkeypatch.setattr(raw_archive, "put_bytes", _put)
    return raw_archive, calls


def test_archives_triplet_for_html(monkeypatch):
    raw_archive, calls = _capture(monkeypatch)

    base = raw_archive.archive_raw(
        source_key="src-x",
        url="https://example.com/lista",
        content="<html><script>x()</script><body>Hola <b>mundo</b></body></html>",
        content_type="text/html",
        listing_hash="abc123",
    )

    assert base.startswith("raw/src-x/")
    assert base.endswith(base.split("/")[-1])
    keys = [c[0] for c in calls]
    assert keys == [f"{base}/raw.html", f"{base}/texto.txt", f"{base}/meta.json"]

    meta = json.loads([c[1] for c in calls if c[0].endswith("meta.json")][0])
    assert meta["url"] == "https://example.com/lista"
    assert len(meta["sha256"]) == 64
    assert meta["listing_hash"] == "abc123"
    assert meta["extractor_version"] == raw_archive.RAW_EXTRACTOR_VERSION

    text = [c[1].decode() for c in calls if c[0].endswith("texto.txt")][0]
    assert "Hola" in text and "mundo" in text
    assert "<b>" not in text and "x()" not in text, "scripts y tags fuera del texto"


def test_json_content_uses_json_extension(monkeypatch):
    raw_archive, calls = _capture(monkeypatch)

    base = raw_archive.archive_raw(
        source_key="wp",
        url="https://example.com/wp-json",
        content='{"id": 1, "title": "Convocatoria"}',
        content_type="application/json",
    )

    assert any(c[0] == f"{base}/raw.json" for c in calls)
    assert not any(c[0].endswith("raw.html") for c in calls)


def test_same_content_reuses_key(monkeypatch):
    raw_archive, calls = _capture(monkeypatch)

    first = raw_archive.archive_raw(source_key="s", url=None, content="<p>igual</p>")
    second = raw_archive.archive_raw(source_key="s", url=None, content="<p>igual</p>")

    assert first == second, "content-addressed: mismo contenido, misma key"


def test_oversized_payload_is_skipped_not_truncated(monkeypatch):
    raw_archive, calls = _capture(monkeypatch)
    monkeypatch.setattr(raw_archive, "RAW_MAX_BYTES", 10)

    assert raw_archive.archive_raw(source_key="s", url=None, content="x" * 50) is None
    assert calls == []


def test_empty_or_missing_source_is_skipped(monkeypatch):
    raw_archive, calls = _capture(monkeypatch)

    assert raw_archive.archive_raw(source_key="s", url=None, content="") is None
    assert raw_archive.archive_raw(source_key="", url=None, content="<p>x</p>") is None
    assert calls == []
