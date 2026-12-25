from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.utils import sha256_text
from database.db import Database
from database.models import CandidateProfile, ProjectItem
from profile_engine.github_importer import GitHubImporter
from resume_engine.resume_parser import parse_resume


def compute_facts_hash(profile: CandidateProfile) -> str:
    payload = {
        "name": profile.name,
        "email": profile.email,
        "university": profile.university,
        "graduation_year": profile.graduation_year,
        "cgpa": profile.cgpa,
        "skills": sorted(s.lower() for s in profile.all_skills()),
        "projects": sorted(p.name.lower() for p in profile.projects),
        "internships": sorted(f"{e.company}:{e.role}".lower() for e in profile.internships),
        "employment": sorted(f"{e.company}:{e.role}".lower() for e in profile.employment_experience),
    }
    return sha256_text(json.dumps(payload, sort_keys=True))


class ProfileManager:
    """Manages master_profile.json without overwriting verified master fields with AI guesses."""

    def __init__(self, profile_path: Path, db: Database | None = None) -> None:
        self.profile_path = Path(profile_path)
        self.db = db

    def load(self) -> CandidateProfile:
        if not self.profile_path.exists():
            return CandidateProfile()
        data = json.loads(self.profile_path.read_text(encoding="utf-8"))
        return CandidateProfile.model_validate(data)

    def save(self, profile: CandidateProfile) -> CandidateProfile:
        profile.verified_facts_hash = compute_facts_hash(profile)
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        self.profile_path.write_text(
            json.dumps(profile.model_dump(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        if self.db is not None:
            self.db.save_profile_snapshot(profile.model_dump(), profile.verified_facts_hash)
        return profile

    def import_from_resume(
        self,
        resume_path: Path,
        overwrite_empty_only: bool = True,
    ) -> tuple[CandidateProfile, dict[str, Any]]:
        profile = self.load()
        parsed = parse_resume(resume_path)
        scalar_fields = [
            "name", "email", "phone", "linkedin_url", "github_url",
            "cgpa", "graduation_year", "summary", "master_resume_path",
        ]
        for field_name in scalar_fields:
            val = parsed.get(field_name, "")
            if not val:
                continue
            current = getattr(profile, field_name)
            if not overwrite_empty_only or not current or field_name == "master_resume_path":
                setattr(profile, field_name, val)

        existing_skills = {s.lower() for s in profile.technical_skills}
        for sk in parsed.get("technical_skills", []):
            if sk.lower() not in existing_skills:
                profile.technical_skills.append(sk)
                existing_skills.add(sk.lower())

        saved = self.save(profile)
        return saved, {"parsed_skills": len(parsed.get("technical_skills", [])), "sections": list(parsed.get("sections", {}).keys())}

    def enrich_from_github(
        self,
        github_url_or_user: str | None = None,
        max_repos: int = 12,
    ) -> tuple[CandidateProfile, dict[str, Any]]:
        profile = self.load()
        target = github_url_or_user or profile.github_url
        if not target:
            return profile, {"status": "missing_github_url"}
        importer = GitHubImporter()
        gh_projects, meta = importer.fetch_public_projects(target, max_repos=max_repos)
        if meta.get("status") != "ok":
            return profile, meta

        existing_names = {p.name.lower(): p for p in profile.projects}
        added = 0
        for proj in gh_projects:
            key = proj.name.lower()
            if key not in existing_names:
                profile.projects.append(proj)
                existing_names[key] = proj
                added += 1
        meta["projects_added"] = added
        saved = self.save(profile)
        return saved, meta

    def missing_required_fields(self, profile: CandidateProfile | None = None) -> list[str]:
        p = profile or self.load()
        missing: list[str] = []
        for field_name in ("name", "email", "phone"):
            if not getattr(p, field_name).strip():
                missing.append(field_name)
        if not p.master_resume_path and not p.all_skills():
            missing.append("master_resume_or_skills")
        return missing
