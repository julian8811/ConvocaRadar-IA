"""NRF Korea — National Research Foundation of Korea (South Korea, English site).

Fuente: ``https://eng.nrf.re.kr/page/62a7fecb-959a-4dcb-80ff-11dcd9913d1e`` —
tablero "News & Notices › Call for proposal" del sitio inglés. El listado está
servido del lado del servidor dentro de ``div.omks--table-list``: cada ``<tr>``
trae el número de serie, el título con ``data-post_key`` (y su bandera
``data-post_close_yn``), el autor, la fecha de publicación
(``span.table-list-date``), las visitas y los adjuntos.

Transporte (verificado en vivo, 2026-11-17): 200, ``text/html``, 146,7 KB, 10
filas por página; el tablero pagina en 5 páginas (45 avisos). Las rutas
``/page/<uuid>`` **sin** query devuelven el shell de la portada (132,3 KB, mismo
md5 para distintos uuid), y la navegación del menú es ``javascript:;`` que
resuelve la URL con ``goMainLayoutUrl(...)``. La única ruta que renderiza el
tablero es la de este ``uuid``; la ficha se arma con
``?ac=view&boardKey=…&postKey=…`` y sí viene servida (276,5 KB con el cuerpo del
aviso).

``robots.txt`` no es legible por máquina: ``/robots.txt`` responde **404** con
cuerpo JSON (``application/json``, 131 bytes). Caveat: la política del sitio no
se puede verificar; la corrida se mantiene en una sola petición al listado.

Fechas: el tablero **no publica día de cierre**. La única fecha de la fila es la
de publicación y los plazos viven dentro del PDF adjunto ("[Call Document] …"),
que este conector no descarga. Por eso todo candidato sale con
``close_date=None`` y la marca ``close-date-unknown``: la fecha de publicación
se documenta en el resumen y nunca se promueve a cierre.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

import structlog
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, fetch_httpx_text, thin_fill_candidates
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "nrf-korea"
BASE_URL = "https://eng.nrf.re.kr/page/62a7fecb-959a-4dcb-80ff-11dcd9913d1e"
ENTITY = "National Research Foundation of Korea (NRF)"
COUNTRY = "South Korea"
ALLOWED_DOMAINS = ("eng.nrf.re.kr",)
CATEGORIES = ["grants", "research", "south-korea"]

# Tablero "Call for proposal" del sitio inglés (el uuid del menú del sitio).
BOARD_PATH = "/page/62a7fecb-959a-4dcb-80ff-11dcd9913d1e"
BOARD_KEY = "e0e1b6d7-f66f-4e5b-a69a-8a6e42ea8fb0"

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = (
    "[Cierre desconocido / close date unknown -- el tablero de la NRF sólo publica "
    "la fecha de publicación; el plazo está en el PDF adjunto]"
)

_POST_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")

MAX_CANDIDATES = 10


def detail_url(post_key: str) -> str:
    """Build the server-rendered view URL of a board post."""
    return f"{BASE_URL}?ac=view&menuTypeCd=&boardKey={BOARD_KEY}&pageNum=1&postKey={post_key}"


def is_post_url(url: str) -> bool:
    """True when *url* is a post view of the NRF call board."""
    parsed = urlparse(url)
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    if parsed.path.rstrip("/") != BOARD_PATH:
        return False
    query = parse_qs(parsed.query)
    return (query.get("ac") or [""])[0] == "view" and bool((query.get("postKey") or [""])[0])


def publish_day(value: str | None) -> str | None:
    """Return the ISO day of the board's publication stamp (never a deadline)."""
    match = _POST_DATE_RE.match(clean_text(value or ""))
    return match.group(1) if match else None


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    """Explicit unknown-close mark — never an invented date."""
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}"
    return candidate


@register(SOURCE_KEY)
class NrfKoreaConnector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        # Extra kwargs (entity_name, default_country, connector_config, …) are
        # accepted and ignored so connector_for() can build us from seed rows.
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        # One request per run: the board renders server-side and there is no
        # crawl policy to read (robots.txt answers 404 JSON).
        try:
            final_url, html, content_type = await fetch_httpx_text(
                self.base_url,
                fallback_content_type="text/html",
                timeout_seconds=90,
                retries=1,
                playwright_fallback=False,
            )
        except Exception as exc:
            logger.warning("nrf_korea_fetch_failed", url=self.base_url, error=str(exc))
            return RawSourceResult(
                source_key=self.source_key,
                url=self.base_url,
                content="",
                content_type="text/html",
                metadata={"fetch_error": str(exc)},
            )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=html,
            content_type=content_type,
        )

    def parse_html(self, html: str, page_url: str) -> list[OpportunityCandidate]:
        """Offline, testable parse of the NRF "Call for proposal" board."""
        candidates: list[OpportunityCandidate] = []
        seen: set[str] = set()
        tree = HTMLParser(html)
        for row in tree.css("div.omks--table-list table tbody tr"):
            anchor = row.css_first("a[data-post_key]")
            if anchor is None:
                continue
            post_key = (anchor.attributes.get("data-post_key") or "").strip()
            # The board's own closed flag: a finished announcement is not a call.
            if (anchor.attributes.get("data-post_close_yn") or "").strip().upper() == "Y":
                continue
            title = clean_text(anchor.text())
            if not post_key or len(title) < 8:
                continue
            official_url = detail_url(post_key)
            if official_url in seen:
                continue
            seen.add(official_url)
            date_node = row.css_first("span.table-list-date")
            published = publish_day(date_node.text() if date_node is not None else "")
            summary = (
                f"{title}. Board publication: {published}."
                if published
                else f"{title}. Board publication date not shown."
            )
            candidates.append(
                OpportunityCandidate(
                    title=title[:180],
                    entity=ENTITY,
                    country=COUNTRY,
                    official_url=official_url,
                    summary=summary[:700],
                    categories=list(CATEGORIES),
                    topics=[SOURCE_KEY],
                    raw_text=clean_text(row.text())[:2500],
                    confidence_score=0.7,
                    external_id=post_key,
                )
            )
            if len(candidates) >= MAX_CANDIDATES:
                break
        filled = thin_fill_candidates(candidates)
        restored: list[OpportunityCandidate] = []
        for candidate in filled:
            # `thin_fill` would read the publication stamp out of raw_text as a
            # close. The board publishes no deadline: keep the close empty.
            candidate.close_date = None
            candidate.open_date = None
            restored.append(mark_close_unknown(candidate))
        return restored

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_html(raw.content, raw.url)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_post_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not an NRF call board post")
        return ValidationResult(ok=True)
