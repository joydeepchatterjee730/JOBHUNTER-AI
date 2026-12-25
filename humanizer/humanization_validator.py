from __future__ import annotations

from typing import Any

from database.models import CandidateProfile
from resume_engine.resume_parser import extract_skills_from_text
from resume_engine.resume_validator import _build_verified_narrative, _skill_is_verified


def validate_humanized_content(
    original_text: str,
    humanized_text: str,
    profile: CandidateProfile,
) -> tuple[bool, list[str]]:
    """Ensure humanization did NOT alter facts, invent unsupported skills, or wipe content."""
    issues: list[str] = []
    if not (humanized_text or "").strip():
        return False, ["Humanized text is empty."]
    if len(humanized_text.strip()) < max(20, int(len(original_text.strip()) * 0.35)):
        issues.append("Humanized text is suspiciously shorter than original (>65% reduction).")

    verified_skills = {s.lower() for s in profile.all_skills()}
    verified_narrative = _build_verified_narrative(profile)
    orig_skills = {s.lower() for s in extract_skills_from_text(original_text)}
    new_skills = extract_skills_from_text(humanized_text)

    for sk in new_skills:
        if sk.lower() not in orig_skills and not _skill_is_verified(sk, verified_skills, verified_narrative):
            issues.append(f"Humanized text introduced unsupported skill: '{sk}'")

    if profile.name and profile.name.lower() in original_text.lower():
        if profile.name.lower() not in humanized_text.lower():
            issues.append("Humanized text dropped candidate name.")

    if profile.graduation_year and profile.graduation_year in original_text:
        if profile.graduation_year not in humanized_text:
            issues.append(f"Humanized text altered/dropped graduation year {profile.graduation_year}.")

    if profile.cgpa and profile.cgpa in original_text:
        if profile.cgpa not in humanized_text:
            issues.append(f"Humanized text altered/dropped CGPA {profile.cgpa}.")

    return (len(issues) == 0), issues
