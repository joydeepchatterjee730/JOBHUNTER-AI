from __future__ import annotations

from typing import Any

from resume_engine.resume_parser import extract_skills_from_text


def check_ats_alignment(resume_text: str, jd_text: str) -> dict[str, Any]:
    """Compute keyword alignment between tailored resume text and job description."""
    jd_keywords = extract_skills_from_text(jd_text)
    resume_lower = (resume_text or "").lower()
    matched = [kw for kw in jd_keywords if kw.lower() in resume_lower]
    missing = [kw for kw in jd_keywords if kw.lower() not in resume_lower]
    score = round((len(matched) / len(jd_keywords) * 100.0), 1) if jd_keywords else 100.0
    return {
        "ats_score": score,
        "matched_keywords": matched,
        "missing_keywords": missing,
        "total_jd_keywords": len(jd_keywords),
    }
