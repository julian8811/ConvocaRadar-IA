"""Idartes / CultuRed API connector.

The Idartes "portafolio" pages are a SPA: the HTML carries no data and the
detail route is client-rendered, so the generic HTML connector could never read
a closing date. The data behind it is served as JSON by

    https://fomento.cultured.gov.co/api/convocatorias_publicadas

Each item carries ``nombre``, ``entidad``, ``estado``, ``anio`` and a
``cronograma`` list of events with ``tipo_evento``/``fecha_inicio``. The
closing date is the "Cierre registro de entidades e Inscripción de proyectos"
event; the opening one is "Apertura de la convocatoria".

Only calls with a verifiable window reach the catalog: the vigencia gate rejects
the rest, so a stale ``estado`` label cannot smuggle a closed call in.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, fetch_httpx_text, thin_fill_candidates
from app.connectors.registry import register

IDARTES_API_URL = "https://fomento.cultured.gov.co/api/convocatorias_publicadas"

_CLOSE_EVENT_MARKERS = ("cierre",)
_CLOSE_EVENT_SCOPES = ("inscrip", "registro")
_OPEN_EVENT_MARKERS = ("apertura", "inicio")


def _event_date(event: dict[str, object]) -> datetime | None:
    for key in ("fecha_inicio", "fecha_fin"):
        raw = event.get(key)
        if not raw:
            continue
        try:
            return datetime.fromisoformat(str(raw)[:10]).replace(tzinfo=None)
        except ValueError:
            continue
    return None


def extract_window(cronograma: object) -> tuple[datetime | None, datetime | None]:
    """Return (open_date, close_date) from the CultuRed schedule.

    A schedule lists many events (comments, evaluation, publication...). The
    two that matter are the opening of the call and the closing of the
    registration window.
    """
    if not isinstance(cronograma, list):
        return None, None
    open_date: datetime | None = None
    close_date: datetime | None = None
    for event in cronograma:
        if not isinstance(event, dict):
            continue
        label = clean_text(str(event.get("tipo_evento") or "")).lower()
        if not label:
            continue
        date = _event_date(event)
        if date is None:
            continue
        if any(marker in label for marker in _CLOSE_EVENT_MARKERS) and any(
            scope in label for scope in _CLOSE_EVENT_SCOPES
        ):
            if close_date is None or date > close_date:
                close_date = date
            continue
        if any(marker in label for marker in _OPEN_EVENT_MARKERS) and any(
            scope in label for scope in _CLOSE_EVENT_SCOPES
        ):
            if open_date is None or date < open_date:
                open_date = date
    return open_date, close_date


@register("idartes-pde-portafolio-2026")
class CulturedConvocatoriasConnector:
    source_key = "idartes-pde-portafolio-2026"
    EXTERNAL_ID_PREFIX = "idartes"
    DEFAULT_ENTITY = "Idartes"

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = base_url or IDARTES_API_URL

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url, fallback_content_type="application/json"
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def _items(self, raw: RawSourceResult) -> list[dict[str, object]]:
        try:
            payload = json.loads(raw.content)
        except (ValueError, TypeError):
            return []
        if not isinstance(payload, dict):
            return []
        items = payload.get("respuesta")
        return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        candidates: list[OpportunityCandidate] = []
        for item in self._items(raw):
            title = clean_text(str(item.get("nombre") or ""))
            if not title or len(title) < 8:
                continue
            external_id = item.get("id")
            if external_id is None:
                continue
            open_date, close_date = extract_window(item.get("cronograma"))
            if close_date is None:
                # Sin fecha de cierre no hay convocatoria rastreable.
                continue
            link = str(item.get("link") or "").strip()
            official_url = link if link.startswith("http") else IDARTES_API_URL
            tipo = clean_text(str(item.get("tipo_programa") or ""))
            candidates.append(
                OpportunityCandidate(
                    title=title,
                    entity=clean_text(str(item.get("entidad") or self.DEFAULT_ENTITY))
                    or self.DEFAULT_ENTITY,
                    country="Colombia",
                    region="LatAm",
                    categories=[tipo] if tipo else ["convocatorias", "cultura"],
                    summary=tipo or "",
                    official_url=official_url,
                    open_date=open_date,
                    close_date=close_date,
                    external_id=(
                        f"{self.EXTERNAL_ID_PREFIX}-{external_id}-{item.get('anio') or ''}"
                    ).strip("-"),
                    confidence_score=0.9,
                )
            )
        # Convención del proyecto: completar campos faltantes (monto, sector…)
        # con el contenido del detalle cuando exista.
        return thin_fill_candidates(candidates[:200])

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title:
            return ValidationResult(ok=False, reason="sin titulo")
        if candidate.close_date is None:
            return ValidationResult(ok=False, reason="sin fecha de cierre")
        return ValidationResult(ok=True)


@register("sicon-bogota-estimulos")
class CulturedBogotaConnector(CulturedConvocatoriasConnector):
    """SICON's successor: the same CultuRed API, under the legacy source key.

    SICON (``sicon.scrd.gov.co``) is now a notice pointing at CultuRed, and
    CultuRed's SPA reads ``fomento.cultured.gov.co/api/convocatorias_publicadas``
    — the API this connector already consumes for Idartes. The legacy key is
    kept so history and ``external_id`` dedup stay stable; only the prefix and
    default entity change.
    """

    source_key = "sicon-bogota-estimulos"
    EXTERNAL_ID_PREFIX = "cultured"
    DEFAULT_ENTITY = "Secretaría Distrital de Cultura, Recreación y Deporte"
