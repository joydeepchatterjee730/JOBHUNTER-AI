from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from application_engine.answer_bank import AnswerBank
from core.utils import safe_filename, utc_now_iso
from database.models import CandidateProfile


def _classify_ashby_field(label: str, name: str, ftype: str) -> dict[str, str | None]:
    hint = f"{label} {name}".lower()
    if ftype == "file":
        return {"canonical": "resume_file" if ("resume" in hint or "cv" in hint or not "cover" in hint) else "cover_letter_file", "sensitive": None}
    if re.search(r"full[\s_\-]*name|^name$", hint):
        return {"canonical": "name", "sensitive": None}
    if ftype != "textarea" and re.search(r"\bemail(?:\s+address)?\b", hint) and len(label) < 60:
        return {"canonical": "email", "sensitive": None}
    if ftype != "textarea" and re.search(r"\bphone\b|\bmobile\b", hint) and len(label) < 60:
        return {"canonical": "phone", "sensitive": None}
    if ftype != "textarea" and "linkedin" in hint and len(label) < 80:
        return {"canonical": "linkedin_url", "sensitive": None}
    if ftype != "textarea" and "github" in hint and len(label) < 80:
        return {"canonical": "github_url", "sensitive": None}
    if ftype != "textarea" and ("portfolio" in hint or "website" in hint) and len(label) < 80:
        return {"canonical": "portfolio_url", "sensitive": None}
    if re.search(r"(authorized|work auth|visa|sponsor|citizenship)", hint):
        return {"canonical": None, "sensitive": "work_authorization_question"}
    if re.search(r"(gender|race|ethnicity|veteran|disability|eeo|pronoun)", hint):
        return {"canonical": None, "sensitive": "demographic_question"}
    if re.search(r"(salary|compensation|expected pay|ctc)", hint):
        return {"canonical": None, "sensitive": "salary_commitment"}
    if ftype != "textarea" and re.search(r"(graduation\s*(?:date|year)|expected\s*graduation|grad\s*date)", hint) and len(label) < 100:
        return {"canonical": "graduation_year", "sensitive": None}
    if ftype != "textarea" and re.search(r"(school|university|college|institution)", hint) and len(label) < 80:
        return {"canonical": "university", "sensitive": None}
    if re.search(r"(relocat|start date|how did you hear|referred|worked.*before)", hint):
        return {"canonical": None, "sensitive": "needs_candidate_confirmation"}
    if re.search(r"(certify|consent|agree|background check|privacy)", hint):
        return {"canonical": None, "sensitive": "legal_declaration"}
    return {"canonical": None, "sensitive": None}


class AshbyApplicationAdapter:
    """Reusable Playwright adapter for Ashby (`jobs.ashbyhq.com/*/application`) forms.

    Follows the same inspect_form() + fill_application(fill_only=True) contract as Greenhouse and Lever.
    """

    platform = "ashby"

    def __init__(self, answer_bank: AnswerBank | None = None) -> None:
        self.answer_bank = answer_bank or AnswerBank()

    def inspect_form(self, page: Any) -> dict[str, Any]:
        meta = page.evaluate("""() => {
          const titleEl = document.querySelector('h1');
          const html = document.documentElement.innerHTML || '';
          const text = (document.body.innerText || '').slice(0, 6000);
          const blockers = {
            recaptcha: Boolean(document.querySelector('.g-recaptcha, iframe[src*="recaptcha"]')),
            hcaptcha: Boolean(document.querySelector('.h-captcha, iframe[src*="hcaptcha"]')),
            turnstile: Boolean(/turnstile|cf-challenge/i.test(html)),
            email_pin: /verification code|one-time password/i.test(text)
          };
          const fields = [];
          for (const el of document.querySelectorAll('input, textarea, select')) {
            const type = (el.type || el.tagName || 'text').toLowerCase();
            if (['hidden', 'submit', 'button', 'reset'].includes(type) || el.disabled) continue;
            let label = '';
            if (el.id) {
              const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
              if (lbl) label = lbl.innerText.trim();
            }
            if (!label) {
              const wrap = el.closest('[class*="fieldEntry"], label');
              if (wrap) {
                const l = wrap.querySelector('label');
                if (l) label = l.innerText.trim();
              }
            }
            if (!label) label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || '';
            const rect = el.getBoundingClientRect();
            if (type !== 'file' && rect.width === 0 && rect.height === 0) continue;
            fields.push({
              tag: el.tagName.toLowerCase(),
              type,
              id: el.id || '',
              name: el.name || '',
              label: label.replace(/\\s+/g, ' ').trim(),
              required: Boolean(el.required || el.getAttribute('aria-required') === 'true' || label.includes('*')),
              value: el.value || ''
            });
          }
          return {
            url: location.href,
            page_title: document.title || '',
            job_heading: titleEl ? titleEl.innerText.trim() : '',
            blockers,
            fields
          };
        }""")
        classified = []
        for f in meta["fields"]:
            cls = _classify_ashby_field(f["label"], f["name"], f["type"])
            f["canonical"] = cls["canonical"]
            f["sensitive"] = cls["sensitive"]
            classified.append(f)
        return {
            "url": meta["url"],
            "page_title": meta["page_title"],
            "job_heading": meta["job_heading"],
            "job_location": "",
            "blockers": [k for k, v in meta["blockers"].items() if v],
            "fields": classified,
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
        val_map = {
            "name": profile.name.title().strip(),
            "email": profile.email.strip(),
            "phone": profile.phone.strip(),
            "linkedin_url": profile.linkedin_url.strip(),
            "github_url": profile.github_url.strip(),
            "portfolio_url": profile.portfolio_url.strip(),
            "university": profile.university.strip(),
            "graduation_year": re.search(r"(20\d{2})", profile.graduation_year or "").group(1) if re.search(r"(20\d{2})", profile.graduation_year or "") else "",
        }
        filled: list[dict[str, str]] = []
        uploaded: list[dict[str, str]] = []
        paused_fields: list[dict[str, Any]] = []
        errors: list[str] = []

        for f in inspection["fields"]:
            canonical = f.get("canonical")
            sensitive = f.get("sensitive")
            fid = str(f.get("id") or "")
            fname = str(f.get("name") or "")
            sel = f'[id="{fid.replace(chr(34), chr(92) + chr(34))}"]' if fid else (
                f'{f["tag"]}[name="{fname.replace(chr(34), chr(92) + chr(34))}"]' if fname else None
            )
            if f["type"] == "file":
                if canonical == "resume_file" and resume_pdf_path and Path(resume_pdf_path).exists() and sel:
                    try:
                        page.locator(sel).first.set_input_files(str(Path(resume_pdf_path).resolve()))
                        uploaded.append({"field": canonical, "file": str(Path(resume_pdf_path).resolve())})
                    except Exception as exc:
                        errors.append(f"Resume upload failed: {exc}")
                continue
            if sensitive:
                if f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": sensitive})
                continue
            if not canonical:
                if f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": "unfamiliar_mandatory_question"})
                continue
            val = val_map.get(canonical, "").strip()
            if val and sel:
                try:
                    page.locator(sel).first.fill(val)
                    filled.append({"field": canonical, "label": f["label"] or canonical, "value_preview": val[:80]})
                except Exception as exc:
                    if f.get("required"):
                        paused_fields.append({"label": f["label"] or canonical, "reason": f"fill_failed:{type(exc).__name__}"})

        page.wait_for_timeout(800)
        prefix = f"ashby_{safe_filename(company_expected, 20)}_{safe_filename(app_tag, 20)}"
        screenshot_path = out_dir / f"{prefix}_review.png"
        manifest_path = out_dir / f"{prefix}_review.json"
        page.screenshot(path=str(screenshot_path), full_page=True)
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
            "vacancy_match_verified": company_expected.lower() in inspection["page_title"].lower() or bool(inspection["job_heading"]),
            "blockers_detected": inspection["blockers"],
            "total_visible_fields": len(inspection["fields"]),
            "filled_fields": filled,
            "uploaded_documents": uploaded,
            "paused_fields": paused_fields,
            "errors": errors,
            "screenshot_path": str(screenshot_path),
            "manifest_path": str(manifest_path),
            "recommended_status": "AWAITING_USER_INPUT" if (inspection["blockers"] or paused_fields or errors) else "PREPARED",
        }
        manifest_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        return result
