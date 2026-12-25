from __future__ import annotations

from typing import Any

from database.models import CandidateProfile
from resume_engine.resume_parser import extract_skills_from_text


def check_factual_consistency(
    profile: CandidateProfile,
    job: dict[str, Any],
    content_map: dict[str, str],
) -> tuple[bool, list[str]]:
    """Compare final application content against verified master profile and job metadata."""
    issues: list[str] = []
    verified_skills = {s.lower() for s in profile.all_skills()}

    for label, text in content_map.items():
        if not text:
            continue
        found = extract_skills_from_text(text)
        # Allow JD-referenced skills only if explicitly marked as learning/interest is absent;
        # flag fabricated claims strictly.
        if label == "summary":
            for sk in found:
                if sk.lower() not in verified_skills:
                    issues.append(f"[{label}] Mentions unverified skill: {sk}")
        company = (job.get("company") or "").strip()
        if label == "cover_letter" and company and company.lower() not in text.lower():
            issues.append(f"[{label}] Does not mention target company '{company}'.")
        if label == "cover_letter" and "MISSING_INFO:" in text:
            issues.append(f"[{label}] Contains unresolved MISSING_INFO placeholder.")

    return (len(issues) == 0), issues
