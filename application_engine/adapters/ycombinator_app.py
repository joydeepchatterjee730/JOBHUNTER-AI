from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from application_engine.answer_bank import AnswerBank
from core.utils import safe_filename, utc_now_iso
from database.models import CandidateProfile


def parse_yc_experience_min_years(exp_text: str) -> int | None:
    """Parse minimum years from YC experience labels like '3+ years', '1-3 years', or 'Any (new grads ok)'."""
    s = (exp_text or "").strip().lower()
    if not s or "any" in s or "new grad" in s or "no experience" in s:
        return None
    m = re.search(r"(\d+)\s*(?:\+|-\s*\d+|–\s*\d+|to\s*\d+)?\s*(?:years?|yrs?)", s)
    if m:
        return int(m.group(1))
    return None


def _candidate_has_years_experience(profile: CandidateProfile, min_years: int) -> bool:
    """Conservative check: never fabricate full-time years from student/internship profile."""
    if min_years <= 0:
        return True
    # Only count full-time employment_experience entries conservatively
    if not profile.employment_experience:
        return False
    return False  # Exact date-duration calculation not assumed without verified dates


class YCombinatorApplicationAdapter:
    """Playwright adapter for Y Combinator (`ycombinator.com/companies/*/jobs/*`) listings.

    Truthful & compliant behavior:
    - Extracts live structured job metadata (title, compensation, location, Experience badge,
      Visa badge, and the official `Apply to role` destination URL).
    - Detects Work at a Startup / `account.ycombinator.com` login walls and pauses honestly
      for one-time human authentication (NEVER bypasses login or submits credentials).
    - Flags experience-level mismatches (e.g., `3+ years` vs. 2027 student profile) without
      fabricating experience.
    - If an external public ATS link (Greenhouse/Lever/Ashby) is shown instead of YC auth,
      reports it in `external_apply_url` so the caller can hand off to that adapter.
    """

    platform = "ycombinator"

    def __init__(self, answer_bank: AnswerBank | None = None) -> None:
        self.answer_bank = answer_bank or AnswerBank()

    def inspect_form(self, page: Any) -> dict[str, Any]:
        meta = page.evaluate("""() => {
          const text = (document.body.innerText || '');
          const html = document.documentElement.innerHTML || '';
          const h1 = document.querySelector('h1');
          const links = Array.from(document.querySelectorAll('a')).map(a => ({
            text: (a.innerText || '').trim(),
            href: a.href || ''
          })).filter(a => a.href);

          let applyLink = '';
          let externalAtsLink = '';
          for (const l of links) {
            const tl = l.text.toLowerCase();
            const hl = l.href.toLowerCase();
            if (!applyLink && (tl.includes('apply to role') || hl.includes('workatastartup.com/application') || hl.includes('account.ycombinator.com/authenticate'))) {
              applyLink = l.href;
            }
            if (!externalAtsLink && /(boards\\.greenhouse\\.io|job-boards\\.greenhouse\\.io|jobs\\.lever\\.co|jobs\\.ashbyhq\\.com|app\\.fabrichq\\.ai)/.test(hl)) {
              externalAtsLink = l.href;
            }
          }

          const pickLabel = (labelName) => {
            const re = new RegExp(labelName + '\\\\s*\\\\n+([^\\\\n]+)', 'i');
            const m = text.match(re);
            return m ? m[1].trim() : '';
          };

          const hasRecaptcha = Boolean(document.querySelector('.g-recaptcha, iframe[src*="recaptcha"]') || /g-recaptcha/i.test(html));
          const hasHcaptcha = Boolean(document.querySelector('.h-captcha, iframe[src*="hcaptcha"]') || /h-captcha/i.test(html));
          const requiresYcAuth = Boolean(
            applyLink.includes('account.ycombinator.com') ||
            applyLink.includes('workatastartup.com/application') ||
            location.hostname.includes('account.ycombinator.com')
          );

          const isClosed = /this job is no longer available|position has been filled|job not found/i.test(text);
          const inputs = Array.from(document.querySelectorAll('form input, form textarea, form select')).filter(el => {
            const t = (el.type || '').toLowerCase();
            return !['hidden', 'submit', 'button', 'reset'].includes(t) && !el.disabled;
          }).map(el => ({
            tag: el.tagName.toLowerCase(),
            type: (el.type || '').toLowerCase(),
            name: el.name || '',
            id: el.id || '',
            required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
            label: el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || ''
          }));

          return {
            url: location.href,
            page_title: document.title || '',
            job_heading: h1 ? h1.innerText.trim() : '',
            experience_label: pickLabel('Experience'),
            visa_label: pickLabel('Visa'),
            job_type_label: pickLabel('Job type'),
            role_label: pickLabel('Role'),
            apply_link: applyLink,
            external_ats_url: externalAtsLink,
            requires_yc_auth: requiresYcAuth,
            is_closed: isClosed,
            blockers: {
              expired_login: requiresYcAuth,
              recaptcha: hasRecaptcha,
              hcaptcha: hasHcaptcha,
              closed_listing: isClosed,
            },
            fields: inputs,
          };
        }""")
        return {
            "url": meta["url"],
            "page_title": meta["page_title"],
            "job_heading": meta["job_heading"],
            "experience_label": meta["experience_label"],
            "visa_label": meta["visa_label"],
            "job_type_label": meta["job_type_label"],
            "role_label": meta["role_label"],
            "apply_link": meta["apply_link"],
            "external_ats_url": meta["external_ats_url"],
            "requires_yc_auth": meta["requires_yc_auth"],
            "is_closed": meta["is_closed"],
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
        paused_fields: list[dict[str, Any]] = []

        min_years = parse_yc_experience_min_years(inspection["experience_label"])
        if min_years is not None and not _candidate_has_years_experience(profile, min_years):
            blockers.append("experience_mismatch_needs_review")
            paused_fields.append({
                "label": f"Experience requirement ({inspection['experience_label']})",
                "reason": (
                    f"YC listing states '{inspection['experience_label']}' while candidate profile has "
                    f"no full-time employment history (expected graduation: {profile.graduation_year or '2027'})."
                ),
            })

        if inspection["requires_yc_auth"]:
            paused_fields.append({
                "label": "Y Combinator / Work at a Startup Authentication",
                "reason": (
                    f"Official apply route requires authenticated YC account: {inspection['apply_link']}. "
                    "Sign in manually once in browser; never bypass authentication."
                ),
            })

        prefix = f"yc_{safe_filename(company_expected, 20)}_{safe_filename(app_tag, 20)}"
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
            "visa_label": inspection["visa_label"],
            "job_type_label": inspection["job_type_label"],
            "apply_link": inspection["apply_link"],
            "external_ats_url": inspection["external_ats_url"],
            "requires_yc_auth": inspection["requires_yc_auth"],
            "is_closed": inspection["is_closed"],
            "vacancy_match_verified": company_expected.lower() in inspection["page_title"].lower(),
            "blockers_detected": list(dict.fromkeys(blockers)),
            "total_visible_fields": len(inspection["fields"]),
            "filled_fields": [],
            "uploaded_documents": [],
            "paused_fields": paused_fields,
            "errors": [],
            "screenshot_path": str(screenshot_path),
            "manifest_path": str(manifest_path),
            "recommended_status": (
                "CLOSED"
                if inspection["is_closed"]
                else ("AWAITING_USER_INPUT" if (blockers or paused_fields) else "PREPARED")
            ),
        }
        manifest_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        return result
