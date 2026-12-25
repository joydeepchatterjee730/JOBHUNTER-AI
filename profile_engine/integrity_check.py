from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from database.models import CandidateProfile
from resume_engine.resume_parser import extract_resume_text

_URL_RE = re.compile(r"^https?://[^\s]+\.[^\s]+$", re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


def check_profile_integrity(
    profile: CandidateProfile,
    master_resume_path: Path | None = None,
) -> dict[str, Any]:
    """Audit master_profile.json consistency against master_resume.pdf/docx.

    Checks:
    - Required contact details & URL formats
    - Duplicate skills (case/punctuation normalized)
    - Graduation year, CGPA, and internship date ordering & presence in master resume
    - Unsupported / misparsed education or project entries
    """
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, str] = {}

    # 1. Required fields & contact format
    for req in ("name", "email", "phone", "university", "graduation_year"):
        if not str(getattr(profile, req, "") or "").strip():
            errors.append(f"Missing required profile field: '{req}'")
    if profile.email and not _EMAIL_RE.match(profile.email.strip()):
        errors.append(f"Invalid email format: '{profile.email}'")
    for url_field in ("linkedin_url", "github_url", "portfolio_url"):
        val = str(getattr(profile, url_field, "") or "").strip()
        if val and not _URL_RE.match(val):
            errors.append(f"Malformed URL in '{url_field}': '{val}'")
    checks["contact_and_urls"] = "FAIL" if any("Missing required" in e or "Invalid email" in e or "Malformed URL" in e for e in errors) else "PASS"

    # 2. Duplicate skills check within each bucket (case-insensitive & .js stripped normalization)
    # Note: technical_skills legitimately mirrors programming_languages/frameworks/tools as a flat summary.
    all_skills = profile.all_skills()
    dup_skills: list[str] = []
    for bucket_name, bucket_vals in (
        ("technical_skills", profile.technical_skills),
        ("programming_languages", profile.programming_languages),
        ("frameworks", profile.frameworks),
        ("tools", profile.tools),
    ):
        seen_norm: dict[str, str] = {}
        for sk in bucket_vals:
            norm = re.sub(r"\.js$", "", sk.strip().lower())
            norm = re.sub(r"\s+", " ", norm)
            if norm in seen_norm and seen_norm[norm].lower() != sk.lower():
                dup_skills.append(f"{bucket_name}: '{seen_norm[norm]}' vs '{sk}'")
            elif norm in seen_norm:
                dup_skills.append(f"{bucket_name}: duplicate '{sk}'")
            else:
                seen_norm[norm] = sk
    if dup_skills:
        warnings.append(f"Duplicate/near-duplicate skills detected: {', '.join(dup_skills)}")
        checks["skills_dedup"] = "WARN"
    else:
        checks["skills_dedup"] = "PASS"

    # 3. Date sanity for graduation year & internships/employment
    grad_years = [int(y) for y in _YEAR_RE.findall(str(profile.graduation_year or ""))]
    if not grad_years:
        errors.append(f"Graduation year unparseable: '{profile.graduation_year}'")
        checks["graduation_year"] = "FAIL"
    else:
        checks["graduation_year"] = "PASS"
        gy = grad_years[0]
        if gy < 2015 or gy > 2032:
            warnings.append(f"Unusual graduation year: {gy}")

    date_issues: list[str] = []
    for section, entries in (("internship", profile.internships), ("employment", profile.employment_experience)):
        for entry in entries:
            sd_years = [int(y) for y in _YEAR_RE.findall(entry.start_date or "")]
            ed_str = (entry.end_date or "").lower()
            if ed_str and not any(t in ed_str for t in ("present", "current", "ongoing")):
                ed_years = [int(y) for y in _YEAR_RE.findall(entry.end_date or "")]
                if sd_years and ed_years and ed_years[0] < sd_years[0]:
                    date_issues.append(f"{section} '{entry.company}' end year {ed_years[0]} < start year {sd_years[0]}")
    if date_issues:
        errors.extend(date_issues)
        checks["experience_dates"] = "FAIL"
    else:
        checks["experience_dates"] = "PASS"

    # 4. CGPA sanity
    cgpa_str = str(profile.cgpa or "").strip()
    if cgpa_str:
        m = re.search(r"(\d+(?:\.\d+)?)", cgpa_str)
        if not m or not (0.0 < float(m.group(1)) <= 10.0):
            errors.append(f"CGPA out of expected 0–10 range: '{cgpa_str}'")
            checks["cgpa"] = "FAIL"
        else:
            checks["cgpa"] = "PASS"
    else:
        warnings.append("CGPA not set in profile.")
        checks["cgpa"] = "WARN"

    # 5. Cross-check against master resume text if available
    if master_resume_path and Path(master_resume_path).exists():
        raw_text = extract_resume_text(Path(master_resume_path))
        low_text = raw_text.lower()
        resume_mismatches: list[str] = []

        if profile.name and profile.name.lower() not in low_text:
            resume_mismatches.append(f"Profile name '{profile.name}' not found verbatim in master resume")
        if profile.email and profile.email.lower() not in low_text:
            resume_mismatches.append(f"Profile email '{profile.email}' not found in master resume")
        if grad_years and str(grad_years[0]) not in raw_text:
            resume_mismatches.append(f"Graduation year '{grad_years[0]}' not found in master resume text")
        if cgpa_str and cgpa_str not in raw_text:
            resume_mismatches.append(f"CGPA '{cgpa_str}' not found in master resume text")
        for intr in profile.internships:
            if intr.company and intr.company.lower() not in low_text:
                resume_mismatches.append(f"Internship company '{intr.company}' not found in master resume")
        for proj in profile.projects:
            p_head = (proj.name or "").split("–")[0].split("-")[0].strip().lower()
            if p_head and p_head not in low_text:
                warnings.append(f"Project '{proj.name}' not found verbatim in master resume (verify GitHub source)")
        if resume_mismatches:
            errors.extend(resume_mismatches)
            checks["master_resume_consistency"] = "FAIL"
        else:
            checks["master_resume_consistency"] = "PASS"
    else:
        warnings.append("Master resume file not found for cross-verification.")
        checks["master_resume_consistency"] = "SKIPPED"

    # 6. Project URL format check
    for proj in profile.projects:
        if proj.github_url and not _URL_RE.match(proj.github_url.strip()):
            warnings.append(f"Project '{proj.name}' has malformed GitHub URL: '{proj.github_url}'")
    checks["projects_metadata"] = "PASS" if len(profile.projects) >= 1 else "WARN"

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "summary": {
            "name": profile.name,
            "graduation_year": profile.graduation_year,
            "cgpa": profile.cgpa,
            "skills_count": len(all_skills),
            "internships_count": len(profile.internships),
            "employment_count": len(profile.employment_experience),
            "projects_count": len(profile.projects),
            "certifications_count": len(profile.certifications),
            "achievements_count": len(profile.achievements),
            "work_authorization_status": (
                "UNKNOWN"
                if (profile.work_authorization or "").strip().upper() in ("", "UNKNOWN")
                else profile.work_authorization.strip()
            ),
            "work_authorization_set": (profile.work_authorization or "").strip().upper() not in ("", "UNKNOWN"),
        },
    }
