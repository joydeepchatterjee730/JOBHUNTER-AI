from __future__ import annotations

from typing import Any

from database.models import CandidateProfile
from resume_engine.resume_parser import extract_skills_from_text


def _build_verified_narrative(profile: CandidateProfile) -> str:
    """Concatenate factual profile text normalized for hyphen/whitespace comparisons."""
    parts: list[str] = [profile.summary or ""]
    for exp in list(profile.internships) + list(profile.employment_experience):
        parts.extend([exp.role or "", exp.company or "", " ".join(exp.bullets or []), " ".join(exp.skills or [])])
    for proj in profile.projects:
        parts.extend([proj.name or "", proj.description or "", " ".join(proj.highlights or []), " ".join(proj.technologies or [])])
    text = " ".join(parts).lower()
    return text.replace("-", " ").replace("–", " ")


def _skill_is_verified(skill: str, verified_skills: set[str], verified_narrative: str = "") -> bool:
    s = skill.strip().lower()
    if s in verified_skills:
        return True
    # Match base name when profile stores "<name>.js" (e.g. "Express" <-> "Express.js")
    if f"{s}.js" in verified_skills or s.removesuffix(".js") in verified_skills:
        return True
    # Check verbatim evidence in verified profile bullets/descriptions (multi-word terms only, >= 6 chars)
    s_norm = s.replace("-", " ")
    if len(s_norm) >= 6 and " " in s_norm and verified_narrative and s_norm in verified_narrative:
        return True
    return False


def validate_tailored_resume(
    tailored_data: dict[str, Any],
    profile: CandidateProfile,
) -> tuple[bool, list[str]]:
    """Verify the tailored resume introduces NO fabricated skills, companies, or identity changes."""
    issues: list[str] = []

    if profile.name and tailored_data.get("name", "").strip().lower() != profile.name.strip().lower():
        issues.append("Candidate name mismatch against master profile.")
    if profile.email and tailored_data.get("email", "").strip().lower() != profile.email.strip().lower():
        issues.append("Candidate email mismatch against master profile.")

    verified_skills = {s.lower() for s in profile.all_skills()}
    verified_narrative = _build_verified_narrative(profile)
    tailored_skills = tailored_data.get("skills", [])
    for sk in tailored_skills:
        if not _skill_is_verified(sk, verified_skills, verified_narrative):
            issues.append(f"Unverified skill added in skills section: {sk}")

    # Check if summary introduces known technical skills absent from profile
    summary_skills = extract_skills_from_text(tailored_data.get("summary", ""))
    for sk in summary_skills:
        if not _skill_is_verified(sk, verified_skills, verified_narrative):
            issues.append(f"Unverified skill mentioned in summary: {sk}")

    # Check company names match master profile
    verified_companies = {
        e.company.strip().lower()
        for e in (list(profile.employment_experience) + list(profile.internships))
    }
    for exp in tailored_data.get("experiences", []):
        comp = str(exp.get("company", "")).strip().lower()
        if comp and verified_companies and comp not in verified_companies:
            issues.append(f"Unverified company in experience: {exp.get('company')}")

    return (len(issues) == 0), issues
