"""Zero-dependency OOXML (.docx) and ReportLab (.pdf) institutional document builders."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>
"""

_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""


def _w_paragraph(text: str, *, bold: bool = False, size_half_pt: int = 22, color_hex: str | None = None) -> str:
    safe = xml_escape(text or "")
    rpr_parts = [f'<w:sz w:val="{size_half_pt}"/><w:szCs w:val="{size_half_pt}"/>']
    if bold:
        rpr_parts.append("<w:b/>")
    if color_hex:
        rpr_parts.append(f'<w:color w:val="{color_hex}"/>')
    rpr = f"<w:rPr>{''.join(rpr_parts)}</w:rPr>"
    return f"<w:p><w:r>{rpr}<w:t xml:space=\"preserve\">{safe}</w:t></w:r></w:p>"


def build_docx_bytes(
    *,
    title: str,
    subtitle: str = "",
    metadata: list[tuple[str, str]] | None = None,
    sections: list[tuple[str, str]] | None = None,
) -> bytes:
    """Build a standalone, valid OOXML (.docx) document natively via zipfile + XML."""
    paragraphs: list[str] = [
        _w_paragraph(title, bold=True, size_half_pt=32, color_hex="005652"),
    ]
    if subtitle:
        paragraphs.append(_w_paragraph(subtitle, bold=False, size_half_pt=20, color_hex="475569"))
    paragraphs.append(_w_paragraph(""))

    for label, value in (metadata or []):
        paragraphs.append(_w_paragraph(f"{label}: {value}", bold=False, size_half_pt=21))

    if metadata:
        paragraphs.append(_w_paragraph(""))

    for heading, body in (sections or []):
        paragraphs.append(_w_paragraph(heading, bold=True, size_half_pt=26, color_hex="005652"))
        for line in (body or "").splitlines():
            clean = line.strip()
            if clean:
                paragraphs.append(_w_paragraph(clean, bold=False, size_half_pt=22))
        paragraphs.append(_w_paragraph(""))

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(paragraphs)}<w:sectPr/></w:body>"
        "</w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _RELS_XML)
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
    return buf.getvalue()


def _endorsement_status_text(status: str) -> str:
    if status == "approved":
        return "APROBADO — AVAL INSTITUCIONAL DEFINITIVO"
    if status == "faculty_approved":
        return "VISTO BUENO DE DECANATURA (PENDIENTE AVAL INSTITUCIONAL FINAL)"
    return status.upper()


def build_endorsement_letter_pdf(
    *,
    req,
    opp,
    org,
    faculty_name: str | None,
    requester_name: str,
    reviewer_name: str | None,
) -> bytes:
    """Render an institutional Endorsement Letter (Carta de Aval) PDF via ReportLab."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=48,
        rightMargin=48,
        topMargin=46,
        bottomMargin=46,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ColmayorTitle",
        parent=styles["Heading1"],
        fontSize=15,
        leading=20,
        textColor=colors.HexColor("#005652"),
        spaceAfter=6,
    )
    sub_style = ParagraphStyle(
        "ColmayorSub",
        parent=styles["Normal"],
        fontSize=9.5,
        textColor=colors.HexColor("#475569"),
        spaceAfter=14,
    )
    body_style = ParagraphStyle(
        "ColmayorBody",
        parent=styles["Normal"],
        fontSize=10.5,
        leading=15,
        spaceAfter=10,
    )

    issue_date = datetime.now(UTC).strftime("%Y-%m-%d")
    status_label = _endorsement_status_text(req.status)
    story = [
        Paragraph(xml_escape(org.name or "Institución"), title_style),
        Paragraph(
            f"Carta de Aval Institucional · Radicado {xml_escape(req.id[:8].upper())} · Fecha: {issue_date}",
            sub_style,
        ),
        Paragraph(
            f"<b>Estado del trámite:</b> {xml_escape(status_label)}",
            body_style,
        ),
        Paragraph(
            f"Por medio del presente documento se deja constancia del aval para la postulación del proyecto "
            f"<b>«{xml_escape(req.project_title)}»</b> ante la convocatoria "
            f"<b>«{xml_escape(opp.title if opp else req.opportunity_id)}»</b>"
            + (f" de <b>{xml_escape(opp.entity)}</b>." if opp and opp.entity else "."),
            body_style,
        ),
        Spacer(1, 8),
    ]

    rows = [
        ["Investigador proponente", requester_name],
        ["Facultad / Unidad", faculty_name or "Institucional"],
        ["Grupo de investigación", req.research_group or "Por definir"],
        [
            "Monto solicitado",
            f"{req.requested_amount:,.0f}" if req.requested_amount is not None else "Según presupuesto oficial",
        ],
        ["Observaciones de revisión", req.reviewer_notes or "Sin observaciones adicionales."],
        ["Revisor autorizado", reviewer_name or "Dirección / Vicerrectoría de Investigación"],
    ]
    tbl = Table(rows, colWidths=[150, 345])
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#E8F6F5")),
                ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#005652")),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("PADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(tbl)
    story.append(Spacer(1, 18))
    if req.summary:
        story.append(Paragraph(f"<b>Resumen ejecutivo:</b> {xml_escape(req.summary)}", body_style))
        story.append(Spacer(1, 14))
    story.append(
        Paragraph(
            f"Atentamente,<br/><br/><b>{xml_escape(reviewer_name or 'Dirección de Investigaciones')}</b><br/>"
            f"{xml_escape(org.name or 'Institución')}",
            body_style,
        )
    )
    doc.build(story)
    return buf.getvalue()


def build_endorsement_letter_docx(
    *,
    req,
    opp,
    org,
    faculty_name: str | None,
    requester_name: str,
    reviewer_name: str | None,
) -> bytes:
    """Render matching Carta de Aval Institucional as editable OOXML (.docx)."""
    issue_date = datetime.now(UTC).strftime("%Y-%m-%d")
    status_label = _endorsement_status_text(req.status)
    metadata = [
        ("Radicado", req.id[:8].upper()),
        ("Fecha de emisión", issue_date),
        ("Estado", status_label),
        ("Convocatoria", opp.title if opp else req.opportunity_id),
        ("Entidad financiadora", opp.entity if opp else "N/D"),
        ("Proyecto", req.project_title),
        ("Investigador proponente", requester_name),
        ("Facultad / Unidad", faculty_name or "Institucional"),
        ("Grupo de investigación", req.research_group or "Por definir"),
        (
            "Monto solicitado",
            f"{req.requested_amount:,.0f}" if req.requested_amount is not None else "Según presupuesto",
        ),
    ]
    sections = [
        (
            "Constancia de Aval",
            f"Se deja constancia del aval institucional para la postulación del proyecto «{req.project_title}» "
            f"bajo el estado: {status_label}.\n"
            f"Observaciones: {req.reviewer_notes or 'Sin observaciones adicionales.'}",
        ),
    ]
    if req.summary:
        sections.append(("Resumen Ejecutivo", req.summary))
    sections.append(
        (
            "Firma Autorizada",
            f"{reviewer_name or 'Dirección de Investigaciones'}\n{org.name or 'Institución'}",
        )
    )
    return build_docx_bytes(
        title=f"Carta de Aval Institucional — {org.name or 'Institución'}",
        subtitle="Vicerrectoría / Dirección de Investigaciones",
        metadata=metadata,
        sections=sections,
    )
