"""Retención sin hard delete (B1, 2026-11-13).

El sweeper diario de vencidas borraba filas (y sus dependientes). Eso destruía
el historial: sin él no hay análisis de cobertura, ni estacionalidad, ni
evidencia de extracción para reprocesar.

Contrato:
- ``purge_expired_opportunities`` ARCHIVA: ``status='archived'`` +
  ``archived_at``, sin borrar la fila ni sus hijos.
- el resultado conserva ``deleted=0`` por compatibilidad y suma ``archived``.
- los listados excluyen ``archived`` salvo que se pida explícitamente.
"""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _row(i: int) -> SimpleNamespace:
    return SimpleNamespace(id=f"o-{i}", status="open", archived_at=None)


def test_expiry_archives_instead_of_deleting(monkeypatch):
    from app.services import expiry

    rows = [_row(1), _row(2), _row(3)]
    db = MagicMock()
    db.scalars.return_value = rows

    written: list[tuple] = []
    monkeypatch.setattr(expiry, "storage_put_bytes", lambda key, payload, ct: written.append((key, ct)))
    monkeypatch.setattr(expiry, "storage_delete_object", lambda key: None)

    result = expiry.purge_expired_opportunities(db, today=date(2026, 11, 13), backup_retain=7)

    assert result["expired_found"] == 3
    assert result["archived"] == 3
    assert result["deleted"] == 0
    assert result["aborted_reason"] is None
    assert all(r.status == "archived" for r in rows)
    assert all(isinstance(r.archived_at, datetime) for r in rows)
    assert db.execute.call_count == 0, "no debe ejecutar borrados"
    db.commit.assert_called_once()
    assert written and written[0][1] == "application/json", "el backup de auditoría se mantiene"


def test_expiry_aborts_when_backup_fails(monkeypatch):
    from app.services import expiry

    rows = [_row(1)]
    db = MagicMock()
    db.scalars.return_value = rows

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("storage caído")

    monkeypatch.setattr(expiry, "storage_put_bytes", _boom)

    result = expiry.purge_expired_opportunities(db, today=date(2026, 11, 13))

    assert result["aborted_reason"] is not None
    assert rows[0].status == "open", "sin backup no se archiva nada"
    db.rollback.assert_called_once()


def test_default_listing_excludes_archived():
    from app.services.search import build_opportunity_query

    stmt = build_opportunity_query("org-1")
    sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))

    assert "!= 'archived'" in sql, "el listado por defecto debe excluir archivadas"


def test_explicit_archived_status_is_not_excluded():
    from app.services.search import build_opportunity_query

    stmt = build_opportunity_query("org-1", status="archived")
    sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))

    assert "!= 'archived'" not in sql
