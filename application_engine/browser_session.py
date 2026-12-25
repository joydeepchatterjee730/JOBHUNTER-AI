from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from application_engine.site_detector import detect_site_and_blockers
from core.utils import safe_filename, utc_now_iso


class BrowserSessionManager:
    """Manages form-state checkpoints and manual human pause/resume for CAPTCHA / hCaptcha.

    SAFETY GUARANTEE:
    Never solves, clicks through, waits out, or bypasses CAPTCHA, hCaptcha, Turnstile, or OTP.
    When paused, keeps the SAME open page/tab intact so the human verifies directly and resumes
    without restarting or losing already-filled fields.
    """

    def __init__(self, checkpoint_dir: Path) -> None:
        self.checkpoint_dir = Path(checkpoint_dir)
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

    def checkpoint_path(self, application_id: str) -> Path:
        return self.checkpoint_dir / f"{safe_filename(application_id, 32)}_checkpoint.json"

    def save_checkpoint(
        self,
        *,
        application_id: str,
        page_url: str,
        platform: str,
        filled_fields: list[dict[str, Any]],
        uploaded_documents: list[dict[str, Any]],
        blockers: list[str],
        stage: str,
    ) -> Path:
        path = self.checkpoint_path(application_id)
        payload = {
            "application_id": application_id,
            "page_url": page_url,
            "platform": platform,
            "stage": stage,
            "blockers": blockers,
            "filled_fields": filled_fields,
            "uploaded_documents": uploaded_documents,
            "saved_at": utc_now_iso(),
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def load_checkpoint(self, application_id: str) -> dict[str, Any] | None:
        path = self.checkpoint_path(application_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (ValueError, OSError):
            return None

    def clear_checkpoint(self, application_id: str) -> None:
        path = self.checkpoint_path(application_id)
        if path.exists():
            path.unlink()

    def pause_and_resume_after_manual_verification(
        self,
        *,
        page: Any,
        application_id: str,
        platform: str,
        filled_fields: list[dict[str, Any]],
        uploaded_documents: list[dict[str, Any]],
        blockers: list[str],
        wait_for_human_fn: Callable[[dict[str, Any]], bool],
    ) -> dict[str, Any]:
        """Pause on the open page for manual verification and resume ONLY after challenge clears.

        `wait_for_human_fn(checkpoint_info)` must return True once the human indicates they completed
        verification (or False to abort/stay paused).
        """
        cp_path = self.save_checkpoint(
            application_id=application_id,
            page_url=page.url,
            platform=platform,
            filled_fields=filled_fields,
            uploaded_documents=uploaded_documents,
            blockers=blockers,
            stage="PAUSED_FOR_MANUAL_VERIFICATION",
        )
        cp_info = {
            "application_id": application_id,
            "page_url": page.url,
            "platform": platform,
            "blockers": blockers,
            "checkpoint_path": str(cp_path),
            "filled_count": len(filled_fields),
        }

        human_proceeded = bool(wait_for_human_fn(cp_info))
        if not human_proceeded:
            return {
                "resumed": False,
                "status": "AWAITING_USER_INPUT",
                "remaining_blockers": blockers,
                "checkpoint_path": str(cp_path),
                "reason": "Manual verification deferred by user.",
            }

        # Re-inspect the SAME open page (without reloading or discarding filled fields!)
        html = page.content()
        text = page.inner_text("body")
        check = detect_site_and_blockers(page.url, html, text)
        remaining = [b for b in check["blockers"] if b in {"captcha", "otp", "expired_login"}]

        if remaining:
            self.save_checkpoint(
                application_id=application_id,
                page_url=page.url,
                platform=platform,
                filled_fields=filled_fields,
                uploaded_documents=uploaded_documents,
                blockers=remaining,
                stage="STILL_BLOCKED_AFTER_MANUAL_CHECK",
            )
            return {
                "resumed": False,
                "status": "AWAITING_USER_INPUT",
                "remaining_blockers": remaining,
                "checkpoint_path": str(cp_path),
                "reason": f"Verification challenge still present: {', '.join(remaining)}",
            }

        self.save_checkpoint(
            application_id=application_id,
            page_url=page.url,
            platform=platform,
            filled_fields=filled_fields,
            uploaded_documents=uploaded_documents,
            blockers=[],
            stage="RESUMED_VERIFIED",
        )
        return {
            "resumed": True,
            "status": "RESUMED",
            "remaining_blockers": [],
            "checkpoint_path": str(cp_path),
        }
