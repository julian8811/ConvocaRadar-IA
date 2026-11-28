"""Pillar 2 service: Auto-Fetch TdR PDFs and Co-Financing Budget Excel Export."""

from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.storage import put_bytes
from app.models import Opportunity, OpportunityDocument, Organization, ProposalBudget
from app.schemas.intelligence import BudgetLineItem, ProposalBudgetRead
from app.services.decision_ai import analyze_tdr_text, extract_pdf_text_bytes
from app.services.validation import is_public_http_url

MAX_PDF_BYTES = 15 * 1024 * 1024
_PDF_LINK_HINTS = (
    ".pdf",
    "terminos",
    "términos",
    "tdr",
    "bases",
    "anexo",
    "guia",
    "guía",
    "adenda",
    "resolucion",
    "resolución",
)


def _discover_pdf_links(base_url: str, html_bytes: bytes) -> list[str]:
    html_text = html_bytes.decode("utf-8", errors="ignore")
    tree = HTMLParser(html_text)
    found: list[str] = []
    seen: set[str] = set()

    for node in tree.css("a[href]"):
        href = (node.attributes.get("href") or "").strip()
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        resolved = urljoin(base_url, href)
        if not is_public_http_url(resolved):
            continue
        link_text = (node.text(strip=True) or "").lower()
        lower_url = resolved.lower()
        is_pdf = ".pdf" in lower_url.split("?")[0] or "pdf" in lower_url
        has_hint = any(hint in lower_url or hint in link_text for hint in _PDF_LINK_HINTS)
        if not (is_pdf or (has_hint and (".pdf" in lower_url or "download" in lower_url or "archivo" in lower_url))):
            continue
        if resolved not in seen:
            seen.add(resolved)
            found.append(resolved)

    return found


def _safe_pdf_filename(url: str, index: int) -> str:
    parsed = urlparse(url)
    candidate = Path(parsed.path).name or f"tdr-{index}.pdf"
    candidate = re.sub(r"[^A-Za-z0-9._-]+", "-", candidate).strip("-")
    if not candidate:
        candidate = f"tdr-{index}.pdf"
    if not candidate.lower().endswith(".pdf"):
        candidate = f"{candidate}.pdf"
    return candidate[:120]


async def auto_fetch_tdr_documents(
    db: Session,
    opp: Opportunity,
    *,
    max_files: int = 3,
    run_analysis: bool = True,
) -> dict:
    """Discover and download PDF TdRs from opportunity URLs, deduping by SHA-256."""
    seed_urls = [
        url
        for url in dict.fromkeys([opp.official_url, opp.application_url])
        if url and is_public_http_url(url)
    ]

    discovered_pdfs: list[str] = []
    skipped: list[str] = []
    downloaded: list[dict] = []

    if not seed_urls:
        return {
            "opportunity_id": opp.id,
            "scanned_urls": [],
            "discovered_pdf_urls": [],
            "downloaded": [],
            "skipped": ["La convocatoria no tiene official_url ni application_url pública válida."],
            "analysis": None,
        }

    existing_docs = list(
        db.scalars(
            select(OpportunityDocument).where(OpportunityDocument.opportunity_id == opp.id)
        )
    )
    by_checksum = {doc.checksum: doc for doc in existing_docs if doc.checksum}

    headers = {"User-Agent": "ConvocaRadar-TdRFetcher/1.0"}
    direct_payloads: dict[str, bytes] = {}

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers) as client:
        for seed in seed_urls:
            try:
                resp = await client.get(seed)
                resp.raise_for_status()
            except Exception as exc:
                skipped.append(f"{seed}: {exc.__class__.__name__}")
                continue

            final_url = str(resp.url)
            ctype = (resp.headers.get("content-type") or "").lower()
            raw = resp.content[: MAX_PDF_BYTES + 1]
            if "application/pdf" in ctype or raw.startswith(b"%PDF") or final_url.lower().split("?")[0].endswith(".pdf"):
                if is_public_http_url(final_url):
                    discovered_pdfs.append(final_url)
                    direct_payloads[final_url] = raw
            else:
                for link in _discover_pdf_links(final_url, raw):
                    if link not in discovered_pdfs:
                        discovered_pdfs.append(link)

        for idx, pdf_url in enumerate(discovered_pdfs[:max_files], start=1):
            content = direct_payloads.get(pdf_url)
            if content is None:
                try:
                    pdf_resp = await client.get(pdf_url)
                    pdf_resp.raise_for_status()
                    ctype = (pdf_resp.headers.get("content-type") or "").lower()
                    content = pdf_resp.content[: MAX_PDF_BYTES + 1]
                    if "pdf" not in ctype and not content.startswith(b"%PDF"):
                        skipped.append(f"{pdf_url}: no es un PDF válido ({ctype or 'unknown'})")
                        continue
                except Exception as exc:
                    skipped.append(f"{pdf_url}: {exc.__class__.__name__}")
                    continue

            if len(content) > MAX_PDF_BYTES:
                skipped.append(f"{pdf_url}: excede tamaño máximo permitido (15 MB)")
                continue

            checksum = hashlib.sha256(content).hexdigest()
            existing = by_checksum.get(checksum)
            if existing is not None:
                downloaded.append(
                    {
                        "document_id": existing.id,
                        "file_name": existing.file_name,
                        "source_url": pdf_url,
                        "checksum": checksum,
                        "deduplicated": True,
                        "extracted_chars": len(existing.text_content or ""),
                    }
                )
                continue

            text_content = extract_pdf_text_bytes(content)
            safe_name = _safe_pdf_filename(pdf_url, idx)
            storage_key = f"opportunities/{opp.id}/{checksum[:16]}-{safe_name}"
            stored = put_bytes(storage_key, content, "application/pdf")

            doc = OpportunityDocument(
                opportunity_id=opp.id,
                file_name=safe_name,
                file_type="application/pdf",
                file_url=pdf_url,
                storage_path=stored.storage_path,
                text_content=text_content,
                checksum=checksum,
            )
            db.add(doc)
            db.flush()
            by_checksum[checksum] = doc
            downloaded.append(
                {
                    "document_id": doc.id,
                    "file_name": doc.file_name,
                    "source_url": pdf_url,
                    "checksum": checksum,
                    "deduplicated": False,
                    "extracted_chars": len(text_content),
                }
            )

    analysis = None
    if run_analysis and downloaded:
        docs_for_analysis = [
            doc
            for doc in db.scalars(
                select(OpportunityDocument).where(OpportunityDocument.opportunity_id == opp.id)
            )
            if (doc.text_content or "").strip()
        ]
        combined_text = "\n\n".join(doc.text_content for doc in docs_for_analysis)
        if combined_text.strip() and docs_for_analysis:
            analysis = analyze_tdr_text(docs_for_analysis[0], combined_text)

    return {
        "opportunity_id": opp.id,
        "scanned_urls": seed_urls,
        "discovered_pdf_urls": discovered_pdfs,
        "downloaded": downloaded,
        "skipped": skipped,
        "analysis": analysis,
    }


def serialize_budget(budget: ProposalBudget) -> ProposalBudgetRead:
    items = [BudgetLineItem(**raw) for raw in (budget.items or [])]
    req = round(sum(item.requested_amount for item in items), 2) if items else round(float(budget.total_requested or 0.0), 2)
    cash = round(sum(item.cofinancing_cash for item in items), 2) if items else round(float(budget.total_cofinancing_cash or 0.0), 2)
    inkind = round(sum(item.cofinancing_inkind for item in items), 2) if items else round(float(budget.total_cofinancing_inkind or 0.0), 2)
    total_project = round(req + cash + inkind, 2)
    ratio = round(((cash + inkind) / total_project) * 100.0, 1) if total_project > 0 else 0.0
    return ProposalBudgetRead(
        id=budget.id,
        organization_id=budget.organization_id,
        opportunity_id=budget.opportunity_id,
        created_by=budget.created_by,
        currency=budget.currency,
        total_requested=req,
        total_cofinancing_cash=cash,
        total_cofinancing_inkind=inkind,
        total_project=total_project,
        cofinancing_ratio_pct=ratio,
        items=items,
        notes=budget.notes or "",
        created_at=budget.created_at,
        updated_at=budget.updated_at,
    )


def export_budget_xlsx(
    opp: Opportunity,
    organization: Organization,
    budget_read: ProposalBudgetRead,
) -> bytes:
    """Export Co-Financing Budget to a Colmayor-styled XLSX workbook."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Presupuesto"

    green_fill = PatternFill(start_color="1B5E20", end_color="1B5E20", fill_type="solid")
    sub_fill = PatternFill(start_color="E8F5E9", end_color="E8F5E9", fill_type="solid")
    white_bold = Font(color="FFFFFF", bold=True, size=11)
    bold_font = Font(bold=True, size=10)

    ws.merge_cells("A1:F1")
    ws["A1"] = f"Matriz Presupuestal y Contrapartida — {organization.name}"
    ws["A1"].fill = green_fill
    ws["A1"].font = Font(color="FFFFFF", bold=True, size=13)
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 28

    ws["A2"] = "Convocatoria:"
    ws["A2"].font = bold_font
    ws.merge_cells("B2:F2")
    ws["B2"] = f"{opp.title} ({opp.entity})"

    ws["A3"] = "Moneda:"
    ws["A3"].font = bold_font
    ws["B3"] = budget_read.currency
    ws["C3"] = "% Contrapartida:"
    ws["C3"].font = bold_font
    ws["D3"] = f"{budget_read.cofinancing_ratio_pct:.1f}%"

    headers = [
        "Rubro",
        "Descripción",
        f"Solicitado ({budget_read.currency})",
        f"Contrapartida Efectivo ({budget_read.currency})",
        f"Contrapartida Especie ({budget_read.currency})",
        f"Total Rubro ({budget_read.currency})",
    ]
    header_row = 5
    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col_idx, value=header)
        cell.fill = green_fill
        cell.font = white_bold
        cell.alignment = Alignment(horizontal="center" if col_idx >= 3 else "left")

    row_idx = header_row + 1
    for item in budget_read.items:
        row_total = item.requested_amount + item.cofinancing_cash + item.cofinancing_inkind
        ws.cell(row=row_idx, column=1, value=item.rubro)
        ws.cell(row=row_idx, column=2, value=item.description)
        for col_idx, amount in (
            (3, item.requested_amount),
            (4, item.cofinancing_cash),
            (5, item.cofinancing_inkind),
            (6, row_total),
        ):
            num_cell = ws.cell(row=row_idx, column=col_idx, value=float(amount))
            num_cell.number_format = "#,##0.00"
        row_idx += 1

    ws.cell(row=row_idx, column=1, value="TOTAL PROYECTO").font = bold_font
    ws.cell(row=row_idx, column=1).fill = sub_fill
    ws.cell(row=row_idx, column=2, value=f"Contrapartida total: {budget_read.cofinancing_ratio_pct:.1f}%").fill = sub_fill
    for col_idx, amount in (
        (3, budget_read.total_requested),
        (4, budget_read.total_cofinancing_cash),
        (5, budget_read.total_cofinancing_inkind),
        (6, budget_read.total_project),
    ):
        total_cell = ws.cell(row=row_idx, column=col_idx, value=float(amount))
        total_cell.font = bold_font
        total_cell.fill = sub_fill
        total_cell.number_format = "#,##0.00"

    if budget_read.notes:
        notes_row = row_idx + 2
        ws.cell(row=notes_row, column=1, value="Observaciones:").font = bold_font
        ws.merge_cells(start_row=notes_row, start_column=2, end_row=notes_row, end_column=6)
        ws.cell(row=notes_row, column=2, value=budget_read.notes)

    widths = {1: 28, 2: 38, 3: 22, 4: 26, 5: 26, 6: 22}
    for col_idx, width in widths.items():
        col_letter = chr(64 + col_idx)
        ws.column_dimensions[col_letter].width = width

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
