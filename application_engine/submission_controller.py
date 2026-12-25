from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from application_engine.adapters.ashby_app import AshbyApplicationAdapter
from application_engine.adapters.fabrichq_app import FabricHQApplicationAdapter
from application_engine.adapters.greenhouse_app import GreenhouseApplicationAdapter
from application_engine.adapters.lever_app import LeverApplicationAdapter
from application_engine.adapters.ycombinator_app import YCombinatorApplicationAdapter
from application_engine.answer_bank import AnswerBank
from application_engine.document_uploader import upload_documents
from application_engine.form_analyzer import analyze_page_form
from application_engine.form_filler import fill_form_fields
from application_engine.site_detector import detect_site_and_blockers
from application_engine.submission_verifier import verify_submission_evidence
from core.config import AppConfig
from core.statuses import ApplicationStatus, AuthorizationMode, PASSED_HUMANIZATION_STATUSES
from core.utils import safe_filename, utc_now_iso
from database.db import Database
from database.models import CandidateProfile


def get_ats_adapter(ats_platform: str, answer_bank: AnswerBank | None = None) -> Any | None:
    """Return specialized Playwright ATS adapter when available, else None (generic fallback)."""
    p = (ats_platform or "").lower().strip()
    if p == "greenhouse":
        return GreenhouseApplicationAdapter(answer_bank=answer_bank)
    if p == "lever":
        return LeverApplicationAdapter(answer_bank=answer_bank)
    if p == "ashby":
        return AshbyApplicationAdapter(answer_bank=answer_bank)
    if p == "ycombinator":
        return YCombinatorApplicationAdapter(answer_bank=answer_bank)
    if p == "fabrichq":
        return FabricHQApplicationAdapter(answer_bank=answer_bank)
    return None


class SubmissionController:
    """Executes Playwright applications safely under Modes 1/2/3 with honest verification.

    Dispatches Greenhouse, Lever, and Ashby pages to their specialized adapters
    and falls back to generic form analysis/filling for direct career & local test forms.
    """

    def __init__(self, db: Database, config: AppConfig, *, gmail_client: Any | None = None, recipient_email: str = "") -> None:
        self.db = db
        self.config = config
        self.policy = config.application_policy or {}
        self.gmail_client = gmail_client
        self.recipient_email = recipient_email
        tpl_path = config.root / "config" / "answer_templates.yaml"
        self.answer_bank = AnswerBank(tpl_path if tpl_path.exists() else None)

    def _submissions_today_count(self) -> int:
        today = utc_now_iso()[:10]
        with self.db.transaction() as conn:
            return int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM applications
                    WHERE status IN ('APPLIED', 'EMAIL_SENT', 'DELIVERY_CONFIRMED', 'SUBMISSION_UNVERIFIED')
                      AND substr(COALESCE(application_date, updated_at), 1, 10) = ?
                    """,
                    (today,),
                ).fetchone()[0]
            )

    def _is_non_india_held(self, app_row: dict[str, Any], profile: CandidateProfile) -> bool:
        hold_flag = bool((self.policy.get("autonomous_criteria") or {}).get("hold_unknown_international_work_auth", True))
        if not hold_flag:
            return False
        if (profile.work_authorization or "").strip().upper() not in ("", "UNKNOWN"):
            return False
        scope = str(app_row.get("remote_scope") or "").strip().lower()
        return scope not in ("", "india_onsite_or_hybrid", "india_remote", "worldwide_remote")

    def _notify_human_verification_if_configured(
        self,
        *,
        app_row: dict[str, Any],
        blockers: list[str],
        paused_fields: list[dict[str, Any]],
        url: str,
        reason: str,
    ) -> dict[str, Any] | None:
        """Send an exceptional deduplicated Gmail action email ONLY for human verification / legal blocks."""
        if self.gmail_client is None or not self.recipient_email:
            return None
        from application_engine.action_workflow import ActionWorkflowManager
        from application_engine.checkpoints import classify_blocker_categories

        cats = classify_blocker_categories(blockers, paused_fields, reason)
        primary = cats[0] if cats else "OTHER_HUMAN_INPUT"
        # Exceptional notifications only: send for CAPTCHA/MFA/login/legal/NDA/mandatory human blockers
        missing = [f"{pf.get('label', '')} ({pf.get('reason', '')})" for pf in (paused_fields or [])]
        awm = ActionWorkflowManager(self.db, gmail_client=self.gmail_client, recipient_email=self.recipient_email)
        return awm.create_and_send_action_email(
            application_id=str(app_row["application_id"]),
            company=str(app_row.get("company") or "Company"),
            job_title=str(app_row.get("title") or "Role"),
            app_status=ApplicationStatus.AWAITING_USER_INPUT.value,
            action_type=primary,
            reason=reason,
            application_url=url,
            missing_fields=missing,
            checkpoint_key=f"{app_row['application_id']}:{primary}",
            dry_run=False,
        )

    def _allowed_for_autonomous(self, app_row: dict[str, Any], ats_platform: str, profile: CandidateProfile | None = None) -> tuple[bool, str]:
        criteria = self.policy.get("autonomous_criteria") or {}
        allowed_ats = set(criteria.get("allowed_ats_platforms", []))
        if allowed_ats and ats_platform not in allowed_ats:
            return False, f"ATS platform '{ats_platform}' not in allowed_ats_platforms"
        if profile is not None and self._is_non_india_held(app_row, profile):
            return False, "Non-India location held while work_authorization=UNKNOWN"
        min_score = float(criteria.get("min_match_score", 70.0))
        if float(app_row.get("overall_score") or 0.0) < min_score:
            return False, f"Match score below autonomous threshold ({min_score})"
        if criteria.get("require_eligible", True) and not bool(app_row.get("eligible")):
            return False, "Application is not marked eligible"
        if criteria.get("require_content_validated", True) and not bool(app_row.get("content_validated")):
            return False, "Content validation gate has not passed"
        if criteria.get("require_clever_humanized", True) and app_row.get("humanization_status") not in PASSED_HUMANIZATION_STATUSES:
            return (
                False,
                f"Clever humanization status is '{app_row.get('humanization_status')}' "
                f"(required: one of {sorted(PASSED_HUMANIZATION_STATUSES)})",
            )
        max_per_day = int(criteria.get("max_submissions_per_day", 25))
        if max_per_day > 0 and self._submissions_today_count() >= max_per_day:
            return False, f"Daily submission cap reached ({max_per_day}/day)"
        return True, "ok"

    def process_application(
        self,
        *,
        app_row: dict[str, Any],
        profile: CandidateProfile,
        cover_letter_text: str = "",
        batch_approved: bool = False,
        headless: bool | None = None,
    ) -> dict[str, Any]:
        app_id = app_row["application_id"]
        cur_status = str(app_row.get("status") or "")
        if cur_status == ApplicationStatus.APPLIED.value and app_row.get("submission_verified"):
            return {"application_id": app_id, "status": "SKIPPED_ALREADY_APPLIED"}
        if cur_status in {ApplicationStatus.EMAIL_SENT.value, ApplicationStatus.DELIVERY_CONFIRMED.value}:
            return {"application_id": app_id, "status": "SKIPPED_ALREADY_SENT_EMAIL"}

        url = app_row.get("application_url") or app_row.get("original_url") or ""
        if not url:
            self.db.update_application_status(app_id, ApplicationStatus.FAILED.value, details="Missing application URL")
            return {"application_id": app_id, "status": "FAILED", "reason": "Missing application URL"}

        mode = str(self.policy.get("mode", AuthorizationMode.MODE_1_PREPARE_ONLY.value))
        use_headless = (
            headless
            if headless is not None
            else bool((self.policy.get("autonomous_criteria") or {}).get("headless", True))
        )
        capture_ss = bool((self.policy.get("autonomous_criteria") or {}).get("capture_screenshots", True))
        approved_answers = json.loads(app_row.get("answers_json") or "{}") if isinstance(app_row.get("answers_json"), str) else dict(app_row.get("answers_json") or {})

        from playwright.sync_api import sync_playwright

        persist_sessions = bool((self.policy.get("autonomous_criteria") or {}).get("persist_browser_sessions", False))
        use_persistent = persist_sessions and mode == AuthorizationMode.AUTO_SUBMIT_WITH_HUMAN_VERIFICATION.value

        with sync_playwright() as p:
            browser = None
            if use_persistent:
                sess_dir = self.config.root / "browser_data" / "ats_sessions" / safe_filename(app_id, 32)
                sess_dir.mkdir(parents=True, exist_ok=True)
                context = p.chromium.launch_persistent_context(user_data_dir=str(sess_dir), headless=use_headless)
                page = context.pages[0] if context.pages else context.new_page()
            else:
                browser = p.chromium.launch(headless=use_headless)
                context = browser.new_context()
                page = context.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page_html = page.content()
                visible_text = page.inner_text("body")
                site_info = detect_site_and_blockers(page.url, page_html, visible_text)
                ats_platform = str(site_info.get("ats_platform") or app_row.get("ats_platform") or "unknown")

                # Dispatch to specialized ATS adapter if available
                adapter = get_ats_adapter(ats_platform, answer_bank=self.answer_bank)
                if adapter is not None:
                    kwargs: dict[str, Any] = {
                        "page": page,
                        "profile": profile,
                        "resume_pdf_path": app_row.get("resume_pdf_path"),
                        "cover_letter_path": app_row.get("cover_letter_path"),
                        "cover_letter_text": cover_letter_text,
                        "job_title_expected": app_row.get("title") or "",
                        "company_expected": app_row.get("company") or "",
                        "out_dir": self.config.confirmations_dir,
                        "app_tag": app_id,
                        "fill_only": True,
                    }
                    if ats_platform in ("lever", "ashby"):
                        kwargs["approved_answers"] = approved_answers
                    adapter_res = adapter.fill_application(**kwargs)
                    blockers = list(site_info.get("blockers") or []) + list(adapter_res.get("blockers_detected") or [])
                    blockers = list(dict.fromkeys(blockers))
                    paused_fields = adapter_res.get("paused_fields") or []
                    filled_list = adapter_res.get("filled_fields") or adapter_res.get("filled") or []
                    uploaded_list = adapter_res.get("uploaded_files") or adapter_res.get("uploaded") or []
                    ss_path = adapter_res.get("screenshot_path")

                    if blockers or paused_fields:
                        reasons: list[str] = []
                        if blockers:
                            reasons.append(f"blockers: {', '.join(blockers)}")
                        if paused_fields:
                            reasons.append(f"{len(paused_fields)} field(s) need candidate input")
                        reason = f"Paused on {ats_platform} adapter ({'; '.join(reasons)})"
                        self.db.update_application_status(
                            app_id,
                            ApplicationStatus.AWAITING_USER_INPUT.value,
                            details=reason,
                            extra_fields={"last_error": reason},
                        )
                        notif = self._notify_human_verification_if_configured(
                            app_row=app_row,
                            blockers=blockers,
                            paused_fields=paused_fields,
                            url=page.url or url,
                            reason=reason,
                        )
                        return {
                            "application_id": app_id,
                            "adapter": ats_platform,
                            "status": "AWAITING_USER_INPUT",
                            "blockers": blockers,
                            "filled": filled_list,
                            "uploaded": uploaded_list,
                            "paused_fields": paused_fields,
                            "screenshot": ss_path,
                            "notification": notif,
                        }
                else:
                    if site_info["blockers"]:
                        reason = f"Paused for safety/compliance blockers: {', '.join(site_info['blockers'])}"
                        self.db.update_application_status(
                            app_id,
                            ApplicationStatus.AWAITING_USER_INPUT.value,
                            details=reason,
                            extra_fields={"last_error": reason},
                        )
                        notif = self._notify_human_verification_if_configured(
                            app_row=app_row,
                            blockers=list(site_info["blockers"]),
                            paused_fields=[],
                            url=page.url or url,
                            reason=reason,
                        )
                        return {
                            "application_id": app_id,
                            "adapter": "generic",
                            "status": "AWAITING_USER_INPUT",
                            "blockers": site_info["blockers"],
                            "notification": notif,
                        }

                    fields = analyze_page_form(page)
                    fill_res = fill_form_fields(page, fields, profile, cover_letter_text)
                    upload_res = upload_documents(
                        page,
                        fields,
                        app_row.get("resume_pdf_path"),
                        app_row.get("cover_letter_path"),
                    )
                    all_pauses = list(fill_res["pause_reasons"]) + list(upload_res["errors"])
                    filled_list = fill_res["filled"]
                    uploaded_list = upload_res["uploaded"]
                    if all_pauses:
                        reason = f"Paused for input: {'; '.join(all_pauses)}"
                        self.db.update_application_status(
                            app_id,
                            ApplicationStatus.AWAITING_USER_INPUT.value,
                            details=reason,
                            extra_fields={"last_error": reason},
                        )
                        return {
                            "application_id": app_id,
                            "adapter": "generic",
                            "status": "AWAITING_USER_INPUT",
                            "filled": filled_list,
                            "uploaded": uploaded_list,
                            "pause_reasons": all_pauses,
                        }
                    ss_path = None
                    if capture_ss:
                        self.config.confirmations_dir.mkdir(parents=True, exist_ok=True)
                        ss_file = self.config.confirmations_dir / f"{safe_filename(app_row.get('company', 'co'))}_{app_id}_prepared.png"
                        page.screenshot(path=str(ss_file), full_page=True)
                        ss_path = str(ss_file)

                # Decide whether we may click Submit (HARD GATES always enforced!)
                can_submit = False
                hard_block_reasons: list[str] = []
                hum_status = str(app_row.get("humanization_status") or "")
                if hum_status not in PASSED_HUMANIZATION_STATUSES and bool(
                    (self.policy.get("autonomous_criteria") or {}).get("require_clever_humanized", True)
                ):
                    hard_block_reasons.append(f"humanization_unresolved ({hum_status})")
                if not bool(app_row.get("content_validated")) and bool(
                    (self.policy.get("autonomous_criteria") or {}).get("require_content_validated", True)
                ):
                    hard_block_reasons.append("content_validation_unresolved")

                if mode in (
                    AuthorizationMode.MODE_3_AUTONOMOUS_AUTHORIZED.value,
                    AuthorizationMode.AUTO_SUBMIT_WITH_HUMAN_VERIFICATION.value,
                ):
                    can_submit, deny_reason = self._allowed_for_autonomous(app_row, ats_platform, profile=profile)
                    if hard_block_reasons:
                        can_submit = False
                        deny_reason = "; ".join(hard_block_reasons)
                    if not can_submit:
                        self.db.update_application_status(
                            app_id,
                            ApplicationStatus.READY_FOR_SUBMISSION.value,
                            details=f"Filled form; auto-submit held: {deny_reason}",
                        )
                        return {
                            "application_id": app_id,
                            "adapter": ats_platform if adapter else "generic",
                            "status": "READY_FOR_SUBMISSION",
                            "filled": filled_list,
                            "uploaded": uploaded_list,
                            "held_reason": deny_reason,
                            "screenshot": ss_path,
                        }
                elif mode == AuthorizationMode.MODE_2_BATCH_APPROVAL.value and batch_approved:
                    if not bool(app_row.get("eligible")):
                        hard_block_reasons.append("application_not_eligible")
                    if hard_block_reasons:
                        self.db.update_application_status(
                            app_id,
                            ApplicationStatus.AWAITING_USER_INPUT.value,
                            details=f"Submission blocked by mandatory gates: {'; '.join(hard_block_reasons)}",
                        )
                        return {
                            "application_id": app_id,
                            "adapter": ats_platform if adapter else "generic",
                            "status": "AWAITING_USER_INPUT",
                            "blocked_by_gates": hard_block_reasons,
                            "screenshot": ss_path,
                        }
                    can_submit = True
                else:
                    self.db.update_application_status(
                        app_id,
                        ApplicationStatus.PREPARED.value,
                        details=f"Mode={mode}: filled {len(filled_list)} fields, uploaded {len(uploaded_list)} files (stopped before submit).",
                    )
                    return {
                        "application_id": app_id,
                        "adapter": ats_platform if adapter else "generic",
                        "status": "PREPARED",
                        "filled": filled_list,
                        "uploaded": uploaded_list,
                        "screenshot": ss_path,
                    }

                # Submit and verify evidence
                self.db.update_application_status(app_id, ApplicationStatus.SUBMITTING.value, details="Clicking submit button")
                submit_btn = page.locator("button[type='submit'], input[type='submit'], button:has-text('Submit')").first
                submit_btn.click(timeout=10000)
                page.wait_for_timeout(1500)
                post_text = page.inner_text("body")
                ver = verify_submission_evidence(page.url, post_text)

                conf_ss_path = None
                if capture_ss:
                    conf_file = self.config.confirmations_dir / f"{safe_filename(app_row.get('company', 'co'))}_{app_id}_result.png"
                    page.screenshot(path=str(conf_file), full_page=True)
                    conf_ss_path = str(conf_file)

                if ver["verified"]:
                    self.db.update_application_status(
                        app_id,
                        ApplicationStatus.APPLIED.value,
                        details=f"Verified submission: {ver['evidence_summary']}",
                        extra_fields={
                            "submission_verified": 1,
                            "confirmation_reference": ver["confirmation_reference"],
                            "confirmation_url": ver["confirmation_url"],
                            "application_date": utc_now_iso(),
                            "last_error": None,
                        },
                    )
                    self.db.add_submission_evidence(
                        app_id,
                        "confirmation_page",
                        ver["evidence_summary"],
                        screenshot_path=conf_ss_path,
                    )
                    return {
                        "application_id": app_id,
                        "adapter": ats_platform if adapter else "generic",
                        "status": "APPLIED",
                        "verified": True,
                        "confirmation_reference": ver["confirmation_reference"],
                        "screenshot": conf_ss_path,
                    }

                self.db.update_application_status(
                    app_id,
                    ApplicationStatus.SUBMISSION_UNVERIFIED.value,
                    details="Submit clicked, but no reliable confirmation evidence detected.",
                    extra_fields={"submission_verified": 0, "last_error": "No confirmation evidence detected"},
                )
                return {
                    "application_id": app_id,
                    "adapter": ats_platform if adapter else "generic",
                    "status": "SUBMISSION_UNVERIFIED",
                    "verified": False,
                    "screenshot": conf_ss_path,
                }
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"
                self.db.update_application_status(
                    app_id,
                    ApplicationStatus.FAILED.value,
                    details=err,
                    extra_fields={"last_error": err, "retry_count": int(app_row.get("retry_count", 0)) + 1},
                )
                return {"application_id": app_id, "status": "FAILED", "error": err}
            finally:
                context.close()
                if browser is not None:
                    browser.close()
