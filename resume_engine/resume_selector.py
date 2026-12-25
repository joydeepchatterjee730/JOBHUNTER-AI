from __future__ import annotations

from typing import Any

from database.models import CandidateProfile, ExperienceItem, ProjectItem


def _overlap_score(item_text: str, jd_keywords: set[str]) -> int:
    lower = item_text.lower()
    return sum(1 for kw in jd_keywords if kw and kw in lower)


def select_relevant_skills(profile: CandidateProfile, jd_skills: list[str]) -> list[str]:
    jd_lower = {s.lower() for s in jd_skills}
    all_skills = profile.all_skills()
    matched = [s for s in all_skills if s.lower() in jd_lower]
    others = [s for s in all_skills if s.lower() not in jd_lower]
    return matched + others


def select_relevant_projects(
    profile: CandidateProfile,
    jd_skills: list[str],
    limit: int = 4,
) -> list[ProjectItem]:
    jd_lower = {s.lower() for s in jd_skills}
    scored = sorted(
        profile.projects,
        key=lambda p: _overlap_score(
            f"{p.name} {p.description} {' '.join(p.technologies)} {' '.join(p.highlights)}",
            jd_lower,
        ),
        reverse=True,
    )
    return scored[:limit]


def select_relevant_experiences(
    profile: CandidateProfile,
    jd_skills: list[str],
) -> list[ExperienceItem]:
    jd_lower = {s.lower() for s in jd_skills}
    combined = list(profile.employment_experience) + list(profile.internships)
    return sorted(
        combined,
        key=lambda e: _overlap_score(
            f"{e.company} {e.role} {' '.join(e.skills)} {' '.join(e.bullets)}",
            jd_lower,
        ),
        reverse=True,
    )
