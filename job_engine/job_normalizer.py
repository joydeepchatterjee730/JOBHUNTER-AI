from __future__ import annotations

import re
from typing import Any

from core.utils import normalize_text, sha256_text, strip_html, utc_now_iso
from database.models import NormalizedJob
from resume_engine.resume_parser import extract_skills_from_text


def infer_category(title: str, job_roles_cfg: dict[str, Any] | None = None) -> str:
    lower = (title or "").lower()
    categories = (job_roles_cfg or {}).get("categories", {})
    for cat_key, cat_data in categories.items():
        candidates = list(cat_data.get("titles", [])) + list(cat_data.get("synonyms", []))
        for cand in candidates:
            if cand.lower() in lower:
                return cat_key
    if any(k in lower for k in ("llm", "gen ai", "genai", "nlp", "computer vision", "ai engineer", "applied ai")):
        return "artificial_intelligence"
    if any(k in lower for k in ("machine learning", "ml engineer", "mlops", "deep learning", "data scientist")):
        return "machine_learning"
    if any(k in lower for k in ("data engineer", "analytics engineer", "data analyst", "etl")):
        return "data_engineering"
    if any(k in lower for k in ("product manager", "product analyst", "product ops", "apm")):
        return "product_management"
    if any(k in lower for k in ("software", "sde", "swe", "backend", "frontend", "full stack", "fullstack", "python developer")):
        return "software_engineering"
    return "other"


def infer_work_mode(location: str, description: str = "") -> str:
    text = f"{location} {description[:500]}".lower()
    if any(k in text for k in ("remote", "work from home", "wfh", "distributed")):
        if "hybrid" in text:
            return "Hybrid / Remote"
        return "Remote"
    if "hybrid" in text:
        return "Hybrid"
    if any(k in text for k in ("on-site", "onsite", "in-office", "in office")):
        return "Onsite"
    return "Unknown"


def infer_employment_type(title: str, raw_type: str = "", description: str = "") -> str:
    combined = f"{title} {raw_type} {description[:300]}".lower()
    # Use word boundaries so words like "internal" or "international" are never misclassified as Internship
    if re.search(r"\b(intern|interns|internship|internships|co-op|coop)\b", combined):
        return "Internship"
    if re.search(r"\b(contract|contractor|freelance|temporary)\b", combined):
        return "Contract"
    if re.search(r"\b(part[\s\-]time)\b", combined):
        return "Part-time"
    if re.search(r"\b(full[\s\-]time|fulltime|permanent)\b", combined):
        return "Full-time"
    return raw_type.strip() if raw_type.strip() else "Full-time"


def parse_experience_range(text: str) -> tuple[str, float | None, float | None]:
    if not text:
        return "", None, None
    # Range like "0-2 years" or "1 to 3 yrs"
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|–|to)\s*(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)", text, re.IGNORECASE)
    if m:
        low, high = float(m.group(1)), float(m.group(2))
        return m.group(0), low, high
    # Minimum like "3+ years" or "minimum 2 years"
    m2 = re.search(r"(?:at least|minimum|min\.?\s*)?(\d+(?:\.\d+)?)\s*\+\s*(?:years?|yrs?)", text, re.IGNORECASE)
    if m2:
        low = float(m2.group(1))
        return m2.group(0), low, None
    # Explicit fresher / new grad
    if re.search(r"\b(fresher|new grad|entry[\s\-]level|0\s*years?|graduate)\b", text, re.IGNORECASE):
        return "0-1 years (Entry Level / New Grad)", 0.0, 1.0
    return "", None, None


def compute_dedup_key(company: str, title: str, location: str) -> str:
    c = re.sub(r"\b(inc|llc|ltd|corp|pvt|private|limited|technologies|tech)\b\.?", "", normalize_text(company))
    c = re.sub(r"[^a-z0-9]+", " ", c).strip()
    t = re.sub(r"[^a-z0-9]+", " ", normalize_text(title)).strip()
    l = re.sub(r"[^a-z0-9]+", " ", normalize_text(location.split(",")[0])).strip()
    return sha256_text(f"{c}|{t}|{l}")[:24]


def build_normalized_job(
    *,
    source_name: str,
    source_job_id: str,
    ats_platform: str,
    company: str,
    title: str,
    description_html: str = "",
    description_plain: str = "",
    location: str = "",
    raw_employment_type: str = "",
    salary: str = "",
    posting_date: str | None = None,
    original_url: str = "",
    application_url: str = "",
    work_mode_override: str | None = None,
    job_roles_cfg: dict[str, Any] | None = None,
) -> NormalizedJob:
    desc = description_plain.strip() or strip_html(description_html)
    exp_str, min_y, max_y = parse_experience_range(f"{title}\n{desc}")
    now = utc_now_iso()
    job_id = f"{source_name}_{sha256_text(f'{source_name}:{source_job_id}')[:16]}"
    posting_source = "source_api" if posting_date else "discovery_fallback"
    return NormalizedJob(
        job_id=job_id,
        source_job_id=str(source_job_id),
        source_name=source_name,
        ats_platform=ats_platform,
        company=company.strip() or "Unknown Company",
        title=title.strip() or "Untitled Role",
        category=infer_category(title, job_roles_cfg),
        description=desc,
        description_html=description_html,
        location=location.strip(),
        work_mode=work_mode_override or infer_work_mode(location, desc),
        employment_type=infer_employment_type(title, raw_employment_type, desc),
        experience_requirement=exp_str,
        min_years_exp=min_y,
        max_years_exp=max_y,
        salary=salary.strip(),
        posting_date=posting_date,
        posting_date_source=posting_source,
        discovery_date=now,
        original_url=original_url.strip(),
        application_url=(application_url or original_url).strip(),
        skills=extract_skills_from_text(f"{title}\n{desc}"),
        dedup_key=compute_dedup_key(company, title, location),
        content_hash=sha256_text(normalize_text(desc) or normalize_text(title)),
    )
