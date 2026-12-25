from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from application_engine.answer_bank import AnswerBank
from application_engine.autocomplete import select_autocomplete_option as _shared_select_autocomplete
from core.utils import safe_filename, utc_now_iso
from database.models import CandidateProfile


def select_autocomplete_option(page: Any, input_locator: Any, query_text: str, timeout_ms: int = 4000) -> str | None:
    """Backwards-compatible wrapper over shared autocomplete option selector."""
    res = _shared_select_autocomplete(page, input_locator, query_text, timeout_ms=timeout_ms)
    return str(res["value"]) if res.get("selected") else None


def _split_name(full_name: str) -> tuple[str, str]:
    parts = [p for p in (full_name or "").strip().split() if p]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0].title(), ""
    return parts[0].title(), " ".join(parts[1:]).title()


def _classify_greenhouse_field(label: str, field_id: str, name: str, ftype: str) -> dict[str, str | None]:
    hint = f"{label} {field_id} {name}".lower()
    if ftype == "file":
        if "cover" in hint:
            return {"canonical": "cover_letter_file", "sensitive": None}
        if "resume" in hint or "cv" in hint:
            return {"canonical": "resume_file", "sensitive": None}
        return {"canonical": None, "sensitive": "unknown_file_upload"}

    if re.search(r"(preferred[\s_\-]*first|preferred[\s_\-]*name)", hint):
        return {"canonical": "preferred_first_name", "sensitive": None}
    if re.search(r"(first[\s_\-]*name|first_name)", hint) and ftype != "textarea" and len(label) < 60:
        return {"canonical": "first_name", "sensitive": None}
    if re.search(r"(last[\s_\-]*name|last_name)", hint) and ftype != "textarea" and len(label) < 60:
        return {"canonical": "last_name", "sensitive": None}
    if ftype != "textarea" and (field_id.lower() == "email" or name.lower() == "email" or (re.search(r"\bemail(?:\s+address)?\b", hint) and len(label) < 60)):
        return {"canonical": "email", "sensitive": None}
    if ftype != "textarea" and (field_id.lower() == "phone" or name.lower() == "phone" or (re.search(r"\bphone\b|\bmobile\b", hint) and len(label) < 60)):
        return {"canonical": "phone", "sensitive": None}
    if ftype != "textarea" and re.search(r"candidate[\s_\-]*location|\bcity\b|\blocation\b", hint) and len(label) < 80:
        return {"canonical": "location", "sensitive": None}
    if ftype != "textarea" and "linkedin" in hint and len(label) < 80:
        return {"canonical": "linkedin_url", "sensitive": None}
    if ftype != "textarea" and "github" in hint and len(label) < 80:
        return {"canonical": "github_url", "sensitive": None}
    if ftype != "textarea" and re.search(r"portfolio|personal website|\bwebsite\b", hint) and len(label) < 80:
        return {"canonical": "portfolio_url", "sensitive": None}
    if re.search(r"(gender|race|ethnicity|hispanic|latino|veteran|disability|eeo|pronoun|sexual orientation)", hint):
        return {"canonical": None, "sensitive": "demographic_question"}
    if re.search(r"(authorized to work|work authorization|visa|sponsor|sponsorship|citizenship|citizen)", hint):
        return {"canonical": None, "sensitive": "work_authorization_question"}
    if re.search(r"(salary|compensation|expected pay)", hint):
        return {"canonical": None, "sensitive": "salary_commitment"}
    if re.search(r"(i certify|background check|felony|criminal|non-compete|privacy|consent|agree)", hint):
        return {"canonical": None, "sensitive": "legal_declaration"}
    # Check graduation date BEFORE school/university so "enrolled in university... expected graduation date" maps properly!
    if ftype != "textarea" and re.search(r"(graduation\s*(?:date|year|month)|expected\s*graduation|grad\s*date)", hint) and len(label) < 100:
        return {"canonical": "graduation_year", "sensitive": None}
    if ftype != "textarea" and re.search(r"(school|university|college|institution)", hint) and len(label) < 80:
        return {"canonical": "university", "sensitive": None}
    if ftype != "textarea" and re.search(r"\bdegree\b", hint) and len(label) < 80:
        return {"canonical": "degree", "sensitive": None}
    if ftype != "textarea" and re.search(r"\bdiscipline\b|\bmajor\b|\bfield of study\b", hint) and len(label) < 80:
        return {"canonical": "branch", "sensitive": None}
    if re.search(r"cover letter", hint):
        return {"canonical": "cover_letter_text", "sensitive": None}
    return {"canonical": None, "sensitive": None}


class GreenhouseApplicationAdapter:
    """Playwright adapter for classic (`boards.greenhouse.io`) and modern (`job-boards.greenhouse.io`) forms.

    Guarantees:
    - Never bypasses reCAPTCHA, hCaptcha, Cloudflare Turnstile, or email PIN verification.
    - Never fabricates answers to unfamiliar, demographic, legal, salary, or work-authorization questions.
    - In `fill_only=True` mode (default for real-world testing), stops strictly BEFORE clicking Submit
      and writes a full-page screenshot + JSON review manifest.
    """

    platform = "greenhouse"

    def __init__(self, answer_bank: AnswerBank | None = None) -> None:
        self.answer_bank = answer_bank or AnswerBank()

    def inspect_form(self, page: Any) -> dict[str, Any]:
        """Extract page header, blockers, and all visible Greenhouse fields (including file inputs)."""
        page_meta = page.evaluate("""() => {
          const titleEl = document.querySelector('h1.app-title, h1');
          const locEl = document.querySelector('.location, .job__location');
          const html = document.documentElement.innerHTML || '';
          const text = (document.body.innerText || '').slice(0, 6000);
          const hasRecaptcha = Boolean(
            document.querySelector('.g-recaptcha, iframe[src*="recaptcha"], #recaptcha, [data-sitekey]') ||
            /recaptcha/i.test(html)
          );
          const hasHcaptcha = Boolean(document.querySelector('.h-captcha, iframe[src*="hcaptcha"]'));
          const hasEmailPin = /verification code|email pin|enter the code sent/i.test(text);
          const hasAlreadyApplied = /already applied|duplicate application/i.test(text);

          const fields = [];
          const els = document.querySelectorAll('input, textarea, select');
          for (const el of els) {
            const type = (el.type || el.tagName || 'text').toLowerCase();
            if (type === 'hidden' || type === 'submit' || type === 'button' || type === 'reset') continue;
            if (el.id && el.id.startsWith('g-recaptcha')) continue;
            if (el.disabled) continue;

            let label = '';
            if (el.id) {
              const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
              if (lbl) label = lbl.innerText.trim();
            }
            if (!label && el.closest('label')) label = el.closest('label').innerText.trim();
            if (!label && el.closest('.field, .select, .input-wrapper, [class*="field"]')) {
              const nearLbl = el.closest('.field, .select, .input-wrapper, [class*="field"]').querySelector('label');
              if (nearLbl) label = nearLbl.innerText.trim();
            }
            if (!label) label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || '';

            const rect = el.getBoundingClientRect();
            const isVisible = type === 'file' || (rect.width > 0 && rect.height > 0);
            if (!isVisible) continue;

            fields.push({
              tag: el.tagName.toLowerCase(),
              type,
              id: el.id || '',
              name: el.name || '',
              role: el.getAttribute('role') || '',
              label: label.replace(/\\s+/g, ' ').trim(),
              required: Boolean(el.required || el.getAttribute('aria-required') === 'true' || label.includes('*')),
              value: el.value || ''
            });
          }
          return {
            url: location.href,
            page_title: document.title || '',
            job_heading: titleEl ? titleEl.innerText.trim() : '',
            job_location: locEl ? locEl.innerText.trim() : '',
            blockers: {
              recaptcha: hasRecaptcha,
              hcaptcha: hasHcaptcha,
              email_pin: hasEmailPin,
              already_applied: hasAlreadyApplied
            },
            fields
          };
        }""")

        classified_fields: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()
        for f in page_meta["fields"]:
            # Deduplicate React-Select hidden/proxy inputs sharing identical label + type
            dedup_k = (f["label"].lower().strip(), f["type"])
            if f["label"] and not f["id"] and not f["name"] and dedup_k in seen_keys:
                continue
            if f["label"]:
                seen_keys.add(dedup_k)
            cls = _classify_greenhouse_field(f["label"], f["id"], f["name"], f["type"])
            f["canonical"] = cls["canonical"]
            f["sensitive"] = cls["sensitive"]
            classified_fields.append(f)

        active_blockers = [k for k, v in page_meta["blockers"].items() if v]
        return {
            "url": page_meta["url"],
            "page_title": page_meta["page_title"],
            "job_heading": page_meta["job_heading"],
            "job_location": page_meta["job_location"],
            "blockers": active_blockers,
            "fields": classified_fields,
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
        fill_only: bool = True,
    ) -> dict[str, Any]:
        """Analyze, fill supported fields, upload documents, save review screenshot & manifest.

        Never clicks Submit when `fill_only=True`.
        """
        out_dir.mkdir(parents=True, exist_ok=True)
        inspection = self.inspect_form(page)

        first_name, last_name = _split_name(profile.name)
        edu0 = profile.education[0] if profile.education else None
        val_map = {
            "first_name": first_name,
            "preferred_first_name": first_name,
            "last_name": last_name,
            "email": profile.email.strip(),
            "phone": profile.phone.strip(),
            "location": profile.location.strip(),
            "linkedin_url": profile.linkedin_url.strip(),
            "github_url": profile.github_url.strip(),
            "portfolio_url": profile.portfolio_url.strip(),
            "university": edu0.institution if edu0 else profile.university,
            "degree": edu0.degree if edu0 else "",
            "branch": edu0.branch if edu0 else profile.branch,
            "graduation_year": re.search(r"(20\d{2})", profile.graduation_year or "").group(1) if re.search(r"(20\d{2})", profile.graduation_year or "") else "",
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

            # File uploads
            if f["type"] == "file":
                if canonical == "resume_file" and resume_pdf_path and Path(resume_pdf_path).exists() and sel:
                    try:
                        page.locator(sel).first.set_input_files(str(Path(resume_pdf_path).resolve()))
                        uploaded.append({"field": canonical, "file": str(Path(resume_pdf_path).resolve())})
                    except Exception as exc:
                        errors.append(f"Resume upload failed: {exc}")
                elif canonical == "cover_letter_file" and cover_letter_path and Path(cover_letter_path).exists() and sel:
                    try:
                        page.locator(sel).first.set_input_files(str(Path(cover_letter_path).resolve()))
                        uploaded.append({"field": canonical, "file": str(Path(cover_letter_path).resolve())})
                    except Exception as exc:
                        errors.append(f"Cover letter upload failed: {exc}")
                elif f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": sensitive or "missing_required_file"})
                continue

            # Sensitive fields -> NEVER fabricate!
            if sensitive:
                if f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": sensitive})
                else:
                    skipped_optional.append(f"{f['label']} ({sensitive})")
                continue

            if not canonical:
                if f.get("required"):
                    paused_fields.append({"label": f["label"], "reason": "unfamiliar_mandatory_question"})
                else:
                    skipped_optional.append(f["label"] or fname or fid)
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

            # Skip custom comboboxes that reject free-text fill gracefully;
            # for React-Select / autocomplete fields, click an ACTUAL visible dropdown option!
            try:
                loc = page.locator(sel).first
                if f["tag"] == "select":
                    loc.select_option(label=val)
                    filled.append({"field": canonical, "label": f["label"] or canonical, "value_preview": val[:80]})
                elif f.get("role") == "combobox" or canonical == "location":
                    selected = select_autocomplete_option(page, loc, val)
                    if selected:
                        filled.append({"field": canonical, "label": f["label"] or canonical, "value_preview": selected[:80]})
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
                else:
                    skipped_optional.append(f"{f['label'] or canonical} (fill_failed)")

        page.wait_for_timeout(800)

        # Verify heading/company loosely matches intended vacancy
        heading_l = inspection["job_heading"].lower()
        title_l = job_title_expected.lower()
        page_text_l = (page.inner_text("body") or "").lower()
        job_match_ok = (
            (any(w in heading_l for w in title_l.split()[:2]) if heading_l else False)
            or (company_expected.lower() in inspection["page_title"].lower())
            or (company_expected.lower() in page_text_l[:2000])
        )

        # Capture full-page screenshot + JSON review manifest
        prefix = f"greenhouse_{safe_filename(company_expected, 20)}_{safe_filename(app_tag, 20)}"
        screenshot_path = out_dir / f"{prefix}_review.png"
        manifest_path = out_dir / f"{prefix}_review.json"
        page.screenshot(path=str(screenshot_path), full_page=True)

        result = {
            "timestamp": utc_now_iso(),
            "platform": self.platform,
            "fill_only": fill_only,
            "submitted": False,  # NEVER true in fill_only mode!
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
