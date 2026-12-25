from __future__ import annotations

import re
from typing import Any

_SENSITIVE_QUESTION_PATTERNS = {
    "demographic_question": re.compile(
        r"(gender|race|ethnicity|veteran|disability|hispanic|latino|sexual orientation|pronouns|eeo)",
        re.IGNORECASE,
    ),
    "legal_declaration": re.compile(
        r"(felony|criminal|background check|i certify|under penalty|non-compete|arbitration|consent to)",
        re.IGNORECASE,
    ),
    "salary_commitment": re.compile(
        r"(expected salary|salary expectation|desired compensation|minimum salary|ctc expectation)",
        re.IGNORECASE,
    ),
}

_FIELD_MAP_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("first_name", re.compile(r"(first[\s_\-]*name|fname|given[\s_\-]*name)", re.IGNORECASE)),
    ("last_name", re.compile(r"(last[\s_\-]*name|lname|surname|family[\s_\-]*name)", re.IGNORECASE)),
    ("name", re.compile(r"(full[\s_\-]*name|^name$|applicant[\s_\-]*name|candidate[\s_\-]*name)", re.IGNORECASE)),
    ("email", re.compile(r"(email|e-mail)", re.IGNORECASE)),
    ("phone", re.compile(r"(phone|mobile|telephone|contact[\s_\-]*number)", re.IGNORECASE)),
    ("location", re.compile(r"(city|location|current[\s_\-]*address)", re.IGNORECASE)),
    ("linkedin_url", re.compile(r"(linkedin)", re.IGNORECASE)),
    ("github_url", re.compile(r"(github)", re.IGNORECASE)),
    ("portfolio_url", re.compile(r"(portfolio|website|personal[\s_\-]*site)", re.IGNORECASE)),
    ("cover_letter", re.compile(r"(cover[\s_\-]*letter|why do you want|additional information)", re.IGNORECASE)),
]


def classify_field_label(label: str, name_attr: str = "", field_id: str = "", input_type: str = "text") -> dict[str, Any]:
    hint = f"{label} {name_attr} {field_id}".strip()
    if input_type == "file":
        if re.search(r"cover", hint, re.IGNORECASE):
            return {"canonical": "cover_letter_file", "sensitive": None}
        return {"canonical": "resume_file", "sensitive": None}

    for sens_key, pat in _SENSITIVE_QUESTION_PATTERNS.items():
        if pat.search(hint):
            return {"canonical": None, "sensitive": sens_key}

    for canonical, pat in _FIELD_MAP_RULES:
        if pat.search(hint):
            return {"canonical": canonical, "sensitive": None}

    return {"canonical": None, "sensitive": None}


def analyze_page_form(page: Any) -> list[dict[str, Any]]:
    """Inspect visible form inputs/textareas/selects via Playwright page.evaluate."""
    script = """() => {
      const results = [];
      const els = document.querySelectorAll('input, textarea, select');
      for (const el of els) {
        if (el.type === 'hidden' || el.disabled) continue;
        const rect = el.getBoundingClientRect();
        if (el.type !== 'file' && (rect.width === 0 && rect.height === 0)) continue;
        let label = '';
        if (el.id) {
          const lbl = document.querySelector(`label[for="${el.id}"]`);
          if (lbl) label = lbl.innerText.trim();
        }
        if (!label && el.closest('label')) {
          label = el.closest('label').innerText.trim();
        }
        if (!label) label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || '';
        results.push({
          tag: el.tagName.toLowerCase(),
          type: (el.type || 'text').toLowerCase(),
          id: el.id || '',
          name: el.name || '',
          label: label.replace(/\\s+/g, ' ').trim(),
          required: el.required || el.getAttribute('aria-required') === 'true' || label.includes('*'),
          value: el.value || ''
        });
      }
      return results;
    }"""
    raw_fields = page.evaluate(script)
    analyzed: list[dict[str, Any]] = []
    for f in raw_fields:
        if f["type"] in {"submit", "button", "reset", "image"}:
            continue
        cls = classify_field_label(f["label"], f["name"], f["id"], f["type"])
        f["canonical"] = cls["canonical"]
        f["sensitive"] = cls["sensitive"]
        analyzed.append(f)
    return analyzed
