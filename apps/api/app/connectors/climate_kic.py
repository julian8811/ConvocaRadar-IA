"""Climate-KIC — convocatorias abiertas (``open calls``).

Fuente: ``https://www.climate-kic.org/get-involved/open-calls/``. Es el listado
que la propia home enlaza desde "Get involved" (la home no publica llamadas).

Medición en vivo (2026-11-18)
-----------------------------
* **Transporte**: HTML plano, 25.140 bytes, sin navegador. Una sola petición por
  corrida. La página no expone RSS/JSON de open calls: el feed del sitio es
  ``/custom-rss-feeds/``, que el propio ``robots.txt`` desautoriza.
* **robots.txt**: ``200 text/plain`` (167 bytes): ``User-agent: *`` +
  ``Allow: /`` con ``Disallow`` sólo de ``/dlm_uploads/``, ``/twk-tests/`` y
  ``/custom-rss-feeds/``. ``/get-involved/open-calls/`` está permitido.
* **Selectores medidos**: ``div.bg-white.rounded-20`` = **118** nodos;
  ``a[href*="/open-call/"]`` = **118** nodos; ``div.p-20`` = 118. Las 118
  tarjetas declaran la etiqueta visible ``Deadline`` y 118/118 traen fecha:
  **0 nodos de navegación** dentro del selector (el menú del sitio vive fuera de
  la tarjeta, así que ruido y convocatoria no comparten estructura).
* **Fechas**: formato ``Deadline`` + ``YYYY-MM-DD hh:mm: CET``. Medido en vivo
  (2026-11-18): **118/118** tarjetas con fecha parseable, de las cuales **5**
  tienen cierre futuro; las otras 113 son archivo 2021-2026 y la política de
  vigencia las descarta con motivo (el conector conserva la fecha real, no la
  borra). Sin ``allow_past`` el archivo entraría como fila sin fecha.

Descubrimiento descartado: la home (``/``) no lista convocatorias
(27.359 bytes, sólo ``/get-involved/open-calls/`` y
``/get-involved/investment-opportunities/``); ``/get-involved/investment-opportunities/``
son oportunidades de inversión, no convocatorias, y no se integran.

Fechas autoritativas: sólo la etiqueta ``Deadline`` decide el cierre y la
tarjeta no publica apertura (``17:00: CET`` es hora, no fecha). Se restauran
**después** de ``thin_fill_candidates``, que si no tomaría cualquier otra fecha
del texto de la tarjeta.
"""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import (
    clean_text,
    extract_close_date_from_labels,
    fetch_httpx_text,
    thin_fill_candidates,
)
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "climate-kic"
BASE_URL = "https://www.climate-kic.org/get-involved/open-calls/"
ENTITY = "Climate-KIC (EIT Climate-KIC)"
COUNTRY = "European Union"
REGION = "Europe"
ALLOWED_DOMAINS = ("www.climate-kic.org", "climate-kic.org")
CATEGORIES = ["innovation", "climate", "convocatorias", "european-union"]

#: Tarjeta de convocatoria del listado (medido: 118 nodos, 118 con enlace).
CARD_SELECTOR = "div.bg-white.rounded-20"
#: Ficha de convocatoria: ``/open-call/<slug>/``.
DETAIL_PATH_RE = re.compile(r"^/open-call/[a-z0-9-]+/?$")
CLOSE_DATE_LABELS = ("Deadline",)

MAX_CANDIDATES = 120
REQUEST_TIMEOUT_SECONDS = 30

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown — la tarjeta de Climate-KIC no "
    "publica 'Deadline'; verificar el plazo en la ficha oficial]"
)


def is_detail_url(url: str) -> bool:
    """True cuando *url* es una ficha ``/open-call/<slug>/`` del propio host."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    return bool(DETAIL_PATH_RE.match(parsed.path))


def canonical_url(url: str) -> str:
    """Quita query/fragment y normaliza la barra final."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") + "/"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def slug_of(url: str) -> str:
    return urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]


def parse_deadline(text: str | None) -> datetime | None:
    """Fecha de la etiqueta ``Deadline`` de la tarjeta (sin inventar nada).

    ``allow_past=True`` a propósito: el listado es también el archivo 2021-2026,
    así que la fecha real de una tarjeta vencida se conserva y la política de
    vigencia la descarta **con motivo**. Sin eso, la fecha queda fuera de la
    ventana de extracción y el archivo entraría como fila sin fecha.
    """
    if not text:
        return None
    return extract_close_date_from_labels(text, labels=CLOSE_DATE_LABELS, allow_past=True)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Marca explícita de cierre desconocido — nunca una fecha inventada."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"[:700]
    return candidate


def _card_title(card) -> str:
    node = card.css_first("span.text-28sn")
    if node is not None:
        return clean_text(node.text())
    anchor = card.css_first('a[href*="/open-call/"]')
    return clean_text(anchor.text()) if anchor is not None else ""


@register(SOURCE_KEY)
class ClimateKicConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        final_url, content, content_type = await fetch_httpx_text(
            self.base_url,
            fallback_content_type="text/html",
            timeout_seconds=REQUEST_TIMEOUT_SECONDS,
            retries=1,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Parse sincrónico y testeable del listado (sin red)."""
        tree = HTMLParser(html or "")
        candidates: list[OpportunityCandidate] = []
        authoritative: dict[str, datetime | None] = {}
        seen: set[str] = set()
        for card in tree.css(CARD_SELECTOR):
            anchor = card.css_first("a[href]")
            if anchor is None:
                continue
            href = (anchor.attributes.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            link = urljoin(page_url, href)
            if not is_detail_url(link):
                # El listado sólo se parsea por tarjeta: un enlace suelto del
                # menú nunca llega hasta aquí, pero se filtra igual.
                continue
            title = _card_title(card)
            if len(title) < 5:
                continue
            official_url = canonical_url(link)
            if official_url in seen:
                continue
            seen.add(official_url)

            card_text = clean_text(card.text())
            close_date = parse_deadline(card_text)
            authoritative[official_url] = close_date

            candidate = OpportunityCandidate(
                title=title[:180],
                entity=ENTITY,
                country=COUNTRY,
                region=REGION,
                official_url=official_url,
                language="en",
                summary=card_text[:700] or title,
                categories=list(CATEGORIES),
                topics=[SOURCE_KEY],
                raw_text=card_text[:2500] or title,
                confidence_score=0.8,
                close_date=close_date,
                application_url=official_url,
                external_id=slug_of(official_url),
            )
            candidates.append(candidate)
            if len(candidates) >= MAX_CANDIDATES:
                break

        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` tomaría cualquier fecha del texto de la tarjeta
            # ("Deadline 2026-12-31 00:00: CET" ya está, pero el resumen puede
            # traer otras): sólo la etiqueta `Deadline` decide el cierre y la
            # tarjeta no publica apertura.
            candidate.close_date = authoritative.get(candidate.official_url)
            candidate.open_date = None
            restored.append(candidate if candidate.close_date else mark_close_unknown(candidate))
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        if not raw.content:
            return []
        return self.parse_html(raw.content, raw.url or self.base_url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a Climate-KIC open call")
        return ValidationResult(ok=True)
