from __future__ import annotations

from pydantic import BaseModel, Field


class EducationItem(BaseModel):
    institution: str = ""
    degree: str = ""
    branch: str = ""
    graduation_year: str = ""
    cgpa: str = ""


class ExperienceItem(BaseModel):
    company: str
    role: str
    start_date: str = ""
    end_date: str = ""
    location: str = ""
    is_internship: bool = False
    bullets: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)


class ProjectItem(BaseModel):
    name: str
    description: str = ""
    url: str = ""
    github_url: str = ""
    technologies: list[str] = Field(default_factory=list)
    highlights: list[str] = Field(default_factory=list)
    source: str = "resume"  # resume | github | manual


class CandidateProfile(BaseModel):
    name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    master_resume_path: str = ""
    summary: str = ""
    education: list[EducationItem] = Field(default_factory=list)
    university: str = ""
    branch: str = ""
    graduation_year: str = ""
    cgpa: str = ""
    technical_skills: list[str] = Field(default_factory=list)
    programming_languages: list[str] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    internships: list[ExperienceItem] = Field(default_factory=list)
    employment_experience: list[ExperienceItem] = Field(default_factory=list)
    projects: list[ProjectItem] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    achievements: list[str] = Field(default_factory=list)
    preferred_industries: list[str] = Field(default_factory=list)
    job_categories: list[str] = Field(default_factory=list)
    location_preferences: list[str] = Field(default_factory=list)
    employment_preferences: list[str] = Field(default_factory=lambda: ["Full-time", "Internship"])
    work_authorization: str = ""
    salary_expectations: str = ""
    verified_facts_hash: str = ""

    def all_skills(self) -> list[str]:
        seen: dict[str, str] = {}
        for group in (self.technical_skills, self.programming_languages, self.frameworks, self.tools):
            for skill in group:
                key = skill.strip().lower()
                if key and key not in seen:
                    seen[key] = skill.strip()
        return list(seen.values())


class NormalizedJob(BaseModel):
    job_id: str
    source_job_id: str
    source_name: str
    ats_platform: str
    company: str
    title: str
    category: str = "other"
    description: str = ""
    description_html: str = ""
    location: str = ""
    work_mode: str = "Unknown"
    employment_type: str = "Unknown"
    experience_requirement: str = ""
    min_years_exp: float | None = None
    max_years_exp: float | None = None
    salary: str = ""
    posting_date: str | None = None
    posting_date_source: str = "unknown"  # source_api | discovery_fallback
    discovery_date: str = ""
    application_deadline: str | None = None
    original_url: str = ""
    application_url: str = ""
    skills: list[str] = Field(default_factory=list)
    eligibility_notes: str = ""
    dedup_key: str = ""
    content_hash: str = ""
