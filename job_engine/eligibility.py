from __future__ import annotations

import re
from typing import Any

from database.models import CandidateProfile
from job_engine.freshness_filter import classify_remote_scope

_EXTRA_SENIOR_PATTERNS = re.compile(
    r"\b(sde[\s\-]?3|sde[\s\-]?iii|swe[\s\-]?3|l5|l6|l7|sr\.?|manager\s+ii|director|vp|cto|svp|engineering\s+manager|staff|principal|head\s+of|cluster\s+head)\b",
    re.IGNORECASE,
)
_NON_TARGET_ROLE_PATTERNS = re.compile(
    r"\b(legal\s+counsel|influencer\s+marketing|collections?\s+manager|regional\s+collections?|area\s+collections?|sales\s+executive|account\s+executive|recruiter|talent\s+acquisition|chartered\s+accountant|supply\s+chain\s+manager|warehouse|last\s+mile|fleet\s+manager|hr\s+partner|payroll|compliance\s+analyst|contracts?\s+specialist|contract\s+operations)\b",
    re.IGNORECASE,
)
_PHD_REQUIRED_PATTERNS = re.compile(
    r"\b(ph\.?d\.?\s+intern|ph\.?d\.?\s+student|pursuing\s+a?\s*ph\.?d|enrolled\s+in\s+a?\s*ph\.?d|4th[\s\-]or\s+5th[\s\-]year\s+ph\.?d)\b",
    re.IGNORECASE,
)
_NO_SPONSORSHIP_PATTERNS = re.compile(
    r"(unable to sponsor|no visa sponsorship|without (?:visa )?sponsorship|not offer(?:ing)? (?:visa )?sponsorship|must be authorized to work in the (?:us|united states|uk|eu))",
    re.IGNORECASE,
)
_IMMEDIATE_FT_PATTERNS = re.compile(
    r"(start full[\s\-]?time (?:right away|immediately)|available to start immediately|full[\s\-]?time immediately)",
    re.IGNORECASE,
)
_INDIA_TOKENS = ("india", "bengaluru", "bangalore", "chennai", "hyderabad", "pune", "mumbai", "delhi", "noida", "gurgaon", "gurugram", "kolkata")


def _extract_grad_year(profile: CandidateProfile) -> int | None:
    m = re.search(r"(20\d{2})", str(profile.graduation_year or ""))
    return int(m.group(1)) if m else None


def evaluate_eligibility_detailed(
    job: dict[str, Any],
    profile: CandidateProfile,
    job_roles_cfg: dict[str, Any],
    requirements: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Structured eligibility evaluation covering seniority, experience, degree/batch, location/relocation, and work auth.

    Hard blockers return eligible=False (cannot be overridden by high skill scores).
    Verification items (e.g. unconfirmed relocation/work auth) return warnings so callers never
    treat a deterministically eligible vacancy as fully actionable or AI-verified.
    """
    hard_failures: list[str] = []
    warnings: list[str] = []

    title = str(job.get("title") or "")
    title_lower = title.lower()
    desc = str(job.get("description") or "")
    desc_lower = desc.lower()
    location = str(job.get("location") or "")
    loc_lower = location.lower()
    work_mode = str(job.get("work_mode") or "").lower()
    emp_type = str(job.get("employment_type") or "").lower()

    exp_cfg = job_roles_cfg.get("experience_preferences") or {}
    max_years = float(exp_cfg.get("max_years", 2))

    # 1. Seniority & non-target role check (hard failure)
    seniority_status = "PASS"
    for kw in exp_cfg.get("exclude_senior_keywords", []):
        if kw.lower() in title_lower:
            hard_failures.append(f"Seniority excluded by title keyword: '{kw}'")
            seniority_status = "FAIL"
            break
    if seniority_status == "PASS" and _EXTRA_SENIOR_PATTERNS.search(title):
        hard_failures.append(f"Senior/high-level role excluded by title pattern: '{title}'")
        seniority_status = "FAIL"
    if seniority_status == "PASS" and _NON_TARGET_ROLE_PATTERNS.search(title):
        hard_failures.append(f"Non-target functional role excluded: '{title}'")
        seniority_status = "FAIL"

    # 2. Experience check (hard failure if > max_years+1; warning if 1-2 yrs full-time required with internships only)
    experience_status = "PASS"
    min_req = job.get("min_years_exp")
    has_full_time_exp = len(profile.employment_experience) > 0
    if min_req is not None and float(min_req) > max_years + 1.0:
        hard_failures.append(
            f"Minimum experience ({min_req} yrs) exceeds configured target ({max_years} yrs + 1 yr buffer)"
        )
        experience_status = "FAIL"
    elif min_req is not None and float(min_req) >= 1.0 and not has_full_time_exp and "intern" not in emp_type:
        warnings.append(
            f"Experience verification needed: JD specifies '{job.get('experience_requirement') or f'{min_req}+ yrs'}' "
            f"and profile lists internship/project experience only (no full-time employment)."
        )
        experience_status = "NEEDS_VERIFICATION"

    # 3. Employment type preference check (hard failure)
    if "intern" in emp_type and not exp_cfg.get("accept_internships", True):
        hard_failures.append("Internships disabled in preferences")
    if "full-time" in emp_type and not exp_cfg.get("accept_full_time", True):
        hard_failures.append("Full-time roles disabled in preferences")

    # 4. Education & graduation batch check
    education_status = "PASS"
    cand_degree_text = " ".join(
        [profile.branch or ""] + [f"{e.degree} {e.branch}" for e in profile.education]
    ).lower()
    cand_is_phd = "ph.d" in cand_degree_text or "phd" in cand_degree_text
    if (_PHD_REQUIRED_PATTERNS.search(title) or _PHD_REQUIRED_PATTERNS.search(desc[:2500])) and not cand_is_phd:
        hard_failures.append("Degree requirement mismatch: role requires Ph.D. enrollment/student status.")
        education_status = "FAIL"

    grad_year = _extract_grad_year(profile)
    if grad_year and grad_year > 2026 and "full-time" in emp_type and _IMMEDIATE_FT_PATTERNS.search(desc):
        warnings.append(
            f"Graduation batch warning: JD asks for immediate full-time start, candidate expected graduation is {grad_year}."
        )
        if education_status == "PASS":
            education_status = "NEEDS_VERIFICATION"

    # 5. Location & relocation check (never label US-only remote as worldwide!)
    scope_info = classify_remote_scope(location, desc, work_mode)
    remote_scope = str(scope_info["remote_scope"])
    matches_pref_loc = bool(scope_info["is_india_compatible"])
    if matches_pref_loc:
        location_status = "PASS"
    elif remote_scope == "region_restricted_remote":
        location_status = "NEEDS_VERIFICATION"
        warnings.append(
            f"Region-restricted remote role: '{location}' is NOT confirmed worldwide remote / India-eligible."
        )
    elif remote_scope == "remote_unverified":
        location_status = "NEEDS_VERIFICATION"
        warnings.append(f"Remote geographic eligibility unconfirmed for location: '{location}'.")
    else:
        location_status = "NEEDS_VERIFICATION"
        warnings.append(
            f"Location/relocation unconfirmed: job lists '{location or 'unspecified'}' outside preferred India/global-remote locations."
        )

    # 6. Work authorization & sponsorship check (strict when work_authorization is UNKNOWN/empty)
    auth_status = "PASS"
    auth_req = ((requirements or {}).get("work_auth_req") or "").lower()
    cand_auth_raw = (profile.work_authorization or "").strip()
    cand_auth = cand_auth_raw.lower()
    auth_is_unknown = cand_auth in ("", "unknown", "unspecified", "not specified")
    no_spons = _NO_SPONSORSHIP_PATTERNS.search(desc)

    if "citizen" in auth_req and "citizen" not in cand_auth:
        if auth_is_unknown:
            hard_failures.append(
                f"International work authorization/citizenship required ('{auth_req}') but candidate work_authorization is UNKNOWN."
            )
        else:
            hard_failures.append(f"Work authorization mismatch: JD states '{auth_req}'")
        auth_status = "FAIL"
    elif no_spons and not matches_pref_loc:
        if auth_is_unknown:
            hard_failures.append(
                f"Unverified international authorization/sponsorship excluded: JD states '{no_spons.group(0)}' "
                f"and candidate work_authorization is UNKNOWN."
            )
            auth_status = "FAIL"
        else:
            warnings.append(
                f"Work authorization / sponsorship risk: JD states '{no_spons.group(0)}' and job location is outside India."
            )
            auth_status = "NEEDS_VERIFICATION"
    elif remote_scope == "region_restricted_remote" and auth_is_unknown:
        hard_failures.append(
            f"Region-restricted remote role ('{location}') requires unverified international authorization (work_authorization=UNKNOWN)."
        )
        auth_status = "FAIL"
    elif not matches_pref_loc and auth_is_unknown:
        warnings.append("Work authorization for non-India location is UNKNOWN in candidate profile.")
        auth_status = "NEEDS_VERIFICATION"

    return {
        "eligible": len(hard_failures) == 0,
        "hard_failures": hard_failures,
        "warnings": warnings,
        "dimensions": {
            "seniority": seniority_status,
            "experience": experience_status,
            "education_batch": education_status,
            "location_relocation": location_status,
            "work_authorization": auth_status,
        },
        "actionability": (
            "NOT_ELIGIBLE"
            if hard_failures
            else ("NEEDS_VERIFICATION" if warnings else "DIRECTLY_ACTIONABLE")
        ),
    }


def evaluate_eligibility(
    job: dict[str, Any],
    profile: CandidateProfile,
    job_roles_cfg: dict[str, Any],
    requirements: dict[str, Any] | None = None,
) -> tuple[bool, list[str]]:
    """Backwards-compatible hard eligibility gate tuple."""
    res = evaluate_eligibility_detailed(job, profile, job_roles_cfg, requirements)
    return res["eligible"], res["hard_failures"]
