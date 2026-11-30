"""Export utilities: CSV, XLSX, PDF, HTML report generation.

Extracted from ``app/services.py`` (Change 3 — Architecture Refactor).
"""

from __future__ import annotations

import asyncio
import csv
import io
import re as _re
from datetime import UTC, datetime
from functools import lru_cache as _lru_cache
from html import unescape as _html_unescape
from typing import Any, cast

from app.core.text import repair_mojibake, safe_escape

from openpyxl import Workbook
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import (
    Flowable,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.models import Opportunity, OpportunityStatus
from app.core.time import format_bogota, now_bogota
from app.core.text import repair_mojibake
from app.core.sectors import SECTOR_TAXONOMY_V1

# ``safe_escape`` is pure and the same entity/URL/country/label strings are escaped
# from several report sections (card, editorial table, sector table, annex).
safe_escape = _lru_cache(maxsize=16384)(safe_escape)


CSV_HEADERS = [
    "Titulo",
    "Entidad",
    "Pais",
    "Estado",
    "Apertura",
    "Cierre",
    "Monto_texto",
    "Monto_valor",
    "Resumen",
    "Fortalezas_Colmayor",
    "Palabras_clave",
    "URL_oficial",
    "Sector",
]


# ── Institutional Strengths Catalog (https://www.colmayor.edu.co/) ─────
# Derived from Colmayor's 4 faculties, research groups (CONEXIA, Ambiente
# Habitat y Sostenibilidad, Biociencias, UFCB, PlanD+E, Desarrollo Local),
# and 6 institutional axes (CEITTO, FabLab, CEMBIO, Extension, Movilidad).
_COLMAYOR_STRENGTHS: tuple[dict[str, object], ...] = (
    {
        "key": "biotecnologia",
        "label": "Biotecnología y Biociencias",
        "faculty": "F3 Salud · Biociencias / UFCB",
        "bg": "#E6F4EA",
        "fg": "#137333",
        "border": "#A8DAB5",
        "stems": (
            "biotecnolog",
            "biocienc",
            "microbiolog",
            "bacteriolog",
            "genom",
            "bioquim",
            "molecular",
            "biolog",
            "fitosanidad",
            "control biolog",
            "bioinsum",
            "ferment",
            "biosensor",
            "microorgan",
            "biotech",
            "bioscience",
            "microbiome",
            "genetic",
            "cellular",
        ),
        "words": ("life science", "life sciences", "cembio", "ufcb"),
    },
    {
        "key": "salud",
        "label": "Salud Pública y SST",
        "faculty": "F3 Ciencias de la Salud",
        "bg": "#FCE8E6",
        "fg": "#B3261E",
        "border": "#F5B7B1",
        "stems": (
            "salud",
            "clinica",
            "clinic",
            "epidemiol",
            "hematolog",
            "sanitar",
            "seguridad y salud",
            "enfermedad",
            "diagnost",
            "vacun",
            "mental",
            "nutric",
            "alimentar",
            "public health",
            "healthcare",
            "medical",
            "disease",
            "pathogen",
            "cancer",
            "aged care",
            "disability",
        ),
        "words": ("sst", "oms", "ops", "nih", "mental health"),
    },
    {
        "key": "ambiente",
        "label": "Ambiente y Sostenibilidad",
        "faculty": "F2 Arquitectura e Ing. · AHS",
        "bg": "#E4F5F3",
        "fg": "#0F5E59",
        "border": "#9AD4CE",
        "stems": (
            "ambient",
            "sostenib",
            "ecolog",
            "biodivers",
            "climat",
            "energia",
            "renovable",
            "hidric",
            "residuo",
            "circular",
            "carbon",
            "descarbon",
            "agua",
            "sustainab",
            "environment",
            "climate",
            "clean energy",
            "green energy",
            "ecosystem",
            "ocean",
            "forest",
            "pollution",
        ),
        "words": ("agua", "solar", "pbot", "ods", "sdg"),
    },
    {
        "key": "arquitectura",
        "label": "Arquitectura, Urbanismo y Hábitat",
        "faculty": "F2 Arquitectura e Ingeniería",
        "bg": "#EDE7F6",
        "fg": "#5E35B1",
        "border": "#C5B3E6",
        "stems": (
            "arquitect",
            "urbanis",
            "construcc",
            "edific",
            "vivienda",
            "infraestruct",
            "catastr",
            "territori",
            "geomati",
            "patolog",
            "movilidad urbana",
            "habitat",
            "urban",
            "building",
            "housing",
            "infrastructure",
            "civil engineering",
            "smart city",
            "cities",
        ),
        "words": ("sig", "gis", "bim"),
    },
    {
        "key": "turismo",
        "label": "Turismo, Gastronomía y Gestión",
        "faculty": "F1 Administración · CONEXIA",
        "bg": "#FFF3E0",
        "fg": "#B05A00",
        "border": "#FAD09E",
        "stems": (
            "turism",
            "gastronom",
            "culinari",
            "hoteler",
            "hospital",
            "patrimon",
            "cultur",
            "empresar",
            "mipym",
            "pyme",
            "comercial",
            "alimento",
            "food",
            "tourism",
            "hospitality",
            "heritage",
            "creative",
            "cultural",
            "enterprise",
            "sme",
            "business",
        ),
        "words": ("conexia", "agroalimentario"),
    },
    {
        "key": "social",
        "label": "Desarrollo Social y Educación",
        "faculty": "F4 Sociales y Educación · PlanD+E",
        "bg": "#E8F0FE",
        "fg": "#174EA6",
        "border": "#AECBFA",
        "stems": (
            "educac",
            "pedagog",
            "docen",
            "formacion",
            "social",
            "comunit",
            "genero",
            "inclusi",
            "juventud",
            "infanc",
            "desarrollo local",
            "comunicac",
            "intercultur",
            "education",
            "community",
            "social",
            "gender",
            "equity",
            "indigenous",
            "youth",
            "learning",
            "teaching",
        ),
        "words": ("paz", "derechos humanos", "human rights", "clacso"),
    },
    {
        "key": "ctei",
        "label": "CTeI, Innovación y CEITTO",
        "faculty": "Investigación · FabLab / CEITTO",
        "bg": "#F3F7E2",
        "fg": "#4D5D0A",
        "border": "#C8D675",
        "stems": (
            "innovac",
            "investigac",
            "tecnolog",
            "inteligencia artificial",
            "digital",
            "emprendim",
            "transferenc",
            "propiedad intelectual",
            "patente",
            "prototip",
            "data science",
            "machine learning",
            "quantum",
            "innovation",
            "research",
            "technology",
            "startup",
            "hardware",
            "robotics",
            "instrumentation",
            "scientific",
        ),
        "words": ("ia", "ai", "i+d+i", "ctei", "r&d", "stem", "ceitto", "fablab"),
    },
    {
        "key": "internacional",
        "label": "Internacionalización y Movilidad",
        "faculty": "Cooperación, Becas y Redes",
        "bg": "#E0F2F7",
        "fg": "#006064",
        "border": "#80DEEA",
        "stems": (
            "internacional",
            "movilidad",
            "beca",
            "pasantia",
            "estancia",
            "posgrado",
            "doctorad",
            "maestria",
            "cooperacion",
            "intercamb",
            "fellowship",
            "scholarship",
            "postdoc",
            "mobility",
            "phd",
            "exchange",
            "international",
            "erasmus",
            "horizon",
            "fulbright",
        ),
        "words": ("bolsa", "doutorado", "masters", "placement"),
    },
)


_STEM_DISPLAY: dict[str, str] = {
    # Biotecnología y Biociencias
    "biotec": "biotecnología",
    "biotecnol": "biotecnología",
    "biotecnolog": "biotecnología",
    "biotech": "biotecnología",
    "biocienc": "biociencias",
    "bioscience": "biociencias",
    "microbi": "microbiología",
    "microbiolog": "microbiología",
    "microbiome": "microbioma",
    "bacteriolog": "bacteriología",
    "genom": "genómica",
    "genetic": "genética",
    "bioquim": "bioquímica",
    "biomolec": "biomolecular",
    "biolog": "biología",
    "control biolog": "control biológico",
    "bioinsum": "bioinsumos",
    "ferment": "fermentación",
    "microorgan": "microorganismos",
    "cellular": "biología celular",
    "life science": "ciencias de la vida",
    "life sciences": "ciencias de la vida",
    # Salud Pública y SST
    "farmac": "farmacología",
    "laborat": "laboratorio",
    "inmunol": "inmunología",
    "clinica": "clínica",
    "clinic": "clínica",
    "epidemiol": "epidemiología",
    "hematolog": "hematología",
    "sanitar": "sanitario",
    "diagnost": "diagnóstico",
    "vacun": "vacunas",
    "nutric": "nutrición",
    "alimentar": "alimentación",
    "public health": "salud pública",
    "healthcare": "atención en salud",
    "medical": "salud médica",
    "disease": "enfermedades",
    "pathogen": "patógenos",
    "cancer": "cáncer",
    "aged care": "cuidado adulto mayor",
    "disability": "discapacidad",
    "mental health": "salud mental",
    # Ambiente y Sostenibilidad
    "ambient": "ambiente",
    "environment": "ambiente",
    "sostenib": "sostenibilidad",
    "sustainab": "sostenibilidad",
    "ecolog": "ecología",
    "biodivers": "biodiversidad",
    "climat": "clima",
    "climate": "cambio climático",
    "energia": "energía",
    "renovable": "energía renovable",
    "clean energy": "energía limpia",
    "green energy": "energía verde",
    "hidric": "recurso hídrico",
    "residuo": "residuos",
    "descarbon": "descarbonización",
    "carbon": "carbono",
    "ecosystem": "ecosistemas",
    "ocean": "océanos",
    "forest": "bosques",
    "pollution": "contaminación",
    # Arquitectura, Urbanismo y Hábitat
    "arquitect": "arquitectura",
    "urbanis": "urbanismo",
    "urban": "desarrollo urbano",
    "construcc": "construcción",
    "edific": "edificación",
    "building": "edificación",
    "housing": "vivienda",
    "infraestruct": "infraestructura",
    "infrastructure": "infraestructura",
    "civil engineering": "ingeniería civil",
    "smart city": "ciudad inteligente",
    "cities": "ciudades",
    "catastr": "catastro",
    "territori": "territorio",
    "geomati": "geomática",
    "patolog": "patología",
    "habitat": "hábitat",
    "gis": "sig",
    # Turismo, Gastronomía y Gestión
    "turism": "turismo",
    "tourism": "turismo",
    "gastronom": "gastronomía",
    "culinari": "culinaria",
    "hoteler": "hotelería",
    "hospital": "hospitalidad",
    "hospitality": "hospitalidad",
    "patrimon": "patrimonio",
    "heritage": "patrimonio",
    "cultur": "cultura",
    "cultural": "cultura",
    "creative": "industrias creativas",
    "empresar": "empresarial",
    "enterprise": "empresas",
    "business": "empresas",
    "mipym": "mipymes",
    "pyme": "pymes",
    "sme": "pymes",
    "comercial": "comercial",
    "alimento": "alimentos",
    "food": "alimentación",
    # Desarrollo Social y Educación
    "educac": "educación",
    "education": "educación",
    "pedagog": "pedagogía",
    "docen": "docencia",
    "formacion": "formación",
    "learning": "aprendizaje",
    "teaching": "enseñanza",
    "comunit": "comunitario",
    "community": "comunidad",
    "genero": "género",
    "gender": "género",
    "inclusi": "inclusión",
    "equity": "equidad",
    "indigenous": "pueblos indígenas",
    "youth": "juventud",
    "infanc": "infancia",
    "comunicac": "comunicación",
    "intercultur": "intercultural",
    "human rights": "derechos humanos",
    # CTeI, Innovación y CEITTO
    "innovac": "innovación",
    "innovation": "innovación",
    "investigac": "investigación",
    "research": "investigación",
    "tecnolog": "tecnología",
    "technology": "tecnología",
    "inteligencia artificial": "inteligencia artificial",
    "ai": "ia",
    "machine learning": "aprendizaje automático",
    "data science": "ciencia de datos",
    "quantum": "cuántica",
    "emprendim": "emprendimiento",
    "startup": "emprendimiento",
    "transferenc": "transferencia",
    "prototip": "prototipado",
    "robotics": "robótica",
    "instrumentation": "instrumentación",
    "scientific": "científico",
    "r&d": "i+d",
    # Internacionalización y Movilidad
    "internacional": "internacional",
    "international": "internacional",
    "cooperacion": "cooperación",
    "intercamb": "intercambio",
    "exchange": "intercambio",
    "movilidad": "movilidad",
    "mobility": "movilidad",
    "doctorad": "doctorado",
    "phd": "doctorado",
    "doutorado": "doctorado",
    "maestria": "maestría",
    "masters": "maestría",
    "pasantia": "pasantía",
    "placement": "pasantía",
    "fellowship": "becas",
    "scholarship": "becas",
    "bolsa": "beca",
    "beca": "becas",
    "postdoc": "posdoctorado",
}

_COUNTRY_ES: dict[str, str] = {
    "africa": "África",
    "african union": "Unión Africana",
    "argentina": "Argentina",
    "australia": "Australia",
    "austria": "Austria",
    "belgium": "Bélgica",
    "bolivia": "Bolivia",
    "brazil": "Brasil",
    "canada": "Canadá",
    "chile": "Chile",
    "colombia": "Colombia",
    "congo, democratic republic of": "República Democrática del Congo",
    "costa rica": "Costa Rica",
    "croatia": "Croacia",
    "cyprus": "Chipre",
    "denmark": "Dinamarca",
    "ecuador": "Ecuador",
    "egypt": "Egipto",
    "eswatini": "Esuatini",
    "ethiopia": "Etiopía",
    "european union": "Unión Europea",
    "finland": "Finlandia",
    "france": "Francia",
    "gabon": "Gabón",
    "germany": "Alemania",
    "ghana": "Ghana",
    "global": "Global",
    "guinea": "Guinea",
    "india": "India",
    "international": "Internacional",
    "iraq": "Irak",
    "ireland": "Irlanda",
    "israel": "Israel",
    "italy": "Italia",
    "kenya": "Kenia",
    "lebanon": "Líbano",
    "libya": "Libia",
    "lithuania": "Lituania",
    "luxembourg": "Luxemburgo",
    "mexico": "México",
    "multiple destinations": "Múltiples destinos",
    "netherlands": "Países Bajos",
    "north macedonia": "Macedonia del Norte",
    "norway": "Noruega",
    "pakistan": "Pakistán",
    "palestine, state of": "Palestina",
    "paraguay": "Paraguay",
    "philippines": "Filipinas",
    "poland": "Polonia",
    "portugal": "Portugal",
    "saudi arabia": "Arabia Saudita",
    "serbia, republic of": "Serbia",
    "sierra leone": "Sierra Leona",
    "slovakia": "Eslovaquia",
    "slovenia": "Eslovenia",
    "spain": "España",
    "sweden": "Suecia",
    "switzerland": "Suiza",
    "syrian arab republic": "Siria",
    "taiwan": "Taiwán",
    "tunisia": "Túnez",
    "türkiye": "Turquía",
    "ukraine": "Ucrania",
    "united kingdom": "Reino Unido",
    "united states": "Estados Unidos",
    "united states of america": "Estados Unidos",
    "uzbekistan": "Uzbekistán",
    "viet nam": "Vietnam",
    "western and central africa": "África Occidental y Central",
    "zimbabwe": "Zimbabue",
}

_CATEGORY_ES: dict[str, str] = {
    "research": "Investigación",
    "innovation": "Innovación",
    "education": "Educación",
    "health": "Salud",
    "environment": "Ambiente",
    "climate": "Clima",
    "climate change": "Cambio Climático",
    "technology": "Tecnología",
    "digital": "Transformación Digital",
    "artificial intelligence": "Inteligencia Artificial",
    "biotechnology": "Biotecnología",
    "energy": "Energía",
    "clean energy": "Energía Limpia",
    "culture": "Cultura",
    "social": "Desarrollo Social",
    "international": "Internacionalización",
    "cooperation": "Cooperación",
    "development": "Desarrollo",
    "scholarships": "Becas",
    "fellowships": "Becas y Estancias",
    "fellowship": "Becas y Estancias",
    "mobility": "Movilidad",
    "grants": "Subvenciones",
    "grant": "Subvenciones",
    "funding": "Financiación",
    "federal funding": "Financiación Federal",
    "procurement": "Contratación Pública",
    "tenders": "Licitaciones",
    "tender": "Licitaciones",
    "united-nations": "Naciones Unidas",
    "united nations": "Naciones Unidas",
    "public sector": "Sector Público",
    "business": "Empresas",
    "entrepreneurship": "Emprendimiento",
    "hackathon": "Hackatón",
    "agriculture": "Agricultura",
    "science": "Ciencia",
    "infrastructure": "Infraestructura",
    "tourism": "Turismo",
    "sustainability": "Sostenibilidad",
    "other": "Otros",
    "general": "General",
}


def _clean_plain_text(value: str | None) -> str:
    """Decode HTML entities once and repair mojibake for non-HTML exports and search."""
    if not value:
        return ""
    return _clean_plain_text_cached(str(value))


@_lru_cache(maxsize=8192)
def _clean_plain_text_cached(value: str) -> str:
    # Same titles/entities/topics are cleaned several times per rendered card.
    return repair_mojibake(_html_unescape(value)).strip()


def _localize_country_es(country: str | None) -> str:
    raw = _clean_plain_text(country)
    if not raw:
        return "Global"
    return _COUNTRY_ES.get(raw.lower(), raw)


def _localize_category_es(cat: str | None) -> str:
    raw = _clean_plain_text(cat)
    if not raw:
        return ""
    low = raw.lower()
    if low in _CATEGORY_ES:
        return _CATEGORY_ES[low]
    spaced = low.replace("-", " ").replace("_", " ").strip()
    return _CATEGORY_ES.get(spaced, raw)


# Static regexes are compiled once at import time: rebuilding the pattern string on
# every call thrashed ``re``'s 512-entry cache inside the per-opportunity loops.
_AMOUNT_ZERO_RE = _re.compile(
    r"^\s*(?:USD|EUR|COP|GBP|BRL|MXN|\$|€|£)?\s*0(?:[.,]0+)?\s*$", _re.IGNORECASE
)
_AMOUNT_BUDGET_OF_RE = _re.compile(
    r"^(?:the\s+)?(?:total\s+)?budget\s+of\s+(?:the\s+)?(?:program|call|project)\s+is\s+"
    r"(?:around|approximately|up\s+to)?\s*",
    _re.IGNORECASE,
)
_AMOUNT_CONTRACT_PACKAGE_RE = _re.compile(
    r"^(?:the\s+)?amount\s+for\s+this\s+contract\s+package\s+is\s+", _re.IGNORECASE
)
_AMOUNT_FUNDING_PREFIX_RE = _re.compile(
    r"^(?:total\s+funding|maximum\s+award|award\s+ceiling)\s*[:\-]?\s*", _re.IGNORECASE
)
_AMOUNT_TRAILING_DOTS_RE = _re.compile(r"\s*\.+$")
_AMOUNT_WORD_REPLACEMENTS: tuple[tuple[_re.Pattern[str], str], ...] = (
    (_re.compile(r"\bup\s+to\b", _re.IGNORECASE), "Hasta"),
    (_re.compile(r"\bat[eé]\b", _re.IGNORECASE), "Hasta"),
    (_re.compile(r"\bper\s+year\b", _re.IGNORECASE), "al año"),
    (_re.compile(r"\bper\s+annum\b", _re.IGNORECASE), "al año"),
    (_re.compile(r"\bper\s+month\b", _re.IGNORECASE), "al mes"),
    (_re.compile(r"\bmensais\b", _re.IGNORECASE), "mensuales"),
    (_re.compile(r"\bbillion\b", _re.IGNORECASE), "mil millones"),
    (_re.compile(r"\bmillions?\b", _re.IGNORECASE), "millones"),
    (_re.compile(r"\bmilhões\b", _re.IGNORECASE), "millones"),
    (_re.compile(r"\bthousand\b", _re.IGNORECASE), "mil"),
    (_re.compile(r"\btotal\s+fund\b", _re.IGNORECASE), "Fondo total"),
    (_re.compile(r"\bmaximum\b", _re.IGNORECASE), "Máximo"),
    (_re.compile(r"\bminimum\b", _re.IGNORECASE), "Mínimo"),
)
_AMOUNT_WHITESPACE_RE = _re.compile(r"\s+")
_AMOUNT_HAS_DIGIT_RE = _re.compile(r"\d")
_AMOUNT_DOLLAR_LETTER_RE = _re.compile(r"^\$[A-Za-z]")

# Word-boundary pattern per Colmayor strength word. Filled eagerly from the
# catalog and lazily if the catalog is mutated at runtime (same semantics).
_COLMAYOR_WORD_PATTERNS: dict[str, _re.Pattern[str]] = {
    str(word): _re.compile(rf"\b{_re.escape(str(word))}\b")
    for _strength in _COLMAYOR_STRENGTHS
    for word in _strength["words"]  # type: ignore[index]
}

# One alternation of every strength word, longest first so a shorter word never
# shadows a longer one that starts at the same offset. Scanning it once per item
# replaces the ~35 per-word ``\bword\b`` searches (and the ``re`` cache churn).
# One alternation of every strength word, longest first so a shorter word never
# shadows a longer one that starts at the same offset. Scanning it once per item
# replaces the ~35 per-word ``\bword\b`` searches (and the ``re`` cache churn).
_COLMAYOR_WORD_ALTERNATION: tuple[object, _re.Pattern[str]] | None = None


def _colmayor_catalog_signature() -> tuple[object, ...]:
    """Cheap fingerprint used to rebuild derived patterns if the catalog changes."""
    return (
        len(_COLMAYOR_STRENGTHS),
        tuple((len(s["stems"]), len(s["words"])) for s in _COLMAYOR_STRENGTHS),  # type: ignore[index]
    )


def _colmayor_word_regex(signature: tuple[object, ...]) -> _re.Pattern[str]:
    global _COLMAYOR_WORD_ALTERNATION
    cached = _COLMAYOR_WORD_ALTERNATION
    if cached is not None and cached[0] == signature:
        return cached[1]  # type: ignore[return-value]
    words = sorted(
        (str(word) for strength in _COLMAYOR_STRENGTHS for word in strength["words"]),  # type: ignore[index]
        key=len,
        reverse=True,
    )
    pattern = _re.compile(r"\b(?:" + "|".join(_re.escape(word) for word in words) + r")\b")
    _COLMAYOR_WORD_ALTERNATION = (signature, pattern)
    return pattern

_NOISY_NUMBER_HEADER_RE = _re.compile(
    r"^\s*(number|opportunity\s+number|notice)\s*[:：]", _re.IGNORECASE
)
_NOISY_PIPE_STATUS_RE = _re.compile(r"^[A-Z0-9\-]+\s*\|\s*[A-Z0-9\-]+\s*\|\s*Status:\s*")
_NOISY_CALL_RANGE_RE = _re.compile(r"\bcall\s+opens\s+.+\bcall\s+closes\s+")
_NOISY_POSTED_RE = _re.compile(r"^\s*[A-Z0-9\-]{4,}\s+[A-Z0-9\-]{3,}\s+posted\b", _re.IGNORECASE)
_NOISY_DOTTED_CLASS_RE = _re.compile(r"^\.[a-z0-9_-]+\s+\.[a-z0-9_-]+")
_NOISY_PRIZE_ZERO_RE = _re.compile(r"^\s*prize:\s*\$0\b")

_SUMMARY_STYLE_RE = _re.compile(r"<style[\s\S]*?</style>", _re.IGNORECASE)
_SUMMARY_SCRIPT_RE = _re.compile(r"<script[\s\S]*?</script>", _re.IGNORECASE)
_SUMMARY_INLINE_CSS_RE = _re.compile(
    # The repeated selector chain is atomic: after the longest chain no ``{`` can
    # follow a shorter one, so backtracking into it never changes the match, and
    # dropping it turns runaway scans over scraped CSS dumps into a linear pass.
    r"\.[a-z0-9_-]+(?>(?:\s*(?:\.[a-z0-9_-]+|:not\([^)]*\)))*)\s*\{[^}]*\}",
    _re.IGNORECASE,
)
_SUMMARY_JSON_TAIL_RE = _re.compile(
    r'(?:,null,\{|\{"className":|\\?"children\\?":)[\s\S]*$'
)
_SUMMARY_REDIRECT_RE = _re.compile(
    r"^[\s\S]*?You(?:'ll| will) be redirected back here to continue your work\.\s*",
    _re.IGNORECASE,
)
_SUMMARY_ENCERRADAS_RE = _re.compile(r"^[\s\S]*?Oportunidades encerradas\s*", _re.IGNORECASE)
_SUMMARY_HELP_CENTER_RE = _re.compile(r"^[\s\S]*?Help Center\s+Opens new tab\s*", _re.IGNORECASE)
_SUMMARY_TAG_RE = _re.compile(r"<[^>]+>")
_SUMMARY_STATUS_RE = _re.compile(r"\bOpportunity status\s*:.*$", _re.IGNORECASE)
_SUMMARY_FUNDERS_RE = _re.compile(r"\bFunders?\s*:.*$", _re.IGNORECASE)
_SUMMARY_CIERRE_RE = _re.compile(r"^\[Cierre desconocido[^\]]*\]\s*", _re.IGNORECASE)
_SUMMARY_PENDIENTE_RE = _re.compile(
    r"\s*Resumen pendiente de contenido suficiente\.?\s*", _re.IGNORECASE
)
_SUMMARY_NO_DETAILS_RE = _re.compile(
    r"\s*(?:Sin embargo,?\s*)?No se (?:proporcionan|especifican|detallan|incluyen) detalles[^.]*\.?",
    _re.IGNORECASE,
)
_SUMMARY_WHITESPACE_RE = _re.compile(r"\s+")


def _localize_amount_es(raw: str | None) -> str:
    if not raw:
        return _localize_amount_cached("")
    return _localize_amount_cached(str(raw))


@_lru_cache(maxsize=4096)
def _localize_amount_cached(raw: str) -> str:
    s = _clean_plain_text(raw)
    if not s:
        return ""
    if _AMOUNT_ZERO_RE.match(s):
        return ""
    s = _AMOUNT_BUDGET_OF_RE.sub("Hasta ", s)
    s = _AMOUNT_CONTRACT_PACKAGE_RE.sub("", s)
    s = _AMOUNT_FUNDING_PREFIX_RE.sub("", s)
    s = _AMOUNT_TRAILING_DOTS_RE.sub("", s).strip()
    for pattern, rep in _AMOUNT_WORD_REPLACEMENTS:
        s = pattern.sub(rep, s)
    return _AMOUNT_WHITESPACE_RE.sub(" ", s).strip()


# Grown lazily from the characters actually folded: scanning all 0x110000 code
# points once cost ~80ms, and only marks that appear can affect a fold.
_COMBINING_TRANSLATE: dict[int, None] = {}
_COMBINING_CHECKED: set[int] = set()


def _combining_translate_table(value: str) -> dict[int, None]:
    """``translate`` table dropping the combining code points present in *value*.

    Equivalent to ``"".join(c for c in value if not unicodedata.combining(c))``:
    every combining code point that can occur in *value* is mapped to ``None`` and
    everything else is left untouched.
    """
    import unicodedata as _ud

    checked = _COMBINING_CHECKED
    table = _COMBINING_TRANSLATE
    pending = {ord(check) for check in set(value)} - checked
    if pending:
        for code_point in pending:
            checked.add(code_point)
            if _ud.combining(chr(code_point)):
                table[code_point] = None
    return table


def _fold_accents(value: str) -> str:
    return _fold_accents_cached(value or "")


@_lru_cache(maxsize=4096)
def _fold_accents_cached(value: str) -> str:
    import unicodedata as _ud

    normalized = _ud.normalize("NFKD", value.lower())
    return normalized.translate(_combining_translate_table(normalized))


def _match_colmayor_strengths(item: object) -> tuple[list[dict[str, object]], list[str]]:
    """Return matched Colmayor strength domains (max 3) and keyword tags (max 5)."""
    chunks = [
        getattr(item, "title", "") or "",
        getattr(item, "summary", "") or "",
        getattr(item, "description", "") or "",
        getattr(item, "sector", "") or "",
        " ".join(getattr(item, "categories", None) or []),
        " ".join(getattr(item, "topics", None) or []),
    ]
    folded = _fold_accents(" ".join(chunks))
    if not folded.strip():
        return [], []
    scored, kw_tags = _score_colmayor_strengths(folded, _colmayor_catalog_signature())
    return [entry[1] for entry in scored], list(kw_tags)


@_lru_cache(maxsize=4096)
def _score_colmayor_strengths(
    folded: str, signature: tuple[object, ...]
) -> tuple[tuple[tuple[int, dict[str, object], tuple[str, ...]], ...], tuple[str, ...]]:
    """Score one folded catalog text: one word scan plus the cheap stem ``in`` checks.

    A report renders the same item from several sections (card, editorial table,
    sector table, annex), so the score is memoized per folded text and catalog
    fingerprint instead of rescanning ~35 words and ~165 stems every time.
    """
    del signature  # cache key only: forces a rescore when the catalog changes
    catalog_signature = _colmayor_catalog_signature()
    # Every strength word that appears with word boundaries, in one scan. The
    # cursor restarts one character after each hit so overlapping candidates are
    # not skipped, which keeps the found set identical to per-word searches.
    word_re = _colmayor_word_regex(catalog_signature)
    matched_words: set[str] = set()
    cursor = 0
    while True:
        match = word_re.search(folded, cursor)
        if match is None:
            break
        matched_words.add(match.group())
        cursor = match.start() + 1

    scored: list[tuple[int, dict[str, object], list[str]]] = []
    for strength in _COLMAYOR_STRENGTHS:
        hits: list[str] = []
        for stem in strength["stems"]:  # type: ignore[index]
            if stem in folded:
                hits.append(stem)
        for word in strength["words"]:  # type: ignore[index]
            if word in matched_words:
                hits.append(word)
        if hits:
            scored.append((len(hits), strength, hits))

    scored.sort(key=lambda entry: (-entry[0], str(entry[1]["key"])))
    kw_tags: list[str] = []
    seen_kw: set[str] = set()
    for _, _, hits in scored[:3]:
        for kw in hits:
            raw_kw = kw.strip()
            clean_kw = _STEM_DISPLAY.get(raw_kw, raw_kw)
            if clean_kw and clean_kw not in seen_kw:
                seen_kw.add(clean_kw)
                kw_tags.append(clean_kw)
            if len(kw_tags) >= 5:
                break
        if len(kw_tags) >= 5:
            break
    return (
        tuple((count, strength, tuple(hits)) for count, strength, hits in scored[:3]),
        tuple(kw_tags),
    )


def _is_noisy_summary_text(text: str) -> bool:
    return _is_noisy_summary_text_cached(text or "")


@_lru_cache(maxsize=8192)
def _is_noisy_summary_text_cached(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    low = t.lower()
    if low.startswith("sitemap entry") or low == "resumen pendiente de contenido suficiente.":
        return True
    if _NOISY_NUMBER_HEADER_RE.match(t):
        return True
    if " | Agency:" in t:
        return True
    if any(low.startswith(p) for p in ("convocatoria uniandes:", "findeter ")):
        return True
    if _NOISY_PIPE_STATUS_RE.match(t):
        return True
    if t.startswith("Title ") or t.startswith("http"):
        return True
    if any(
        marker in low
        for marker in (
            "skip to main content",
            "início oportunidades abertas",
            "inicio oportunidades abertas",
            "login or new user registration",
            "sign in to simpler.grants.gov",
            "utiliza login.gov",
            "forgotten password?",
            "navigation menus forecast opportunities",
            "jump into the main content",
            "help center opens new tab",
            "window.datalayer",
            "function gtag(",
            ".jet-listing-",
            ".elementor-element",
            "volver arriba cerrar",
            "skip to content ",
            "evaluation periodevaluation",
            "anterior siguiente",
        )
    ):
        return True
    if _NOISY_CALL_RANGE_RE.search(low):
        return True
    if _NOISY_POSTED_RE.match(t):
        return True
    if _NOISY_DOTTED_CLASS_RE.match(low):
        return True
    if _NOISY_PRIZE_ZERO_RE.match(low):
        return True
    return False


def _summary_keeps_primary(item: object, primary: str) -> bool:
    """True when the selection below always answers with the first candidate."""
    raw_sum = repair_mojibake(str(getattr(item, "summary", "") or "")).strip()
    raw_sum_clean = bool(raw_sum) and not _is_noisy_summary_text(raw_sum)
    return bool(raw_sum_clean and len(primary) >= 40 and not primary.endswith(("…", "...")))


def _clean_summary_text(item: object, *, max_len: int = 1600) -> str:
    """Return the most complete clean summary across summary -> description -> raw_text."""
    title_clean = _clean_plain_text(getattr(item, "title", "") or "").lower()
    raw_candidates = [
        getattr(item, "summary", "") or "",
        getattr(item, "description", "") or "",
        getattr(item, "raw_text", "") or "",
    ]
    cleaned_options: list[str] = []
    for raw in raw_candidates:
        text = _clean_summary_candidate(str(raw))
        if not text:
            continue
        if title_clean and text.lower().startswith(title_clean):
            stripped = text[len(title_clean) :].lstrip(" :-\u2014|.")
            if stripped and not _is_noisy_summary_text(stripped):
                text = stripped
            elif len(text) <= len(title_clean) + 12:
                continue
        if text.lower() == title_clean or len(text) < 12:
            continue
        cleaned_options.append(text)
        # With a usable primary summary the selection below can only answer with
        # it, so the (often much larger) description/raw_text need no cleaning.
        if len(cleaned_options) == 1 and _summary_keeps_primary(item, text):
            break

    if cleaned_options:
        raw_sum = repair_mojibake(str(getattr(item, "summary", "") or "")).strip()
        raw_sum_clean = bool(raw_sum) and not _is_noisy_summary_text(raw_sum)
        primary = cleaned_options[0]
        longest = max(cleaned_options, key=len)
        if raw_sum_clean and len(primary) >= 40 and not primary.endswith(("…", "...")):
            chosen = primary
        elif (len(primary) < 120 or primary.endswith(("…", "..."))) and len(longest) > len(
            primary
        ) + 40:
            chosen = longest
        else:
            chosen = primary
        if len(chosen) <= max_len:
            return chosen
        cut = chosen[:max_len]
        last_dot = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        if last_dot > max_len * 0.45:
            return cut[: last_dot + 1].strip()
        last_space = cut.rfind(" ")
        return (cut[:last_space].strip() + "\u2026") if last_space > 40 else cut.strip() + "\u2026"

    entity = repair_mojibake(getattr(item, "entity", "") or "entidad oficial")
    country = _localize_country_es(getattr(item, "country", "") or "Global")
    return f"Convocatoria publicada por {entity} ({country})."


@_lru_cache(maxsize=4096)
def _clean_summary_candidate(raw: str) -> str:
    """Strip boilerplate from one raw candidate.

    ``_clean_summary_text`` walks summary -> description -> raw_text and the same
    report renders each item several times (cards, editorial table, annex, CSV),
    so the result is memoized per distinct raw text: each text is cleaned once.
    """
    text = repair_mojibake(raw)
    low = text.lower()
    # Each pass below is skipped unless its required literal is present: the old
    # pipeline ran all of them over every multi-KB candidate. Removals and
    # space-replacements cannot create new markers, so ``low`` (plus the live
    # ``text`` for the case-free markers) stays a sound guard for this phase.
    if "<style" in low:
        text = _SUMMARY_STYLE_RE.sub(" ", text)
    if "<script" in low:
        text = _SUMMARY_SCRIPT_RE.sub(" ", text)
    if "{" in text and "." in text:
        text = _SUMMARY_INLINE_CSS_RE.sub(" ", text)
    # The three JSON-tail cuts were already equivalent to cutting at the leftmost
    # of their markers, so they collapse into a single leftmost alternation.
    if ",null,{" in text or '{"className":' in text or "children" in text:
        text = _SUMMARY_JSON_TAIL_RE.sub("", text)
    if "redirected back here" in low:
        text = _SUMMARY_REDIRECT_RE.sub("", text)
    if "oportunidades encerradas" in low:
        text = _SUMMARY_ENCERRADAS_RE.sub("", text)
    if "help center" in low and "opens new tab" in low:
        text = _SUMMARY_HELP_CENTER_RE.sub("", text)
    if ">" in text:
        text = _SUMMARY_TAG_RE.sub(" ", text)
    text = _html_unescape(text)
    low = text.lower()
    if "opportunity status" in low:
        text = _SUMMARY_STATUS_RE.sub("", text)
    if "funder" in low:
        text = _SUMMARY_FUNDERS_RE.sub("", text)
    if "cierre desconocido" in low:
        text = _SUMMARY_CIERRE_RE.sub("", text)
    if "resumen pendiente de contenido suficiente" in low:
        text = _SUMMARY_PENDIENTE_RE.sub(" ", text)
    if "no se " in low and "detalles" in low:
        text = _SUMMARY_NO_DETAILS_RE.sub(" ", text)
    if "\x1c" in text or "\x1d" in text or "\x1e" in text or "\x1f" in text:
        text = _SUMMARY_WHITESPACE_RE.sub(" ", text).strip()[:2500]
    else:
        # ``str.split`` splits on the same characters as ``\s`` except those four
        # C0 separators, and ``join`` inserts exactly one space, so this is
        # byte-identical and never slower than the substitution.
        text = " ".join(text.split())[:2500]
    if not text or _is_noisy_summary_text(text):
        return ""
    return text


def export_csv(opportunities: list[Opportunity]) -> str:
    """Export opportunities as CSV string (UTF-8 BOM, ';' separator, ES headers)."""
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(CSV_HEADERS)
    for item in opportunities:
        strengths, kws = _match_colmayor_strengths(item)
        raw_status = getattr(item, "status", "") or ""
        opened = getattr(item, "open_date", None)
        closing = getattr(item, "close_date", None)
        writer.writerow(
            [
                _clean_plain_text(getattr(item, "title", "") or ""),
                _clean_plain_text(getattr(item, "entity", "") or ""),
                _localize_country_es(getattr(item, "country", "") or ""),
                _BADGE_LABEL_ES.get(raw_status, raw_status),
                opened.date().isoformat() if opened else "",
                closing.date().isoformat() if closing else "",
                _localize_amount_es(getattr(item, "funding_amount_raw", None) or ""),
                item.funding_amount_value
                if getattr(item, "funding_amount_value", None) is not None
                else "",
                _clean_summary_text(item, max_len=1200),
                " | ".join(str(s["label"]) for s in strengths),
                ", ".join(kws),
                getattr(item, "official_url", None) or "",
                getattr(item, "sector", None) or "",
            ]
        )
    return "\ufeff" + output.getvalue()


def _iso_date(value: datetime | None) -> str:
    """Return ``YYYY-MM-DD`` for a datetime, or an empty string when absent.

    Call sites used to write ``x.date().isoformat() if getattr(x, ...) else ""``,
    which a type checker cannot narrow; the guard belongs here.
    """
    return value.date().isoformat() if value is not None else ""


def export_xlsx(opportunities: list[Opportunity], generated_label: str = "") -> bytes:
    """Export opportunities as branded XLSX bytes (Manual V7: navy header)."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    import openpyxl.worksheet.properties

    NAVY, TEAL, MUTED = "172139", "018383", "52617A"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Convocatorias"
    sheet.sheet_properties.pageSetUpPr = openpyxl.worksheet.properties.PageSetupProperties(
        fitToPage=True
    )
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    _footer = sheet.oddFooter
    if _footer is not None:
        _center = _footer.center
        if _center is not None:
            _center.text = "Observatorio de Convocatorias \u00b7 IU Colegio Mayor de Antioquia"
        _right = _footer.right
        if _right is not None:
            _right.text = "P\u00e1gina &P de &N"
    last_col = get_column_letter(len(CSV_HEADERS))
    sheet.merge_cells(f"A1:{last_col}1")
    title_cell = sheet["A1"]
    title_cell.value = "Reporte ejecutivo de convocatorias \u2014 Observatorio"
    title_cell.font = Font(name="Montserrat", size=14, bold=True, color="FFFFFF")
    title_cell.fill = PatternFill("solid", fgColor=NAVY)
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[1].height = 28
    sheet.merge_cells(f"A2:{last_col}2")
    meta_cell = sheet["A2"]
    meta_cell.value = generated_label or "IU Colegio Mayor de Antioquia"
    meta_cell.font = Font(name="Montserrat", size=9, italic=True, color=MUTED)
    sheet.append([])
    sheet.append(CSV_HEADERS)
    header_row = sheet[4]
    for cell in header_row:
        cell.font = Font(name="Montserrat", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.row_dimensions[4].height = 30
    fills = {
        "open": PatternFill("solid", fgColor="E6F4EA"),
        "closing_soon": PatternFill("solid", fgColor="FDF0E4"),
        "unknown": PatternFill("solid", fgColor="EEF2F7"),
        "closed": PatternFill("solid", fgColor="FDE8E8"),
    }
    url_col_idx = CSV_HEADERS.index("URL_oficial") + 1
    for item in opportunities:
        raw = (getattr(item, "funding_amount_raw", None) or "").strip()
        val = getattr(item, "funding_amount_value", None)
        if not raw or raw.lower() in ("none", "\u2014", "-", "n/a"):
            if val is not None:
                cur = (getattr(item, "funding_amount_currency", None) or "").strip()
                amount_text = f"{cur} {val:,.0f}".strip()
                amount_val: object = val
            else:
                amount_text, amount_val = "No disponible", ""
        else:
            amount_text, amount_val = _localize_amount_es(raw), (val if val is not None else "")
        strengths, kws = _match_colmayor_strengths(item)
        raw_status = getattr(item, "status", "") or ""
        sheet.append(
            [
                _clean_plain_text(getattr(item, "title", "") or ""),
                _clean_plain_text(getattr(item, "entity", "") or ""),
                _localize_country_es(getattr(item, "country", "") or ""),
                _BADGE_LABEL_ES.get(raw_status, raw_status),
                _iso_date(getattr(item, "open_date", None)),
                _iso_date(getattr(item, "close_date", None)),
                amount_text,
                amount_val,
                _clean_summary_text(item, max_len=1200),
                " | ".join(str(s["label"]) for s in strengths),
                ", ".join(kws),
                getattr(item, "official_url", None) or "",
                getattr(item, "sector", None) or "",
            ]
        )
        row_idx = sheet.max_row
        row_fill = fills.get(getattr(item, "status", ""))
        for cell in sheet[row_idx]:
            if row_fill is not None:
                cell.fill = row_fill
            cell.font = Font(name="Calibri", size=10)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        url_cell = sheet.cell(row=row_idx, column=url_col_idx)
        if getattr(item, "official_url", None):
            # openpyxl accepts a plain target string at runtime; its stub only
            # declares the Hyperlink object.
            cast(Any, url_cell).hyperlink = item.official_url
            url_cell.font = Font(name="Calibri", size=10, color="0A58A5", underline="single")
    widths = [40, 24, 14, 12, 12, 12, 18, 14, 48, 28, 24, 30, 16]
    for idx, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(idx)].width = width
    sheet.auto_filter.ref = f"A4:{last_col}{sheet.max_row}"
    sheet.freeze_panes = "A5"
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


# ── Institutional brand: Colegio Mayor de Antioquia ────────────────────
# Tokens Manual de Identidad V7 (IU Colegio Mayor de Antioquia).

_BRAND_PRIMARY = "#018383"
_BRAND_SECONDARY = "#00AEAC"
_BRAND_ACCENT = "#015b5c"
_BRAND_DARK = "#172139"
_BRAND_GOLD = "#fea101"
_BRAND_ORANGE = "#E9901E"
_BRAND_LIME = "#B4C42C"
_BRAND_BG = "#E8EEED"
_BRAND_BAR = "#172139"
_BRAND_FONT = '"Montserrat", "Calibri", "Segoe UI", system-ui, sans-serif'

_EMBEDDED_LOGO_B64 = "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"


def _load_brand_logo() -> tuple[str, str]:
    """Load the transparent Colmayor horizontal lockup for the membrete.

    The horizontal lockup is the institutional logo the reports must show. The
    64x64 favicon stays as a fallback only: scaled to navbar height it reads as
    a different (wrong) shield, and it used to win simply by being first.
    """
    try:
        import base64
        from pathlib import Path

        brand_dir = Path(__file__).resolve().parent.parent / "assets" / "brand" / "colmayor"
        for filename in ("logo_horizontal.png", "favicon.png", "escudo.png"):
            logo_path = brand_dir / filename
            if logo_path.is_file():
                return base64.b64encode(logo_path.read_bytes()).decode("ascii"), "image/png"
    except Exception:
        pass
    return _EMBEDDED_LOGO_B64, "image/png"


_LOGO_B64, _LOGO_MIME = _load_brand_logo()

_LOGO_IMG = (
    f'<img src="data:{_LOGO_MIME};base64,{_LOGO_B64}" '
    f'alt="Colegio Mayor de Antioquia" '
    f'style="height:48px;width:auto;max-width:230px;object-fit:contain;" />'
)


# Badge labels in Spanish (visual localization; classes keep English keys).
_BADGE_LABEL_ES = {
    "open": "Abierta",
    "closing_soon": "Por cerrar",
    "closed": "Cerrada",
    "unknown": "Sin validar",
    "draft": "Borrador",
    "archived": "Archivada",
}


# ── T5 sector-grouped report ─────────────────────────────────────────────
# Helpers are pure string/ordering logic (no I/O, no network). A row counts
# as sectorized only when ``sector`` is a non-empty string, so
# pre-migration rows (``None``/missing) and non-string stand-ins keep the
# legacy flat output byte-identical (compat pin).


def _sector_of(item: object) -> str | None:
    sector = getattr(item, "sector", None)
    if isinstance(sector, str) and sector.strip():
        return sector.strip()
    return None


def _folded_sector_lookup() -> dict[str, str]:
    """Folded label -> canonical taxonomy label (first taxonomy entry wins)."""
    lookup: dict[str, str] = {}
    for sector in SECTOR_TAXONOMY_V1:
        lookup.setdefault(_fold_accents(sector), sector)
    return lookup


_SECTOR_BY_FOLDED = _folded_sector_lookup()


def _canonical_sector(label: str) -> str:
    """Map a raw sector label onto ``SECTOR_TAXONOMY_V1`` (accent-tolerant).

    Falsy input is handled by callers (they bucket it as ``otros``);
    unknown non-empty labels are kept verbatim and ordered just before
    ``otros`` by :func:`_sector_order_key`.
    """
    if label in SECTOR_TAXONOMY_V1:
        return label
    return _SECTOR_BY_FOLDED.get(_fold_accents(label), label)


def _sector_order_key(sector: str) -> tuple[int, str]:
    """Taxonomy order with ``otros`` strictly last; unknown labels before it."""
    if sector == "otros":
        return (2, "")
    if sector in SECTOR_TAXONOMY_V1:
        return (0, f"{SECTOR_TAXONOMY_V1.index(sector):02d}")
    return (1, sector)


# ── Operational-priority layer (Opcion B) ─────────────────────────────────
# Small reports (<= _OP_COMPACT_THRESHOLD items) keep the legacy full-card
# layout untouched; large reports switch to: sticky priority bar + alert with
# the next closings + hot cards for urgent items + dense 1-row-per-item
# tables + collapsed unvalidated backlog. No network (system font stack).

_OP_COMPACT_THRESHOLD = 12
_OP_URGENT_DAYS = 15
_OP_HOT_MAX = 24
_OP_DENSE_MAX = 500
_OP_BACKLOG_MAX = 100


def _op_today(now=None):
    from datetime import date as _date

    try:
        return (now or now_bogota()).date()
    except Exception:
        return _date.today()


def _days_to_close(item: object, today) -> int | None:
    close = getattr(item, "close_date", None)
    if close is None:
        return None
    try:
        return (close.date() - today).days
    except Exception:
        return None


def _is_urgent(item: object, today) -> bool:
    status = getattr(item, "status", None) or OpportunityStatus.unknown.value
    if status == OpportunityStatus.closed.value:
        return False
    if status == OpportunityStatus.closing_soon.value:
        return True
    days = _days_to_close(item, today)
    return days is not None and 0 <= days <= _OP_URGENT_DAYS


def _partition_operational(opportunities: list, today):
    """Split into (urgent, validated_rest, unvalidated) preserving input order."""
    unknown = OpportunityStatus.unknown.value
    unvalidated = [i for i in opportunities if (getattr(i, "status", None) or unknown) == unknown]
    validated = [i for i in opportunities if (getattr(i, "status", None) or unknown) != unknown]
    urgent = [i for i in validated if _is_urgent(i, today)]
    urgent_ids = {id(i) for i in urgent}
    rest = [i for i in validated if id(i) not in urgent_ids]

    def _rest_key(item):
        days = _days_to_close(item, today)
        if days is not None and days >= 0:
            return (0, days, "")
        return (1, 10_000, str(getattr(item, "title", "")))

    urgent.sort(
        key=lambda i: (
            _days_to_close(i, today) if _days_to_close(i, today) is not None else 10_000,
            str(getattr(i, "title", "")),
        )
    )
    rest.sort(key=_rest_key)
    return urgent, rest, unvalidated


def _op_bar_html(urgent_n: int, validated_n: int, unvalidated_n: int, total: int) -> str:
    return f"""<div class="op-bar" role="navigation" aria-label="Prioridades del reporte">
      <span class="op-pill op-pill--red">Por cerrar &middot; {urgent_n}</span>
      <span class="op-pill op-pill--amber">Validadas &middot; {validated_n}</span>
      <span class="op-pill">Sin validar &middot; {unvalidated_n}</span>
      <span class="op-total">{total} en total</span>
    </div>"""


def _op_alert_html(urgent: list, unvalidated_n: int) -> str:
    if urgent:
        _shown = urgent[:8]
        items = "".join(
            "<li><strong>{}</strong> — cierra {}</li>".format(
                safe_escape(repair_mojibake(getattr(i, "title", "Sin título"))),
                safe_escape(_iso_date(getattr(i, "close_date", None))) or "pronto",
            )
            for i in _shown
        )
        _more = (
            f'<p class="note"><a href="#oportunidades">'
            f"Ver las {len(urgent)} priorizadas abajo &darr;</a></p>"
            if len(urgent) > len(_shown)
            else ""
        )
        return (
            f'<div class="op-alert"><h3>Hoy: {len(urgent)} vencen en '
            f"&le;{_OP_URGENT_DAYS} d&iacute;as — asignar responsable</h3><ul>{items}</ul>{_more}</div>"
        )
    if unvalidated_n:
        return (
            '<div class="op-alert op-alert--calm"><h3>Sin urgencias con fecha: el backlog es la prioridad</h3>'
            f"<p>{unvalidated_n} registros sin validar colapsados al final. Curadur&iacute;a antes que difusi&oacute;n.</p></div>"
        )
    return ""


def _dense_row_html(item: object) -> str:
    url = getattr(item, "official_url", None) or getattr(item, "application_url", None) or "#"
    title = safe_escape(repair_mojibake(getattr(item, "title", "Sin título")))
    link = (
        f'<a href="{safe_escape(url)}" target="_blank" rel="noopener noreferrer">{title}</a>'
        if url != "#"
        else title
    )
    close = getattr(item, "close_date", None)
    close_txt = safe_escape(close.date().isoformat()) if close else "—"
    raw = getattr(item, "funding_amount_raw", "") or ""
    val = getattr(item, "funding_amount_value", None)
    amount = raw if raw else (f"{val:,.0f}".replace(",", ".") if val is not None else "—")
    return (
        f"<tr><td>{link}</td><td>{safe_escape(getattr(item, 'country', '') or '')}</td>"
        f'<td class="num">{close_txt}</td><td>{safe_escape(amount) if amount else "—"}</td></tr>'
    )


def _dense_table_html(items: list) -> str:
    rows = "\n".join(_dense_row_html(i) for i in items)
    note = ""
    # Todo completo: sin tope, la tabla trae todo
    return (
        '<div class="dense-wrap"><table class="dense-table">'
        "<thead><tr><th>Convocatoria</th><th>Pa&iacute;s</th><th>Cierre</th><th>Monto</th></tr></thead>"
        f"<tbody>{rows or '<tr><td colspan="4">Sin registros.</td></tr>'}</tbody></table>{note}</div>"
    )


def _op_backlog_html(unvalidated: list) -> str:
    """Anexo A: backlog completo como tabla (titulo + entidad + enlace)."""
    if not unvalidated:
        return ""
    from collections import Counter as _Counter
    from urllib.parse import urlparse as _up2

    def _short_link(u: str) -> str:
        try:
            parts = _up2(u)
            net = (parts.netloc or "").replace("www.", "")
            segs = [seg for seg in parts.path.split("/") if seg]
            tail = segs[-1] if segs else ""
            if len(tail) > 32:
                tail = tail[:32] + "…"
            return f"{net}/…/{tail}" if tail else net
        except Exception:
            return "enlace"

    top = _Counter(
        repair_mojibake(getattr(i, "entity", "") or "Sin entidad") for i in unvalidated
    ).most_common(5)
    top_txt = " &middot; ".join(f"{safe_escape(n)} ({c})" for n, c in top)
    rows = "".join(
        "<tr><td>{t}</td><td>{e}</td><td>{l}</td></tr>".format(
            t=safe_escape(repair_mojibake(getattr(i, "title", "Sin título"))),
            e=safe_escape(repair_mojibake(getattr(i, "entity", "") or "—")),
            l=(
                f'<a href="{safe_escape(u)}" target="_blank" rel="noopener noreferrer">'
                f"{safe_escape(_short_link(u))}</a>"
                if (u := (getattr(i, "official_url", None) or getattr(i, "application_url", None)))
                else "—"
            ),
        )
        for i in unvalidated
    )
    return (
        f'<section class="section" id="anexo">'
        f'<h2 class="section-title">Anexo A &middot; Backlog sin validar'
        f'<span class="count">{len(unvalidated)} registros</span></h2>'
        f'<p class="section__subtitle" style="margin:0 0 12px;color:var(--muted);font-size:12px;">Top fuentes: {top_txt}</p>'
        f'<div class="dense-wrap"><table class="annex-table editorial-table">'
        f'<thead><tr><th style="width:52%;">Convocatoria</th><th style="width:28%;">Entidad</th><th style="width:20%;">Enlace</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div></section>"
    )


def _op_css() -> str:
    return """
/* ── Operational priority layer & Editorial Membrete V7 ── */
section[id]{scroll-margin-top:84px}
.op-bar {
  position: sticky; top: 8px; z-index: 20;
  max-width: 1120px; margin: 0 auto 16px;
  display: flex; gap: 10px; align-items: center; flex-wrap: wrap;
  background: var(--brandbar); color: #fff;
  border-radius: 10px; padding: 11px 18px;
  box-shadow: 0 6px 20px rgba(23,33,57,0.18);
}
.op-pill { display: inline-block; padding: 5px 12px; border-radius: 999px; font-size: 0.76rem; font-weight: 700; background: rgba(255,255,255,0.12); color: #e2e8f0; border: 1px solid rgba(255,255,255,0.2); white-space: nowrap; }
.op-pill--red { background: #fef2f2; color: #991b1b; border-color: #fecaca; }
.op-pill--amber { background: #fffbeb; color: #92400e; border-color: #fde68a; }
.op-total { margin-left: auto; font-size: 0.78rem; color: #B4C42C; font-weight: 700; }
.op-alert { background: linear-gradient(90deg, #FFF7ED, #ffffff); border: 1px solid #fed7aa; border-left: 4px solid var(--orange); border-radius: 0 8px 8px 0; padding: 14px 18px; margin: 18px 0; }
.op-alert--calm { background: linear-gradient(90deg, #F2F7F7, #ffffff); border-color: var(--border); border-left-color: var(--primary); }
.op-alert h3 { margin: 0; font-size: 0.92rem; color: var(--dark); }
.op-alert ul { margin: 8px 0 0; padding-left: 18px; font-size: 0.84rem; color: var(--text); }
.op-alert p { margin: 6px 0 0; font-size: 0.84rem; color: var(--muted); }
.dense-wrap { overflow-x: auto; }
.dense-table { width: 100%; border-collapse: collapse; font-size: 0.83rem; }
.dense-table th { text-align: left; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.05em; color: #fff; padding: 10px 12px; background: var(--primary); border-bottom: 2px solid var(--accent); }
.dense-table td { padding: 9px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }
.dense-table tr:hover td { background: #EFF6F6; }
.dense-table td.num { font-family: ui-monospace, "JetBrains Mono", Menlo, monospace; white-space: nowrap; }
table.editorial-table { width: 100%; border-collapse: collapse; margin-bottom: 22px; font-size: 12px; }
table.editorial-table th {
  background: var(--primary); color: #fff; text-align: left;
  padding: 10px 12px; font-weight: 700; font-size: 11.5px;
  letter-spacing: .03em; text-transform: none; border-bottom: 2px solid var(--accent);
}
table.editorial-table td {
  padding: 10px 12px; border-bottom: 1px solid var(--border);
  vertical-align: top; line-height: 1.45;
}
table.editorial-table tr:nth-child(even) td { background: #F8FAFA; }
table.editorial-table tr:hover td { background: #EFF6F6; }

/* ── Redesigned DIV card layout (complete summary per call) ── */
.opp-list { display: flex; flex-direction: column; gap: 14px; margin-bottom: 22px; }
.opp-card {
  background: #ffffff; border: 1px solid var(--border);
  border-left: 4px solid var(--primary); border-radius: 10px;
  padding: 16px 20px; transition: border-color 0.15s ease, box-shadow 0.15s ease;
  break-inside: avoid;
}
.opp-card:hover { border-color: var(--secondary); box-shadow: 0 4px 14px rgba(16,129,129,0.08); }
.opp-card--urgent { border-left-color: var(--orange); background: #FFFCFA; }
.opp-card__header {
  display: flex; justify-content: space-between; align-items: flex-start;
  gap: 14px; flex-wrap: wrap;
}
.opp-card__heading { flex: 1 1 220px; min-width: 0; }
.opp-card__controls {
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap; flex-shrink: 0; max-width: 100%;
}
.opp-title { font-weight: 800; color: var(--dark); font-size: 14.5px; line-height: 1.35; margin-bottom: 4px; display: block; overflow-wrap: anywhere; word-break: break-word; }
.opp-title a:hover { color: var(--primary); text-decoration: underline; }
.opp-entity { font-size: 12px; color: var(--accent); font-weight: 600; display: block; overflow-wrap: anywhere; }
.opp-card__meta-grid {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px; margin-top: 12px;
}
.opp-card__meta-box {
  background: #F7F9F8; border: 1px solid var(--border);
  border-radius: 7px; padding: 8px 11px; min-width: 0;
}
.opp-card__meta-label {
  display: block; font-size: 10px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.06em; color: var(--muted); margin-bottom: 2px;
}
.opp-card__meta-val {
  display: block; font-size: 12px; font-weight: 700; color: var(--dark);
  overflow-wrap: anywhere;
}
.opp-card__meta-val--amount { color: var(--accent); }
.opp-card__summary {
  margin-top: 12px; padding: 12px 15px;
  background: #FBFDFD; border: 1px solid #E2ECEB;
  border-left: 3px solid var(--secondary); border-radius: 0 8px 8px 0;
}
.opp-meta {
  font-size: 12.8px; color: #1e293b; line-height: 1.62;
  white-space: normal; overflow-wrap: anywhere; word-break: break-word;
}
.opp-meta strong { color: var(--dark); font-weight: 700; }
.opp-card__details {
  margin-top: 10px; display: grid; grid-template-columns: repeat(auto-fit, minmax(min(240px, 100%), 1fr));
  gap: 8px 14px; font-size: 11.5px; color: #334155;
  padding: 8px 12px; background: #F8FAFC; border-radius: 6px; border: 1px dashed var(--border);
}
.opp-card__details > div { min-width: 0; overflow-wrap: anywhere; word-break: break-word; }
.opp-card__details strong { color: var(--dark); }
.tag-row { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 11px; align-items: center; }
.cm-tag {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 3px 9px; border-radius: 999px;
  font-size: 10.5px; font-weight: 700; letter-spacing: 0.02em;
  border: 1px solid transparent; white-space: nowrap;
}
.kw-tag {
  display: inline-block; padding: 2px 8px; border-radius: 4px;
  font-size: 10.5px; font-weight: 600;
  background: #F1F5F9; color: #475569; border: 1px solid #E2E8F0;
  white-space: nowrap;
}
.filter-bar {
  background: #F7F9F8; border: 1px solid var(--border); border-top: 3px solid var(--primary);
  border-radius: 10px; padding: 14px 16px; margin: 16px 0 22px;
  display: flex; flex-direction: column; gap: 11px;
}
.filter-bar__top { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.filter-bar__search {
  flex: 1 1 260px; max-width: 440px; min-height: 34px;
  padding: 6px 12px; border: 1px solid var(--border); border-radius: 7px;
  font-size: 12px; font-family: inherit; color: var(--dark); background: #fff;
}
.filter-bar__search:focus, .filter-select:focus { outline: 2px solid var(--secondary); border-color: var(--primary); }
.filter-bar__label { font-size: 11px; font-weight: 800; color: var(--dark); text-transform: uppercase; letter-spacing: 0.06em; margin-right: 4px; }
.filter-bar__count { font-size: 12px; font-weight: 700; color: var(--primary); margin-left: auto; }
.filter-reset-btn {
  cursor: pointer; border: 1px solid #fca5a5; background: #fef2f2; color: #991b1b;
  border-radius: 7px; padding: 5px 11px; font-size: 11px; font-weight: 700; font-family: inherit;
}
.filter-reset-btn:hover { background: #fee2e2; }
.filter-bar__controls {
  display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 9px;
}
.filter-field { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.filter-field label {
  font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted);
}
.filter-select {
  width: 100%; min-width: 0; min-height: 32px; padding: 4px 8px;
  border: 1px solid var(--border); border-radius: 7px; background: #fff;
  color: var(--dark); font-size: 11.5px; font-weight: 600; font-family: inherit;
}
.filter-bar__pills { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.filter-bar__active { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.filter-bar__active-label { font-size: 10.5px; font-weight: 700; color: var(--muted); margin-right: 2px; }
.active-chip {
  cursor: pointer; display: inline-flex; align-items: center; gap: 5px;
  padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; font-family: inherit;
  background: rgba(16,129,129,0.12); color: var(--accent); border: 1px solid rgba(16,129,129,0.35);
}
.active-chip:hover { background: rgba(16,129,129,0.22); }
.empty-filter-state {
  text-align: center; padding: 28px 20px; margin: 14px 0 24px;
  background: #F8FAFA; border: 1px dashed var(--border); border-radius: 10px;
}
.empty-filter-state p { margin: 0 0 12px; font-size: 13.5px; font-weight: 600; color: var(--dark); }
.cm-tag, .kw-tag { cursor: pointer; }
.filter-btn {
  cursor: pointer; border: 1px solid var(--border); background: #fff;
  color: var(--dark); border-radius: 999px; padding: 4px 10px;
  font-size: 11px; font-weight: 600; font-family: inherit;
  transition: all 0.12s ease;
}
.filter-btn:hover { border-color: var(--primary); color: var(--primary); }
.filter-btn.is-active { background: var(--primary); color: #fff; border-color: var(--primary); }
.opp-row.is-hidden, tr.is-hidden, .is-hidden { display: none !important; }
.opp-date-open { display: block; font-size: 10.5px; color: var(--muted); white-space: nowrap; }
.opp-date-close { display: block; font-size: 11.5px; color: var(--dark); margin-top: 2px; white-space: nowrap; }
.btn-link {
  display: inline-block; padding: 5px 11px; border-radius: 5px;
  background: var(--primary); color: #fff; text-decoration: none;
  font-size: 11px; font-weight: 700; white-space: nowrap;
}
.btn-link:hover { background: var(--accent); }
.btn-link--secondary { background: #F2F7F7; color: var(--accent); border: 1px solid var(--border); }
.btn-link--secondary:hover { background: #E2ECEB; }
@media (max-width: 900px) {
  .opp-card__meta-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .filter-bar__controls { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 760px) {
  .op-total { margin-left: 0; }
  .op-bar { padding: 10px 12px; gap: 6px; }
  .op-pill { white-space: normal; }
  .shell { padding: 0 14px 32px; }
  .toc { grid-template-columns: 1fr; }
  .opp-card__details { grid-template-columns: 1fr; }
  .cm-tag, .kw-tag { white-space: normal; word-break: break-word; }
  .filter-bar__search { max-width: 100%; width: 100%; }
  .filter-bar__count { margin-left: 0; }
}
@media (max-width: 560px) {
  .opp-card__meta-grid { grid-template-columns: 1fr; }
  .filter-bar__controls { grid-template-columns: 1fr; }
  .opp-card { padding: 14px; }
}
@media print { .op-bar, .filter-bar, .empty-filter-state { display: none; } .opp-card { box-shadow: none !important; break-inside: avoid; } }
@media (max-width: 760px) { .op-total { margin-left: 0; } }
/* -- Institutional print layer (Manual V7) -- */
.print-cover{display:none}
.print-url{display:none}
.toc{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(2,1fr);gap:6px 24px}
.toc li{padding:8px 4px;border-bottom:1px solid var(--border);font-size:.88rem}
.toc a{color:var(--primary);font-weight:700;text-decoration:none}
.toc a:hover{text-decoration:underline}
.inst-footer{
  margin-top:48px;padding-top:16px;border-top:1px solid var(--border);
  display:flex;justify-content:space-between;align-items:center;
  font-size:10.5px;color:var(--muted);gap:12px;flex-wrap:wrap;
}
.inst-footer strong{color:var(--primary)}
.annex-table{width:100%;border-collapse:collapse;font-size:.82rem}
.annex-table th{background:var(--primary);color:#fff;text-align:left;padding:9px 12px;font-size:11.5px;letter-spacing:.03em;border-bottom:2px solid var(--accent)}
.annex-table td{border-bottom:1px solid var(--border);padding:8px 12px;vertical-align:top}
.annex-table td a{color:var(--primary);font-weight:600}
@media print{.print-cover{display:block;page-break-after:always}.print-cover .cover-inner{background:var(--brandbar);color:#fff;border-radius:16px;padding:56px 40px;text-align:center}.print-cover .cover-logo{display:inline-block;background:#fff;border-radius:12px;padding:10px 18px;margin:0 auto 18px}.print-url{display:block;font-size:.7rem;color:#52617a;margin-top:6px;word-break:break-all}.toc{grid-template-columns:1fr}}"""


def generate_report_html_by_sector(
    title: str, organization: object, opportunities: list[Opportunity]
) -> str:
    """Alias of :func:`generate_report_html` (sector grouping is built in)."""
    return generate_report_html(title, organization, opportunities)


def generate_report_html(title: str, organization: object, opportunities: list[Opportunity]) -> str:
    """Generate a rich HTML report for an organization's opportunities.

    The ``organization`` argument is duck-typed: it must have a ``name`` attribute.
    """
    org_name = repair_mojibake(getattr(organization, "name", "Organización"))
    # Deduplicate large live catalogs by (title, entity, close_date), keeping richest row.
    if len(opportunities) > _OP_COMPACT_THRESHOLD:
        deduped: dict[tuple[str, str, str], tuple[int, Opportunity]] = {}
        order_keys: list[tuple[str, str, str]] = []
        for opp in opportunities:
            k_title = repair_mojibake(getattr(opp, "title", "") or "").strip().lower()
            k_entity = repair_mojibake(getattr(opp, "entity", "") or "").strip().lower()
            k_close = _iso_date(getattr(opp, "close_date", None))
            key = (k_title, k_entity, k_close)
            richness = (
                (
                    4
                    if (
                        getattr(opp, "funding_amount_raw", None)
                        or getattr(opp, "funding_amount_value", None) is not None
                    )
                    else 0
                )
                + (2 if getattr(opp, "open_date", None) else 0)
                + (1 if getattr(opp, "sector", None) else 0)
                + min(len((getattr(opp, "summary", "") or "").strip()), 200) // 50
            )
            if key not in deduped:
                deduped[key] = (richness, opp)
                order_keys.append(key)
            elif richness > deduped[key][0]:
                deduped[key] = (richness, opp)
        opportunities = [deduped[k][1] for k in order_keys]

    total = len(opportunities)
    open_count = sum(1 for item in opportunities if item.status == OpportunityStatus.open.value)
    closing_soon_count = sum(
        1 for item in opportunities if item.status == OpportunityStatus.closing_soon.value
    )
    closed_count = sum(1 for item in opportunities if item.status == OpportunityStatus.closed.value)
    unknown_count = sum(
        1 for item in opportunities if item.status == OpportunityStatus.unknown.value
    )
    with_source = sum(1 for item in opportunities if item.source_id)
    with_summary = sum(
        1
        for item in opportunities
        if (item.summary or "").strip() or (item.description or "").strip()
    )
    with_amount = sum(
        1
        for item in opportunities
        if (
            (
                _localize_amount_es(getattr(item, "funding_amount_raw", None))
                and len(_localize_amount_es(getattr(item, "funding_amount_raw", None))) <= 60
            )
            or (
                getattr(item, "funding_amount_value", None) is not None
                and float(item.funding_amount_value or 0) > 0
            )
        )
    )
    with_date = sum(1 for item in opportunities if item.close_date)
    _country_counts: dict[str, int] = {}
    for item in opportunities:
        _c_label = _localize_country_es(getattr(item, "country", None))
        if getattr(item, "country", None) and _c_label:
            _country_counts[_c_label] = _country_counts.get(_c_label, 0) + 1
    _category_counts: dict[str, int] = {}
    for item in opportunities:
        for _cat in getattr(item, "categories", None) or []:
            _cat_es = _localize_category_es(_cat)
            if _cat_es:
                _category_counts[_cat_es] = _category_counts.get(_cat_es, 0) + 1
    top_countries = sorted(_country_counts.items(), key=lambda entry: (-entry[1], entry[0]))[:6]
    top_categories = sorted(_category_counts.items(), key=lambda entry: (-entry[1], entry[0]))[:6]

    # Operational-priority partition (Opcion B). Computed once, reused below.
    _op_today_val = _op_today()
    _urgent, _rest, _unvalidated = _partition_operational(opportunities, _op_today_val)
    _is_compact = total > _OP_COMPACT_THRESHOLD
    if _is_compact:

        def _relevance_key(item: Opportunity):
            strengths, _ = _match_colmayor_strengths(item)
            has_amt = (
                1
                if (
                    (getattr(item, "funding_amount_raw", None) or "").strip()
                    or getattr(item, "funding_amount_value", None) is not None
                )
                else 0
            )
            has_open = 1 if getattr(item, "open_date", None) else 0
            low_title = (getattr(item, "title", "") or "").lower()
            low_sum = (getattr(item, "summary", "") or "").lower()
            is_proc = (
                1
                if (
                    "eu procurement notice" in low_sum
                    or any(
                        w in low_title
                        for w in (
                            "rfq",
                            "invitation to bid",
                            "request for quotation",
                            "request for eoi",
                        )
                    )
                )
                else 0
            )
            days = _days_to_close(item, _op_today_val)
            day_rank = days if (days is not None and days >= 0) else 10_000
            return (
                is_proc,
                0 if strengths else 1,
                -has_amt,
                -has_open,
                day_rank,
                str(getattr(item, "title", "")),
            )

        _urgent.sort(key=_relevance_key)
        _rest.sort(key=_relevance_key)
    _op_bar = _op_bar_html(len(_urgent), total - len(_unvalidated), len(_unvalidated), total)
    _op_alert = _op_alert_html(_urgent, len(_unvalidated))

    def _display_amount(item: Opportunity) -> str:
        raw = _localize_amount_es(getattr(item, "funding_amount_raw", None))
        if (
            raw
            and len(raw) <= 60
            and _AMOUNT_HAS_DIGIT_RE.search(raw)
            and not _AMOUNT_DOLLAR_LETTER_RE.match(raw)
            and raw.lower() not in ("none", "\u2014", "-", "n/a", "")
        ):
            return raw
        val = getattr(item, "funding_amount_value", None)
        if val is not None:
            try:
                fval = float(val)
                if fval <= 0:
                    return ""
                cur = (getattr(item, "funding_amount_currency", None) or "").strip()
                formatted = f"{fval:,.0f}".replace(",", ".")
                return f"{cur} {formatted}".strip()
            except (TypeError, ValueError):
                return ""
        return ""

    def _format_amount(item: Opportunity) -> str:
        if item.funding_amount_raw:
            return _localize_amount_es(item.funding_amount_raw)
        if item.funding_amount_value is not None:
            return f"{item.funding_amount_value:,.0f}".replace(",", ".")
        return ""

    def _link_for(item: Opportunity) -> str:
        return item.official_url or item.application_url or "#"

    from app.services.validation import (
        is_public_http_url,
    )  # lazy: avoid heavy import at module level

    def _rich_summary(item: Opportunity) -> str:
        """Return complete clean summary text using the shared cleaner."""
        return _clean_summary_text(item, max_len=1600)

    def _strength_tags_html(item: Opportunity) -> tuple[str, list[str]]:
        strengths, kw_tags = _match_colmayor_strengths(item)
        pills: list[str] = []
        strength_keys: list[str] = []
        for s_info in strengths:
            s_key = str(s_info["key"])
            strength_keys.append(s_key)
            pills.append(
                f'<span class="cm-tag" style="background:{s_info["bg"]};color:{s_info["fg"]};border-color:{s_info["border"]};" '
                f'title="{safe_escape(str(s_info["faculty"]))}">{safe_escape(str(s_info["label"]))}</span>'
            )
        seen_kw = {k.lower() for k in kw_tags}
        for topic in getattr(item, "topics", None) or []:
            if len(kw_tags) >= 5:
                break
            t_clean = _clean_plain_text(str(topic)).lstrip("#").lower()
            if t_clean and t_clean not in seen_kw:
                seen_kw.add(t_clean)
                kw_tags.append(t_clean)
        for kw in kw_tags[:5]:
            pills.append(f'<span class="kw-tag">#{safe_escape(kw)}</span>')
        if not pills and getattr(item, "categories", None):
            for cat in item.categories[:3]:
                cat_es = _localize_category_es(cat)
                if cat_es:
                    pills.append(f'<span class="chip">{safe_escape(cat_es)}</span>')
        if not pills:
            sec_raw = _clean_plain_text(getattr(item, "sector", None) or "")
            fallback_chip = sec_raw.capitalize() if sec_raw else "Oportunidad vigente"
            pills.append(f'<span class="chip">{safe_escape(fallback_chip)}</span>')
        html_out = f'<div class="tag-row">{"".join(pills)}</div>'
        return html_out, strength_keys

    def _card_html(item: Opportunity) -> str:
        body_text = _rich_summary(item)
        has_summary = bool(body_text)
        has_close = bool(item.close_date)
        entity_str = safe_escape(repair_mojibake(item.entity or ""))
        domain_str = ""
        url = _link_for(item)
        if url and url != "#":
            try:
                from urllib.parse import urlparse as _up

                domain_str = _up(url).netloc.replace("www.", "")
            except Exception:
                pass
        chips, _ = _strength_tags_html(item)
        show_domain = (
            (not has_summary)
            and domain_str
            and (not entity_str or entity_str in ("Findeter", "Universidad de los Andes"))
        )
        _status_key = item.status or "unknown"
        _badge_label = _BADGE_LABEL_ES.get(_status_key, _status_key.replace("_", " "))
        _title_esc = safe_escape(repair_mojibake(item.title or "Sin t\u00edtulo"))
        _title_attr = _title_esc.replace('"', "&quot;")
        _body_attr = safe_escape(body_text).replace('"', "&quot;") if has_summary else ""
        _close_txt = _iso_date(item.close_date) if has_close else "\u2014"
        _amount_txt = _display_amount(item) or "No disponible"
        return f"""
        <article class="story-card{" story-card--compact" if not has_summary else ""}">
          <div class="story-card__top">
            <span class="badge badge--{safe_escape(_status_key)}">{safe_escape(_badge_label)}</span>
            <span class="story-card__country">{safe_escape(_localize_country_es(item.country or ""))}</span>
          </div>
          <h3 class="story-card__title" title="{_title_attr}">{f'<a href="{safe_escape(url)}" target="_blank" rel="noopener noreferrer">{_title_esc}</a>' if url != "#" else _title_esc}</h3>
          {f'<p class="story-card__body" title="{_body_attr}">{safe_escape(body_text)}</p>' if has_summary else ""}
          {chips}
          <div class="story-card__foot">
          <div class="story-card__meta-grid">
            <div class="story-card__metaitem" title="{entity_str}">
              <span class="story-card__label">{"Fuente" if show_domain else "Entidad"}</span>
              <span class="story-card__value">{entity_str if not show_domain else domain_str}</span>
            </div>
            <div class="story-card__metaitem" title="{safe_escape(_close_txt)}">
              <span class="story-card__label">Cierre</span>
              <span class="story-card__value">{safe_escape(_close_txt)}</span>
            </div>
            <div class="story-card__metaitem" title="{safe_escape(_amount_txt)}">
              <span class="story-card__label">Monto</span>
              <span class="story-card__value">{safe_escape(_amount_txt)}</span>
            </div>
          </div>
          <div class="story-card__actions">
            {f'<a class="btn" href="{safe_escape(url)}" target="_blank" rel="noopener noreferrer">Ver convocatoria</a>' if url != "#" else ""}
            {f'<a class="btn btn--outline" href="{safe_escape(item.application_url)}" target="_blank" rel="noopener noreferrer">Postular</a>' if item.application_url and is_public_http_url(item.application_url) and item.application_url != url else ""}
          </div>
          {f'<div class="print-url"><strong>Enlace oficial:</strong> {safe_escape(url)}</div>' if url != "#" else ""}
          </div>
        </article>
        """

    def _editorial_table_html(items: list[Opportunity]) -> str:
        """Render opportunities as full-width structured Propuesta 1 editorial div cards."""
        cards_html: list[str] = []
        for _card_idx, item in enumerate(items):
            url = _link_for(item)
            _entity_plain = (
                _clean_plain_text(getattr(item, "entity", "") or "") or "Entidad no identificada"
            )
            _country_plain = _localize_country_es(getattr(item, "country", "") or "Global")
            entity_str = safe_escape(_entity_plain)
            country_str = safe_escape(_country_plain)
            _status_key = getattr(item, "status", None) or "unknown"
            _badge_label = _BADGE_LABEL_ES.get(_status_key, _status_key.replace("_", " "))
            _title_raw = repair_mojibake(getattr(item, "title", None) or "Sin t\u00edtulo")
            _title_esc = safe_escape(_title_raw)
            _title_link = (
                f'<a href="{safe_escape(url)}" target="_blank" rel="noopener noreferrer">{_title_esc}</a>'
                if url != "#"
                else _title_esc
            )
            body_text = _rich_summary(item)
            _summary_html = (
                f'<div class="opp-card__summary">'
                f'<div class="opp-meta"><strong>Resumen:</strong> {safe_escape(body_text)}</div>'
                f"</div>"
            )
            _tags_html, _strength_keys = _strength_tags_html(item)
            _open = getattr(item, "open_date", None)
            _open_txt = _open.strftime("%d/%m/%Y") if _open else "Según publicación oficial"
            _close = getattr(item, "close_date", None)
            _close_txt = (
                _close.strftime("%d/%m/%Y") if _close else "Ventanilla abierta / consultar enlace"
            )
            _amount_val = _display_amount(item)
            _raw_amt_low = _clean_plain_text(
                getattr(item, "funding_amount_raw", None) or ""
            ).lower()
            _title_low = _clean_plain_text(_title_raw).lower()
            _ent_low = _clean_plain_text(getattr(item, "entity", "") or "").lower()
            if _amount_val:
                _amount_txt = _amount_val
            elif "$0" in _raw_amt_low or any(
                w in _title_low
                for w in ("hackathon", "curso", "course", "certificat", "sparkathon", "challenge")
            ):
                _amount_txt = "No monetario / Reconocimiento"
            elif "fapesp" in _ent_low:
                _amount_txt = "Según tabla oficial FAPESP"
            else:
                _amount_txt = "Consultar en términos oficiales"
            _sector_key = _canonical_sector(_sector_of(item) or "otros")
            _sector_raw = _clean_plain_text(getattr(item, "sector", None) or "")
            _sector_txt = _sector_raw.capitalize() if _sector_raw else "Multisectorial"
            _has_amount = "1" if _amount_val else "0"
            _has_close = "1" if _close else "0"
            _is_urgent_card = _is_urgent(item, _op_today_val)
            _days_raw = _days_to_close(item, _op_today_val)
            _days_val = str(_days_raw) if _days_raw is not None else "999999"
            _raw_fval = getattr(item, "funding_amount_value", None)
            try:
                _amt_sort_val = (
                    float(_raw_fval)
                    if (_raw_fval is not None and float(_raw_fval) > 0)
                    else (1.0 if _amount_val else 0.0)
                )
            except (TypeError, ValueError):
                _amt_sort_val = 1.0 if _amount_val else 0.0
            _elig_list = [
                _clean_plain_text(str(x))
                for x in (getattr(item, "eligible_applicants", None) or [])
                if _clean_plain_text(str(x))
            ]
            _req_list = [
                _clean_plain_text(str(x))
                for x in (getattr(item, "requirements", None) or [])
                if _clean_plain_text(str(x))
                and _clean_plain_text(str(x)).lower()
                not in ("mandatory requirements", "requirements", "requisitos")
            ]
            _detail_parts: list[str] = []
            if _elig_list:
                _detail_parts.append(
                    f"<div><strong>Elegibilidad:</strong> {safe_escape('; '.join(_elig_list[:2]))}</div>"
                )
            if _req_list:
                _detail_parts.append(
                    f"<div><strong>Requisitos:</strong> {safe_escape('; '.join(_req_list[:2]))}</div>"
                )
            _details_html = (
                f'<div class="opp-card__details">{"".join(_detail_parts)}</div>'
                if _detail_parts
                else ""
            )
            _actions = []
            if url != "#":
                _actions.append(
                    f'<a href="{safe_escape(url)}" target="_blank" rel="noopener noreferrer" class="btn-link">Ver convocatoria</a>'
                )
            app_url = getattr(item, "application_url", None)
            if app_url and is_public_http_url(app_url) and app_url != url:
                _actions.append(
                    f'<a href="{safe_escape(app_url)}" target="_blank" rel="noopener noreferrer" class="btn-link btn-link--secondary">Postular</a>'
                )
            _action_html = "".join(_actions)
            _print_url = (
                f'<div class="print-url"><strong>Enlace oficial:</strong> {safe_escape(url)}</div>'
                if url != "#"
                else ""
            )
            _topics_blob = " ".join(
                _clean_plain_text(str(t)) for t in (getattr(item, "topics", None) or [])
            )
            _search_blob = _fold_accents(
                f"{_clean_plain_text(_title_raw)} {_entity_plain} {_country_plain} "
                f"{body_text} {_sector_txt} {' '.join(_elig_list)} {' '.join(_req_list)} {_topics_blob}"
            )[:900]
            _title_fold = _fold_accents(_clean_plain_text(_title_raw))[:140]
            cards_html.append(
                f"""<div class="opp-card opp-row{" opp-card--urgent" if _is_urgent_card else ""}" data-strengths="{safe_escape(" ".join(_strength_keys))}" data-has-amount="{_has_amount}" data-has-close="{_has_close}" data-country="{safe_escape(_country_plain)}" data-sector="{safe_escape(_sector_key)}" data-entity="{safe_escape(_entity_plain)}" data-status="{safe_escape(_status_key)}" data-urgent="{"1" if _is_urgent_card else "0"}" data-days="{_days_val}" data-amount-val="{_amt_sort_val:.2f}" data-title="{safe_escape(_title_fold)}" data-orig-idx="{_card_idx}" data-search="{safe_escape(_search_blob).replace(chr(34), "&quot;")}">
          <div class="opp-card__header">
            <div class="opp-card__heading">
              <span class="opp-title">{_title_link}</span>
              <span class="opp-entity">{entity_str} &middot; {country_str}</span>
            </div>
            <div class="opp-card__controls">
              <span class="badge badge--{safe_escape(_status_key)}">{safe_escape(_badge_label)}</span>
              {_action_html}
            </div>
          </div>
          <div class="opp-card__meta-grid">
            <div class="opp-card__meta-box">
              <span class="opp-card__meta-label">Apertura</span>
              <span class="opp-card__meta-val opp-date-open">{safe_escape(_open_txt)}</span>
            </div>
            <div class="opp-card__meta-box">
              <span class="opp-card__meta-label">Cierre</span>
              <span class="opp-card__meta-val opp-date-close">{safe_escape(_close_txt)}</span>
            </div>
            <div class="opp-card__meta-box">
              <span class="opp-card__meta-label">Monto / Financiaci&oacute;n</span>
              <span class="opp-card__meta-val opp-card__meta-val--amount">{safe_escape(_amount_txt)}</span>
            </div>
            <div class="opp-card__meta-box">
              <span class="opp-card__meta-label">Sector</span>
              <span class="opp-card__meta-val">{safe_escape(_sector_txt)}</span>
            </div>
          </div>
          {_summary_html}
          {_details_html}
          {_tags_html}
          {_print_url}
        </div>"""
            )
        if not cards_html:
            return '<div class="opp-list"><div class="opp-card">No hay convocatorias para mostrar.</div></div>'
        return f'<div class="opp-list">\n{"".join(cards_html)}\n</div>'

    sectorized = any(_sector_of(item) for item in opportunities)
    if _is_compact and _urgent:
        _hot = list(_urgent)
    elif _is_compact:
        _hot = _rest[:12]
        _rest = _rest[12:]
    else:
        _hot = []
    featured = _hot if _is_compact else opportunities[:9]
    featured_cards = "\n".join(_card_html(item) for item in featured)
    all_cards = "\n".join(_card_html(item) for item in opportunities)

    def _sector_section_html(sector: str, items: list[Opportunity]) -> str:
        """One sector group: Propuesta 1 editorial table for large reports, cards for small."""
        count_label = "1 convocatoria" if len(items) == 1 else f"{len(items)} convocatorias"
        small_count_label = "1 oportunidad" if len(items) == 1 else f"{len(items)} oportunidades"
        amounts = [_format_amount(item) for item in items]
        top_amounts = [amount for amount in amounts if amount][:2]
        dates = sorted(item.close_date.date().isoformat() for item in items if item.close_date)[:2]
        summary_bits = []
        if top_amounts:
            summary_bits.append("Top montos: " + ", ".join(safe_escape(a) for a in top_amounts))
        if dates:
            summary_bits.append("Pr\u00f3ximos cierres: " + ", ".join(dates))
        summary = (
            f'<p class="sector-group__meta">{" &middot; ".join(summary_bits)}</p>'
            if summary_bits
            else ""
        )
        if _is_compact:
            return f"""<section class="sector-group" data-sector="{safe_escape(sector)}">
      <h2 class="section-title">
        Sector: {safe_escape(sector.capitalize())}
        <span class="sector-group__count count">{count_label}</span>
      </h2>
      {summary}
      {_editorial_table_html(items)}
    </section>"""
        cards = "\n".join(_card_html(item) for item in items)
        return f"""<section class="sector-group" data-sector="{safe_escape(sector)}">
      <div class="sector-group__head">
        <div class="sector-group__title-row">
          <h3 class="sector-group__title">{safe_escape(sector.capitalize())}</h3>
          <span class="sector-group__count">{small_count_label}</span>
        </div>
        {summary}
      </div>
      <div class="story-grid">
        {cards}
      </div>
    </section>"""

    if sectorized:
        groups: dict[str, list[Opportunity]] = {}
        for item in opportunities:
            groups.setdefault(_canonical_sector(_sector_of(item) or "otros"), []).append(item)
        if _is_compact:
            _dense_groups: dict[str, list[Opportunity]] = {}
            for item in _rest:
                _dense_groups.setdefault(_canonical_sector(_sector_of(item) or "otros"), []).append(
                    item
                )
            _dense_sections = []
            for _sec in sorted(_dense_groups, key=_sector_order_key):
                _items = _dense_groups[_sec]
                _dense_sections.append(_sector_section_html(_sec, _items))
            all_body = "\n".join(_dense_sections) + _op_backlog_html(_unvalidated)
        else:
            all_body = "\n".join(
                _sector_section_html(sector, groups[sector])
                for sector in sorted(groups, key=_sector_order_key)
            )
        sector_css = """
/* Propuesta 1 sector headings + compact metadata */
.sector-group { margin-top: 26px; }
.sector-group:first-child { margin-top: 0; }
.sector-group__head {
  margin-bottom: 14px; padding: 12px 16px;
  border: 1px solid var(--border); border-left: 4px solid var(--primary);
  border-radius: 8px; background: #F7F9F8;
}
.sector-group__title-row {
  display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap;
}
.sector-group__title { margin: 0; font-size: 1.05rem; font-weight: 700; color: var(--dark); text-transform: capitalize; }
.sector-group__count {
  display: inline-block; padding: 2px 10px; border-radius: 999px;
  font-size: 0.74rem; font-weight: 700; letter-spacing: 0.02em;
  background: rgba(16,129,129,0.1); color: var(--primary);
  border: 1px solid rgba(16,129,129,0.25); white-space: nowrap;
}
.sector-group__meta { margin: 0 0 10px; color: var(--muted); font-size: 11.5px; line-height: 1.5; }
@media print {
  .sector-group, .sector-group__head { box-shadow: none !important; break-inside: avoid; }
}"""
    else:
        if _is_compact:
            all_body = _editorial_table_html(_rest) + _op_backlog_html(_unvalidated)
        else:
            all_body = f"""<div class="story-grid">
      {all_cards or '<div class="story-card"><p class="story-card__body">No hay convocatorias disponibles.</p></div>'}
    </div>"""
        sector_css = ""
    if _is_compact:
        _stats_section = f"""<section class="stats-grid" aria-label="Indicadores">
  <div class="stat"><span>Total</span><strong>{total}</strong></div>
  <div class="stat"><span>Abiertas</span><strong>{open_count}</strong></div>
  <div class="stat"><span>Por cerrar</span><strong>{len(_urgent)}</strong></div>
  <div class="stat"><span>Sin validar</span><strong>{len(_unvalidated)}</strong></div>
</section>"""
        _hero_extra = (
            f" Priorizadas {len(_urgent)} urgentes en tabla ejecutiva, "
            f"{len(_rest)} clasificadas y {len(_unvalidated)} sin validar en anexo."
        )
        _dest_title = "Priorizadas \u2014 acci\u00f3n inmediata"
        _dest_sub = (
            "Convocatorias con cierre pr\u00f3ximo o prioridad operativa en formato editorial."
        )
        _todas_sub = f"{len(_rest)} validadas en tabla institucional"
        _featured_grid = _editorial_table_html(featured)
    else:
        _stats_section = f"""<section class="stats-grid" aria-label="Indicadores">
  <div class="stat"><span>Total</span><strong>{total}</strong></div>
  <div class="stat"><span>Abiertas</span><strong>{open_count}</strong></div>
  <div class="stat"><span>Por cerrar</span><strong>{closing_soon_count}</strong></div>
  <div class="stat"><span>Con fecha</span><strong>{with_date}</strong></div>
  <div class="stat"><span>Con fuente</span><strong>{with_source}</strong></div>
  <div class="stat"><span>Con resumen</span><strong>{with_summary}</strong></div>
  <div class="stat"><span>Con monto</span><strong>{with_amount}</strong></div>
  <div class="stat"><span>Sin validar</span><strong>{unknown_count}</strong></div>
</section>"""
        _hero_extra = ""
        _dest_title = "Convocatorias destacadas"
        _dest_sub = "Selecci\u00f3n editorial con las oportunidades m\u00e1s relevantes."
        _todas_sub = f"{total} oportunidades identificadas con enlace oficial"
        _featured_grid = f"""<div class="story-grid">
      {featured_cards or '<div class="story-card"><p class="story-card__body">No hay convocatorias para mostrar.</p></div>'}
    </div>"""
    cover_date = format_bogota(now_bogota())
    total_validated = total - len(_unvalidated)
    _hero_lead = (
        f"Consolidado oficial de fondos, subvenciones y oportunidades competitivas vigentes para {safe_escape(org_name)}. "
        f"Generado: {cover_date} (hora de Bogot&aacute;) &middot; {total} oportunidades identificadas.{_hero_extra}"
    )
    country_rows = "\n".join(
        f"<tr><td>{safe_escape(country)}</td><td><strong>{count}</strong></td></tr>"
        for country, count in top_countries
    )
    category_rows = "\n".join(
        f"<tr><td>{safe_escape(category)}</td><td><strong>{count}</strong></td></tr>"
        for category, count in top_categories
    )
    _strength_counts: dict[str, int] = {str(s["key"]): 0 for s in _COLMAYOR_STRENGTHS}
    for _item in opportunities:
        _ms, _ = _match_colmayor_strengths(_item)
        for _s in _ms:
            _k = str(_s["key"])
            _strength_counts[_k] = _strength_counts.get(_k, 0) + 1
    _strength_rows = "\n".join(
        f'<tr><td><span class="cm-tag" style="background:{s["bg"]};color:{s["fg"]};border-color:{s["border"]};">{safe_escape(str(s["label"]))}</span>'
        f' <span style="font-size:11px;color:#64748b;">({safe_escape(str(s["faculty"]))})</span></td>'
        f"<td><strong>{_strength_counts.get(str(s['key']), 0)}</strong></td></tr>"
        for s in _COLMAYOR_STRENGTHS
    )
    if _is_compact:
        _all_country_counts: dict[str, int] = {}
        _all_sector_counts: dict[str, int] = {}
        _all_entity_counts: dict[str, int] = {}
        _cnt_days7 = 0
        _cnt_days30 = 0
        _cnt_days60 = 0
        _cnt_gt15 = 0
        _cnt_nodate = 0
        for _opp in opportunities:
            _c_p = _localize_country_es(getattr(_opp, "country", "") or "Global")
            _all_country_counts[_c_p] = _all_country_counts.get(_c_p, 0) + 1
            _s_k = _canonical_sector(_sector_of(_opp) or "otros")
            _all_sector_counts[_s_k] = _all_sector_counts.get(_s_k, 0) + 1
            _e_p = _clean_plain_text(getattr(_opp, "entity", "") or "") or "Entidad no identificada"
            _all_entity_counts[_e_p] = _all_entity_counts.get(_e_p, 0) + 1
            _d_c = _days_to_close(_opp, _op_today_val)
            if _d_c is None:
                _cnt_nodate += 1
            else:
                if _d_c <= 7:
                    _cnt_days7 += 1
                if _d_c <= 30:
                    _cnt_days30 += 1
                if _d_c <= 60:
                    _cnt_days60 += 1
                if _d_c > 15:
                    _cnt_gt15 += 1

        _country_opts = "".join(
            f'<option value="{safe_escape(c)}">{safe_escape(c)} ({cnt})</option>'
            for c, cnt in sorted(_all_country_counts.items(), key=lambda x: (-x[1], x[0]))
        )
        _sector_opts = "".join(
            f'<option value="{safe_escape(sec)}">{safe_escape(sec.capitalize())} ({cnt})</option>'
            for sec, cnt in sorted(
                _all_sector_counts.items(), key=lambda x: _sector_order_key(x[0])
            )
        )
        _entity_opts = "".join(
            f'<option value="{safe_escape(ent)}">{safe_escape(ent)} ({cnt})</option>'
            for ent, cnt in sorted(_all_entity_counts.items(), key=lambda x: (-x[1], x[0]))
        )
        _strength_pills = "".join(
            f'<button type="button" class="filter-btn" data-filter="strength:{s["key"]}">'
            f"{safe_escape(str(s['label']))} ({_strength_counts.get(str(s['key']), 0)})</button>"
            for s in _COLMAYOR_STRENGTHS
            if _strength_counts.get(str(s["key"]), 0) > 0
        )
        _filter_bar = (
            f'<div class="filter-bar" role="region" aria-label="Sistema de filtros por pa\u00eds, sector, plazo, entidad y fortalezas Colmayor">'
            f'<div class="filter-bar__top">'
            f'<span class="filter-bar__label">Filtrar convocatorias:</span>'
            f'<input type="search" id="cm-filter-search" class="filter-bar__search" placeholder="Buscar por t\u00edtulo, entidad, pa\u00eds, tema, elegibilidad o requisito..." aria-label="Buscar convocatorias" />'
            f'<span class="filter-bar__count" id="cm-filter-count">Mostrando todas ({total})</span>'
            f'<button type="button" id="cm-filter-reset" class="filter-reset-btn is-hidden">Limpiar filtros</button>'
            f"</div>"
            f'<div class="filter-bar__controls">'
            f'<div class="filter-field"><label for="cm-filter-country">Pa\u00eds</label>'
            f'<select id="cm-filter-country" class="filter-select"><option value="">Todos los pa\u00edses ({total})</option>{_country_opts}</select></div>'
            f'<div class="filter-field"><label for="cm-filter-sector">Sector</label>'
            f'<select id="cm-filter-sector" class="filter-select"><option value="">Todos los sectores ({total})</option>{_sector_opts}</select></div>'
            f'<div class="filter-field"><label for="cm-filter-window">Plazo de cierre</label>'
            f'<select id="cm-filter-window" class="filter-select">'
            f'<option value="">Todos los plazos ({total})</option>'
            f'<option value="urgent15">Urgentes / Por cerrar (&le; 15 d\u00edas) ({len(_urgent)})</option>'
            f'<option value="days7">Cierra en &le; 7 d\u00edas ({_cnt_days7})</option>'
            f'<option value="days30">Cierra en &le; 30 d\u00edas ({_cnt_days30})</option>'
            f'<option value="days60">Cierra en &le; 60 d\u00edas ({_cnt_days60})</option>'
            f'<option value="gt15">Abiertas (&gt; 15 d\u00edas) ({_cnt_gt15})</option>'
            f'<option value="nodate">Ventanilla abierta / Sin fecha fija ({_cnt_nodate})</option>'
            f"</select></div>"
            f'<div class="filter-field"><label for="cm-filter-entity">Entidad convocante</label>'
            f'<select id="cm-filter-entity" class="filter-select"><option value="">Todas las entidades ({len(_all_entity_counts)})</option>{_entity_opts}</select></div>'
            f'<div class="filter-field"><label for="cm-filter-sort">Ordenar por</label>'
            f'<select id="cm-filter-sort" class="filter-select">'
            f'<option value="relevance">Relevancia institucional</option>'
            f'<option value="close_asc">Cierre m\u00e1s pr\u00f3ximo</option>'
            f'<option value="close_desc">Cierre m\u00e1s lejano</option>'
            f'<option value="amount_desc">Mayor monto registrado</option>'
            f'<option value="title_asc">T\u00edtulo (A\u2013Z)</option>'
            f"</select></div>"
            f"</div>"
            f'<div class="filter-bar__pills">'
            f'<button type="button" class="filter-btn is-active" data-filter="all">Todas ({total})</button>'
            f'<button type="button" class="filter-btn" data-filter="urgent">Urgentes &le;15d ({len(_urgent)})</button>'
            f'<button type="button" class="filter-btn" data-filter="amount">Con monto ({with_amount})</button>'
            f'<button type="button" class="filter-btn" data-filter="close">Con cierre ({with_date})</button>'
            f"{_strength_pills}"
            f"</div>"
            f'<div class="filter-bar__active is-hidden" id="cm-active-filters" aria-live="polite"></div>'
            f"</div>"
        )
        _empty_state = (
            '<div id="cm-empty-state" class="empty-filter-state is-hidden" role="status">'
            "<p>No se encontraron convocatorias que coincidan con los filtros seleccionados.</p>"
            '<button type="button" id="cm-empty-reset" class="btn btn--primary">Restablecer todos los filtros</button>'
            "</div>"
        )
    else:
        _filter_bar = ""
        _empty_state = ""
    return f"""<!doctype html>
<html lang="es">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="description" content="{safe_escape(title)} \u2014 Observatorio de Convocatorias"><title>{safe_escape(title)}</title>
<style>
:root {{
  --primary: {_BRAND_PRIMARY};
  --secondary: {_BRAND_SECONDARY};
  --accent: {_BRAND_ACCENT};
  --dark: {_BRAND_DARK};
  --gold: {_BRAND_GOLD};
  --orange: {_BRAND_ORANGE};
  --lime: {_BRAND_LIME};
  --bg: {_BRAND_BG};
  --brandbar: {_BRAND_BAR};
  --surface: #ffffff;
  --text: #172139;
  --muted: #52617a;
  --border: #D8E3E2;
  --success: #137333;
  --warning: #b06000;
  --danger: #b91c1c;
  --shadow: 0 12px 40px rgba(23,33,57,0.15);
  --brand-font: {_BRAND_FONT};
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 24px 16px 60px;
  font-family: var(--brand-font);
  color: var(--text);
  background: var(--bg);
  line-height: 1.5;
}}
a {{ color: inherit; text-decoration: none; }}
.shell {{
  max-width: 1120px; margin: 0 auto;
  background: #ffffff;
  border-top: 6px solid var(--orange);
  border-radius: 4px;
  box-shadow: var(--shadow);
  padding: 0 54px 60px;
}}

/* ── Header / Membrete Colmayor V7 ─────────────────────── */
.brand-bar {{
  display: flex; align-items: center; justify-content: space-between; gap: 20px;
  margin: 0 0 24px; padding: 26px 0 18px;
  background: transparent;
  border-bottom: 2px solid var(--primary);
  border-radius: 0;
}}
.brand-logo {{
  width: auto; max-width: 240px; min-height: 56px; display: flex; align-items: center; flex-shrink: 0;
}}
.brand-logo svg, .brand-logo img {{
  height: 56px; width: auto; max-width: 230px; object-fit: contain;
}}
.brand-text {{
  flex: 1; display: flex; flex-direction: column; gap: 2px; min-width: 0; text-align: right;
}}
.brand-name {{
  font-size: 12px; font-weight: 800; color: var(--primary);
  letter-spacing: 0.06em; text-transform: uppercase; line-height: 1.3;
}}
.brand-tagline {{
  font-size: 11px; font-weight: 600; line-height: 1.45;
  color: var(--muted);
}}
.brand-meta {{
  font-size: 11px; color: var(--muted); line-height: 1.45;
}}

/* ── Title block (Propuesta 1 Editorial) ───────────────── */
.title-block {{ margin-bottom: 22px; }}
.eyebrow {{
  font-size: 11px; font-weight: 700; letter-spacing: 0.14em;
  text-transform: uppercase; color: var(--primary); margin-bottom: 5px;
}}
h1 {{
  margin: 0 0 8px; font-size: 24px; font-weight: 800;
  line-height: 1.25; letter-spacing: -0.02em;
  color: var(--dark);
}}
.hero__lead {{
  font-size: 13.5px; color: var(--muted); margin: 0; line-height: 1.55;
}}
.callout {{
  background: linear-gradient(90deg, #F2F7F7, #ffffff);
  border-left: 4px solid var(--lime);
  border-radius: 0 8px 8px 0;
  padding: 14px 18px; margin: 18px 0 0;
  font-size: 13px; line-height: 1.55; color: var(--text);
}}
.callout strong {{ color: var(--accent); }}
.hero__toolbar {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 16px; }}
.btn {{
  display: inline-flex; align-items: center; justify-content: center;
  min-height: 34px; padding: 0 14px; border-radius: 6px;
  border: 1px solid var(--border); background: #F7F9F8;
  color: var(--dark); font-weight: 600; font-size: 12px;
  transition: all 0.15s ease;
}}
.btn:hover {{ background: #E8F4F4; border-color: var(--primary); }}
.btn--primary {{
  border-color: transparent; background: var(--primary);
  color: #fff;
}}
.btn--primary:hover {{ background: var(--accent); }}
.btn--outline {{
  border-color: var(--secondary); color: var(--primary);
  background: transparent;
}}

/* ── Stats grid (4 KPI cards) ──────────────────────────── */
.stats-grid {{
  display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px;
  margin: 20px 0 28px;
}}
.stat {{
  border: 1px solid var(--border); border-radius: 8px; padding: 14px;
  background: #F7F9F8; text-align: center;
}}
.stat:hover {{ border-color: var(--primary); }}
.stat span {{
  display: block; font-size: 10.5px; font-weight: 700;
  text-transform: uppercase; letter-spacing: 0.06em; color: var(--primary);
}}
.stat strong {{
  display: block; margin-top: 5px; font-size: 24px; font-weight: 800; line-height: 1;
  color: var(--dark);
}}

/* ── Editorial Sections ────────────────────────────────── */
.section {{
  margin-top: 30px;
}}
h2.section-title, .section__title {{
  font-size: 15px; font-weight: 700; color: var(--primary);
  margin: 0 0 12px; padding-bottom: 6px;
  border-bottom: 1.5px solid var(--border);
  display: flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap;
}}
h2.section-title span.count, .section__title span.count {{
  font-size: 12px; color: var(--muted); font-weight: 500;
}}
.section__subtitle {{ margin: -4px 0 12px; color: var(--muted); font-size: 12px; }}
.section__body {{ padding: 0; }}

/* ── Story cards ──────────────────────────────────────────── */
/* Type scale: title > summary > meta. Equal row height via stretch +
   footer pinned with margin-top auto; summary clamped to 4 lines so
   long texts never blow up the card. Print-safe 1px borders. */
.story-grid {{
  display: grid; grid-template-columns: repeat(4, 1fr); gap: 16px;
  align-items: stretch;
}}
.story-card {{
  border: 1px solid var(--border); border-radius: 18px;
  background: var(--surface);
  padding: 18px; display: flex; flex-direction: column;
  height: 100%; min-width: 0; word-wrap: break-word; overflow-wrap: break-word;
}}
.story-card:hover {{
  border-color: var(--secondary);
}}
.story-card__top {{
  display: flex; justify-content: space-between; align-items: center;
  gap: 10px; margin-bottom: 12px; flex-wrap: wrap;
}}
.story-card__country {{ color: var(--muted); font-size: 0.82rem; }}
.story-card__title {{
  margin: 0 0 8px; font-size: 1.02rem; font-weight: 700; line-height: 1.3; color: var(--dark);
  overflow: hidden; text-overflow: ellipsis;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  line-clamp: 2;
}}
.story-card__title a:hover {{ color: var(--primary); }}
.story-card__title a:focus-visible {{ outline: 2px solid var(--secondary); outline-offset: 2px; border-radius: 4px; }}
.story-card__body {{
  margin: 0; color: var(--muted); font-size: 0.88rem;
  line-height: 1.5;
  overflow: hidden; text-overflow: ellipsis;
  display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical;
  line-clamp: 4;
}}
.story-card__foot {{ margin-top: auto; padding-top: 4px; }}
.story-card__meta-grid {{
  display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px;
  align-items: start;
  margin: 12px 0 0; padding-top: 10px;
  border-top: 1px solid rgba(25,88,85,0.12);
}}
.story-card__metaitem {{
  display: flex; flex-direction: column; gap: 2px;
  min-width: 0;
}}
.story-card__label {{
  font-size: 0.68rem; text-transform: uppercase; letter-spacing: 0.08em;
  font-weight: 700; color: var(--muted); line-height: 1.3;
}}
.story-card__value {{
  font-size: 0.8rem; font-weight: 600; color: var(--dark); line-height: 1.35;
  overflow: hidden; text-overflow: ellipsis;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  line-clamp: 2; white-space: normal; overflow-wrap: anywhere; word-break: break-word;
}}
.story-card__actions {{
  display: flex; gap: 8px; flex-wrap: wrap; margin-top: 14px;
}}

/* ── Chips (categories) ────────────────────────────────────── */
.story-card__chips {{
  display: flex; flex-wrap: wrap; gap: 4px; margin: 8px 0 0;
}}
.chip {{
  display: inline-block; padding: 2px 8px;
  border-radius: 999px; font-size: 0.7rem; font-weight: 600;
  background: rgba(16,129,129,0.08); color: var(--primary);
  letter-spacing: 0.02em;
}}

/* ── Compact card (no summary) ─────────────────────────────── */
.story-card--compact .story-card__meta-grid {{
  margin-top: 8px;
}}

/* ── Badges ───────────────────────────────────────────────── */
/* Consistent pill geometry across statuses; 1px ring keeps each
   badge legible on white print backgrounds. */
.badge {{
  display: inline-flex; align-items: center; padding: 4px 10px;
  border-radius: 999px; font-size: 0.75rem; font-weight: 700;
  line-height: 1.3; white-space: nowrap;
  letter-spacing: 0.02em;
  border: 1px solid transparent;
}}
.badge--open {{ background: rgba(21,128,61,0.1); color: var(--success); border-color: rgba(21,128,61,0.25); }}
.badge--closing_soon {{ background: rgba(180,83,9,0.1); color: var(--warning); border-color: rgba(180,83,9,0.25); }}
.badge--closed {{ background: rgba(100,116,139,0.12); color: #475569; border-color: rgba(100,116,139,0.3); }}
.badge--unknown {{ background: rgba(100,116,139,0.12); color: #475569; border-color: rgba(100,116,139,0.3); }}
.badge--draft {{ background: rgba(0,174,172,0.1); color: var(--primary); border-color: rgba(16,129,129,0.25); }}
.badge--archived {{ background: rgba(100,116,139,0.12); color: #475569; border-color: rgba(100,116,139,0.3); }}

/* ── Table ─────────────────────────────────────────────────── */
.grid-table-wrap {{ overflow-x: auto; }}
table {{ width: 100%; border-collapse: collapse; }}
thead th {{
  background: var(--primary); color: #ffffff; font-size: 0.75rem;
  font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em;
  border-bottom: 2px solid var(--accent);
  text-align: left; padding: 12px 14px;
}}
tbody tr:nth-child(even) td {{ background: #F8FAFA; }}
tbody td {{
  border-bottom: 1px solid rgba(25,88,85,0.06); padding: 12px 14px;
  font-size: 0.85rem; vertical-align: top;
}}
tbody tr:hover {{ background: rgba(0,174,172,0.03); }}
.col-title a {{ display: block; font-weight: 700; color: var(--dark); }}
.col-title a:hover {{ color: var(--primary); }}
.col-title span {{ display: block; margin-top: 3px; color: var(--muted); font-size: 0.78rem; }}

/* ── Methodology ─────────────────────────────────────────── */
.stack {{ display: grid; gap: 14px; }}
.grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }}
.note {{ font-size: 0.82rem; color: var(--muted); margin: 0; }}
.grid-table-wrap {{ overflow-x: auto; }}
section[id] {{ scroll-margin-top: 84px; }}
.btn:focus-visible, a:focus-visible {{
  outline: 2px solid var(--secondary); outline-offset: 2px; border-radius: 6px;
}}

/* ── Print (PDF renders from this HTML) ────────────────────── */
/* Flat 1px borders instead of shadows; keep cards unbroken. */
@media print {{
  body {{ background: #ffffff; padding: 0; }}
  .shell {{ max-width: none; }}
  .shell, .title-block, .section, .stat, .story-card, .brand-bar {{
    box-shadow: none !important;
  }}
  .shell {{ padding: 0; border-top: 4px solid var(--orange); }}
  .story-grid {{ grid-template-columns: repeat(2, 1fr); }}
  .story-card {{ break-inside: avoid; }}
  .btn:hover, .story-card:hover, .stat:hover {{ box-shadow: none; }}
  a {{ text-decoration: none; }}
}}

/* ── Responsive ───────────────────────────────────────────── */
@media (max-width: 1100px) {{
  .story-grid {{ grid-template-columns: repeat(2, 1fr); }}
  .stats-grid {{ grid-template-columns: repeat(2, 1fr); }}
}}
@media (max-width: 760px) {{
  body {{ padding: 14px 10px 28px; }}
  .shell {{ padding: 0 20px 36px; }}
  .brand-bar {{ flex-wrap: wrap; }}
  .brand-text {{ text-align: left; }}
  .story-grid, .stats-grid, .grid-2 {{ grid-template-columns: 1fr; }}
  .story-card__meta-grid {{ grid-template-columns: 1fr; }}
}}{sector_css}{_op_css()}
</style></head>
<body>
{_op_bar}
<article class="shell">

<section class="print-cover"><div class="cover-inner"><div class="cover-logo">{_LOGO_IMG}</div><h1>Reporte ejecutivo de convocatorias</h1><p>Observatorio de Convocatorias &middot; {safe_escape(org_name)}</p><p>Generado: {cover_date} (hora de Bogot&aacute;) &middot; {total} oportunidades identificadas</p><p>Por cerrar &le;15 d&iacute;as: {len(_urgent)} &middot; Validadas: {total_validated} &middot; Sin validar: {len(_unvalidated)}</p></div></section>

<header class="brand-bar">
  <div class="brand-logo">{_LOGO_IMG}</div>
  <div class="brand-text">
    <div class="brand-name">Observatorio de Convocatorias</div>
    <div class="brand-tagline">Reporte Oficial de Convocatorias &middot; CM-MA-002 V7</div>
    <div class="brand-meta">Generado: {cover_date} (hora de Bogot&aacute;) &middot; {safe_escape(org_name)}</div>
  </div>
</header>

<div class="title-block">
  <div class="eyebrow">Vigilancia Tecnol&oacute;gica e Inteligencia Competitiva</div>
  <h1>{safe_escape(title)}</h1>
  <p class="hero__lead">{_hero_lead}</p>
  <div class="callout">
    <strong>Alcance del Informe:</strong> Se consolidan <strong>{total:,}</strong> registros indexados en tiempo real por los conectores de ConvocaRadar para el Colegio Mayor de Antioquia. Se priorizan convocatorias con cierre confirmado y alineaci&oacute;n con los sectores estrat&eacute;gicos de la instituci&oacute;n.
  </div>
  <div class="hero__toolbar">
    <a class="btn btn--primary" href="#oportunidades">Ver convocatorias</a>
    <a class="btn" href="#resumen">Resumen ejecutivo</a>
    <a class="btn" href="#anexo">Anexo sin validar</a>
    <a class="btn" href="#metodologia">Metodolog&iacute;a</a>
  </div>
</div>

{_op_alert}
{_stats_section}

<section class="section" id="indice">
  <h2 class="section-title">Contenido <span class="count">Navegaci&oacute;n del documento</span></h2>
  <ul class="toc">
    <li><a href="#resumen">1 &middot; Resumen ejecutivo</a></li>
    <li><a href="#priorizadas">2 &middot; Priorizadas &mdash; {len(_urgent)} urgentes</a></li>
    <li><a href="#oportunidades">3 &middot; Todas las convocatorias</a></li>
    <li><a href="#anexo">Anexo A &middot; Backlog sin validar &mdash; {len(_unvalidated)}</a></li>
    <li><a href="#metodologia">Anexo B &middot; Metodolog&iacute;a y fuentes</a></li>
  </ul>
</section>

<section class="section" id="resumen">
  <h2 class="section-title">Resumen ejecutivo <span class="count">{total} oportunidades</span></h2>
  <p class="section__subtitle">Lectura r&aacute;pida de la distribuci&oacute;n geogr&aacute;fica, tem&aacute;tica y alineaci&oacute;n con fortalezas de IU Colegio Mayor de Antioquia.</p>
  <div class="section__body stack">
    <p style="margin:0;font-size:13px;">Se identificaron <strong>{total}</strong> oportunidades relevantes. <strong>{len(_urgent)}</strong> vencen en &le;{_OP_URGENT_DAYS} d&iacute;as y requieren atenci&oacute;n inmediata. Cobertura verificada: <strong>{with_summary}</strong> con resumen, <strong>{with_date}</strong> con fecha de cierre y <strong>{with_amount}</strong> con monto identificado.</p>
    <div class="grid-2">
      <div class="grid-table-wrap">
        <table class="editorial-table"><thead><tr><th>Pa&iacute;ses principales</th><th style="width:110px;">Oportunidades</th></tr></thead><tbody>{country_rows or '<tr><td colspan="2">Sin datos</td></tr>'}</tbody></table>
      </div>
      <div class="grid-table-wrap">
        <table class="editorial-table"><thead><tr><th>Categor&iacute;as principales</th><th style="width:110px;">Oportunidades</th></tr></thead><tbody>{category_rows or '<tr><td colspan="2">Sin datos</td></tr>'}</tbody></table>
      </div>
    </div>
    <div class="grid-table-wrap">
      <table class="editorial-table"><thead><tr><th>Alineaci&oacute;n con Fortalezas Colmayor (colmayor.edu.co)</th><th style="width:110px;">Oportunidades</th></tr></thead><tbody>{_strength_rows}</tbody></table>
    </div>
  </div>
</section>

{_filter_bar}
{_empty_state}

<section class="section" id="priorizadas">
  <h2 class="section-title">{_dest_title} <span class="count">{len(featured)} registros</span></h2>
  <p class="section__subtitle">{_dest_sub}</p>
  <div class="section__body">
    {_featured_grid}
  </div>
</section>

<section class="section" id="oportunidades">
  <h2 class="section-title">Todas las convocatorias <span class="count">{_todas_sub}</span></h2>
  <div class="section__body">
    {all_body}
  </div>
</section>

<section class="section" id="metodologia">
  <h2 class="section-title">Metodolog&iacute;a y fuentes <span class="count">CM-MA-002 V7</span></h2>
  <div class="section__body stack">
    <p style="margin:0;font-size:13px;">Reporte generado desde +90 fuentes configuradas en 14 pa&iacute;ses, con normalizaci&oacute;n, deduplicaci&oacute;n y priorizaci&oacute;n autom&aacute;tica mediante algoritmos de compatibilidad, etiquetas de fortalezas institucionales Colmayor y enriquecimiento LLM.</p>
    <p class="note">Cobertura de datos: {with_source} con fuente, {with_summary} con resumen, {with_amount} con monto y {with_date} con fecha de cierre.</p>
  </div>
</section>

<footer class="inst-footer">
  <div><strong>IU Colegio Mayor de Antioquia</strong> &middot; Vigilancia Tecnol&oacute;gica CEITTO</div>
  <div>CM-MA-002 V7 &middot; L&iacute;nea Institucional &middot; Acreditados en Alta Calidad</div>
</footer>
</article>
<script>
(function(){{
  var bar=document.querySelector('.filter-bar');
  if(!bar)return;
  var searchEl=document.getElementById('cm-filter-search');
  var countryEl=document.getElementById('cm-filter-country');
  var sectorEl=document.getElementById('cm-filter-sector');
  var windowEl=document.getElementById('cm-filter-window');
  var entityEl=document.getElementById('cm-filter-entity');
  var sortEl=document.getElementById('cm-filter-sort');
  var resetEl=document.getElementById('cm-filter-reset');
  var emptyResetEl=document.getElementById('cm-empty-reset');
  var activeEl=document.getElementById('cm-active-filters');
  var emptyStateEl=document.getElementById('cm-empty-state');
  var countEl=document.getElementById('cm-filter-count');
  var allBtn=bar.querySelector('.filter-btn[data-filter="all"]');
  var urgentBtn=bar.querySelector('.filter-btn[data-filter="urgent"]');
  var amountBtn=bar.querySelector('.filter-btn[data-filter="amount"]');
  var closeBtn=bar.querySelector('.filter-btn[data-filter="close"]');
  var strengthBtns=Array.prototype.slice.call(bar.querySelectorAll('.filter-btn[data-filter^="strength:"]'));
  var rows=Array.prototype.slice.call(document.querySelectorAll('.opp-row'));
  var lists=Array.prototype.slice.call(document.querySelectorAll('.opp-list'));
  var sections=[];
  var prio=document.getElementById('priorizadas');
  if(prio)sections.push(prio);
  Array.prototype.forEach.call(document.querySelectorAll('section[data-sector]'),function(sec){{sections.push(sec);}});
  sections.forEach(function(sec){{
    var badge=sec.querySelector('h2 .count');
    if(badge)badge.setAttribute('data-orig-text',badge.textContent);
  }});

  var state={{
    q:'',
    country:'',
    sector:'',
    win:'',
    entity:'',
    sort:'relevance',
    onlyUrgent:false,
    onlyAmount:false,
    onlyClose:false,
    strengths:[]
  }};

  function fold(s){{
    s=(s||'').toLowerCase();
    return s.normalize?s.normalize('NFD').replace(/[\\u0300-\\u036f]/g,''):s;
  }}

  function hasActiveFilters(){{
    return Boolean(
      state.q||state.country||state.sector||state.win||state.entity||
      state.onlyUrgent||state.onlyAmount||state.onlyClose||state.strengths.length>0
    );
  }}

  function syncButtons(){{
    var anyPill=state.onlyUrgent||state.onlyAmount||state.onlyClose||state.strengths.length>0;
    if(allBtn)allBtn.classList.toggle('is-active',!anyPill);
    if(urgentBtn)urgentBtn.classList.toggle('is-active',state.onlyUrgent);
    if(amountBtn)amountBtn.classList.toggle('is-active',state.onlyAmount);
    if(closeBtn)closeBtn.classList.toggle('is-active',state.onlyClose);
    strengthBtns.forEach(function(b){{
      var k=(b.getAttribute('data-filter')||'').slice(9);
      b.classList.toggle('is-active',state.strengths.indexOf(k)!==-1);
    }});
    if(resetEl)resetEl.classList.toggle('is-hidden',!hasActiveFilters());
  }}

  function appendChip(label,onRemove){{
    var chip=document.createElement('button');
    chip.type='button';
    chip.className='active-chip';
    chip.textContent=label+' \u00d7';
    chip.addEventListener('click',onRemove);
    activeEl.appendChild(chip);
  }}

  function renderActiveChips(){{
    if(!activeEl)return;
    activeEl.innerHTML='';
    var active=hasActiveFilters();
    activeEl.classList.toggle('is-hidden',!active);
    if(!active)return;
    var lbl=document.createElement('span');
    lbl.className='filter-bar__active-label';
    lbl.textContent='Filtros activos:';
    activeEl.appendChild(lbl);
    if(state.q){{
      appendChip('Texto: "'+state.q+'"',function(){{
        state.q='';
        if(searchEl)searchEl.value='';
        applyFilters();
      }});
    }}
    if(state.country){{
      appendChip('Pa\u00eds: '+state.country,function(){{
        state.country='';
        if(countryEl)countryEl.value='';
        applyFilters();
      }});
    }}
    if(state.sector){{
      appendChip('Sector: '+state.sector,function(){{
        state.sector='';
        if(sectorEl)sectorEl.value='';
        applyFilters();
      }});
    }}
    if(state.win){{
      var winText=windowEl&&windowEl.selectedIndex>=0?windowEl.options[windowEl.selectedIndex].text.replace(/\\s*\\(\\d+\\)\\s*$/,''):state.win;
      appendChip('Plazo: '+winText,function(){{
        state.win='';
        if(windowEl)windowEl.value='';
        applyFilters();
      }});
    }}
    if(state.entity){{
      appendChip('Entidad: '+state.entity,function(){{
        state.entity='';
        if(entityEl)entityEl.value='';
        applyFilters();
      }});
    }}
    if(state.onlyUrgent){{
      appendChip('Urgentes \u226415d',function(){{state.onlyUrgent=false;applyFilters();}});
    }}
    if(state.onlyAmount){{
      appendChip('Con monto',function(){{state.onlyAmount=false;applyFilters();}});
    }}
    if(state.onlyClose){{
      appendChip('Con cierre',function(){{state.onlyClose=false;applyFilters();}});
    }}
    state.strengths.forEach(function(k){{
      var btn=bar.querySelector('.filter-btn[data-filter="strength:'+k+'"]');
      var txt=btn?btn.textContent.replace(/\\s*\\(\\d+\\)\\s*$/,''):k;
      appendChip(txt,function(){{
        state.strengths=state.strengths.filter(function(item){{return item!==k;}});
        applyFilters();
      }});
    }});
  }}

  function matchesWindow(el,winMode){{
    if(!winMode)return true;
    var urgent=el.getAttribute('data-urgent')==='1';
    var hasClose=el.getAttribute('data-has-close')==='1';
    var days=parseInt(el.getAttribute('data-days')||'999999',10);
    if(winMode==='urgent15')return urgent||(hasClose&&days<=15);
    if(winMode==='days7')return hasClose&&days<=7;
    if(winMode==='days30')return hasClose&&days<=30;
    if(winMode==='days60')return hasClose&&days<=60;
    if(winMode==='gt15')return hasClose&&days>15;
    if(winMode==='nodate')return !hasClose;
    return true;
  }}

  function applySort(mode){{
    state.sort=mode||'relevance';
    lists.forEach(function(listEl){{
      var cards=Array.prototype.slice.call(listEl.children).filter(function(c){{return c.classList&&c.classList.contains('opp-row');}});
      if(cards.length<2)return;
      cards.sort(function(a,b){{
        if(state.sort==='close_asc'){{
          var da=parseInt(a.getAttribute('data-days')||'999999',10);
          var db=parseInt(b.getAttribute('data-days')||'999999',10);
          return da!==db?da-db:parseInt(a.getAttribute('data-orig-idx')||'0',10)-parseInt(b.getAttribute('data-orig-idx')||'0',10);
        }}
        if(state.sort==='close_desc'){{
          var ha=a.getAttribute('data-has-close')==='1';
          var hb=b.getAttribute('data-has-close')==='1';
          if(ha!==hb)return ha?-1:1;
          var da2=parseInt(a.getAttribute('data-days')||'0',10);
          var db2=parseInt(b.getAttribute('data-days')||'0',10);
          return db2!==da2?db2-da2:parseInt(a.getAttribute('data-orig-idx')||'0',10)-parseInt(b.getAttribute('data-orig-idx')||'0',10);
        }}
        if(state.sort==='amount_desc'){{
          var aa=parseFloat(a.getAttribute('data-amount-val')||'0');
          var ab=parseFloat(b.getAttribute('data-amount-val')||'0');
          return ab!==aa?ab-aa:parseInt(a.getAttribute('data-orig-idx')||'0',10)-parseInt(b.getAttribute('data-orig-idx')||'0',10);
        }}
        if(state.sort==='title_asc'){{
          var ta=a.getAttribute('data-title')||'';
          var tb=b.getAttribute('data-title')||'';
          return ta.localeCompare(tb,'es');
        }}
        return parseInt(a.getAttribute('data-orig-idx')||'0',10)-parseInt(b.getAttribute('data-orig-idx')||'0',10);
      }});
      var frag=document.createDocumentFragment();
      cards.forEach(function(c){{frag.appendChild(c);}});
      listEl.appendChild(frag);
    }});
  }}

  function applyFilters(){{
    var terms=fold(state.q).trim().split(/\\s+/).filter(Boolean);
    var visible=0;
    rows.forEach(function(el){{
      var show=true;
      if(state.country&&el.getAttribute('data-country')!==state.country)show=false;
      if(show&&state.sector&&el.getAttribute('data-sector')!==state.sector)show=false;
      if(show&&state.entity&&el.getAttribute('data-entity')!==state.entity)show=false;
      if(show&&state.win&&!matchesWindow(el,state.win))show=false;
      if(show&&state.onlyUrgent&&el.getAttribute('data-urgent')!=='1')show=false;
      if(show&&state.onlyAmount&&el.getAttribute('data-has-amount')!=='1')show=false;
      if(show&&state.onlyClose&&el.getAttribute('data-has-close')!=='1')show=false;
      if(show&&state.strengths.length>0){{
        var list=(el.getAttribute('data-strengths')||'').split(/[\\s,]+/).filter(Boolean);
        var matched=state.strengths.some(function(k){{return list.indexOf(k)!==-1;}});
        if(!matched)show=false;
      }}
      if(show&&terms.length>0){{
        var hay=el.getAttribute('data-search')||fold(el.textContent||'');
        for(var i=0;i<terms.length;i++){{
          if(hay.indexOf(terms[i])===-1){{show=false;break;}}
        }}
      }}
      el.classList.toggle('is-hidden',!show);
      if(show)visible++;
    }});

    var filtered=hasActiveFilters();
    sections.forEach(function(sec){{
      var secRows=sec.querySelectorAll('.opp-row');
      var visInSec=sec.querySelectorAll('.opp-row:not(.is-hidden)').length;
      sec.classList.toggle('is-hidden',filtered&&secRows.length>0&&visInSec===0);
      var badge=sec.querySelector('h2 .count');
      if(badge){{
        badge.textContent=filtered?(visInSec+' de '+secRows.length+' visibles'):(badge.getAttribute('data-orig-text')||badge.textContent);
      }}
    }});

    if(countEl){{
      countEl.textContent=filtered?('Mostrando '+visible+' de '+rows.length+' convocatorias'):('Mostrando todas ('+visible+')');
    }}
    if(emptyStateEl){{
      emptyStateEl.classList.toggle('is-hidden',visible>0);
    }}
    syncButtons();
    renderActiveChips();
  }}

  function resetAll(){{
    state.q='';
    state.country='';
    state.sector='';
    state.win='';
    state.entity='';
    state.onlyUrgent=false;
    state.onlyAmount=false;
    state.onlyClose=false;
    state.strengths=[];
    if(searchEl)searchEl.value='';
    if(countryEl)countryEl.value='';
    if(sectorEl)sectorEl.value='';
    if(windowEl)windowEl.value='';
    if(entityEl)entityEl.value='';
    applyFilters();
  }}

  if(searchEl){{
    searchEl.addEventListener('input',function(){{
      state.q=searchEl.value||'';
      applyFilters();
    }});
  }}
  if(countryEl)countryEl.addEventListener('change',function(){{state.country=countryEl.value;applyFilters();}});
  if(sectorEl)sectorEl.addEventListener('change',function(){{state.sector=sectorEl.value;applyFilters();}});
  if(windowEl)windowEl.addEventListener('change',function(){{state.win=windowEl.value;applyFilters();}});
  if(entityEl)entityEl.addEventListener('change',function(){{state.entity=entityEl.value;applyFilters();}});
  if(sortEl)sortEl.addEventListener('change',function(){{applySort(sortEl.value);}});
  if(resetEl)resetEl.addEventListener('click',resetAll);
  if(emptyResetEl)emptyResetEl.addEventListener('click',resetAll);

  if(allBtn)allBtn.addEventListener('click',function(){{
    state.onlyUrgent=false;
    state.onlyAmount=false;
    state.onlyClose=false;
    state.strengths=[];
    applyFilters();
  }});
  if(urgentBtn)urgentBtn.addEventListener('click',function(){{state.onlyUrgent=!state.onlyUrgent;applyFilters();}});
  if(amountBtn)amountBtn.addEventListener('click',function(){{state.onlyAmount=!state.onlyAmount;applyFilters();}});
  if(closeBtn)closeBtn.addEventListener('click',function(){{state.onlyClose=!state.onlyClose;applyFilters();}});
  strengthBtns.forEach(function(btn){{
    btn.addEventListener('click',function(){{
      var k=(btn.getAttribute('data-filter')||'').slice(9);
      var idx=state.strengths.indexOf(k);
      if(idx===-1)state.strengths.push(k);
      else state.strengths.splice(idx,1);
      applyFilters();
    }});
  }});

  document.addEventListener('click',function(ev){{
    var kwEl=ev.target&&ev.target.closest?ev.target.closest('.kw-tag'):null;
    if(kwEl){{
      var txt=(kwEl.textContent||'').replace(/^#/,'').trim();
      if(txt&&searchEl){{
        searchEl.value=txt;
        state.q=txt;
        applyFilters();
        bar.scrollIntoView({{behavior:'smooth',block:'start'}});
      }}
      return;
    }}
    var cmEl=ev.target&&ev.target.closest?ev.target.closest('.cm-tag'):null;
    if(cmEl&&cmEl.closest('.opp-row')){{
      var row=cmEl.closest('.opp-row');
      var labelFold=fold(cmEl.textContent||'').trim();
      var targetBtn=strengthBtns.find(function(b){{return fold(b.textContent||'').indexOf(labelFold)===0;}});
      if(targetBtn){{
        var k=(targetBtn.getAttribute('data-filter')||'').slice(9);
        if(state.strengths.indexOf(k)===-1)state.strengths.push(k);
        else state.strengths=state.strengths.filter(function(item){{return item!==k;}});
        applyFilters();
        bar.scrollIntoView({{behavior:'smooth',block:'start'}});
      }}
    }}
  }});
}})();
</script>
</body></html>"""


async def _render_pdf_with_playwright(html: str) -> bytes:
    """Render HTML to PDF using Playwright."""
    from playwright.async_api import async_playwright

    from app.connectors.common import launch_chromium

    async with async_playwright() as playwright:
        browser = await launch_chromium(playwright)
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 1800})
            await page.set_content(html, wait_until="load")
            await page.emulate_media(media="print")
            return await page.pdf(
                format="A4",
                print_background=True,
                display_header_footer=True,
                header_template="<span></span>",
                footer_template=(
                    '<div style="width:100%;font-size:8px;font-family:Montserrat,Calibri,sans-serif;'
                    'color:#52617a;padding:0 14mm;display:flex;justify-content:space-between;">'
                    "<span>Observatorio de Convocatorias &middot; IU Colegio Mayor de Antioquia</span>"
                    '<span>P&aacute;gina <span class="pageNumber"></span> de <span class="totalPages"></span></span>'
                    "</div>"
                ),
                margin={"top": "18mm", "right": "14mm", "bottom": "20mm", "left": "14mm"},
            )
        finally:
            await browser.close()


def export_pdf(title: str, organization: object, opportunities: list[Opportunity]) -> bytes:
    """Export opportunities as PDF bytes.

    Falls back to reportlab-based PDF if Playwright is unavailable.
    The ``organization`` argument is duck-typed: must have a ``name`` attribute.
    """
    org_name = repair_mojibake(getattr(organization, "name", "Organización"))
    html = generate_report_html(title, organization, opportunities)
    try:
        return asyncio.run(_render_pdf_with_playwright(html))
    except Exception:
        pass

    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=A4, title=title, leftMargin=36, rightMargin=36)
    styles = getSampleStyleSheet()
    story: list[Flowable] = [
        Paragraph(title, styles["Title"]),
        Paragraph(f"Organización: {org_name}", styles["Normal"]),
        Paragraph(f"Generado: {format_bogota(now_bogota())} (hora de Bogotá)", styles["Normal"]),
        Spacer(1, 16),
        Paragraph("Resumen ejecutivo", styles["Heading2"]),
        Paragraph(
            f"Se identificaron {len(opportunities)} oportunidades para revisión institucional.",
            styles["BodyText"],
        ),
        Spacer(1, 12),
        Paragraph("Convocatorias", styles["Heading2"]),
    ]
    data: list[list[Any]] = [
        ["Convocatoria, Resumen y Fortalezas", "Entidad / País", "Apertura / Cierre", "Monto"]
    ]
    for item in opportunities:
        _ms, _kws = _match_colmayor_strengths(item)
        _clean_sum = _clean_summary_text(item, max_len=450)
        _tags_txt = ", ".join(str(s["label"]) for s in _ms)
        _kw_txt = ", ".join(f"#{k}" for k in _kws[:4])
        _detail_lines = [f"<b>{safe_escape(repair_mojibake(item.title))}</b>"]
        if _clean_sum:
            _detail_lines.append(f"Resumen: {safe_escape(repair_mojibake(_clean_sum))}")
        if _tags_txt or _kw_txt:
            _detail_lines.append(
                f"<i>{safe_escape(' · '.join(p for p in [_tags_txt, _kw_txt] if p))}</i>"
            )
        _open_str = item.open_date.date().isoformat() if item.open_date else "No especificada"
        _close_str = item.close_date.date().isoformat() if item.close_date else "Sin fecha"
        _amt_str = _localize_amount_es(item.funding_amount_raw or "") or (
            f"{repair_mojibake(getattr(item, 'funding_amount_currency', None) or '')} {item.funding_amount_value:,.0f}".strip()
            if item.funding_amount_value is not None
            else "No disponible"
        )
        _status_es = _BADGE_LABEL_ES.get(item.status or "", item.status or "")
        data.append(
            [
                Paragraph("<br/>".join(_detail_lines), styles["BodyText"]),
                Paragraph(
                    f"{safe_escape(repair_mojibake(item.entity))}<br/>"
                    f"<i>{safe_escape(_localize_country_es(item.country))} · {safe_escape(_status_es)}</i>",
                    styles["BodyText"],
                ),
                Paragraph(f"Ap: {_open_str}<br/>Ci: {_close_str}", styles["BodyText"]),
                Paragraph(safe_escape(_amt_str), styles["BodyText"]),
            ]
        )
    table = Table(data, colWidths=[235, 115, 85, 85], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f3f5")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(table)
    story.extend(
        [
            Spacer(1, 14),
            Paragraph("Metodología", styles["Heading2"]),
            Paragraph(
                "Reporte generado desde fuentes configuradas, con normalización, deduplicación y priorización automática.",
                styles["BodyText"],
            ),
        ]
    )
    document.build(story)
    return output.getvalue()
