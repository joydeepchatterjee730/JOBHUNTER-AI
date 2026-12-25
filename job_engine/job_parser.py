from __future__ import annotations

import re
from typing import Any

from resume_engine.resume_parser import extract_skills_from_text


def extract_job_requirements(job: dict[str, Any]) -> dict[str, Any]:
    """Deterministically split JD into mandatory vs preferred skills, education, and work auth hints."""
    desc = job.get("description") or ""
    mandatory_chunks: list[str] = []
    preferred_chunks: list[str] = []
    current = "mandatory"

    for line in desc.splitlines():
        s = line.strip()
        lower = s.lower()
        if any(h in lower for h in ("preferred", "nice to have", "bonus", "plus:", "good to have")):
            current = "preferred"
            preferred_chunks.append(s)
            continue
        if any(h in lower for h in ("required", "requirements", "qualifications", "must have", "responsibilities")):
            current = "mandatory"
            mandatory_chunks.append(s)
            continue
        if current == "preferred":
            preferred_chunks.append(s)
        else:
            mandatory_chunks.append(s)

    mandatory_skills = extract_skills_from_text("\n".join(mandatory_chunks))
    preferred_skills = [
        sk for sk in extract_skills_from_text("\n".join(preferred_chunks))
        if sk not in mandatory_skills
    ]

    edu_match = re.search(
        r"\b(b\.?tech|b\.?e\.?|bachelor'?s?|m\.?tech|master'?s?|ph\.?d|computer science|engineering degree)\b",
        desc,
        re.IGNORECASE,
    )
    auth_match = re.search(
        r"(must be authorized to work|no visa sponsorship|unable to sponsor|us citizen|citizenship required|work authorization)",
        desc,
        re.IGNORECASE,
    )

    return {
        "mandatory_skills": mandatory_skills,
        "preferred_skills": preferred_skills,
        "education_req": edu_match.group(0) if edu_match else "",
        "experience_req": job.get("experience_requirement", ""),
        "work_auth_req": auth_match.group(0) if auth_match else "",
        "extracted_by": "deterministic",
    }
