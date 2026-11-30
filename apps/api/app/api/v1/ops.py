"""Operational endpoints.

Celery/Redis have been removed — all work runs inline within the API
process. The ``/ops/worker-health`` endpoint that probed the Celery
worker has been removed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.admin import require_admin
from app.core.config import get_settings
from app.db.session import get_db
from app.models import FacultyProfile, User
from app.services import audit
from app.services.matching import (
    BACKFILL_DEFAULT_LIMIT,
    parse_faculty_backfill_cursor,
    rederive_faculty_batch,
)

router = APIRouter(prefix="/ops", tags=["ops"])


@router.get("/health")
def health_check(db: Session = Depends(get_db)):
    from app.core.metrics import get_metrics

    metrics = get_metrics()
    return {"status": "ok", "faculty_match": metrics}


@router.post("/faculty-matches/rederive")
def rederive_faculty_matches(
    limit: int = Query(
        default=BACKFILL_DEFAULT_LIMIT,
        ge=1,
        le=100,
        description="Convocatorias clasificadas en esta llamada (una llamada al LLM por convocatoria).",
    ),
    cursor: str | None = Query(
        default=None,
        description="``cursor`` devuelto por la llamada anterior; sin él el lote empieza por la cabeza.",
    ),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Re-deriva en background la clasificación por facultad del backlog (T5/S2).

    El lote clasifica ``limit`` convocatorias sin ningún match ``confirmed`` y
    devuelve ``processed``/``matched``/``skipped``/``llm_unavailable`` junto al
    ``cursor`` con el que se reanuda. Corre inline en el proceso de la API
    (``app/core/task_queue.py``), igual que el resto del trabajo de background:
    no hay worker ni broker que registrar.

    Los matches se refrescan en sitio (``suggested``), nunca se duplican: la
    segunda pasada sobre la misma convocatoria actualiza la fila que ya existe.
    Si el LLM deja de contestar —proveedor caído, cooldown por 429 o respuestas
    que no validan— el lote se detiene en vez de escribir matches de puro
    coseno (que es el ruido que este backfill viene a quitar) y lo reporta con
    ``llm_unavailable: true``, ``deferred`` (filas que quedaron para la próxima)
    y el ``cursor`` intacto.
    """
    settings = get_settings()
    if not settings.faculty_match_enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="faculty match disabled (FACULTY_MATCH_ENABLED=false)",
        )
    if not getattr(settings, "llm_classification_enabled", False):
        # Sin LLM el matcher sólo puede caer al gate por coseno, que es
        # exactamente lo que este lote debe evitar: fallar explícito.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="llm classification disabled (LLM_CLASSIFICATION_ENABLED=false)",
        )
    org_id = user.organization_id
    if not org_id:
        raise HTTPException(status_code=400, detail="User has no organization")
    if not db.scalar(select(func.count()).select_from(FacultyProfile)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="no faculty profiles to classify against",
        )
    try:
        after = parse_faculty_backfill_cursor(cursor)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # El endpoint es sincrónico (Session sincrónica, mismo patrón que
    # ``admin.backfill_close_dates_ai_admin``): FastAPI lo corre en su threadpool,
    # donde no hay un loop activo, así que ``asyncio.run`` es seguro.
    result = asyncio.run(rederive_faculty_batch(db, org_id, limit=limit, after=after))
    audit(db, "rederive_faculty_matches", "opportunity", user, org_id)
    db.commit()
    return result
