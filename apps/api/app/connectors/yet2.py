"""yet2 open projects connector — ``llms.txt`` (el único canal que sirve el sitio).

El documento apunta a ``https://www.yet2.com/``. Medido en vivo (2026-11-17):

- ``https://www.yet2.com/`` y ``https://www.yet2.com/active-projects/`` (el
  listado real, con 5 proyectos) responden **403 "Attention Required!" de
  Cloudflare** tanto a ``curl`` como a **Chromium headless** (que es lo que usa
  ``render_page_html`` en este repo), incluso con ``Accept: text/markdown`` y con
  15 s de espera. Con Chromium **headful** sí pasa (200, 309.584 bytes), pero el
  pipeline no corre navegador con display.
- El propio sitio publica un canal para clientes máquina y lo declara en
  ``robots.txt``: ``Allow: /llms.txt``. ``GET /llms.txt`` responde
  ``200 text/plain`` 5.638 bytes y trae una sección ``## Projects`` con las
  fichas de proyecto.

Ese es el transporte del conector: **text/plain del mismo host**, sin navegador
y respetando la allowlist explícita del ``robots.txt``.

Límites honestos de este canal:

- Es un índice generado por el plugin SEO del sitio (Yoast), no el listado
  completo: publica 4 URLs de proyecto (3 bajo ``/active-projects/``), mientras
  que el listado bloqueado muestra 5 fichas.
- No publica fechas de cierre ni premios. Todo candidato sale con
  ``close_date=None`` y la marca ``close-date-unknown``: no se inventa nada.
- Las fichas están detrás del mismo 403, así que tampoco se puede enriquecer.

Por eso la fuente queda **encendida por contrato verificado y apagada en el
seed** (``enabled: False``): sirve datos parciales y sin fecha, y encenderla es
una decisión del dueño del catálogo, no del conector. Ver ``seed.py``.

Anti-bot: detector estructural (marcador de Cloudflare **y** cero enlaces de
proyecto) para que un challenge devuelva ``[]`` en vez de candidatos basura.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import structlog

from app.connectors.base import OpportunityCandidate, RawSourceResult, ValidationResult
from app.connectors.common import clean_text, fetch_httpx_text, thin_fill_candidates
from app.connectors.registry import register

logger = structlog.get_logger(__name__)

SOURCE_KEY = "yet2"
BASE_URL = "https://www.yet2.com/"
LLMS_URL = "https://www.yet2.com/llms.txt"
ENTITY = "yet2"
COUNTRY = "International"
ALLOWED_DOMAINS = ("yet2.com", "www.yet2.com")
CATEGORIES = ["technology-transfer", "open-innovation", "scouting"]

# Sección del llms.txt que lista proyectos abiertos.
PROJECTS_HEADING = "projects"

# Secciones del sitio que no son fichas de proyecto.
NAV_PREFIXES = (
    "/about",
    "/case-studies",
    "/contact",
    "/cookies-policy",
    "/industries",
    "/insights",
    "/jp",
    "/sectors",
    "/services",
    "/accessibility",
    "/feed",
)

CHALLENGE_MARKERS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "captcha-delivery",
    "request unsuccessful",
    "<!doctype html",
)

CLOSE_DATE_UNKNOWN_TOPIC = "close-date-unknown"
UNKNOWN_CLOSE_NOTE = "(close date unknown — verify on the project page)"

MAX_CANDIDATES = 30

# ``- [Título](https://www.yet2.com/active-projects/<slug>/)``
_LINK_RE = re.compile(r"^-\s*\[(?P<title>[^\]]+)\]\((?P<url>https?://[^)\s]+)\)", re.MULTILINE)
_HEADING_RE = re.compile(r"^##\s+(?P<name>.+)$", re.MULTILINE)
# Escapes de Markdown de Yoast: ``\(``, ``\-``, ``\.``, ``\&`` …
_MD_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!&|<>~])")


def unescape_markdown(value: str) -> str:
    return clean_text(_MD_ESCAPE_RE.sub(r"\1", value or ""))


def is_detail_url(url: str) -> bool:
    """True when *url* is a yet2 project page, not a site section."""
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() not in ALLOWED_DOMAINS:
        return False
    path = parsed.path or "/"
    if path == "/":
        return False
    return not any(path.startswith(prefix) for prefix in NAV_PREFIXES)


def project_links(content: str) -> list[tuple[str, str]]:
    """``(title, url)`` pairs of the ``## Projects`` section of an llms.txt file."""
    text = content or ""
    matches = list(_HEADING_RE.finditer(text))
    for index, match in enumerate(matches):
        if match.group("name").strip().lower() != PROJECTS_HEADING:
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        section = text[match.end() : end]
        pairs: list[tuple[str, str]] = []
        for link in _LINK_RE.finditer(section):
            title = unescape_markdown(link.group("title"))
            url = link.group("url").strip()
            if title and is_detail_url(url):
                pairs.append((title, url))
        return pairs
    return []


def is_challenge_page(content: str) -> bool:
    """True when *content* is a Cloudflare challenge, not the llms.txt index."""
    text = (content or "").strip()
    lowered = text[:4000].lower()
    if not any(marker in lowered for marker in CHALLENGE_MARKERS):
        return False
    return not project_links(text)


def mark_close_unknown(candidate: OpportunityCandidate) -> OpportunityCandidate:
    if CLOSE_DATE_UNKNOWN_TOPIC not in (candidate.topics or []):
        candidate.topics = [*(candidate.topics or []), CLOSE_DATE_UNKNOWN_TOPIC]
    if "close date unknown" not in (candidate.summary or "").lower():
        candidate.summary = f"{UNKNOWN_CLOSE_NOTE} {candidate.summary or candidate.title}".strip()
    return candidate


def _ascii_ratio(value: str) -> float:
    if not value:
        return 0.0
    return sum(1 for char in value if char.isascii()) / len(value)


def parse_llms(content: str) -> list[OpportunityCandidate]:
    """Parse sincrónico y testeable del llms.txt (sin red)."""
    if is_challenge_page(content):
        logger.warning("yet2_challenge_page", url=LLMS_URL)
        return []
    # El mismo proyecto aparece en inglés y en japonés con la misma URL: se
    # queda el título con más caracteres ASCII (el inglés) sin duplicar la ficha.
    by_url: dict[str, str] = {}
    for title, url in project_links(content):
        previous = by_url.get(url)
        if previous is None or _ascii_ratio(title) > _ascii_ratio(previous):
            by_url[url] = title
    candidates: list[OpportunityCandidate] = []
    for url, title in by_url.items():
        candidate = OpportunityCandidate(
            title=title[:200],
            entity=ENTITY,
            country=COUNTRY,
            official_url=url,
            language="en",
            summary=f"{UNKNOWN_CLOSE_NOTE} Open technology-scouting project on yet2: {title}"[:700],
            categories=list(CATEGORIES),
            topics=[SOURCE_KEY, CLOSE_DATE_UNKNOWN_TOPIC],
            raw_text=title[:2500],
            confidence_score=0.6,
            close_date=None,
            external_id=urlparse(url).path.strip("/").rsplit("/", 1)[-1],
        )
        candidates.append(candidate)
        if len(candidates) >= MAX_CANDIDATES:
            break
    return thin_fill_candidates(candidates)


@register(SOURCE_KEY)
class Yet2Connector:
    source_key = SOURCE_KEY
    BASE_URL = BASE_URL

    def __init__(self, base_url: str | None = None, **kwargs) -> None:
        self.base_url = base_url or BASE_URL

    async def fetch(self) -> RawSourceResult:
        url = LLMS_URL
        parsed = urlparse(self.base_url or BASE_URL)
        if (parsed.hostname or "").lower() in ALLOWED_DOMAINS:
            url = f"{parsed.scheme}://{parsed.netloc}/llms.txt"
        final_url, content, content_type = await fetch_httpx_text(
            url,
            headers={"Accept": "text/plain"},
            fallback_content_type="text/plain",
            timeout_seconds=30,
            retries=1,
            playwright_fallback=False,
        )
        return RawSourceResult(
            source_key=self.source_key,
            url=final_url,
            content=content,
            content_type=content_type or "text/plain",
        )

    def parse_text(self, content: str) -> list[OpportunityCandidate]:
        return parse_llms(content)

    async def parse(self, raw: RawSourceResult) -> list[OpportunityCandidate]:
        return self.parse_text(raw.content)

    async def validate(self, candidate: OpportunityCandidate) -> ValidationResult:
        if not candidate.title or not candidate.official_url:
            return ValidationResult(ok=False, reason="Missing title or URL")
        if not is_detail_url(candidate.official_url):
            return ValidationResult(ok=False, reason="URL is not a yet2 project page")
        return ValidationResult(ok=True)
