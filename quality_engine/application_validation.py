from __future__ import annotations

from pathlib import Path
from typing import Any

from core.statuses import PASSED_HUMANIZATION_STATUSES
from database.models import CandidateProfile
from quality_engine.factual_consistency import check_factual_consistency


def validate_application_package(
    *,
    profile: CandidateProfile,
    job: dict[str, Any],
    resume_pdf_path: str | None,
    cover_letter_text: str,
    summary_text: str,
    humanization_status: str,
    require_clever_humanized: bool = True,
) -> tuple[bool, list[str]]:
    issues: list[str] = []
    for req_field in ("name", "email", "phone"):
        if not getattr(profile, req_field, "").strip():
            issues.append(f"Missing required candidate field: {req_field}")

    if not resume_pdf_path or not Path(resume_pdf_path).exists():
        issues.append("Tailored resume PDF file does not exist.")

    facts_ok, fact_issues = check_factual_consistency(
        profile,
        job,
        {"summary": summary_text, "cover_letter": cover_letter_text},
    )
    if not facts_ok:
        issues.extend(fact_issues)

    if require_clever_humanized and humanization_status not in PASSED_HUMANIZATION_STATUSES:
        issues.append(
            f"Humanization gate blocked: status is '{humanization_status}' "
            f"(expected one of {sorted(PASSED_HUMANIZATION_STATUSES)})."
        )

    return (len(issues) == 0), issues
