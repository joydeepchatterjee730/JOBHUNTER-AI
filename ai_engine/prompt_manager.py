from __future__ import annotations

import json
from typing import Any

from database.models import CandidateProfile

SYSTEM_GROUNDING_RULE = (
    "You are a career application specialist. STRICT RULE: Never fabricate skills, metrics, "
    "employment history, projects, certifications, achievements, dates, or work authorization. "
    "Only rephrase and prioritize facts explicitly present in the candidate profile."
)


def build_resume_summary_prompt(profile: CandidateProfile, job: dict[str, Any], matched_skills: list[str]) -> str:
    return (
        f"Write a concise 2-3 sentence ATS-friendly professional summary tailored to the role below.\n"
        f"Role: {job.get('title')} at {job.get('company')}\n"
        f"Matched verified skills: {', '.join(matched_skills) or ', '.join(profile.all_skills()[:8])}\n"
        f"Candidate facts JSON:\n{json.dumps(profile.model_dump(exclude={'verified_facts_hash'}), ensure_ascii=False)[:3500]}\n"
        f"Return plain prose only (no markdown headings)."
    )


def build_cover_letter_prompt(profile: CandidateProfile, job: dict[str, Any], matched_skills: list[str]) -> str:
    return (
        f"Write a concise, genuine, role-specific cover letter (under 280 words) using ONLY verified facts.\n"
        f"Company: {job.get('company')}\n"
        f"Role: {job.get('title')}\n"
        f"Job Description excerpt:\n{(job.get('description') or '')[:2200]}\n"
        f"Candidate Name: {profile.name}\n"
        f"Matched Skills: {', '.join(matched_skills)}\n"
        f"Candidate Profile JSON:\n{json.dumps(profile.model_dump(exclude={'verified_facts_hash'}), ensure_ascii=False)[:3000]}\n"
    )


def build_application_answer_prompt(question: str, profile: CandidateProfile, job: dict[str, Any]) -> str:
    return (
        f"Draft a factual 2-4 sentence answer for this job application question.\n"
        f"If the profile lacks the required fact, output: MISSING_INFO: <what is needed>.\n"
        f"Question: {question}\n"
        f"Company/Role: {job.get('company')} — {job.get('title')}\n"
        f"Candidate Facts:\n{json.dumps(profile.model_dump(exclude={'verified_facts_hash'}), ensure_ascii=False)[:2500]}\n"
    )
