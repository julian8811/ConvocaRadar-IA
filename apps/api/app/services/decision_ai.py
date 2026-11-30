"""Wave 3 Decision AI: TdR PDF extraction/analysis, grounded Q&A, Go/No-Go eligibility, and Executive Briefs."""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.text import safe_escape
from app.models import (
    Opportunity,
    OpportunityChecklistItem,
    OpportunityDocument,
    Organization,
    OrganizationProfile,
)


def extract_pdf_text_bytes(raw: bytes) -> str:
    """Extract text cleanly from PDF bytes using pypdf without failing on malformed pages."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw))
        chunks: list[str] = []
        for page in reader.pages[:40]:
            txt = page.extract_text() or ""
            if txt.strip():
                chunks.append(txt.strip())
        return "\n\n".join(chunks)
    except Exception:
        return ""


def ensure_document_text(document: OpportunityDocument, read_bytes_fn: Any) -> str:
    """Return existing text_content or extract text from stored PDF/text object."""
    if document.text_content and document.text_content.strip():
        return document.text_content
    if not document.storage_path:
        return ""
    try:
        raw = read_bytes_fn(document.storage_path)
    except Exception:
        return ""
    if (
        document.file_type or ""
    ).lower() == "application/pdf" or document.file_name.lower().endswith(".pdf"):
        text = extract_pdf_text_bytes(raw)
    else:
        text = raw.decode("utf-8", errors="ignore")
    if text:
        document.text_content = text[:80000]
    return document.text_content or ""


def _extract_matching_lines(text: str, pattern: re.Pattern[str], *, limit: int = 6) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for raw_line in re.split(r"[\n\r]+|(?<=[.!?])\s+", text):
        line = re.sub(r"\s+", " ", raw_line).strip(" -•*\t")
        if len(line) < 12 or len(line) > 320:
            continue
        if pattern.search(line):
            key = line.lower()[:80]
            if key not in seen:
                seen.add(key)
                found.append(line)
                if len(found) >= limit:
                    break
    return found


_EXPENSE_RE = re.compile(
    r"\b(rubros?|financiabl\w+|gastos?\s+elegibles?|eligible\s+costs?|personal|equipos?|movilidad|vi[aá]ticos?|insumos|laboratorio|consultor[ií]a|equipamiento)\b",
    re.IGNORECASE,
)
_COFIN_RE = re.compile(
    r"\b(contrapartida|cofinanciaci[oó]n|co-financing|matching\s+funds?|aporte\s+propio|porcentaje\s+m[ií]nimo)\b",
    re.IGNORECASE,
)
_CAP_RE = re.compile(
    r"(\$\s?\d[\d.,]+|\b(?:USD|COP|EUR|SMMLV)\s?\d[\d.,]*|\btope\s+m[aá]ximo|\bmonto\s+m[aá]ximo|\bhasta\s+por)\b",
    re.IGNORECASE,
)
_INCOMPAT_RE = re.compile(
    r"\b(incompatib\w+|inhabilit\w+|no\s+podr[aá]n\s+participar|restricci[oó]n|exclusi[oó]n|ineligible|not\s+eligible|prohibid\w+)\b",
    re.IGNORECASE,
)
_RUBRIC_RE = re.compile(
    r"\b(criterios?\s+de\s+evaluaci[oó]n|puntaje|ponderaci[oó]n|puntuaci[oó]n|scoring|evaluation\s+criteria|\d+\s*(?:puntos|%))\b",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"\b(cierre|apertura|publicaci[oó]n|plazo|deadline|cronograma|fecha\s+l[ií]mite|\d{4}-\d{2}-\d{2}|\d{1,2}\s+de\s+[a-záéíóú]+)\b",
    re.IGNORECASE,
)


def analyze_tdr_text(document: OpportunityDocument, text: str) -> dict[str, Any]:
    """Deterministic structural analyzer for TdR / bases documents in Spanish or English."""
    clean = (text or "").strip()
    eligible_expenses = _extract_matching_lines(clean, _EXPENSE_RE, limit=6)
    cofin_lines = _extract_matching_lines(clean, _COFIN_RE, limit=3)
    budget_caps = _extract_matching_lines(clean, _CAP_RE, limit=5)
    incompatibilities = _extract_matching_lines(clean, _INCOMPAT_RE, limit=5)
    evaluation_rubric = _extract_matching_lines(clean, _RUBRIC_RE, limit=6)
    key_dates = _extract_matching_lines(clean, _DATE_RE, limit=5)

    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", clean))
        if len(s.strip()) > 30
    ]
    summary = (
        " ".join(sentences[:3])[:700]
        if sentences
        else ("Documento sin texto legible extraíble; verifique si es un PDF escaneado.")
    )

    return {
        "document_id": document.id,
        "file_name": document.file_name,
        "summary": summary,
        "eligible_expenses": eligible_expenses,
        "cofinancing_required": cofin_lines[0] if cofin_lines else None,
        "budget_caps": budget_caps,
        "incompatibilities": incompatibilities,
        "evaluation_rubric": evaluation_rubric,
        "key_dates": key_dates,
        "text_length": len(clean),
    }


_STOPWORDS = {
    "como",
    "para",
    "sobre",
    "cual",
    "cuales",
    "quien",
    "quienes",
    "donde",
    "cuando",
    "esta",
    "este",
    "estos",
    "estas",
    "puede",
    "pueden",
    "tiene",
    "tienen",
    "sobre",
    "cierre",
    "entre",
    "desde",
    "hasta",
    "convocatoria",
    "the",
    "and",
    "for",
    "with",
    "what",
    "when",
    "does",
    "that",
    "this",
    "from",
}


def _tokenize_query(text: str) -> set[str]:
    tokens = {t.lower() for t in re.findall(r"[A-Za-zÁÉÍÓÚáéíóúÑñ0-9]{3,}", text or "")}
    return {t for t in tokens if t not in _STOPWORDS}


def answer_opportunity_question(
    opportunity: Opportunity,
    documents: list[OpportunityDocument],
    question: str,
) -> dict[str, Any]:
    """Answer a question strictly grounded in opportunity fields and attached documents."""
    q_tokens = _tokenize_query(question)
    candidates: list[tuple[int, str, str]] = []

    named_blocks: list[tuple[str, str]] = [
        ("Resumen", opportunity.summary or ""),
        ("Descripción", opportunity.description or ""),
        ("Elegibilidad", " ; ".join(opportunity.eligible_applicants or [])),
        ("Requisitos", " ; ".join(opportunity.requirements or [])),
        ("Documentos requeridos", " ; ".join(opportunity.documents_required or [])),
        ("Criterios de evaluación", " ; ".join(opportunity.evaluation_criteria or [])),
        ("Restricciones", " ; ".join(opportunity.restrictions or [])),
        ("Texto base", opportunity.raw_text or ""),
    ]
    if opportunity.close_date:
        named_blocks.append(
            ("Fecha de cierre", f"Cierra el {opportunity.close_date.date().isoformat()}.")
        )
    if opportunity.funding_amount_raw:
        named_blocks.append(("Financiación", f"Monto reportado: {opportunity.funding_amount_raw}."))
    for doc in documents:
        if doc.text_content:
            named_blocks.append((f"Documento: {doc.file_name}", doc.text_content))

    for source_label, content in named_blocks:
        if not content.strip():
            continue
        for chunk in re.split(r"[\n\r]+|(?<=[.!?])\s+", content):
            clean = re.sub(r"\s+", " ", chunk).strip()
            if len(clean) < 10:
                continue
            chunk_tokens = _tokenize_query(clean)
            overlap = len(q_tokens & chunk_tokens)
            if overlap > 0:
                candidates.append((overlap, source_label, clean[:320]))

    if not candidates:
        return {
            "question": question,
            "answer": "No se encontró información sobre este punto en la convocatoria ni en los documentos adjuntos.",
            "grounded": False,
            "citations": [],
        }

    candidates.sort(key=lambda item: item[0], reverse=True)
    top: list[tuple[str, str]] = []
    seen_excerpts: set[str] = set()
    for _, src, excerpt in candidates:
        key = excerpt.lower()[:90]
        if key in seen_excerpts:
            continue
        seen_excerpts.add(key)
        top.append((src, excerpt))
        if len(top) >= 3:
            break

    answer_lines = ["Según la información registrada en la convocatoria:"]
    for src, excerpt in top:
        answer_lines.append(f"- [{src}] {excerpt}")

    return {
        "question": question,
        "answer": "\n".join(answer_lines),
        "grounded": True,
        "citations": [{"source": src, "excerpt": exc} for src, exc in top],
    }


def evaluate_eligibility(
    opportunity: Opportunity,
    org_profile: OrganizationProfile | None,
    matched_faculties: list[str],
) -> dict[str, Any]:
    """Deterministic Go / Conditional / No-Go eligibility check for the institution.

    ``matched_faculties`` must come from **confirmed** matches only (S4): every
    name adds up to 20 points and changes the verdict, so an unconfirmed
    ``suggested`` match would move a human decision it never earned. Callers
    filter ``opportunity_axis_matches.status == 'confirmed'`` before calling
    and may legitimately pass an empty list.
    """
    score = 55
    matched_strengths = list(dict.fromkeys(matched_faculties))
    partner_requirements: list[str] = []
    blockers: list[str] = []
    recommendations: list[str] = []

    now = datetime.now(UTC).replace(tzinfo=None)
    if opportunity.status == "closed" or (
        opportunity.close_date and opportunity.close_date < now - timedelta(days=1)
    ):
        blockers.append("El plazo de la convocatoria ya se encuentra vencido.")
        score -= 45

    combined = " ".join(
        [
            opportunity.title or "",
            opportunity.summary or "",
            " ".join(opportunity.eligible_applicants or []),
            " ".join(opportunity.requirements or []),
            " ".join(opportunity.restrictions or []),
        ]
    ).lower()

    if any(
        k in combined
        for k in ("universidad", "ies", "educación superior", "academic", "research", "investig")
    ):
        score += 18
        recommendations.append("Aplica directamente como Institución de Educación Superior (IES).")

    if any(
        k in combined
        for k in ("consorcio", "alianza", "empresa", "sector productivo", "partner", "co-applicant")
    ):
        partner_requirements.append(
            "Se sugiere o exige articulación en alianza/consorcio con empresa o aliado externo."
        )
        if org_profile and org_profile.has_company_partners:
            score += 5
        else:
            score -= 8

    if any(
        k in combined for k in ("solo pymes", "exclusivo mipymes", "only smes", "solo startups")
    ):
        if org_profile and org_profile.organization_type not in {"startup", "company"}:
            partner_requirements.append(
                "Convocatoria enfocada en empresas/MiPymes: evaluar participación como entidad ejecutora o aliada tecnológica."
            )
            score -= 20

    if matched_strengths:
        score += min(20, 7 * len(matched_strengths))
    else:
        recommendations.append(
            "Ejecutar cálculo de afinidad por facultad/eje para asignar unidad académica líder."
        )

    if not opportunity.official_url:
        blockers.append("Falta enlace oficial verificado para consultar términos completos.")
        score -= 10

    if opportunity.close_date:
        days_left = (opportunity.close_date - now).days
        if 0 <= days_left <= 5:
            recommendations.append(
                f"Cierre inminente en {days_left} días: priorizar trámite de aval y presupuesto de inmediato."
            )

    score = max(0, min(100, score))
    if blockers and any("vencido" in b.lower() for b in blockers) or score < 40:
        verdict = "no_go"
        verdict_label = "No elegible / Riesgo alto"
    elif partner_requirements or score < 70:
        verdict = "conditional"
        verdict_label = "Elegible con condiciones o aliado"
    else:
        verdict = "go"
        verdict_label = "Elegible (Go)"

    return {
        "verdict": verdict,
        "verdict_label": verdict_label,
        "score": score,
        "matched_strengths": matched_strengths,
        "partner_requirements": partner_requirements,
        "blockers": blockers,
        "recommendations": recommendations,
    }


def generate_executive_brief(
    opportunity: Opportunity,
    organization: Organization,
    eligibility: dict[str, Any],
    matched_faculties: list[str],
    checklist_items: list[OpportunityChecklistItem],
    *,
    fmt: str = "md",
) -> tuple[str, str]:
    """Generate an executive application brief in Markdown or printable HTML.

    ``matched_faculties`` feeds the "Facultades y ejes afines" sections and must
    therefore contain **confirmed** matches only (S4): listing a faculty on the
    strength of an unconfirmed suggestion would present a guess as a
    classification. An empty list is valid.
    """
    close_str = (
        opportunity.close_date.strftime("%Y-%m-%d")
        if opportunity.close_date
        else "Sin fecha confirmada"
    )
    amount_str = opportunity.funding_amount_raw or "Por validar"

    milestones: list[tuple[str, str]] = []
    if opportunity.close_date:
        for days_before, task_label in [
            (21, "Definición de equipo investigador, aliado externo y estructura técnica"),
            (14, "Presupuesto preliminar, contrapartida y recopilación de documentos legales"),
            (7, "Solicitud formal de aval institucional y revisión de Vicerrectoría / Jurídica"),
            (3, "Carga final de anexos y revisión integral en plataforma"),
            (0, "Cierre oficial y envío definitivo de la postulación"),
        ]:
            target_date = (opportunity.close_date - timedelta(days=days_before)).strftime(
                "%Y-%m-%d"
            )
            milestones.append((f"T-{days_before} ({target_date})", task_label))
    else:
        milestones.append(
            ("Por definir", "Confirmar cronograma oficial en los términos de referencia")
        )

    req_list = (
        [i.label for i in checklist_items]
        if checklist_items
        else (list(opportunity.documents_required or []) + list(opportunity.requirements or []))
    )

    if fmt == "html":
        fac_badges = "".join(
            f'<span style="display:inline-block;padding:4px 10px;border-radius:999px;background:#e0f2fe;color:#075985;font-size:12px;margin:2px;">{safe_escape(f)}</span>'
            for f in (matched_faculties or ["Por asignar"])
        )
        ms_rows = "".join(
            f"<tr><td style='padding:6px 10px;border:1px solid #cbd5e1;font-weight:600;'>{safe_escape(d)}</td><td style='padding:6px 10px;border:1px solid #cbd5e1;'>{safe_escape(t)}</td></tr>"
            for d, t in milestones
        )
        req_html = "".join(
            f"<li>{safe_escape(r)}</li>"
            for r in (req_list[:15] or ["Consultar términos de referencia"])
        )
        html = (
            "<!doctype html><html lang='es'><head><meta charset='utf-8'>"
            f"<title>Ficha Ejecutiva - {safe_escape(opportunity.title)}</title>"
            "<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:860px;margin:32px auto;padding:0 20px;color:#0f172a;line-height:1.5;}h1{font-size:22px;margin-bottom:4px;}h2{font-size:16px;margin-top:24px;border-bottom:2px solid #e2e8f0;padding-bottom:4px;}.meta{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px;margin:14px 0;}</style>"
            "</head><body>"
            f"<p style='font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:#0e7490;font-weight:700;'>{safe_escape(organization.name)} · Ficha Ejecutiva de Postulación</p>"
            f"<h1>{safe_escape(opportunity.title)}</h1>"
            f"<div class='meta'><div><strong>Entidad:</strong> {safe_escape(opportunity.entity)}</div>"
            f"<div><strong>País:</strong> {safe_escape(opportunity.country)}</div>"
            f"<div><strong>Cierre:</strong> {safe_escape(close_str)}</div>"
            f"<div><strong>Monto:</strong> {safe_escape(amount_str)}</div>"
            f"<div><strong>Veredicto Go/No-Go:</strong> {safe_escape(eligibility['verdict_label'])} ({eligibility['score']}/100)</div>"
            f"<div><strong>URL oficial:</strong> <a href='{safe_escape(opportunity.official_url or '')}'>{safe_escape(opportunity.official_url or 'N/D')}</a></div></div>"
            f"<h2>Resumen ejecutivo</h2><p>{safe_escape(opportunity.summary or opportunity.description or 'Sin resumen disponible.')}</p>"
            f"<h2>Facultades y ejes afines</h2><div>{fac_badges}</div>"
            f"<h2>Cronograma inverso sugerido</h2><table style='width:100%;border-collapse:collapse;'>{ms_rows}</table>"
            f"<h2>Lista de chequeo y requisitos</h2><ul>{req_html}</ul>"
            "</body></html>"
        )
        return html, "text/html; charset=utf-8"

    md_lines = [
        f"# Ficha Ejecutiva de Postulación — {organization.name}",
        "",
        f"## {opportunity.title}",
        f"- **Entidad:** {opportunity.entity}",
        f"- **País:** {opportunity.country}",
        f"- **Fecha de cierre:** {close_str}",
        f"- **Financiación:** {amount_str}",
        f"- **Enlace oficial:** {opportunity.official_url or 'No disponible'}",
        f"- **Veredicto Go / No-Go:** {eligibility['verdict_label']} ({eligibility['score']}/100)",
        "",
        "### Resumen",
        opportunity.summary or opportunity.description or "Sin resumen disponible.",
        "",
        "### Facultades / Fortalezas Colmayor relacionadas",
        *(f"- {f}" for f in (matched_faculties or ["Por asignar mediante cálculo de afinidad"])),
        "",
        "### Cronograma inverso sugerido",
        *(f"- **{d}:** {t}" for d, t in milestones),
        "",
        "### Requisitos y documentos clave",
        *(
            f"- [ ] {r}"
            for r in (
                req_list[:15] or ["Verificar documentos exigidos en los Términos de Referencia"]
            )
        ),
    ]
    return "\n".join(md_lines) + "\n", "text/markdown; charset=utf-8"
