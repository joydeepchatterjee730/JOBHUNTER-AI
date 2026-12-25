from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field

from ai_engine.prompt_manager import SYSTEM_GROUNDING_RULE
from ai_engine.structured_output import parse_model_output
from database.models import CandidateProfile


class AIJobEvaluation(BaseModel):
    role_category: str = "other"
    mandatory_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    matched_skills: list[str] = Field(default_factory=list)
    missing_mandatory_skills: list[str] = Field(default_factory=list)
    missing_preferred_skills: list[str] = Field(default_factory=list)
    experience_alignment: str = ""
    education_alignment: str = ""
    location_alignment: str = ""
    eligibility_concerns: list[str] = Field(default_factory=list)
    ai_score_adjustment: float = 0.0  # bounded to [-10, +10]
    explanation: str = ""
    recommendation: str = ""


def build_job_evaluation_prompt(
    profile: CandidateProfile,
    job: dict[str, Any],
    base_score: dict[str, Any],
) -> str:
    compact_profile = {
        "name": profile.name,
        "location": profile.location,
        "education": [e.model_dump() for e in profile.education],
        "graduation_year": profile.graduation_year,
        "skills": profile.all_skills(),
        "internships": [e.model_dump() for e in profile.internships],
        "employment_experience": [e.model_dump() for e in profile.employment_experience],
        "projects": [
            {"name": p.name, "description": p.description, "technologies": p.technologies}
            for p in profile.projects[:5]
        ],
        "job_categories": profile.job_categories,
        "location_preferences": profile.location_preferences,
    }
    return (
        "Evaluate this job vacancy against the candidate profile and return ONLY a valid JSON object "
        "matching these exact keys:\n"
        "{\n"
        '  "role_category": "software_engineering|artificial_intelligence|machine_learning|data_engineering|product_management|other",\n'
        '  "mandatory_skills": ["..."],\n'
        '  "preferred_skills": ["..."],\n'
        '  "matched_skills": ["..."],\n'
        '  "missing_mandatory_skills": ["..."],\n'
        '  "missing_preferred_skills": ["..."],\n'
        '  "experience_alignment": "concise assessment",\n'
        '  "education_alignment": "concise assessment",\n'
        '  "location_alignment": "concise assessment",\n'
        '  "eligibility_concerns": ["specific blockers like senior YOE, wrong grad year, visa/location, or empty list"],\n'
        '  "ai_score_adjustment": 0.0,\n'
        '  "explanation": "2-3 sentences grounded strictly in the JD and profile",\n'
        '  "recommendation": "Prioritize application | Prepare tailored application | Consider | Skip"\n'
        "}\n"
        "Keep ai_score_adjustment between -10.0 and +10.0. Never fabricate candidate skills or experience.\n\n"
        f"JOB:\nCompany: {job.get('company')}\nTitle: {job.get('title')}\n"
        f"Location: {job.get('location')} | Work Mode: {job.get('work_mode')} | Type: {job.get('employment_type')}\n"
        f"Experience parsed: {job.get('experience_requirement') or 'Not specified'}\n"
        f"Description excerpt:\n{(job.get('description') or '')[:3000]}\n\n"
        f"DETERMINISTIC BASE SCORE: {base_score.get('overall_score')}/100 "
        f"(eligible={base_score.get('eligible')}, reasons={base_score.get('eligibility_reasons')})\n\n"
        f"CANDIDATE PROFILE:\n{json.dumps(compact_profile, ensure_ascii=False)}"
    )


def merge_ai_and_deterministic_score(
    base_score: dict[str, Any],
    ai_eval: AIJobEvaluation,
    provider_name: str,
    model_name: str,
) -> dict[str, Any]:
    """Combine AI reasoning with deterministic eligibility gate (hard failures never overridden)."""
    merged = dict(base_score)
    adj = max(-10.0, min(10.0, float(ai_eval.ai_score_adjustment)))
    final_score = round(min(100.0, max(0.0, float(base_score["overall_score"]) + adj)), 1)

    merged["overall_score"] = final_score
    merged["ai_score_adjustment"] = adj
    merged["scored_by"] = f"{provider_name}:{model_name}"

    if ai_eval.matched_skills:
        merged["matched_skills"] = list(dict.fromkeys(ai_eval.matched_skills))
    if ai_eval.missing_mandatory_skills:
        merged["missing_mandatory_skills"] = list(dict.fromkeys(ai_eval.missing_mandatory_skills))
    if ai_eval.missing_preferred_skills:
        merged["missing_preferred_skills"] = list(dict.fromkeys(ai_eval.missing_preferred_skills))

    # Hard deterministic eligibility failure can NEVER be overridden by AI
    if not base_score.get("eligible", True):
        merged["eligible"] = False
        merged["classification"] = "Not Eligible"
    else:
        if ai_eval.eligibility_concerns:
            merged["eligibility_reasons"] = list(
                dict.fromkeys(list(base_score.get("eligibility_reasons", [])) + ai_eval.eligibility_concerns)
            )
        if final_score >= 85.0:
            merged["classification"] = "Excellent Match"
        elif final_score >= 70.0:
            merged["classification"] = "Strong Match"
        elif final_score >= 55.0:
            merged["classification"] = "Moderate Match"
        else:
            merged["classification"] = "Weak Match"

    merged["explanation"] = ai_eval.explanation or base_score.get("explanation", "")
    merged["recommendation"] = ai_eval.recommendation or base_score.get("recommendation", "")
    merged["ai_evaluation_details"] = ai_eval.model_dump()
    return merged


def parse_ai_job_evaluation(raw_text: str) -> AIJobEvaluation:
    return parse_model_output(raw_text, AIJobEvaluation)
