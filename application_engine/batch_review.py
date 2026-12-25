from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from application_engine.answer_bank import AnswerBank
from core.utils import utc_now_iso
from database.db import Database


class BatchReviewManager:
    """Exports unresolved application questions for single-batch candidate review and imports approved answers."""

    def __init__(self, db: Database, confirmations_dir: Path, templates_path: Path | None = None) -> None:
        self.db = db
        self.confirmations_dir = Path(confirmations_dir)
        self.answer_bank = AnswerBank(templates_path)

    def collect_queue(self) -> list[dict[str, Any]]:
        pending_apps = self.db.list_applications(status="AWAITING_USER_INPUT")
        manifests = sorted(self.confirmations_dir.glob("*_review.json")) if self.confirmations_dir.exists() else []
        manifest_by_app: dict[str, dict[str, Any]] = {}
        for mf in manifests:
            try:
                data = json.loads(mf.read_text(encoding="utf-8"))
                # Match by application_id contained in filename
                for app in pending_apps:
                    if app["application_id"] in mf.name:
                        manifest_by_app[app["application_id"]] = data
            except (ValueError, OSError):
                continue

        queue: list[dict[str, Any]] = []
        for app in pending_apps:
            app_id = app["application_id"]
            mf = manifest_by_app.get(app_id, {})
            existing_answers = json.loads(app.get("answers_json") or "{}")
            paused = mf.get("paused_fields", [])
            unresolved = [
                {
                    "label": pf.get("label", ""),
                    "reason": pf.get("reason", "needs_input"),
                    "candidate_answer": existing_answers.get(pf.get("label", ""), ""),
                    "save_as_template_key": "",
                }
                for pf in paused
            ]
            queue.append({
                "application_id": app_id,
                "company": app.get("company"),
                "title": app.get("title"),
                "platform": mf.get("platform", app.get("ats_platform")),
                "application_url": app.get("application_url"),
                "humanization_status": app.get("humanization_status"),
                "blockers_detected": mf.get("blockers_detected", []),
                "screenshot_path": mf.get("screenshot_path"),
                "unresolved_questions": unresolved,
            })
        return queue

    def export_review_bundle(self, out_path: Path) -> tuple[Path, int]:
        items = self.collect_queue()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "exported_at": utc_now_iso(),
            "instructions": (
                "Fill truthful values in `candidate_answer` ONLY for questions you personally approve. "
                "Optionally set `save_as_template_key` to reuse across future applications. "
                "Then run: py -3.13 main.py review-import <this_file>"
            ),
            "applications": items,
        }
        out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path, len(items)

    def import_review_bundle(self, in_path: Path) -> dict[str, Any]:
        payload = json.loads(Path(in_path).read_text(encoding="utf-8"))
        apps = payload.get("applications", []) if isinstance(payload, dict) else []
        stats = {"applications_updated": 0, "answers_saved": 0, "templates_approved": 0}

        for item in apps:
            app_id = item.get("application_id")
            if not app_id:
                continue
            app = self.db.get_application(app_id)
            if not app:
                continue
            answers = json.loads(app.get("answers_json") or "{}")
            changed = False
            for q in item.get("unresolved_questions", []):
                lbl = str(q.get("label") or "").strip()
                ans = str(q.get("candidate_answer") or "").strip()
                if not lbl or not ans:
                    continue
                answers[lbl] = ans
                stats["answers_saved"] += 1
                changed = True
                tpl_key = str(q.get("save_as_template_key") or "").strip()
                if tpl_key:
                    import re
                    self.answer_bank.approve_template(tpl_key, re.escape(lbl), ans)
                    stats["templates_approved"] += 1
            if changed:
                self.db.update_application_status(
                    app_id,
                    app["status"],  # Never auto-advance past Clever/CAPTCHA/validation gates!
                    details="Candidate-approved answers imported via batch review.",
                    extra_fields={"answers_json": json.dumps(answers, ensure_ascii=False)},
                )
                stats["applications_updated"] += 1
        return stats

    def save_single_answer(
        self,
        *,
        application_id: str,
        label: str,
        answer: str,
        save_as_template_key: str = "",
    ) -> dict[str, Any]:
        """Resolve a single candidate-specific question from the Application Review Centre."""
        import re

        app = self.db.get_application(application_id)
        if not app:
            return {"ok": False, "error": f"Application not found: {application_id}"}
        lbl = (label or "").strip()
        ans = (answer or "").strip()
        if not lbl or not ans:
            return {"ok": False, "error": "Both question label and answer are required."}
        answers = json.loads(app.get("answers_json") or "{}")
        answers[lbl] = ans
        template_saved = False
        tpl_key = (save_as_template_key or "").strip()
        if tpl_key:
            self.answer_bank.approve_template(tpl_key, re.escape(lbl), ans)
            template_saved = True
        self.db.update_application_status(
            application_id,
            app["status"],  # Never auto-advance past Clever/CAPTCHA/validation gates!
            details=f"Candidate resolved question '{lbl[:60]}' in Review Centre.",
            extra_fields={"answers_json": json.dumps(answers, ensure_ascii=False)},
        )
        return {"ok": True, "application_id": application_id, "label": lbl, "template_saved": template_saved}

    def build_review_centre(self) -> dict[str, Any]:
        """Build the complete Application Review Centre view across all 11 operational groupings."""
        from application_engine.adapters.email_app import extract_apply_email
        from core.statuses import PASSED_HUMANIZATION_STATUSES, effective_humanization_status

        apps = self.db.list_applications()
        manifests_by_app: dict[str, dict[str, Any]] = {}
        if self.confirmations_dir.exists():
            for mf in sorted(self.confirmations_dir.glob("*_review.json")):
                try:
                    data = json.loads(mf.read_text(encoding="utf-8"))
                    for a in apps:
                        if a["application_id"] in mf.name:
                            manifests_by_app[a["application_id"]] = data
                except (ValueError, OSError):
                    continue

        groups: dict[str, list[dict[str, Any]]] = {
            "newly_discovered": [],
            "strong_matches": [],
            "ready_for_application": [],
            "awaiting_clever": [],
            "awaiting_candidate_input": [],
            "awaiting_captcha": [],
            "ready_for_submission": [],
            "submitted": [],
            "failed": [],
            "rejected": [],
            "closed": [],
        }

        for a in apps:
            app_id = a["application_id"]
            st = str(a.get("status") or "")
            hum = effective_humanization_status(st, a.get("humanization_status"))
            listing_st = str(a.get("listing_status") or "OPEN_NEEDS_VERIFICATION")
            mf = manifests_by_app.get(app_id, {})
            blockers = [str(b) for b in (mf.get("blockers_detected") or [])]
            has_captcha = any("captcha" in b.lower() for b in blockers)
            paused_fields = mf.get("paused_fields") or []
            saved_answers = json.loads(a.get("answers_json") or "{}")
            missing_questions = [
                pf.get("label", "") for pf in paused_fields if not saved_answers.get(pf.get("label", ""))
            ]

            job_desc = ""
            if a.get("application_channel") in (None, "", "unknown"):
                j = self.db.get_job(a["job_id"])
                job_desc = (j or {}).get("description") or ""
                email_addr = extract_apply_email(job_desc, ats_platform=a.get("ats_platform"))
                channel = "email" if email_addr else (a.get("ats_platform") or "unknown")
            else:
                channel = a["application_channel"]

            exact_blocker = "None"
            next_action = "No action needed"
            readiness = "NOT_READY"
            if st in {"APPLIED", "EMAIL_SENT", "DELIVERY_CONFIRMED"}:
                exact_blocker = "Already submitted" + (" (delivery unverified)" if st == "EMAIL_SENT" else "")
                next_action = "Do NOT resend — monitor replies"
                readiness = "SUBMITTED"
            elif listing_st in {"CLOSED", "EXPIRED"} or st in {"CLOSED", "EXPIRED"}:
                exact_blocker = f"Listing {listing_st}"
                next_action = "Archive — keep historical record"
                readiness = "CLOSED"
            elif st in {"NOT_ELIGIBLE", "REJECTED"}:
                exact_blocker = a.get("score_explanation") or st
                next_action = "Skip"
                readiness = "REJECTED"
            elif st == "FAILED":
                exact_blocker = a.get("last_error") or "Execution failure"
                next_action = "Inspect error and retry"
                readiness = "FAILED"
            elif has_captcha:
                exact_blocker = f"Security challenge ({', '.join(blockers)})"
                next_action = "Complete CAPTCHA manually, then resume"
                readiness = "BLOCKED_CAPTCHA"
            elif st == "AWAITING_USER_INPUT":
                exact_blocker = f"{len(missing_questions)} unresolved question(s)" if missing_questions else (a.get("last_error") or "Needs candidate input")
                next_action = "Answer unresolved questions in Review Centre"
                readiness = "BLOCKED_INPUT"
            elif st == "READY_FOR_SUBMISSION":
                exact_blocker = "Pending authorization/final gate"
                next_action = "Review and authorize submission"
                readiness = "READY_FOR_SUBMISSION"
            elif hum in {"WAITING_FOR_CLEVER", "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE"} and a.get("resume_pdf_path"):
                exact_blocker = "Awaiting Clever AI Humanization Workbench confirmation"
                next_action = "Process text in Clever AI Workbench and confirm"
                readiness = "BLOCKED_CLEVER"
            elif a.get("content_validated") and hum in PASSED_HUMANIZATION_STATUSES:
                exact_blocker = "None"
                next_action = "Prepare/submit via channel"
                readiness = "READY"
            elif st == "ELIGIBLE":
                exact_blocker = "Needs AI eval / tailored resume" if not a.get("resume_pdf_path") else "Needs Clever humanization"
                next_action = "Tailor resume package" if not a.get("resume_pdf_path") else "Open Clever Workbench"
                readiness = "ELIGIBLE_UNPREPARED"

            row = {
                "application_id": app_id,
                "job_id": a["job_id"],
                "company": a.get("company") or "",
                "title": a.get("title") or "",
                "location": a.get("location") or "",
                "work_mode": a.get("work_mode") or "",
                "remote_scope": a.get("remote_scope") or "unknown",
                "is_worldwide_remote": bool(a.get("is_worldwide_remote")),
                "source": a.get("source_name") or "",
                "posting_date": a.get("posting_date") or a.get("discovery_date") or "",
                "job_url": a.get("original_url") or "",
                "application_url": a.get("application_url") or "",
                "listing_status": listing_st,
                "status": st,
                "eligibility": "ELIGIBLE" if a.get("eligible") else ("NOT_ELIGIBLE" if a.get("eligible") == 0 else "UNKNOWN"),
                "fit_score": a.get("overall_score"),
                "resume": a.get("resume_pdf_path") or "",
                "cover_letter": a.get("cover_letter_path") or "",
                "clever_status": hum,
                "content_validation": "PASSED" if a.get("content_validated") else "PENDING",
                "application_channel": channel,
                "submission_readiness": readiness,
                "missing_information": missing_questions,
                "exact_blocker": exact_blocker,
                "next_action": next_action,
                "unresolved_questions": [
                    {
                        "label": pf.get("label", ""),
                        "reason": pf.get("reason", "needs_input"),
                        "candidate_answer": saved_answers.get(pf.get("label", ""), ""),
                    }
                    for pf in paused_fields
                ],
                "submission_verified": bool(a.get("submission_verified")),
                "confirmation_reference": a.get("confirmation_reference") or "",
                "updated_at": a.get("updated_at") or "",
            }

            if st in {"APPLIED", "EMAIL_SENT", "DELIVERY_CONFIRMED"}:
                groups["submitted"].append(row)
            elif listing_st in {"CLOSED", "EXPIRED"} or st in {"CLOSED", "EXPIRED"}:
                groups["closed"].append(row)
            elif st in {"FAILED", "SUBMISSION_UNVERIFIED"}:
                groups["failed"].append(row)
            elif st in {"NOT_ELIGIBLE", "REJECTED"}:
                groups["rejected"].append(row)
            elif st == "READY_FOR_SUBMISSION":
                groups["ready_for_submission"].append(row)
            elif has_captcha:
                groups["awaiting_captcha"].append(row)
                if missing_questions:
                    groups["awaiting_candidate_input"].append(row)
            elif st == "AWAITING_USER_INPUT":
                groups["awaiting_candidate_input"].append(row)
            elif st == "WAITING_FOR_CLEVER":
                groups["awaiting_clever"].append(row)
            elif a.get("content_validated") and hum in PASSED_HUMANIZATION_STATUSES:
                groups["ready_for_application"].append(row)
            elif (a.get("overall_score") or 0) >= 70.0 and a.get("eligible"):
                groups["strong_matches"].append(row)
            else:
                groups["newly_discovered"].append(row)

            # Secondary visibility: any active unsubmitted role waiting for Clever also shows in awaiting_clever
            if (
                st not in {"WAITING_FOR_CLEVER", "APPLIED", "EMAIL_SENT", "DELIVERY_CONFIRMED", "CLOSED", "EXPIRED", "NOT_ELIGIBLE", "REJECTED"}
                and hum in {"WAITING_FOR_CLEVER", "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE"}
                and a.get("resume_pdf_path")
            ):
                groups["awaiting_clever"].append(row)

        summary = {k: len(v) for k, v in groups.items()}
        summary["total_applications"] = len(apps)
        return {"summary": summary, "groups": groups}
