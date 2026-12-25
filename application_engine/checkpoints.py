from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from core.statuses import ApplicationStatus, PASSED_HUMANIZATION_STATUSES
from core.utils import utc_now_iso
from database.db import Database

CHECKPOINT_CATEGORIES = (
    "CAPTCHA_REQUIRED",
    "MFA_REQUIRED",
    "LOGIN_REQUIRED",
    "WORK_AUTHORIZATION_REQUIRED",
    "SPONSORSHIP_REQUIRED",
    "EXPERIENCE_MISMATCH",
    "LEGAL_CONSENT_REQUIRED",
    "MANDATORY_PERSONAL_ANSWER",
    "PERSONAL_ESSAY_REQUIRED",
    "ASSESSMENT_REQUIRES_CANDIDATE",
    "INTERVIEW_REQUIRES_CANDIDATE",
    "AVAILABILITY_CONFIRMATION_REQUIRED",
    "OTHER_HUMAN_INPUT",
)

_SENSITIVE_FIELD_TO_CATEGORY = {
    "work_authorization_question": "WORK_AUTHORIZATION_REQUIRED",
    "legal_declaration": "LEGAL_CONSENT_REQUIRED",
    "salary_commitment": "MANDATORY_PERSONAL_ANSWER",
    "demographic_question": "OTHER_HUMAN_INPUT",
    "needs_candidate_confirmation": "MANDATORY_PERSONAL_ANSWER",
}


def classify_field_checkpoint(label: str, reason: str = "") -> str:
    """Classify a single unanswered form field into a canonical human checkpoint category."""
    low = f"{label} {reason}".lower()
    if any(k in low for k in ("sponsor", "sponsorship", "visa")):
        return "SPONSORSHIP_REQUIRED"
    if any(k in low for k in ("authorized to work", "work authorization", "work_authorization", "citizenship", "citizen")):
        return "WORK_AUTHORIZATION_REQUIRED"
    if any(k in low for k in ("privacy policy", "legal_declaration", "certify", "consent", "opt-in", "whatsapp", "terms")):
        return "LEGAL_CONSENT_REQUIRED"
    if any(k in low for k in ("shift", "weekend", "start date", "availability", "notice period", "relocat")):
        return "AVAILABILITY_CONFIRMATION_REQUIRED"
    if any(k in low for k in ("take interview", "interview")):
        return "INTERVIEW_REQUIRES_CANDIDATE"
    if any(k in low for k in ("assessment", "coding test", "take-home")):
        return "ASSESSMENT_REQUIRES_CANDIDATE"
    if any(k in low for k in ("years experience", "3+ years", "3 - 7", "experience_mismatch")):
        return "EXPERIENCE_MISMATCH"
    if any(k in low for k in ("share an example", "why do you want", "describe a", "tell us about", "essay", "solved for a client")):
        return "PERSONAL_ESSAY_REQUIRED"
    if reason in _SENSITIVE_FIELD_TO_CATEGORY:
        return _SENSITIVE_FIELD_TO_CATEGORY[reason]
    return "MANDATORY_PERSONAL_ANSWER"


def classify_blocker_categories(blockers: list[str], paused_fields: list[dict[str, Any]], last_error: str = "") -> list[str]:
    """Produce ordered deduplicated checkpoint categories for an application."""
    cats: list[str] = []
    b_low = " ".join(blockers or []).lower() + " " + (last_error or "").lower()
    if any(k in b_low for k in ("captcha", "recaptcha", "hcaptcha", "turnstile")):
        cats.append("CAPTCHA_REQUIRED")
    if any(k in b_low for k in ("otp", "mfa", "email_pin", "verification code", "2fa")):
        cats.append("MFA_REQUIRED")
    if any(k in b_low for k in ("expired_login", "login_wall", "login_required", "authenticate")):
        cats.append("LOGIN_REQUIRED")
    if "experience_mismatch" in b_low:
        cats.append("EXPERIENCE_MISMATCH")
    if "legal_declaration" in b_low:
        cats.append("LEGAL_CONSENT_REQUIRED")
    if "multi_step_interview" in b_low or "take interview" in b_low:
        cats.append("INTERVIEW_REQUIRES_CANDIDATE")
    if "assessment" in b_low:
        cats.append("ASSESSMENT_REQUIRES_CANDIDATE")

    for pf in paused_fields or []:
        cat = classify_field_checkpoint(str(pf.get("label") or ""), str(pf.get("reason") or ""))
        if cat not in cats:
            cats.append(cat)

    if not cats:
        cats.append("OTHER_HUMAN_INPUT")
    return list(dict.fromkeys(cats))


def _load_manifest_for_app(confirmations_dir: Path, app_id: str) -> dict[str, Any] | None:
    if not confirmations_dir.exists():
        return None
    matches = sorted(
        confirmations_dir.glob(f"*{app_id}*_review.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not matches:
        return None
    try:
        data = json.loads(matches[0].read_text(encoding="utf-8"))
        data["_manifest_file"] = str(matches[0])
        return data
    except Exception:
        return None


def _recommended_next_action(
    *,
    company: str,
    remote_scope: str,
    listing_status: str,
    score: float,
    categories: list[str],
    title: str,
) -> tuple[str, str]:
    """Return (priority_bucket, recommended_action) honestly."""
    if listing_status in ("CLOSED", "EXPIRED"):
        return "CLOSED_OR_EXPIRED", "Skip — listing closed or expired."
    if remote_scope not in ("india_onsite_or_hybrid", "india_remote", "worldwide_remote"):
        return "NON_INDIA_WORK_AUTH_UNKNOWN", "Hold — non-India location while work_authorization=UNKNOWN."
    if "product design" in (title or "").lower():
        return "LOW_FIT_INDIA_ROLE", f"Low priority / review role fit ({company} — {title}) before solving hCaptcha."
    if "product support" in (title or "").lower() and score < 60:
        return "LOW_FIT_INDIA_ROLE", "Low priority — support role with weak match score; answer shifts/essays only if interested."
    if "EXPERIENCE_MISMATCH" in categories and "LOGIN_REQUIRED" in categories:
        return "PRIORITY_HIGH_WITH_CAVEATS", "Sign in to YC once AND decide honestly whether to apply despite 3+ yrs badge."
    if "EXPERIENCE_MISMATCH" in categories and "INTERVIEW_REQUIRES_CANDIDATE" in categories:
        return "PRIORITY_MEDIUM_WITH_CAVEATS", "Review 3–7 yrs mismatch honestly; only accept Privacy Policy & start interview if proceeding."
    if "CAPTCHA_REQUIRED" in categories and len(categories) == 1:
        return "PRIORITY_HIGH_CAPTCHA_ONLY", "Complete hCaptcha/reCAPTCHA in visible browser to resume."
    return "PRIORITY_MEDIUM_HUMAN_INPUT", "Resolve listed CAPTCHA/mandatory fields, then resume application."


class HumanCheckpointManager:
    """Centralized register & idempotent resume planner for human-dependent application checkpoints."""

    def __init__(self, db: Database, confirmations_dir: Path) -> None:
        self.db = db
        self.confirmations_dir = confirmations_dir

    def build_register(self, *, statuses: tuple[str, ...] = ("AWAITING_USER_INPUT", "PAUSED_FOR_HUMAN_ACTION")) -> dict[str, Any]:
        placeholders = ",".join("?" for _ in statuses)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT a.application_id, a.job_id, a.status, a.humanization_status,
                       a.content_validated, a.submission_verified, a.last_error,
                       a.cover_letter_path, a.answers_json, a.updated_at,
                       j.company, j.title, j.location, j.remote_scope, j.listing_status,
                       j.ats_platform, j.application_url, j.original_url, j.employment_type,
                       j.experience_requirement, j.min_years_exp, j.max_years_exp,
                       j.last_verified_at, j.description,
                       s.overall_score, s.eligible, s.classification,
                       r.pdf_path, r.ats_score, r.validation_passed
                FROM applications a
                JOIN discovered_jobs j ON j.job_id = a.job_id
                LEFT JOIN job_scores s ON s.job_id = j.job_id
                LEFT JOIN resume_versions r ON r.resume_id = a.resume_id
                WHERE a.status IN ({placeholders})
                ORDER BY
                    (CASE WHEN j.remote_scope IN ('india_onsite_or_hybrid','india_remote','worldwide_remote') THEN 0 ELSE 1 END),
                    COALESCE(s.overall_score, 0) DESC
                """,
                statuses,
            ).fetchall()

        entries: list[dict[str, Any]] = []
        seen_app_ids: set[str] = set()
        bucket_counts: dict[str, int] = {}
        category_counts: dict[str, int] = {}

        for r in rows:
            aid = r["application_id"]
            if aid in seen_app_ids:
                continue
            seen_app_ids.add(aid)

            manifest = _load_manifest_for_app(self.confirmations_dir, aid) or {}
            blockers = list(manifest.get("blockers_detected") or [])
            paused_fields = list(manifest.get("paused_fields") or [])
            filled_fields = list(manifest.get("filled_fields") or [])
            uploaded_docs = list(manifest.get("uploaded_documents") or [])
            last_err = str(r["last_error"] or "")

            categories = classify_blocker_categories(blockers, paused_fields, last_err)
            for c in categories:
                category_counts[c] = category_counts.get(c, 0) + 1

            unanswered = [
                {
                    "label": str(pf.get("label") or ""),
                    "reason": str(pf.get("reason") or ""),
                    "category": classify_field_checkpoint(str(pf.get("label") or ""), str(pf.get("reason") or "")),
                }
                for pf in paused_fields
            ]

            listing_status = str(r["listing_status"] or "OPEN_NEEDS_VERIFICATION")
            remote_scope = str(r["remote_scope"] or "unknown")
            score = float(r["overall_score"] or 0.0)
            bucket, next_action = _recommended_next_action(
                company=str(r["company"] or ""),
                remote_scope=remote_scope,
                listing_status=listing_status,
                score=score,
                categories=categories,
                title=str(r["title"] or ""),
            )
            bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1

            # Can resume automatically only if listing open, docs validated/humanized, and no interview/unverified submission block
            can_auto_resume = bool(
                listing_status not in ("CLOSED", "EXPIRED")
                and bool(r["content_validated"])
                and r["humanization_status"] in PASSED_HUMANIZATION_STATUSES
                and not bool(r["submission_verified"])
                and "INTERVIEW_REQUIRES_CANDIDATE" not in categories
                and remote_scope in ("india_onsite_or_hybrid", "india_remote", "worldwide_remote")
            )

            # Never include secrets/tokens/cookies in exported register
            entries.append({
                "application_id": aid,
                "job_id": r["job_id"],
                "company": r["company"],
                "title": r["title"],
                "location": r["location"],
                "remote_scope": remote_scope,
                "listing_status": listing_status,
                "employment_type": r["employment_type"],
                "experience_requirement": r["experience_requirement"],
                "score": score,
                "classification": r["classification"],
                "ats_platform": manifest.get("platform") or r["ats_platform"],
                "application_url": manifest.get("page_url") or r["application_url"] or r["original_url"],
                "status": r["status"],
                "humanization_status": r["humanization_status"],
                "content_validated": bool(r["content_validated"]),
                "checkpoint_categories": categories,
                "priority_bucket": bucket,
                "exact_blocker": last_err or (", ".join(blockers) if blockers else "manual_review_required"),
                "fields_completed_count": len(filled_fields),
                "fields_completed": [
                    {"field": f.get("field"), "label": f.get("label")} for f in filled_fields
                ],
                "uploaded_documents": [
                    {"field": d.get("field"), "file": d.get("file")} for d in uploaded_docs
                ],
                "fields_unanswered_count": len(unanswered),
                "fields_unanswered": unanswered,
                "browser_session_preserved": bool(manifest.get("screenshot_path")),
                "screenshot_path": manifest.get("screenshot_path"),
                "manifest_path": manifest.get("_manifest_file"),
                "resume_pdf_path": r["pdf_path"],
                "resume_validation_passed": bool(r["validation_passed"]),
                "cover_letter_path": r["cover_letter_path"],
                "listing_still_open": listing_status in ("OPEN_AND_ACTIONABLE", "OPEN_NEEDS_VERIFICATION"),
                "last_inspection_at": manifest.get("timestamp") or r["last_verified_at"] or r["updated_at"],
                "next_required_human_action": next_action,
                "can_resume_automatically_after_checkpoint": can_auto_resume,
            })

        return {
            "generated_at": utc_now_iso(),
            "total_checkpoints": len(entries),
            "india_or_worldwide_count": sum(
                1 for e in entries if e["remote_scope"] in ("india_onsite_or_hybrid", "india_remote", "worldwide_remote")
            ),
            "non_india_count": sum(
                1 for e in entries if e["remote_scope"] not in ("india_onsite_or_hybrid", "india_remote", "worldwide_remote")
            ),
            "bucket_counts": bucket_counts,
            "category_counts": category_counts,
            "checkpoints": entries,
        }

    def export_register(self, out_path: Path | None = None) -> tuple[Path, dict[str, Any]]:
        self.confirmations_dir.mkdir(parents=True, exist_ok=True)
        register = self.build_register()
        dest = out_path or (self.confirmations_dir / "human_checkpoints_register.json")
        dest.write_text(json.dumps(register, indent=2, ensure_ascii=False), encoding="utf-8")
        return dest, register

    def plan_resume(self, application_id: str) -> dict[str, Any]:
        """Idempotent resume check: never re-submits, never re-humanizes, never resumes closed listings."""
        app = self.db.get_application(application_id)
        if not app:
            return {"can_resume": False, "reason": "APPLICATION_NOT_FOUND"}
        status = str(app.get("status") or "")
        if status in (
            ApplicationStatus.APPLIED.value,
            ApplicationStatus.EMAIL_SENT.value,
            ApplicationStatus.DELIVERY_CONFIRMED.value,
        ):
            return {"can_resume": False, "reason": f"ALREADY_TERMINAL_{status}"}

        with self.db.transaction() as conn:
            job = conn.execute(
                "SELECT listing_status, application_url, original_url, remote_scope, company, title FROM discovered_jobs WHERE job_id = ?",
                (app["job_id"],),
            ).fetchone()
        if not job:
            return {"can_resume": False, "reason": "JOB_NOT_FOUND"}
        if str(job["listing_status"] or "") in ("CLOSED", "EXPIRED"):
            return {"can_resume": False, "reason": f"LISTING_{job['listing_status']}"}
        if not bool(app.get("content_validated")):
            return {"can_resume": False, "reason": "CONTENT_VALIDATION_REQUIRED"}
        if str(app.get("humanization_status") or "") not in PASSED_HUMANIZATION_STATUSES:
            return {"can_resume": False, "reason": f"HUMANIZATION_INCOMPLETE_{app.get('humanization_status')}"}

        manifest = _load_manifest_for_app(self.confirmations_dir, application_id) or {}
        return {
            "can_resume": True,
            "application_id": application_id,
            "company": job["company"],
            "title": job["title"],
            "application_url": manifest.get("page_url") or job["application_url"] or job["original_url"],
            "skip_resume_regeneration": True,
            "skip_humanization": True,
            "preserved_answers": json.loads(app.get("answers_json") or "{}") if isinstance(app.get("answers_json"), str) else dict(app.get("answers_json") or {}),
            "previous_manifest": manifest.get("_manifest_file"),
        }
