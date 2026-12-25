from __future__ import annotations

from typing import Any

from core.statuses import FitClassification
from database.models import CandidateProfile
from job_engine.eligibility import evaluate_eligibility
from job_engine.job_parser import extract_job_requirements


def score_job(
    job: dict[str, Any],
    profile: CandidateProfile,
    job_roles_cfg: dict[str, Any],
    preferences_cfg: dict[str, Any],
    requirements: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Explainable 100-point weighted job fit scorer with hard eligibility enforcement."""
    reqs = requirements or extract_job_requirements(job)
    weights = preferences_cfg.get("scoring_weights") or {
        "technical_skills": 0.30,
        "experience_alignment": 0.20,
        "role_relevance": 0.15,
        "education_eligibility": 0.15,
        "location_work_mode": 0.10,
        "industry_preferences": 0.10,
    }
    thresholds = preferences_cfg.get("thresholds") or {
        "excellent_match": 85.0,
        "strong_match": 70.0,
        "moderate_match": 55.0,
        "weak_match": 40.0,
    }

    cand_skills_map = {s.lower(): s for s in profile.all_skills()}
    mandatory = reqs.get("mandatory_skills") or []
    preferred = reqs.get("preferred_skills") or []
    all_jd_skills = list(dict.fromkeys(mandatory + preferred))

    matched = [sk for sk in all_jd_skills if sk.lower() in cand_skills_map]
    missing_mandatory = [sk for sk in mandatory if sk.lower() not in cand_skills_map]
    missing_preferred = [sk for sk in preferred if sk.lower() not in cand_skills_map]

    # 1. Technical skills (0..100)
    if mandatory:
        tech_score = (sum(1 for s in mandatory if s.lower() in cand_skills_map) / len(mandatory)) * 100.0
        if preferred:
            pref_ratio = sum(1 for s in preferred if s.lower() in cand_skills_map) / len(preferred)
            tech_score = tech_score * 0.8 + pref_ratio * 20.0
    elif all_jd_skills:
        tech_score = (len(matched) / len(all_jd_skills)) * 100.0
    else:
        tech_score = 50.0  # neutral when JD lists no parseable skills

    # 2. Experience alignment (0..100)
    max_target = float((job_roles_cfg.get("experience_preferences") or {}).get("max_years", 2))
    min_req = job.get("min_years_exp")
    if min_req is None:
        exp_score = 75.0
    elif min_req <= max_target:
        exp_score = 100.0
    elif min_req <= max_target + 1:
        exp_score = 65.0
    else:
        exp_score = 20.0

    # 3. Role relevance (0..100)
    category = job.get("category", "other")
    target_cats = set(profile.job_categories or (job_roles_cfg.get("categories") or {}).keys())
    if category in target_cats:
        role_score = 95.0
    elif category != "other":
        role_score = 70.0
    else:
        role_score = 30.0

    # 4. Education & eligibility (0..100)
    eligible, eligibility_reasons = evaluate_eligibility(job, profile, job_roles_cfg, reqs)
    edu_score = 90.0 if eligible else 25.0
    if eligible and reqs.get("education_req") and (profile.university or profile.education or profile.graduation_year):
        edu_score = 100.0

    # 5. Location & work mode (0..100)
    pref_locs = [l.lower() for l in (profile.location_preferences or (job_roles_cfg.get("locations") or {}).get("preferred", []))]
    job_loc = (job.get("location") or "").lower()
    work_mode = (job.get("work_mode") or "").lower()
    if "remote" in work_mode or "remote" in job_loc:
        loc_score = 100.0
    elif any(pl in job_loc for pl in pref_locs if pl):
        loc_score = 100.0
    elif (job_roles_cfg.get("locations") or {}).get("allow_international_if_authorized", True):
        loc_score = 60.0
    else:
        loc_score = 25.0

    # 6. Industry & tech preferences (0..100)
    pref_inds = [i.lower() for i in (profile.preferred_industries or preferences_cfg.get("preferred_industries", []))]
    desc_lower = (job.get("description") or "").lower()
    ind_hits = sum(1 for ind in pref_inds if ind in desc_lower)
    ind_score = min(100.0, 50.0 + ind_hits * 15.0) if pref_inds else 60.0

    components = {
        "technical_skills": round(tech_score, 1),
        "experience_alignment": round(exp_score, 1),
        "role_relevance": round(role_score, 1),
        "education_eligibility": round(edu_score, 1),
        "location_work_mode": round(loc_score, 1),
        "industry_preferences": round(ind_score, 1),
    }
    overall = sum(components[k] * float(weights.get(k, 0.0)) for k in components)
    overall = round(min(100.0, max(0.0, overall)), 1)

    if not eligible:
        classification = FitClassification.NOT_ELIGIBLE.value
        recommendation = "Skip — mandatory eligibility requirement failed"
    elif overall >= float(thresholds.get("excellent_match", 85)):
        classification = FitClassification.EXCELLENT_MATCH.value
        recommendation = "Prioritize application"
    elif overall >= float(thresholds.get("strong_match", 70)):
        classification = FitClassification.STRONG_MATCH.value
        recommendation = "Prepare tailored application"
    elif overall >= float(thresholds.get("moderate_match", 55)):
        classification = FitClassification.MODERATE_MATCH.value
        recommendation = "Consider after top matches"
    else:
        classification = FitClassification.WEAK_MATCH.value
        recommendation = "Low priority"

    explanation = (
        f"{classification} ({overall}/100): matched {len(matched)}/{len(all_jd_skills) or 0} skills; "
        f"missing mandatory: {', '.join(missing_mandatory) or 'none'}; "
        f"eligibility: {'PASS' if eligible else 'FAIL (' + '; '.join(eligibility_reasons) + ')'}."
    )
    return {
        "overall_score": overall,
        "classification": classification,
        "eligible": eligible,
        "eligibility_reasons": eligibility_reasons,
        "component_scores": components,
        "matched_skills": matched,
        "missing_mandatory_skills": missing_mandatory,
        "missing_preferred_skills": missing_preferred,
        "explanation": explanation,
        "recommendation": recommendation,
        "scored_by": "deterministic",
    }
