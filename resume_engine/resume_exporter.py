from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from docx import Document
from docx.shared import Inches, Pt
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer

from core.utils import safe_filename


def build_resume_filename(company: str, role: str, ext: str) -> str:
    date_str = datetime.now().strftime("%Y%m%d")
    return f"{safe_filename(company, 28)}_{safe_filename(role, 32)}_{date_str}_Resume.{ext.lstrip('.')}"


def export_docx(data: dict[str, Any], out_path: Path) -> Path:
    """Export clean, ATS-friendly single-column DOCX (no tables/graphics)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    for section in doc.sections:
        section.top_margin = Inches(0.55)
        section.bottom_margin = Inches(0.55)
        section.left_margin = Inches(0.6)
        section.right_margin = Inches(0.6)

    name_p = doc.add_paragraph()
    run = name_p.add_run(data.get("name") or "Candidate")
    run.bold = True
    run.font.size = Pt(16)

    contact = " | ".join(
        filter(
            None,
            [
                data.get("email"),
                data.get("phone"),
                data.get("location"),
                data.get("linkedin_url"),
                data.get("github_url"),
                data.get("portfolio_url"),
            ],
        )
    )
    if contact:
        cp = doc.add_paragraph(contact)
        cp.runs[0].font.size = Pt(9.5)

    def _add_heading(title: str) -> None:
        h = doc.add_paragraph()
        r = h.add_run(title.upper())
        r.bold = True
        r.font.size = Pt(10.5)
        h.paragraph_format.space_before = Pt(8)
        h.paragraph_format.space_after = Pt(2)

    if data.get("summary"):
        _add_heading("Summary")
        p = doc.add_paragraph(data["summary"])
        p.runs[0].font.size = Pt(9.5)

    if data.get("skills"):
        _add_heading("Technical Skills")
        p = doc.add_paragraph(", ".join(data["skills"]))
        p.runs[0].font.size = Pt(9.5)

    if data.get("experiences"):
        _add_heading("Experience")
        for exp in data["experiences"]:
            date_str = " - ".join(filter(None, [exp.get("start_date"), exp.get("end_date")]))
            ep = doc.add_paragraph()
            er = ep.add_run(f"{exp.get('role', '')} — {exp.get('company', '')}" + (f" ({date_str})" if date_str else ""))
            er.bold = True
            er.font.size = Pt(9.8)
            for b in exp.get("bullets", []):
                bp = doc.add_paragraph(b, style="List Bullet")
                bp.runs[0].font.size = Pt(9.2)

    if data.get("projects"):
        _add_heading("Projects")
        for proj in data["projects"]:
            techs = ", ".join(proj.get("technologies", []))
            pp = doc.add_paragraph()
            pr = pp.add_run(proj.get("name", "") + (f" | {techs}" if techs else ""))
            pr.bold = True
            pr.font.size = Pt(9.8)
            if proj.get("description"):
                bp = doc.add_paragraph(proj["description"], style="List Bullet")
                bp.runs[0].font.size = Pt(9.2)
            for h_item in proj.get("highlights", []):
                bp = doc.add_paragraph(h_item, style="List Bullet")
                bp.runs[0].font.size = Pt(9.2)

    if data.get("education"):
        _add_heading("Education")
        for edu in data["education"]:
            line = " | ".join(
                filter(
                    None,
                    [
                        f"{edu.get('degree', '')} {edu.get('branch', '')}".strip(),
                        edu.get("institution"),
                        edu.get("graduation_year"),
                        f"CGPA: {edu['cgpa']}" if edu.get("cgpa") else "",
                    ],
                )
            )
            p = doc.add_paragraph(line)
            p.runs[0].font.size = Pt(9.5)

    if data.get("certifications"):
        _add_heading("Certifications")
        for c in data["certifications"]:
            bp = doc.add_paragraph(c, style="List Bullet")
            bp.runs[0].font.size = Pt(9.2)

    if data.get("achievements"):
        _add_heading("Achievements")
        for a in data["achievements"]:
            bp = doc.add_paragraph(a, style="List Bullet")
            bp.runs[0].font.size = Pt(9.2)

    doc.save(str(out_path))
    return out_path


def export_pdf(data: dict[str, Any], out_path: Path) -> Path:
    """Export clean, ATS-parseable single-column PDF via ReportLab."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=LETTER,
        leftMargin=0.55 * inch,
        rightMargin=0.55 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.5 * inch,
    )
    styles = getSampleStyleSheet()
    name_style = ParagraphStyle("Name", parent=styles["Heading1"], fontSize=16, spaceAfter=2)
    contact_style = ParagraphStyle("Contact", parent=styles["Normal"], fontSize=9, spaceAfter=6)
    sec_style = ParagraphStyle("Sec", parent=styles["Heading2"], fontSize=10.5, spaceBefore=8, spaceAfter=2)
    body_style = ParagraphStyle("Body", parent=styles["Normal"], fontSize=9.2, leading=12)
    bold_style = ParagraphStyle("Bold", parent=styles["Normal"], fontSize=9.5, leading=12, spaceBefore=3)
    bullet_style = ParagraphStyle("Bul", parent=styles["Normal"], fontSize=9, leading=11.5, leftIndent=12)

    story = [Paragraph(escape(data.get("name") or "Candidate"), name_style)]
    contact = " | ".join(
        filter(
            None,
            [
                data.get("email"),
                data.get("phone"),
                data.get("location"),
                data.get("linkedin_url"),
                data.get("github_url"),
                data.get("portfolio_url"),
            ],
        )
    )
    if contact:
        story.append(Paragraph(escape(contact), contact_style))
    story.append(HRFlowable(width="100%", thickness=0.6))

    def _sec(title: str) -> None:
        story.append(Paragraph(escape(title.upper()), sec_style))
        story.append(HRFlowable(width="100%", thickness=0.3))
        story.append(Spacer(1, 3))

    if data.get("summary"):
        _sec("Summary")
        story.append(Paragraph(escape(data["summary"]), body_style))

    if data.get("skills"):
        _sec("Technical Skills")
        story.append(Paragraph(escape(", ".join(data["skills"])), body_style))

    if data.get("experiences"):
        _sec("Experience")
        for exp in data["experiences"]:
            date_str = " - ".join(filter(None, [exp.get("start_date"), exp.get("end_date")]))
            title = f"<b>{escape(exp.get('role', ''))}</b> — {escape(exp.get('company', ''))}"
            if date_str:
                title += f" ({escape(date_str)})"
            story.append(Paragraph(title, bold_style))
            for b in exp.get("bullets", []):
                story.append(Paragraph(f"• {escape(b)}", bullet_style))

    if data.get("projects"):
        _sec("Projects")
        for proj in data["projects"]:
            techs = ", ".join(proj.get("technologies", []))
            head = f"<b>{escape(proj.get('name', ''))}</b>"
            if techs:
                head += f" | {escape(techs)}"
            story.append(Paragraph(head, bold_style))
            if proj.get("description"):
                story.append(Paragraph(f"• {escape(proj['description'])}", bullet_style))
            for h_item in proj.get("highlights", []):
                story.append(Paragraph(f"• {escape(h_item)}", bullet_style))

    if data.get("education"):
        _sec("Education")
        for edu in data["education"]:
            line = " | ".join(
                filter(
                    None,
                    [
                        f"{edu.get('degree', '')} {edu.get('branch', '')}".strip(),
                        edu.get("institution"),
                        edu.get("graduation_year"),
                        f"CGPA: {edu['cgpa']}" if edu.get("cgpa") else "",
                    ],
                )
            )
            story.append(Paragraph(escape(line), body_style))

    if data.get("certifications"):
        _sec("Certifications")
        for c in data["certifications"]:
            story.append(Paragraph(f"• {escape(c)}", bullet_style))

    if data.get("achievements"):
        _sec("Achievements")
        for a in data["achievements"]:
            story.append(Paragraph(f"• {escape(a)}", bullet_style))

    doc.build(story)
    return out_path
