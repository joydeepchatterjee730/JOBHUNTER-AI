from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from application_engine.answer_bank import AnswerBank
from application_engine.autocomplete import select_autocomplete_option
from core.utils import safe_filename, utc_now_iso
from database.models import CandidateProfile


def _classify_lever_field(label: str, name: str, ftype: str) -> dict[str, str | None]:
    hint = f"{label} {name}".lower()
    if ftype == "file":
        if "resume" in hint or "cv" in hint:
            return {"canonical": "resume_file", "sensitive": None}
        if "cover" in hint:
            return {"canonical": "cover_letter_file", "sensitive": None}
        return {"canonical": None, "sensitive": "unknown_file_upload"}
    if name == "name" or re.search(r"full[\s_\-]*name", hint):
        return {"canonical": "name", "sensitive": None}
    if ftype != "textarea" and (name == "email" or (re.search(r"\bemail(?:\s+address)?\b", hint) and len(label) < 60)):
        return {"canonical": "email", "sensitive": None}
    if ftype != "textarea" and (name == "phone" or (re.search(r"\bphone\b|\bmobile\b", hint) and len(label) < 60)):
        return {"canonical": "phone", "sensitive": None}
    if ftype != "textarea" and (name == "location" or (re.search(r"current[\s_\-]*location|\bcity\b", hint) and len(label) < 80)):
        return {"canonical": "location", "sensitive": None}
    if ftype != "textarea" and (name == "org" or (re.search(r"current[\s_\-]*company", hint) and len(label) < 80)):
        return {"canonical": "current_company", "sensitive": None}
    if ftype != "textarea" and "linkedin" in hint and len(label) < 80:
        return {"canonical": "linkedin_url", "sensitive": None}
    if ftype != "textarea" and "github" in hint and len(label) < 80:
        return {"canonical": "github_url", "sensitive": None}
    if ftype != "textarea" and ("portfolio" in hint or "other website" in hint or re.search(r"urls\[portfolio\]", hint)) and len(label) < 80:
        return {"canonical": "portfolio_url", "sensitive": None}
    if name == "comments" or "additional information" in hint or "cover letter" in hint:
        return {"canonical": "cover_letter_text", "sensitive": None}
    if re.search(r"(gender|race|ethnicity|veteran|disability|eeo|hispanic|pronoun)", hint):
        return {"canonical": None, "sensitive": "demographic_question"}
    if re.search(r"(authorized|work auth|visa|sponsor|citizenship)", hint):
        return {"canonical": None, "sensitive": "work_authorization_question"}
    if re.search(r"(ctc|salary|compensation|expected pay)", hint):
        return {"canonical": None, "sensitive": "salary_commitment"}
    if re.search(r"(notice period|relocat|worked.*before|how did you hear|referred)", hint):
        return {"canonical": None, "sensitive": "needs_candidate_confirmation"}
    if re.search(r"(certify|consent|agree|background check|privacy|felony)", hint):
        return {"canonical": None, "sensitive": "legal_declaration"}
    return {"canonical": None, "sensitive": None}


class LeverApplicationAdapter:
    """Reusable Playwright adapter for Lever (`jobs.lever.co/*/apply`) forms.

    - Never bypasses hCaptcha / reCAPTCHA / anti-bot challenges.
    - Never fabricates personal, referral, CTC, notice-period, relocation, or work-auth answers.
    - In `fill_only=True` mode, stops strictly BEFORE clicking Submit and saves screenshot + JSON manifest.
    """

    platform = "lever"

    def __init__(self, answer_bank: AnswerBank | None = None) -> None:
        self.answer_bank = answer_bank or AnswerBank()

    def inspect_form(self, page: Any) -> dict[str, Any]:
        meta = page.evaluate("""() => {
          const titleEl = document.querySelector('.posting-headline h2, h1, h2');
          const locEl = document.querySelector('.posting-categories .location, .location');
          const html = document.documentElement.innerHTML || '';
          const text = (document.body.innerText || '').slice(0, 6000);
          const blockers = {
            hcaptcha: Boolean(document.querySelector('.h-captcha, iframe[src*="hcaptcha"]') || /hcaptcha/i.test(html)),
            recaptcha: Boolean(document.querySelector('.g-recaptcha, iframe[src*="recaptcha"]')),
            email_pin: /verification code|one-time password/i.test(text),
            already_applied: /already applied/i.test(text)
          };

          const fields = [];
          const els = document.querySelectorAll('form input, form textarea, form select');
          for (const el of els) {
            const type = (el.type || el.tagName || 'text').toLowerCase();
            if (['hidden', 'submit', 'button', 'reset'].includes(type)) continue;
            if (el.disabled) continue;

            let label = '';
            const wrap = el.closest('.application-question, li, .field');
            if (wrap) {
              const lbl = wrap.querySelector('.application-label, label');
              if (lbl) label = lbl.innerText.trim();
            }
            if (!label) label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.name || '';
            const rect = el.getBoundingClientRect();
            const isVis = type === 'file' || (rect.width > 0 && rect.height > 0);
            if (!isVis) continue;

            const required = Boolean(
              el.required ||
              el.getAttribute('aria-required') === 'true' ||
              (wrap && wrap.querySelector('.required')) ||
              label.includes('*') || label.includes('✱')
            );
            fields.push({
              tag: el.tagName.toLowerCase(),
              type,
              id: el.id || '',
              name: el.name || '',
              label: label.replace(/\\s+/g, ' ').replace(/✱/g, '*').trim(),
              required,
              value: el.value || ''
            });
          }
          return {
            url: location.href,
            page_title: document.title || '',
            job_heading: titleEl ? titleEl.innerText.trim() : '',
            job_location: locEl ? locEl.innerText.trim() : '',
            blockers,
            fields
          };
        }""")

        classified: list[dict[str, Any]] = []
        seen_radio_groups: set[str] = set()
        for f in meta["fields"]:
            if f["type"] == "radio" and f["name"]:
                if f["name"] in seen_radio_groups:
                    continue
                seen_radio_groups.add(f["name"])
            cls = _classify_lever_field(f["label"], f["name"], f["type"])
            f["canonical"] = cls["canonical"]
            f["sensitive"] = cls["sensitive"]
            classified.append(f)

        return {
            "url": meta["url"],
            "page_title": meta["page_title"],
            "job_heading": meta["job_heading"],
            "job_location": meta["job_location"],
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
        approved = approved_answers or {}

        # Only auto-fill "Current company" when an experience/internship is actually ongoing
        # (never put a completed past internship into "Current company").
        latest_org = ""
        for exp in list(profile.employment_experience) + list(profile.internships):
            end_l = (exp.end_date or "").strip().lower()
            if not end_l or end_l in {"present", "current", "ongoing"}:
                latest_org = exp.company
                break

        val_map = {
            "name": profile.name.title().strip(),
            "email": profile.email.strip(),
            "phone": profile.phone.strip(),
            "location": profile.location.strip(),
            "current_company": latest_org,
            "linkedin_url": profile.linkedin_url.strip(),
            "github_url": profile.github_url.strip(),
            "portfolio_url": profile.portfolio_url.strip(),
            "cover_letter_text": cover_letter_text.strip(),
        }

        filled: list[dict[str, str]] = []
        uploaded: list[dict[str, str]] = []
        paused_fields: list[dict[str, Any]] = []
        skipped_optional: list[str] = []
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
                elif f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": sensitive or "missing_required_file"})
                continue

            # Candidate-approved batch answer override (never invented!)
            if f["label"] in approved and approved[f["label"]].strip() and sel and f["type"] in {"text", "textarea", "email", "tel", "url"}:
                try:
                    page.locator(sel).first.fill(approved[f["label"]].strip())
                    filled.append({"field": "approved_answer", "label": f["label"], "value_preview": approved[f["label"]][:60]})
                    continue
                except Exception:
                    pass

            if sensitive:
                if f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": sensitive})
                else:
                    skipped_optional.append(f"{f['label']} ({sensitive})")
                continue

            if not canonical:
                ans = self.answer_bank.classify_and_answer(
                    f["label"], profile, job_title=job_title_expected, company=company_expected, cover_letter_text=cover_letter_text
                )
                if ans["status"] != "NEEDS_CANDIDATE_INPUT" and ans.get("answer") and sel and f["type"] in {"text", "textarea", "url"}:
                    try:
                        page.locator(sel).first.fill(str(ans["answer"]))
                        filled.append({"field": ans.get("category", "profile_fact"), "label": f["label"], "value_preview": str(ans["answer"])[:60]})
                        continue
                    except Exception:
                        pass
                if f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": ans.get("reason") or "unfamiliar_mandatory_question"})
                else:
                    skipped_optional.append(f["label"] or fname)
                continue

            val = val_map.get(canonical, "").strip()
            if not val:
                if f.get("required"):
                    paused_fields.append({"label": f["label"] or canonical, "reason": "missing_candidate_info"})
                continue
            if not sel:
                if f.get("required"):
                    paused_fields.append({"label": f["label"] or canonical, "reason": "no_selector"})
                continue
            try:
                loc = page.locator(sel).first
                if f["tag"] == "select":
                    loc.select_option(label=val)
                    filled.append({"field": canonical, "label": f["label"] or canonical, "value_preview": val[:80]})
                elif canonical == "location":
                    auto_res = select_autocomplete_option(page, loc, val)
                    if auto_res.get("selected"):
                        filled.append({"field": canonical, "label": f["label"] or canonical, "value_preview": str(auto_res["value"])[:80]})
                    else:
                        # Fall back to plain fill ONLY when not a dropdown that clears value
                        loc.fill(val)
                        cur = (loc.input_value() or "").strip()
                        if cur:
                            filled.append({"field": canonical, "label": f["label"] or canonical, "value_preview": cur[:80]})
                        elif f.get("required"):
                            paused_fields.append({"label": f["label"] or canonical, "reason": "autocomplete_option_not_selected"})
                        else:
                            skipped_optional.append(f"{f['label'] or canonical} (autocomplete_not_selected)")
                else:
                    loc.fill(val)
                    filled.append({"field": canonical, "label": f["label"] or canonical, "value_preview": val[:80]})
            except Exception as exc:
                if f.get("required"):
                    paused_fields.append({"label": f["label"] or canonical, "reason": f"fill_failed:{type(exc).__name__}"})

        page.wait_for_timeout(1000)

        heading_l = inspection["job_heading"].lower()
        title_l = job_title_expected.lower()
        job_match_ok = (
            (any(w in heading_l for w in title_l.split()[:2]) if heading_l else False)
            or company_expected.lower() in inspection["page_title"].lower()
        )

        prefix = f"lever_{safe_filename(company_expected, 20)}_{safe_filename(app_tag, 20)}"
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
            "job_location": inspection["job_location"],
            "vacancy_match_verified": job_match_ok,
            "blockers_detected": inspection["blockers"],
            "total_visible_fields": len(inspection["fields"]),
            "filled_fields": filled,
            "uploaded_documents": uploaded,
            "paused_fields": paused_fields,
            "skipped_optional_count": len(skipped_optional),
            "errors": errors,
            "screenshot_path": str(screenshot_path),
            "manifest_path": str(manifest_path),
            "recommended_status": (
                "AWAITING_USER_INPUT"
                if (inspection["blockers"] or paused_fields or errors)
                else "PREPARED"
            ),
        }
        manifest_path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        return result
