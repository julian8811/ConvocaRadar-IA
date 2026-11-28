"""Pillar 3 service: Institutional Memory matching and Proposal Draft Copilot."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    ExternalPartner,
    InstitutionalAsset,
    Opportunity,
    Organization,
    ResearchGroup,
)
from app.services.network import _normalize_text, _tokenize, recommend_team_for_opportunity

_DEFAULT_CRITERIA = [
    "Pertinencia, problemática y alineación territorial",
    "Objetivos, metodología y rigor científico-técnico",
    "Capacidad institucional, laboratorios e infraestructura",
    "Equipo investigador, grupos y alianzas estratégicas",
    "Presupuesto, contrapartida, apropiación social e impacto",
]


def _rank_assets_for_opportunity(
    db: Session,
    organization_id: str,
    opp: Opportunity,
    *,
    limit: int = 8,
) -> list[InstitutionalAsset]:
    assets = list(
        db.scalars(
            select(InstitutionalAsset)
            .where(InstitutionalAsset.organization_id == organization_id)
            .order_by(InstitutionalAsset.created_at.desc())
        )
    )
    opp_tokens = _tokenize(
        [
            opp.title,
            opp.entity,
            opp.summary,
            opp.description,
            " ".join(opp.topics or []),
            " ".join(opp.evaluation_criteria or []),
            " ".join(opp.requirements or []),
        ]
    )

    scored: list[tuple[float, InstitutionalAsset]] = []
    for asset in assets:
        a_tokens = _tokenize([asset.title, asset.description, asset.asset_type, *(asset.tags or [])])
        overlap = len(opp_tokens & a_tokens)
        faculty_bonus = 2.0 if (opp.lead_faculty_id and asset.faculty_id == opp.lead_faculty_id) else 0.0
        scored.append((overlap + faculty_bonus, asset))

    scored.sort(key=lambda pair: (-pair[0], pair[1].title.lower()))
    return [asset for _, asset in scored[:limit]]


def _render_draft_markdown(
    resolved_title: str,
    opp: Opportunity,
    group_names: list[str],
    partner_names: list[str],
    sections: list[dict],
) -> str:
    md_lines = [
        f"# Borrador Estructurado de Propuesta: {resolved_title}",
        "",
        f"- **Entidad financiadora:** {opp.entity} ({opp.country})",
        f"- **Convocatoria:** {opp.title}",
        f"- **Financiación reportada:** {opp.funding_amount_raw or 'Por validar'}",
        f"- **Grupos recomendados:** {', '.join(group_names) if group_names else 'Por definir'}",
        f"- **Aliados externos:** {', '.join(partner_names) if partner_names else 'Por definir'}",
        "",
    ]
    if opp.documents_required:
        md_lines.extend(
            [
                "## Documentos habilitantes sugeridos",
                *[f"- {doc_req}" for doc_req in opp.documents_required[:8]],
                "",
            ]
        )

    for sec in sections:
        md_lines.extend([f"## {sec['heading']}", "", sec["content"], ""])
        if sec.get("supporting_assets"):
            md_lines.append(f"*Activos institucionales vinculados:* {', '.join(sec['supporting_assets'])}")
            md_lines.append("")
    return "\n".join(md_lines).strip() + "\n"


def generate_proposal_draft(
    db: Session,
    organization: Organization,
    opp: Opportunity,
    *,
    project_title: str | None = None,
    lead_group_id: str | None = None,
    partner_ids: list[str] | None = None,
    extra_context: str = "",
) -> dict:
    """Generate a structured proposal skeleton aligned to evaluation criteria and Colmayor assets."""
    resolved_title = (project_title or "").strip() or f"Propuesta {organization.name}: {opp.title[:110]}"

    team_data = recommend_team_for_opportunity(db, organization.id, opp, limit_groups=4, limit_partners=4)
    matched_groups: list[ResearchGroup] = [item["group"] for item in team_data["recommended_groups"]]
    if lead_group_id:
        lead = db.scalar(
            select(ResearchGroup).where(
                ResearchGroup.id == lead_group_id,
                ResearchGroup.organization_id == organization.id,
            )
        )
        if lead:
            matched_groups = [lead, *[g for g in matched_groups if g.id != lead.id]]

    selected_partners: list[ExternalPartner] = []
    if partner_ids:
        selected_partners = list(
            db.scalars(
                select(ExternalPartner).where(
                    ExternalPartner.organization_id == organization.id,
                    ExternalPartner.id.in_(partner_ids),
                )
            )
        )
    if not selected_partners:
        selected_partners = [item["partner"] for item in team_data["recommended_partners"][:2]]

    ranked_assets = _rank_assets_for_opportunity(db, organization.id, opp, limit=8)

    criteria_list = [
        str(item).strip()
        for item in (opp.evaluation_criteria or [])
        if str(item).strip()
    ][:6]
    if not criteria_list:
        criteria_list = list(_DEFAULT_CRITERIA)

    group_names = [g.name for g in matched_groups[:4]]
    asset_titles = [a.title for a in ranked_assets[:6]]
    partner_names = [p.name for p in selected_partners[:4]]

    sections: list[dict] = []
    for idx, criterion in enumerate(criteria_list, start=1):
        crit_norm = _normalize_text(criterion)
        supporting: list[str] = []
        crit_tokens = _tokenize([criterion])
        for asset in ranked_assets:
            a_tokens = _tokenize([asset.title, asset.description, *(asset.tags or [])])
            if crit_tokens & a_tokens:
                supporting.append(asset.title)
        if not supporting and ranked_assets:
            supporting = [ranked_assets[(idx - 1) % len(ranked_assets)].title]

        paragraphs: list[str] = [
            f"Este componente responde directamente al criterio «{criterion}» establecido por {opp.entity}."
        ]
        if idx == 1:
            paragraphs.append(
                f"Desde {organization.name}, la propuesta «{resolved_title}» articula capacidades académicas y territoriales "
                f"enfocadas en {(opp.summary or opp.description or opp.title)[:240].strip()}."
            )
        elif any(k in crit_norm for k in ("equip", "talento", "grupo", "alianz", "consorc")):
            if group_names:
                paragraphs.append(f"Grupo(s) ejecutor(es): {', '.join(group_names)}.")
            if partner_names:
                paragraphs.append(f"Aliados estratégicos externos: {', '.join(partner_names)}.")
        elif any(k in crit_norm for k in ("laborat", "infraestruct", "capacid", "tecnic", "metodolog")):
            matched_detail = [
                f"{a.title} ({a.asset_type}): {a.description[:140]}"
                for a in ranked_assets
                if a.title in supporting
            ]
            if matched_detail:
                paragraphs.append("Capacidades institucionales de respaldo: " + " | ".join(matched_detail))
        else:
            if supporting:
                paragraphs.append(f"Evidencias y antecedentes aplicables: {', '.join(supporting[:3])}.")

        if extra_context.strip() and idx in {1, len(criteria_list)}:
            paragraphs.append(f"Enfoque específico definido por el investigador: {extra_context.strip()}")

        if opp.requirements and idx == 2:
            paragraphs.append("Requisitos clave contemplados: " + "; ".join(opp.requirements[:3]) + ".")

        sections.append(
            {
                "criterion": criterion,
                "heading": f"{idx}. {criterion}",
                "content": "\n\n".join(paragraphs),
                "supporting_assets": supporting[:4],
            }
        )

    return {
        "opportunity_id": opp.id,
        "project_title": resolved_title,
        "mode": "deterministic",
        "markdown": _render_draft_markdown(resolved_title, opp, group_names, partner_names, sections),
        "sections": sections,
        "matched_groups": group_names,
        "matched_assets": asset_titles,
        "partner_names": partner_names,
    }


async def generate_proposal_draft_async(
    db: Session,
    organization: Organization,
    opp: Opportunity,
    *,
    project_title: str | None = None,
    lead_group_id: str | None = None,
    partner_ids: list[str] | None = None,
    extra_context: str = "",
    use_llm: bool = True,
) -> dict:
    """Generate a proposal draft, upgrading prose with the configured LLM when available."""
    import json
    import re
    import httpx
    from app.core.config import effective_llm_provider, get_settings

    draft = generate_proposal_draft(
        db,
        organization,
        opp,
        project_title=project_title,
        lead_group_id=lead_group_id,
        partner_ids=partner_ids,
        extra_context=extra_context,
    )
    partner_names = list(draft.pop("partner_names", []))

    if not use_llm:
        return draft

    try:
        provider = effective_llm_provider()
        settings = get_settings()
    except Exception:
        return draft

    if provider == "local" or not settings.llm_api_base or not settings.llm_api_key:
        return draft

    prompt_payload = {
        "institucion": organization.name,
        "proyecto": draft["project_title"],
        "convocatoria": opp.title,
        "entidad": opp.entity,
        "resumen_convocatoria": (opp.summary or opp.description or "")[:1200],
        "grupos": draft["matched_groups"],
        "aliados": partner_names,
        "activos_institucionales": draft["matched_assets"],
        "contexto_investigador": extra_context,
        "secciones": [{"criterion": s["criterion"], "base": s["content"]} for s in draft["sections"]],
    }

    system_msg = (
        "Eres un formulador senior de proyectos de I+D+i en español. "
        "Mejora y redacta cada sección propuesta con tono técnico-académico concreto, "
        "sin inventar cifras ni activos que no estén en el JSON de entrada. "
        'Responde EXCLUSIVAMENTE con un JSON válido: {"sections": [{"criterion": "...", "content": "..."}]}.'
    )

    try:
        async with httpx.AsyncClient(timeout=35.0) as client:
            resp = await client.post(
                f"{settings.llm_api_base.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {settings.llm_api_key}"},
                json={
                    "model": settings.llm_model,
                    "temperature": 0.3,
                    "messages": [
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": json.dumps(prompt_payload, ensure_ascii=False)},
                    ],
                },
            )
            resp.raise_for_status()
            raw_content = resp.json()["choices"][0]["message"]["content"]
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw_content).strip(), flags=re.IGNORECASE)
            parsed = json.loads(cleaned)
            llm_sections = parsed.get("sections") or []
            if isinstance(llm_sections, list) and llm_sections:
                by_crit = {
                    str(item.get("criterion") or "").strip(): str(item.get("content") or "").strip()
                    for item in llm_sections
                    if isinstance(item, dict)
                }
                updated = False
                for idx, sec in enumerate(draft["sections"]):
                    replacement = by_crit.get(sec["criterion"]) or (
                        str(llm_sections[idx].get("content") or "").strip()
                        if idx < len(llm_sections) and isinstance(llm_sections[idx], dict)
                        else ""
                    )
                    if replacement:
                        sec["content"] = replacement
                        updated = True
                if updated:
                    draft["mode"] = "llm"
                    draft["markdown"] = _render_draft_markdown(
                        draft["project_title"],
                        opp,
                        draft["matched_groups"],
                        partner_names,
                        draft["sections"],
                    )
    except Exception:
        pass

    return draft
