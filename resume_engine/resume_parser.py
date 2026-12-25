from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pymupdf as fitz  # PyMuPDF (avoid deprecated fitz import warning)
from docx import Document


KNOWN_SKILLS = [
    "Python", "Java", "C++", "C", "JavaScript", "TypeScript", "Go", "Rust", "SQL", "R",
    "Bash", "HTML", "CSS", "Scala", "Kotlin",
    "PyTorch", "TensorFlow", "Keras", "Scikit-learn", "XGBoost", "LightGBM",
    "Hugging Face", "Transformers", "LangChain", "LangGraph", "LlamaIndex",
    "OpenAI", "FastAPI", "Flask", "Django", "React", "Next.js", "Node.js", "Express",
    "Pandas", "NumPy", "SciPy", "Polars", "Spark", "Airflow", "dbt", "Kafka",
    "PostgreSQL", "MySQL", "MongoDB", "Redis", "SQLite", "DuckDB", "Snowflake", "BigQuery",
    "Docker", "Kubernetes", "AWS", "GCP", "Azure", "Git", "GitHub", "Linux",
    "Playwright", "Selenium", "Streamlit", "OpenPyXL", "REST API", "GraphQL", "gRPC",
    "Machine Learning", "Deep Learning", "NLP", "Computer Vision", "LLM", "RAG", "MLOps",
    "Data Engineering", "Data Analysis", "Statistics", "Product Management", "A/B Testing",
    "Figma", "Jira", "Tableau", "Power BI", "CI/CD", "Terraform",
]

SECTION_HEADERS = {
    "summary": {"summary", "objective", "profile", "about", "about me"},
    "education": {"education", "academics", "academic background"},
    "experience": {"experience", "work experience", "employment", "internships", "internship experience"},
    "projects": {"projects", "personal projects", "academic projects", "key projects"},
    "skills": {"skills", "technical skills", "technologies", "core competencies"},
    "certifications": {"certifications", "certificates", "licenses"},
    "achievements": {"achievements", "awards", "honors", "accomplishments", "certifications achievements"},
}


def extract_text_from_pdf(path: Path) -> str:
    doc = fitz.open(str(path))
    try:
        pages = [page.get_text("text") for page in doc]
    finally:
        doc.close()
    return "\n".join(pages).strip()


def extract_text_from_docx(path: Path) -> str:
    doc = Document(str(path))
    lines = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines).strip()


def extract_resume_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_text_from_pdf(path)
    if ext == ".docx":
        return extract_text_from_docx(path)
    if ext in {".txt", ".md"}:
        return path.read_text(encoding="utf-8")
    raise ValueError(f"Unsupported resume format: {ext}. Supported: .pdf, .docx, .txt, .md")


_CASE_SENSITIVE_SHORT_SKILLS = {"Go", "C", "R"}


def extract_skills_from_text(text: str) -> list[str]:
    found: list[str] = []
    lower = text.lower()
    for skill in KNOWN_SKILLS:
        if skill in _CASE_SENSITIVE_SHORT_SKILLS:
            # Avoid matching common English words like "go" or single letters in prose
            pat = r"(?<![A-Za-z0-9/])" + re.escape(skill) + r"(?![A-Za-z0-9/])"
            if re.search(pat, text):
                found.append(skill)
            continue
        pat = r"(?<![A-Za-z0-9])" + re.escape(skill.lower()) + r"(?![A-Za-z0-9])"
        if re.search(pat, lower):
            found.append(skill)
    return found


def split_sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {"header": []}
    current = "header"
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        norm = re.sub(r"[^a-z\s]", "", line.lower()).strip()
        matched_section = None
        if len(norm.split()) <= 4:
            for sec_name, aliases in SECTION_HEADERS.items():
                if norm in aliases:
                    matched_section = sec_name
                    break
        if matched_section:
            current = matched_section
            sections.setdefault(current, [])
            continue
        sections.setdefault(current, []).append(line)
    return sections


def parse_resume(path: Path) -> dict[str, Any]:
    """Deterministically parse a PDF/DOCX/TXT resume into structured verified fields."""
    text = extract_resume_text(path)
    email_match = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text)
    phone_match = re.search(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3,5}\)?[\s\-]?)?\d{3,5}[\s\-]?\d{4}", text)
    linkedin_match = re.search(
        r"(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", text, re.IGNORECASE
    )
    github_match = re.search(
        r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9\-_]+/?", text, re.IGNORECASE
    )
    cgpa_match = re.search(r"(?:CGPA|GPA)\s*[:\-]?\s*([0-9]+(?:\.[0-9]+)?(?:\s*/\s*(?:10|4(?:\.0)?))?)", text, re.IGNORECASE)
    # Prefer end year of an education range (e.g. "2023 - 2027 (Expected)" -> 2027)
    range_match = re.search(r"\b(20\d{2})\s*[–\-]\s*(20\d{2})\b", text)
    grad_year = range_match.group(2) if range_match else ""
    if not grad_year:
        grad_match = re.search(r"\b(202[0-9]|2030)\b", text)
        grad_year = grad_match.group(1) if grad_match else ""

    linkedin_url = linkedin_match.group(0) if linkedin_match else ""
    if linkedin_url and not linkedin_url.startswith("http"):
        linkedin_url = "https://" + linkedin_url
    github_url = github_match.group(0) if github_match else ""
    if github_url and not github_url.startswith("http"):
        github_url = "https://" + github_url

    sections = split_sections(text)
    header_lines = sections.get("header", [])
    name = ""
    if header_lines:
        candidate = header_lines[0]
        if "@" not in candidate and "http" not in candidate.lower() and len(candidate.split()) <= 5:
            name = candidate

    skills = extract_skills_from_text(text)

    return {
        "raw_text": text,
        "name": name,
        "email": email_match.group(0) if email_match else "",
        "phone": phone_match.group(0).strip() if phone_match else "",
        "linkedin_url": linkedin_url,
        "github_url": github_url,
        "cgpa": cgpa_match.group(1).strip() if cgpa_match else "",
        "graduation_year": grad_year,
        "summary": " ".join(sections.get("summary", []))[:1000],
        "technical_skills": skills,
        "sections": sections,
        "master_resume_path": str(path.resolve()),
    }
