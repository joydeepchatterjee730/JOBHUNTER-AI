from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.config import load_yaml, save_yaml
from database.models import CandidateProfile

_NEVER_AUTO_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("referral_source", re.compile(r"(how did you (?:hear|connect|find)|referred by|referral source)", re.IGNORECASE)),
    ("prior_employment", re.compile(r"(ever worked for|previously worked|former employee|worked at .* before)", re.IGNORECASE)),
    ("work_authorization_question", re.compile(r"(authorized to work|work authorization|visa|sponsor|sponsorship|citizenship|citizen)", re.IGNORECASE)),
    ("relocation_commitment", re.compile(r"(willing to relocate|able to work (?:onsite|in[\s\-]?office|hybrid)|relocat)", re.IGNORECASE)),
    ("salary_commitment", re.compile(r"(salary|compensation|expected ctc|current ctc|expected pay)", re.IGNORECASE)),
    ("demographic_question", re.compile(r"(gender|race|ethnicity|hispanic|latino|veteran|disability|eeo|pronoun|sexual orientation)", re.IGNORECASE)),
    ("legal_declaration", re.compile(r"(i certify|background check|felony|criminal|non-compete|arbitration|consent|privacy notice|agree to)", re.IGNORECASE)),
]


class AnswerBank:
    """Truthful answer resolver separating verified profile facts from candidate-input-required questions."""

    def __init__(self, templates_path: Path | None = None) -> None:
        self.templates_path = Path(templates_path) if templates_path else None
        self.data: dict[str, Any] = load_yaml(self.templates_path) if self.templates_path else {}

    def _find_approved_template(self, label: str) -> tuple[str, str] | None:
        templates = (self.data or {}).get("approved_templates") or {}
        for key, tpl in templates.items():
            if not isinstance(tpl, dict):
                continue
            if not tpl.get("approved_by_candidate", False):
                continue
            answer = str(tpl.get("answer") or "").strip()
            pattern = str(tpl.get("question_pattern") or "")
            if answer and pattern and re.search(pattern, label, re.IGNORECASE):
                return key, answer
        return None

    def classify_and_answer(
        self,
        label: str,
        profile: CandidateProfile,
        *,
        job_title: str = "",
        company: str = "",
        cover_letter_text: str = "",
    ) -> dict[str, Any]:
        """Return resolution status: ANSWERED_FROM_PROFILE | ANSWERED_FROM_APPROVED_TEMPLATE | NEEDS_CANDIDATE_INPUT."""
        q = (label or "").strip()
        ql = q.lower()

        # 1. Check explicitly candidate-approved templates FIRST
        tpl_hit = self._find_approved_template(q)
        if tpl_hit:
            return {
                "status": "ANSWERED_FROM_APPROVED_TEMPLATE",
                "template_key": tpl_hit[0],
                "answer": tpl_hit[1],
                "reason": None,
            }

        # 2. Enforce never-invent rules for personal/legal/referral/auth/relocation/salary
        for cat, pat in _NEVER_AUTO_PATTERNS:
            if pat.search(q):
                return {
                    "status": "NEEDS_CANDIDATE_INPUT",
                    "category": cat,
                    "answer": None,
                    "reason": f"{cat}: requires explicit candidate confirmation (never auto-invented).",
                }

        # 3. Verified factual answers strictly grounded in master_profile.json
        if re.search(r"(cgpa|gpa|grade point)", ql) and profile.cgpa:
            return {"status": "ANSWERED_FROM_PROFILE", "category": "cgpa", "answer": str(profile.cgpa), "reason": None}
        if re.search(r"(graduation\s*(?:date|year)|expected\s*graduation|grad\s*year)", ql) and profile.graduation_year:
            m = re.search(r"(20\d{2})", profile.graduation_year)
            if m:
                return {"status": "ANSWERED_FROM_PROFILE", "category": "graduation_year", "answer": m.group(1), "reason": None}
        if re.search(r"(university|college|school|institution)", ql) and profile.university:
            return {"status": "ANSWERED_FROM_PROFILE", "category": "university", "answer": profile.university, "reason": None}
        if re.search(r"(linkedin)", ql) and profile.linkedin_url:
            return {"status": "ANSWERED_FROM_PROFILE", "category": "linkedin_url", "answer": profile.linkedin_url, "reason": None}
        if re.search(r"(github)", ql) and profile.github_url:
            return {"status": "ANSWERED_FROM_PROFILE", "category": "github_url", "answer": profile.github_url, "reason": None}
        if re.search(r"(portfolio|website)", ql) and profile.portfolio_url:
            return {"status": "ANSWERED_FROM_PROFILE", "category": "portfolio_url", "answer": profile.portfolio_url, "reason": None}
        if re.search(r"(describe a past project|project.*you built|something you built|technical project)", ql) and profile.projects:
            top = profile.projects[0]
            tech = ", ".join(top.technologies[:5])
            ans = f"{top.name}: {top.description}" + (f" Built with {tech}." if tech else "")
            return {"status": "ANSWERED_FROM_PROFILE", "category": "project_summary", "answer": ans[:600], "reason": None}
        if re.search(r"(cover letter|additional information|additional comments)", ql) and cover_letter_text:
            return {"status": "ANSWERED_FROM_PROFILE", "category": "cover_letter", "answer": cover_letter_text.strip(), "reason": None}

        return {
            "status": "NEEDS_CANDIDATE_INPUT",
            "category": "unfamiliar_question",
            "answer": None,
            "reason": "unfamiliar_mandatory_question: no verified profile fact or approved template matches.",
        }

    def approve_template(self, template_key: str, question_pattern: str, answer: str) -> None:
        if not self.templates_path:
            return
        self.data.setdefault("approved_templates", {})
        self.data["approved_templates"][template_key] = {
            "question_pattern": question_pattern,
            "answer": answer.strip(),
            "approved_by_candidate": True,
            "note": "Explicitly approved by candidate via batch review import.",
        }
        save_yaml(self.templates_path, self.data)
