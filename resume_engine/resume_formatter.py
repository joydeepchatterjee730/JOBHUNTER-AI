from __future__ import annotations

from typing import Any


def format_resume_plain_text(data: dict[str, Any]) -> str:
    """Render ATS-friendly plain text representation for checking and validation."""
    lines: list[str] = []
    lines.append(data.get("name", ""))
    contact = " | ".join(
        filter(
            None,
            [
                data.get("email", ""),
                data.get("phone", ""),
                data.get("location", ""),
                data.get("linkedin_url", ""),
                data.get("github_url", ""),
                data.get("portfolio_url", ""),
            ],
        )
    )
    if contact:
        lines.append(contact)
    lines.append("")

    if data.get("summary"):
        lines.append("SUMMARY")
        lines.append(data["summary"])
        lines.append("")

    if data.get("skills"):
        lines.append("TECHNICAL SKILLS")
        lines.append(", ".join(data["skills"]))
        lines.append("")

    if data.get("experiences"):
        lines.append("EXPERIENCE")
        for exp in data["experiences"]:
            date_str = " - ".join(filter(None, [exp.get("start_date"), exp.get("end_date")]))
            lines.append(f"{exp.get('role', '')} | {exp.get('company', '')} ({date_str})")
            for b in exp.get("bullets", []):
                lines.append(f"- {b}")
        lines.append("")

    if data.get("projects"):
        lines.append("PROJECTS")
        for proj in data["projects"]:
            techs = ", ".join(proj.get("technologies", []))
            header = f"{proj.get('name', '')}" + (f" ({techs})" if techs else "")
            lines.append(header)
            if proj.get("description"):
                lines.append(f"- {proj['description']}")
            for h in proj.get("highlights", []):
                lines.append(f"- {h}")
        lines.append("")

    if data.get("education"):
        lines.append("EDUCATION")
        for edu in data["education"]:
            parts = filter(
                None,
                [
                    edu.get("degree"),
                    edu.get("branch"),
                    edu.get("institution"),
                    edu.get("graduation_year"),
                    f"CGPA: {edu['cgpa']}" if edu.get("cgpa") else "",
                ],
            )
            lines.append(" | ".join(parts))
        lines.append("")

    if data.get("certifications"):
        lines.append("CERTIFICATIONS")
        for c in data["certifications"]:
            lines.append(f"- {c}")
        lines.append("")

    if data.get("achievements"):
        lines.append("ACHIEVEMENTS")
        for a in data["achievements"]:
            lines.append(f"- {a}")

    return "\n".join(lines).strip()
