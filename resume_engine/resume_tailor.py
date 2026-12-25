from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ai_engine.orchestrator import AIOrchestrator
from database.db import Database
from database.models import CandidateProfile
from resume_engine.ats_checker import check_ats_alignment
from resume_engine.resume_exporter import build_resume_filename, export_docx, export_pdf
from resume_engine.resume_formatter import format_resume_plain_text
from resume_engine.resume_selector import (
    select_relevant_experiences,
    select_relevant_projects,
    select_relevant_skills,
)
from resume_engine.resume_validator import validate_tailored_resume


class ResumeTailor:
    """Generates role-specific, factually grounded ATS-friendly DOCX + PDF resumes."""

    def __init__(self, db: Database, ai: AIOrchestrator, output_dir: Path) -> None:
        self.db = db
        self.ai = ai
        self.output_dir = Path(output_dir)

    def build_tailored_resume(
        self,
        profile: CandidateProfile,
        job: dict[str, Any],
        matched_skills: list[str] | None = None,
        summary_override: str | None = None,
    ) -> dict[str, Any]:
        jd_skills = json.loads(job.get("skills_json") or "[]") if isinstance(job.get("skills_json"), str) else list(job.get("skills", []))
        matched = matched_skills if matched_skills is not None else [
            s for s in profile.all_skills() if s.lower() in {j.lower() for j in jd_skills}
        ]

        if summary_override:
            summary, provider = summary_override, "clever_humanized"
        else:
            summary, provider = self.ai.generate_tailored_summary(profile, job, matched)

        selected_skills = select_relevant_skills(profile, jd_skills)
        selected_exps = [e.model_dump() for e in select_relevant_experiences(profile, jd_skills)]
        selected_projs = [p.model_dump() for p in select_relevant_projects(profile, jd_skills)]
        education = [ed.model_dump() for ed in profile.education]
        if not education and (profile.university or profile.branch or profile.graduation_year):
            education = [
                {
                    "institution": profile.university,
                    "degree": "",
                    "branch": profile.branch,
                    "graduation_year": profile.graduation_year,
                    "cgpa": profile.cgpa,
                }
            ]

        tailored_data: dict[str, Any] = {
            "name": profile.name,
            "email": profile.email,
            "phone": profile.phone,
            "location": profile.location,
            "linkedin_url": profile.linkedin_url,
            "github_url": profile.github_url,
            "portfolio_url": profile.portfolio_url,
            "summary": summary,
            "skills": selected_skills,
            "experiences": selected_exps,
            "projects": selected_projs,
            "education": education,
            "certifications": list(profile.certifications),
            "achievements": list(profile.achievements),
        }

        plain = format_resume_plain_text(tailored_data)
        ats = check_ats_alignment(plain, f"{job.get('title', '')}\n{job.get('description', '')}")
        valid, issues = validate_tailored_resume(tailored_data, profile)

        docx_path = self.output_dir / build_resume_filename(job.get("company", "Company"), job.get("title", "Role"), "docx")
        pdf_path = self.output_dir / build_resume_filename(job.get("company", "Company"), job.get("title", "Role"), "pdf")
        export_docx(tailored_data, docx_path)
        export_pdf(tailored_data, pdf_path)

        resume_id = self.db.save_resume_version(
            {
                "job_id": job["job_id"],
                "company": job.get("company", ""),
                "role": job.get("title", ""),
                "docx_path": str(docx_path),
                "pdf_path": str(pdf_path),
                "ats_score": ats["ats_score"],
                "matched_keywords": ats["matched_keywords"],
                "missing_keywords": ats["missing_keywords"],
                "validation_passed": valid,
                "validation_issues": issues,
                "source_provider": provider,
            }
        )
        return {
            "resume_id": resume_id,
            "docx_path": str(docx_path),
            "pdf_path": str(pdf_path),
            "summary": summary,
            "plain_text": plain,
            "ats": ats,
            "validation_passed": valid,
            "validation_issues": issues,
            "source_provider": provider,
            "tailored_data": tailored_data,
        }
