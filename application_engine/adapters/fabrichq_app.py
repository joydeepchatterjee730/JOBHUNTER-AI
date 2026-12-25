from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from application_engine.answer_bank import AnswerBank
from core.utils import safe_filename, utc_now_iso
from database.models import CandidateProfile


def parse_fabrichq_experience_range(text: str) -> tuple[int | None, int | None, str]:
    """Extract experience badge like '3 - 7 years experience' from FabricHQ page text."""
    m = re.search(r"(\d+)\s*[-–to]+\s*(\d+)\s*years?\s*experience", text or "", re.IGNORECASE)
    if m:
        return int(m.group(1)), int(m.group(2)), m.group(0).strip()
    m2 = re.search(r"(\d+)\s*\+\s*years?\s*experience", text or "", re.IGNORECASE)
    if m2:
        return int(m2.group(1)), None, m2.group(0).strip()
    return None, None, ""


def _local_phone_digits(raw_phone: str, has_india_prefix: bool) -> str:
    """Strip country code when FabricHQ already renders a separate IN +91 prefix selector."""
    digits = re.sub(r"\D", "", raw_phone or "")
    if has_india_prefix and len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    return digits or (raw_phone or "").strip()


class FabricHQApplicationAdapter:
    """Playwright adapter for FabricHQ (`app.fabrichq.ai/jobs/*`) multi-step applications.

    Typical FabricHQ workflow observed on live pages:
      Step 1: Start Application (Name, Email, Phone [+91], Privacy Policy checkbox)
      Step 2: Upload Resume
      Step 3: Edit Work Preference
      Step 4: Take Interview (human / AI interview step)

    Safety & honesty guarantees:
    - Fills verified Step-1 contact fields (`name`, `email`, `phone`) in `fill_only=True` mode.
    - NEVER checks Privacy Policy / legal declarations autonomously.
    - NEVER fabricates years of experience when the listing requests e.g. `3 - 7 years experience`.
    - ALWAYS pauses before multi-step `Apply Now` / `Take Interview` stages for human confirmation.
    """

    platform = "fabrichq"

    def __init__(self, answer_bank: AnswerBank | None = None) -> None:
        self.answer_bank = answer_bank or AnswerBank()

    def inspect_form(self, page: Any) -> dict[str, Any]:
        meta = page.evaluate("""() => {
          const text = (document.body.innerText || '');
          const html = document.documentElement.innerHTML || '';
          const h1 = document.querySelector('h1, h2, h3, h4');
          const applyingFor = text.match(/Applying for\\s*-\\s*([^\\n]+)/i);
          const heading = h1 ? h1.innerText.trim() : (applyingFor ? applyingFor[1].trim() : '');
          const hasIndiaPrefix = /\\+91/.test(text);
          const hasTakeInterview = /take interview/i.test(text);
          const hasPrivacyConsent = /privacy policy/i.test(text) && Boolean(document.querySelector('input[type="checkbox"]'));
          const isClosed = /job (?:not found|is closed|expired)|no longer accepting/i.test(text);
          const blockers = {
            recaptcha: Boolean(document.querySelector('.g-recaptcha, iframe[src*="recaptcha"]') || /g-recaptcha/i.test(html)),
            hcaptcha: Boolean(document.querySelector('.h-captcha, iframe[src*="hcaptcha"]') || /h-captcha/i.test(html)),
            legal_declaration: hasPrivacyConsent,
            multi_step_interview: hasTakeInterview,
            closed_listing: isClosed,
          };

          const fields = [];
          for (const el of document.querySelectorAll('input, textarea, select')) {
            const type = (el.type || el.tagName || 'text').toLowerCase();
            if (['hidden', 'submit', 'button', 'reset'].includes(type) || el.disabled) continue;
            const rect = el.getBoundingClientRect();
            if (type !== 'file' && rect.width === 0 && rect.height === 0) continue;
            let label = '';
            if (el.id) {
              const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
              if (lbl) label = lbl.innerText.trim();
            }
            if (!label) label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || '';
            fields.push({
              tag: el.tagName.toLowerCase(),
              type,
              id: el.id || '',
              name: el.name || '',
              label: label.replace(/\\s+/g, ' ').trim(),
              required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
              value: el.value || '',
            });
          }
          return {
            url: location.href,
            page_title: document.title || '',
            job_heading: heading,
            body_text_snippet: text.slice(0, 2500),
            has_india_prefix: hasIndiaPrefix,
            has_take_interview: hasTakeInterview,
            has_privacy_consent: hasPrivacyConsent,
            is_closed: isClosed,
            blockers,
            fields,
          };
        }""")
        min_y, max_y, exp_badge = parse_fabrichq_experience_range(meta["body_text_snippet"])
        return {
            "url": meta["url"],
            "page_title": meta["page_title"],
            "job_heading": meta["job_heading"],
            "has_india_prefix": meta["has_india_prefix"],
            "has_take_interview": meta["has_take_interview"],
            "has_privacy_consent": meta["has_privacy_consent"],
            "is_closed": meta["is_closed"],
            "min_years_exp": min_y,
            "max_years_exp": max_y,
            "experience_label": exp_badge,
            "blockers": [k for k, v in meta["blockers"].items() if v],
            "fields": meta["fields"],
        }

    def fill_application(
        self,
        *,
        page: Any,
        profile: CandidateProfile,
        resume_pdf_path: str | None,
        cover_letter_path: str | None,
        cover_letter_text: str,
        job_title_expected: str,
        company_expected: str,
        out_dir: Path,
        app_tag: str,
        approved_answers: dict[str, str] | None = None,
        fill_only: bool = True,
    ) -> dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        inspection = self.inspect_form(page)
        blockers = list(inspection["blockers"])
        filled: list[dict[str, str]] = []
        uploaded: list[dict[str, str]] = []
        paused_fields: list[dict[str, Any]] = []
        errors: list[str] = []

        val_map = {
            "name": profile.name.title().strip(),
            "email": profile.email.strip(),
            "phone": _local_phone_digits(profile.phone.strip(), bool(inspection["has_india_prefix"])),
        }

        for f in inspection["fields"]:
            fname = (f.get("name") or "").lower().strip()
            ftype = (f.get("type") or "").lower().strip()
            fid = str(f.get("id") or "")
            sel = f'[id="{fid.replace(chr(34), chr(92) + chr(34))}"]' if fid else (
                f'input[name="{f["name"]}"]' if f.get("name") else None
            )

            if ftype == "checkbox":
                paused_fields.append({
                    "label": "Privacy Policy consent checkbox",
                    "reason": "legal_declaration (requires explicit user confirmation; never auto-checked)",
                })
                continue

            if ftype == "file" and resume_pdf_path and Path(resume_pdf_path).exists() and sel:
                try:
                    page.locator(sel).first.set_input_files(str(Path(resume_pdf_path).resolve()))
                    uploaded.append({"field": "resume_file", "file": str(Path(resume_pdf_path).resolve())})
                except Exception as exc:
                    errors.append(f"Resume upload failed: {exc}")
                continue

            if fname in val_map and val_map[fname] and sel:
                try:
                    page.locator(sel).first.fill(val_map[fname])
                    filled.append({"field": fname, "label": f["label"] or fname, "value_preview": val_map[fname][:80]})
                except Exception as exc:
                    errors.append(f"Failed to fill {fname}: {exc}")

        min_y = inspection.get("min_years_exp")
        if min_y is not None and min_y > 0 and not profile.employment_experience:
            blockers.append("experience_mismatch_needs_review")
            paused_fields.append({
                "label": f"Experience requirement ({inspection['experience_label']})",
                "reason": (
                    f"FabricHQ listing requests '{inspection['experience_label']}', whereas candidate "
                    f"profile has internship/project experience only (expected graduation: {profile.graduation_year or '2027'})."
                ),
            })

        if inspection.get("has_take_interview"):
            paused_fields.append({
                "label": "Multi-step flow includes 'Take Interview'",
                "reason": "human_decision_required (Steps 2-4 include resume upload, work preference, and interview stage)",
            })

        page.wait_for_timeout(500)
        prefix = f"fabrichq_{safe_filename(company_expected, 20)}_{safe_filename(app_tag, 20)}"
        screenshot_path = out_dir / f"{prefix}_review.png"
        manifest_path = out_dir / f"{prefix}_review.json"
        page.screenshot(path=str(screenshot_path), full_page=False)

        result = {
            "timestamp": utc_now_iso(),
            "platform": self.platform,
            "fill_only": fill_only,
            "submitted": False,
            "company_expected": company_expected,
            "job_title_expected": job_title_expected,
            "page_url": inspection["url"],
            "page_title": inspection["page_title"],
            "job_heading": inspection["job_heading"],
            "experience_label": inspection["experience_label"],
            "min_years_exp": inspection["min_years_exp"],
            "max_years_exp": inspection["max_years_exp"],
            "has_take_interview": inspection["has_take_interview"],
            "vacancy_match_verified": company_expected.lower() in (
                (inspection["job_heading"] or "") + " " + (inspection["page_title"] or "")
            ).lower(),
            "blockers_detected": list(dict.fromkeys(blockers)),
            "total_visible_fields": len(inspection["fields"]),
            "filled_fields": filled,
            "uploaded_documents": uploaded,
            "paused_fields": paused_fields,
            "errors": errors,
            "screenshot_path": str(screenshot_path),
            "manifest_path": str(manifest_path),
            "recommended_status": (
                "CLOSED"
                if inspection["is_closed"]
                else ("AWAITING_USER_INPUT" if (blockers or paused_fields or errors) else "PREPARED")
            ),
        }
        manifest_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        return result
