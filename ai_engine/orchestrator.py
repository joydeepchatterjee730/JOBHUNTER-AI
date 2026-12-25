from __future__ import annotations

from typing import Any

from ai_engine.job_reasoning import (
    build_job_evaluation_prompt,
    merge_ai_and_deterministic_score,
    parse_ai_job_evaluation,
)
from ai_engine.prompt_manager import (
    SYSTEM_GROUNDING_RULE,
    build_application_answer_prompt,
    build_cover_letter_prompt,
    build_resume_summary_prompt,
)
from ai_engine.provider_manager import ProviderManager
from ai_engine.usage_monitor import UsageMonitor
from core.config import AppConfig
from database.db import Database
from database.models import CandidateProfile


class AIOrchestrator:
    """High-level AI reasoning orchestrator with strict factual grounding and honest provider tracking."""

    def __init__(self, db: Database, config: AppConfig) -> None:
        self.db = db
        self.config = config
        self.provider_manager = ProviderManager(config)
        budget = int((config.model_config.get("limits") or {}).get("daily_token_budget", 250000))
        self.usage_monitor = UsageMonitor(db, daily_budget=budget)

    def active_provider_name(self) -> str:
        return self.provider_manager.get_active_provider().provider_name

    def evaluate_job_with_ai(
        self,
        profile: CandidateProfile,
        job: dict[str, Any],
        base_score: dict[str, Any],
        *,
        require_siwc: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Evaluate a job using the active AI provider (SIWC gpt-6-luna when connected)."""
        provider = self.provider_manager.providers["siwc"] if require_siwc else self.provider_manager.get_active_provider()
        if require_siwc and not provider.is_available():
            raise RuntimeError("SIWC provider is required for AI evaluation but is not available.")
        if provider.provider_name == "deterministic_fallback" or not self.usage_monitor.within_budget():
            return base_score, {"provider": "deterministic_fallback", "model": "deterministic-template-v1", "tokens": 0}

        prompt = build_job_evaluation_prompt(profile, job, base_score)
        raw_text, meta = provider.generate_text(prompt, system_prompt=SYSTEM_GROUNDING_RULE)
        self.usage_monitor.record_usage(meta["provider"], meta["model"], int(meta.get("tokens", 0)))
        ai_eval = parse_ai_job_evaluation(raw_text)
        merged = merge_ai_and_deterministic_score(base_score, ai_eval, meta["provider"], meta["model"])
        return merged, meta

    def generate_tailored_summary(
        self,
        profile: CandidateProfile,
        job: dict[str, Any],
        matched_skills: list[str],
    ) -> tuple[str, str]:
        provider = self.provider_manager.get_active_provider()
        if provider.provider_name == "deterministic_fallback" or not self.usage_monitor.within_budget():
            skills_text = ", ".join(matched_skills[:6] or profile.all_skills()[:6])
            edu_part = ""
            if profile.branch or profile.university:
                edu_part = f" with background in {profile.branch or 'technology'}" + (
                    f" at {profile.university}" if profile.university else ""
                )
            text = (
                f"{profile.summary.strip() + ' ' if profile.summary.strip() else ''}"
                f"Candidate targeting the {job.get('title')} role at {job.get('company')}{edu_part}. "
                f"Verified hands-on experience aligned with: {skills_text}."
            ).strip()
            return text, "deterministic_fallback"

        prompt = build_resume_summary_prompt(profile, job, matched_skills)
        text, meta = provider.generate_text(prompt, system_prompt=SYSTEM_GROUNDING_RULE)
        self.usage_monitor.record_usage(meta["provider"], meta["model"], int(meta.get("tokens", 0)))
        return text, meta["provider"]

    def generate_cover_letter(
        self,
        profile: CandidateProfile,
        job: dict[str, Any],
        matched_skills: list[str],
    ) -> tuple[str, str]:
        provider = self.provider_manager.get_active_provider()
        if provider.provider_name == "deterministic_fallback" or not self.usage_monitor.within_budget():
            skills_str = ", ".join(matched_skills[:6] or profile.all_skills()[:6])
            proj_line = ""
            if profile.projects:
                top_proj = profile.projects[0]
                proj_line = (
                    f"\n\nIn my project '{top_proj.name}', I worked on {top_proj.description or 'practical software implementation'}"
                    + (f" using {', '.join(top_proj.technologies[:4])}." if top_proj.technologies else ".")
                )
            text = (
                f"Dear Hiring Team at {job.get('company')},\n\n"
                f"I am applying for the {job.get('title')} position. My verified technical foundation includes "
                f"{skills_str or 'software engineering and problem solving'}, matching key requirements in your posting."
                f"{proj_line}\n\n"
                f"I would welcome the opportunity to contribute to {job.get('company')} and discuss how my projects "
                f"and background fit the team.\n\n"
                f"Sincerely,\n{profile.name or 'Candidate'}"
            )
            return text, "deterministic_fallback"

        prompt = build_cover_letter_prompt(profile, job, matched_skills)
        text, meta = provider.generate_text(prompt, system_prompt=SYSTEM_GROUNDING_RULE)
        self.usage_monitor.record_usage(meta["provider"], meta["model"], int(meta.get("tokens", 0)))
        return text, meta["provider"]

    def draft_application_answer(
        self,
        question: str,
        profile: CandidateProfile,
        job: dict[str, Any],
    ) -> tuple[str, str]:
        provider = self.provider_manager.get_active_provider()
        if provider.provider_name == "deterministic_fallback" or not self.usage_monitor.within_budget():
            return f"MISSING_INFO: Needs verified answer for '{question}'", "deterministic_fallback"
        prompt = build_application_answer_prompt(question, profile, job)
        text, meta = provider.generate_text(prompt, system_prompt=SYSTEM_GROUNDING_RULE)
        self.usage_monitor.record_usage(meta["provider"], meta["model"], int(meta.get("tokens", 0)))
        return text, meta["provider"]
