from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from core.utils import utc_now_iso


MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class Database:
    """Authoritative SQLite persistence layer with migrations, transactions, and recovery."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.transaction() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations "
                "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            applied = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
            }
            for sql_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
                version = int(sql_file.stem.split("_", 1)[0])
                if version in applied:
                    continue
                script = sql_file.read_text(encoding="utf-8")
                conn.executescript(script)
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, utc_now_iso()),
                )

    def backup(self, backup_dir: Path | None = None) -> Path:
        target_dir = Path(backup_dir) if backup_dir else self.db_path.parent / "backups"
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = utc_now_iso().replace(":", "-")
        dest = target_dir / f"jobs_backup_{stamp}.db"
        with self.transaction() as conn:
            backup_conn = sqlite3.connect(str(dest))
            try:
                conn.backup(backup_conn)
            finally:
                backup_conn.close()
        return dest

    # --- Settings ---
    def set_setting(self, key: str, value: Any) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO user_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                """,
                (key, json.dumps(value), utc_now_iso()),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.transaction() as conn:
            row = conn.execute("SELECT value_json FROM user_settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else default

    # --- Candidate profile ---
    def save_profile_snapshot(self, profile_dict: dict[str, Any], facts_hash: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO candidate_profiles (profile_json, verified_facts_hash, updated_at) VALUES (?, ?, ?)",
                (json.dumps(profile_dict, ensure_ascii=False), facts_hash, utc_now_iso()),
            )

    def get_latest_profile_snapshot(self) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT profile_json FROM candidate_profiles ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return json.loads(row["profile_json"]) if row else None

    # --- Sources & sync state ---
    def register_source(
        self,
        source_name: str,
        source_type: str,
        classification: str,
        apply_classification: str,
        enabled: bool,
        config: dict[str, Any],
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO job_sources (source_name, source_type, classification, apply_classification, enabled, config_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_name) DO UPDATE SET
                    source_type=excluded.source_type,
                    classification=excluded.classification,
                    apply_classification=excluded.apply_classification,
                    enabled=excluded.enabled,
                    config_json=excluded.config_json,
                    updated_at=excluded.updated_at
                """,
                (source_name, source_type, classification, apply_classification, int(enabled), json.dumps(config), now),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO source_sync_states (source_name, last_status)
                VALUES (?, 'NEVER_RUN')
                """,
                (source_name,),
            )

    def get_source_sync_state(self, source_name: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM source_sync_states WHERE source_name = ?", (source_name,)
            ).fetchone()
        return dict(row) if row else None

    def get_all_source_sync_states(self) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT s.source_name, s.source_type, s.classification, s.apply_classification, s.enabled,
                       st.last_attempt_at, st.last_success_at, st.last_status, st.jobs_found, st.error_message
                FROM job_sources s
                LEFT JOIN source_sync_states st ON s.source_name = st.source_name
                ORDER BY s.source_name
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def update_source_sync_state(
        self,
        source_name: str,
        success: bool,
        jobs_found: int = 0,
        error_message: str | None = None,
    ) -> None:
        """Only advances last_success_at when success=True."""
        now = utc_now_iso()
        status = "SUCCESS" if success else "FAILED"
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO job_sources (source_name, source_type, classification, apply_classification, enabled, config_json, updated_at)
                VALUES (?, 'adapter', 'DISCOVERY_ONLY', 'MANUAL_AUTHORIZATION_REQUIRED', 1, '{}', ?)
                """,
                (source_name, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO source_sync_states (source_name, last_status) VALUES (?, 'NEVER_RUN')",
                (source_name,),
            )
            if success:
                conn.execute(
                    """
                    UPDATE source_sync_states
                    SET last_attempt_at = ?, last_success_at = ?, last_status = ?, jobs_found = ?, error_message = NULL
                    WHERE source_name = ?
                    """,
                    (now, now, status, jobs_found, source_name),
                )
            else:
                conn.execute(
                    """
                    UPDATE source_sync_states
                    SET last_attempt_at = ?, last_status = ?, error_message = ?
                    WHERE source_name = ?
                    """,
                    (now, status, error_message, source_name),
                )

    # --- Discovered jobs & JD versioning ---
    def upsert_job(self, job: dict[str, Any]) -> tuple[str, bool, bool]:
        """Returns (job_id, is_new, jd_changed)."""
        now = utc_now_iso()
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM discovered_jobs WHERE source_name = ? AND source_job_id = ?",
                (job["source_name"], job["source_job_id"]),
            ).fetchone()

            if existing is None:
                # Check cross-source dedup key
                dup = conn.execute(
                    "SELECT job_id FROM discovered_jobs WHERE dedup_key = ? ORDER BY discovery_date ASC LIMIT 1",
                    (job["dedup_key"],),
                ).fetchone()
                canonical_id = dup["job_id"] if dup else job["job_id"]
                conn.execute(
                    """
                    INSERT INTO discovered_jobs (
                        job_id, source_name, source_job_id, ats_platform, company, title, category,
                        description, description_html, location, work_mode, employment_type,
                        experience_requirement, min_years_exp, max_years_exp, salary,
                        posting_date, posting_date_source, discovery_date, last_seen_at,
                        application_deadline, original_url, application_url, skills_json,
                        eligibility_notes, dedup_key, canonical_job_id, content_hash, jd_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        job["job_id"],
                        job["source_name"],
                        job["source_job_id"],
                        job["ats_platform"],
                        job["company"],
                        job["title"],
                        job.get("category", "other"),
                        job.get("description", ""),
                        job.get("description_html", ""),
                        job.get("location", ""),
                        job.get("work_mode", "Unknown"),
                        job.get("employment_type", "Unknown"),
                        job.get("experience_requirement", ""),
                        job.get("min_years_exp"),
                        job.get("max_years_exp"),
                        job.get("salary", ""),
                        job.get("posting_date"),
                        job.get("posting_date_source", "unknown"),
                        job.get("discovery_date") or now,
                        now,
                        job.get("application_deadline"),
                        job.get("original_url", ""),
                        job.get("application_url", ""),
                        json.dumps(job.get("skills", [])),
                        job.get("eligibility_notes", ""),
                        job["dedup_key"],
                        canonical_id,
                        job["content_hash"],
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO job_description_versions (job_id, version, content_hash, description, recorded_at)
                    VALUES (?, 1, ?, ?, ?)
                    """,
                    (job["job_id"], job["content_hash"], job.get("description", ""), now),
                )
                return job["job_id"], True, False

            job_id = existing["job_id"]
            jd_changed = existing["content_hash"] != job["content_hash"] and bool(job.get("description"))
            if jd_changed:
                new_ver = int(existing["jd_version"]) + 1
                conn.execute(
                    """
                    UPDATE discovered_jobs
                    SET description = ?, description_html = ?, salary = ?, location = ?,
                        work_mode = ?, employment_type = ?, experience_requirement = ?,
                        skills_json = ?, content_hash = ?, jd_version = ?, last_seen_at = ?,
                        application_url = ?, original_url = ?
                    WHERE job_id = ?
                    """,
                    (
                        job.get("description", ""),
                        job.get("description_html", ""),
                        job.get("salary", "") or existing["salary"],
                        job.get("location", "") or existing["location"],
                        job.get("work_mode", existing["work_mode"]),
                        job.get("employment_type", existing["employment_type"]),
                        job.get("experience_requirement", existing["experience_requirement"]),
                        json.dumps(job.get("skills", [])),
                        job["content_hash"],
                        new_ver,
                        now,
                        job.get("application_url", "") or existing["application_url"],
                        job.get("original_url", "") or existing["original_url"],
                        job_id,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO job_description_versions (job_id, version, content_hash, description, recorded_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (job_id, new_ver, job["content_hash"], job.get("description", ""), now),
                )
            else:
                conn.execute(
                    "UPDATE discovered_jobs SET last_seen_at = ? WHERE job_id = ?",
                    (now, job_id),
                )
            return job_id, False, jd_changed

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM discovered_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def list_jobs(self, limit: int = 500, only_canonical: bool = False) -> list[dict[str, Any]]:
        query = """
            SELECT j.*, s.overall_score, s.classification, s.eligible, s.matched_skills_json,
                   s.missing_mandatory_json, s.explanation,
                   a.application_id, a.status AS app_status, a.humanization_status, a.submission_verified
            FROM discovered_jobs j
            LEFT JOIN job_scores s ON j.job_id = s.job_id
            LEFT JOIN applications a ON j.job_id = a.job_id
        """
        if only_canonical:
            query += " WHERE j.canonical_job_id = j.job_id OR j.canonical_job_id IS NULL "
        query += " ORDER BY COALESCE(s.overall_score, -1) DESC, j.discovery_date DESC LIMIT ?"
        with self.transaction() as conn:
            rows = conn.execute(query, (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_unscored_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT j.* FROM discovered_jobs j
                LEFT JOIN job_scores s ON j.job_id = s.job_id
                WHERE s.job_id IS NULL AND (j.canonical_job_id = j.job_id OR j.canonical_job_id IS NULL)
                ORDER BY j.discovery_date DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Job requirements & scores ---
    def save_job_requirements(self, job_id: str, req: dict[str, Any]) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO job_requirements (
                    job_id, mandatory_skills_json, preferred_skills_json, education_req,
                    experience_req, work_auth_req, extracted_by, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    mandatory_skills_json=excluded.mandatory_skills_json,
                    preferred_skills_json=excluded.preferred_skills_json,
                    education_req=excluded.education_req,
                    experience_req=excluded.experience_req,
                    work_auth_req=excluded.work_auth_req,
                    extracted_by=excluded.extracted_by,
                    updated_at=excluded.updated_at
                """,
                (
                    job_id,
                    json.dumps(req.get("mandatory_skills", [])),
                    json.dumps(req.get("preferred_skills", [])),
                    req.get("education_req", ""),
                    req.get("experience_req", ""),
                    req.get("work_auth_req", ""),
                    req.get("extracted_by", "deterministic"),
                    utc_now_iso(),
                ),
            )

    def save_job_score(self, job_id: str, score: dict[str, Any]) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO job_scores (
                    job_id, overall_score, classification, eligible, eligibility_reasons_json,
                    component_scores_json, matched_skills_json, missing_mandatory_json,
                    missing_preferred_json, explanation, recommendation, scored_by, scored_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    overall_score=excluded.overall_score,
                    classification=excluded.classification,
                    eligible=excluded.eligible,
                    eligibility_reasons_json=excluded.eligibility_reasons_json,
                    component_scores_json=excluded.component_scores_json,
                    matched_skills_json=excluded.matched_skills_json,
                    missing_mandatory_json=excluded.missing_mandatory_json,
                    missing_preferred_json=excluded.missing_preferred_json,
                    explanation=excluded.explanation,
                    recommendation=excluded.recommendation,
                    scored_by=excluded.scored_by,
                    scored_at=excluded.scored_at
                """,
                (
                    job_id,
                    float(score["overall_score"]),
                    score["classification"],
                    int(bool(score["eligible"])),
                    json.dumps(score.get("eligibility_reasons", [])),
                    json.dumps(score.get("component_scores", {})),
                    json.dumps(score.get("matched_skills", [])),
                    json.dumps(score.get("missing_mandatory_skills", [])),
                    json.dumps(score.get("missing_preferred_skills", [])),
                    score.get("explanation", ""),
                    score.get("recommendation", ""),
                    score.get("scored_by", "deterministic"),
                    utc_now_iso(),
                ),
            )

    # --- Resume versions ---
    def save_resume_version(self, record: dict[str, Any]) -> str:
        resume_id = record.get("resume_id") or f"res_{uuid.uuid4().hex[:12]}"
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO resume_versions (
                    resume_id, job_id, company, role, docx_path, pdf_path, ats_score,
                    matched_keywords_json, missing_keywords_json, validation_passed,
                    validation_issues_json, source_provider, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    resume_id,
                    record["job_id"],
                    record["company"],
                    record["role"],
                    record.get("docx_path"),
                    record.get("pdf_path"),
                    float(record.get("ats_score", 0.0)),
                    json.dumps(record.get("matched_keywords", [])),
                    json.dumps(record.get("missing_keywords", [])),
                    int(bool(record.get("validation_passed", False))),
                    json.dumps(record.get("validation_issues", [])),
                    record.get("source_provider", "deterministic_fallback"),
                    utc_now_iso(),
                ),
            )
        return resume_id

    def list_resume_versions(self) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM resume_versions ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Humanization records ---
    def save_humanization_record(self, rec: dict[str, Any]) -> str:
        rec_id = rec.get("record_id") or f"hum_{uuid.uuid4().hex[:12]}"
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO humanization_records (
                    record_id, job_id, application_id, content_type, original_text, humanized_text,
                    integration_mode, integration_version, status, error_details,
                    validation_passed, validation_issues_json, created_at, humanized_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO UPDATE SET
                    humanized_text=excluded.humanized_text,
                    integration_mode=excluded.integration_mode,
                    status=excluded.status,
                    error_details=excluded.error_details,
                    validation_passed=excluded.validation_passed,
                    validation_issues_json=excluded.validation_issues_json,
                    humanized_at=excluded.humanized_at
                """,
                (
                    rec_id,
                    rec["job_id"],
                    rec.get("application_id"),
                    rec["content_type"],
                    rec["original_text"],
                    rec.get("humanized_text"),
                    rec["integration_mode"],
                    rec.get("integration_version", "v1"),
                    rec["status"],
                    rec.get("error_details"),
                    None if rec.get("validation_passed") is None else int(bool(rec["validation_passed"])),
                    json.dumps(rec.get("validation_issues", [])),
                    rec.get("created_at") or utc_now_iso(),
                    rec.get("humanized_at"),
                ),
            )
        return rec_id

    def list_humanization_records(self, status: str | None = None) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM humanization_records WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM humanization_records ORDER BY created_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    # --- Applications & events ---
    def get_or_create_application(
        self,
        job_id: str,
        authorization_mode: str = "MODE_1_PREPARE_ONLY",
        initial_status: str = "DISCOVERED",
    ) -> dict[str, Any]:
        with self.transaction() as conn:
            existing = conn.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()
            if existing:
                return dict(existing)
            app_id = f"app_{uuid.uuid4().hex[:12]}"
            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO applications (
                    application_id, job_id, status, authorization_mode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (app_id, job_id, initial_status, authorization_mode, now, now),
            )
            conn.execute(
                """
                INSERT INTO application_events (application_id, event_type, from_status, to_status, details, created_at)
                VALUES (?, 'CREATED', NULL, ?, 'Application record initialized', ?)
                """,
                (app_id, initial_status, now),
            )
            row = conn.execute("SELECT * FROM applications WHERE application_id = ?", (app_id,)).fetchone()
            return dict(row)

    def get_application(self, application_id: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM applications WHERE application_id = ?", (application_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_application_by_job(self, job_id: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def update_application_status(
        self,
        application_id: str,
        new_status: str,
        details: str = "",
        extra_fields: dict[str, Any] | None = None,
    ) -> None:
        """Guards against overwriting a verified APPLIED record back to a non-terminal state."""
        allowed_extra = {
            "resume_id",
            "cover_letter_path",
            "answers_json",
            "humanization_status",
            "content_validated",
            "authorization_mode",
            "submission_verified",
            "confirmation_reference",
            "confirmation_url",
            "application_date",
            "follow_up_date",
            "notes",
            "retry_count",
            "last_error",
        }
        now = utc_now_iso()
        with self.transaction() as conn:
            current = conn.execute(
                "SELECT status, submission_verified FROM applications WHERE application_id = ?",
                (application_id,),
            ).fetchone()
            if not current:
                raise ValueError(f"Application not found: {application_id}")
            old_status = current["status"]
            if old_status == "APPLIED" and current["submission_verified"] == 1 and new_status != "APPLIED":
                raise RuntimeError(
                    f"Refusing to revert verified APPLIED application {application_id} to {new_status}"
                )

            sets = ["status = ?", "updated_at = ?"]
            params: list[Any] = [new_status, now]
            if extra_fields:
                for k, v in extra_fields.items():
                    if k in allowed_extra:
                        sets.append(f"{k} = ?")
                        params.append(v)
            params.append(application_id)
            conn.execute(f"UPDATE applications SET {', '.join(sets)} WHERE application_id = ?", params)
            conn.execute(
                """
                INSERT INTO application_events (application_id, event_type, from_status, to_status, details, created_at)
                VALUES (?, 'STATUS_CHANGE', ?, ?, ?, ?)
                """,
                (application_id, old_status, new_status, details, now),
            )

    def add_submission_evidence(
        self,
        application_id: str,
        evidence_type: str,
        value: str,
        screenshot_path: str | None = None,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO submission_evidence (application_id, evidence_type, value, screenshot_path, captured_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (application_id, evidence_type, value, screenshot_path, utc_now_iso()),
            )

    def list_applications(self, status: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT a.*, j.company, j.title, j.category, j.source_name, j.ats_platform,
                   j.original_url, j.application_url, j.location, j.work_mode, j.employment_type,
                   j.salary, j.experience_requirement, j.posting_date, j.discovery_date,
                   j.listing_status, j.last_verified_at, j.application_channel,
                   j.is_worldwide_remote, j.remote_scope,
                   s.overall_score, s.eligible, s.matched_skills_json, s.missing_mandatory_json,
                   s.explanation AS score_explanation, s.eligibility_reasons_json,
                   r.pdf_path AS resume_pdf_path, r.docx_path AS resume_docx_path, r.ats_score
            FROM applications a
            JOIN discovered_jobs j ON a.job_id = j.job_id
            LEFT JOIN job_scores s ON a.job_id = s.job_id
            LEFT JOIN resume_versions r ON a.resume_id = r.resume_id
        """
        params: list[Any] = []
        if status:
            query += " WHERE a.status = ? "
            params.append(status)
        query += " ORDER BY a.updated_at DESC"
        with self.transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def update_listing_status(
        self,
        job_id: str,
        new_status: str,
        *,
        reason: str = "",
        http_status: int | None = None,
        application_channel: str | None = None,
        is_worldwide_remote: bool | None = None,
        remote_scope: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT listing_status FROM discovered_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if not row:
                return
            old_status = row["listing_status"]
            sets = ["listing_status = ?", "last_verified_at = ?"]
            params: list[Any] = [new_status, now]
            if application_channel is not None:
                sets.append("application_channel = ?")
                params.append(application_channel)
            if is_worldwide_remote is not None:
                sets.append("is_worldwide_remote = ?")
                params.append(int(is_worldwide_remote))
            if remote_scope is not None:
                sets.append("remote_scope = ?")
                params.append(remote_scope)
            params.append(job_id)
            conn.execute(f"UPDATE discovered_jobs SET {', '.join(sets)} WHERE job_id = ?", params)
            if old_status != new_status or reason:
                conn.execute(
                    """
                    INSERT INTO listing_status_history (job_id, from_status, to_status, reason, http_status, checked_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (job_id, old_status, new_status, reason, http_status, now),
                )

    def list_application_events(self, limit: int = 1000) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT e.*, a.job_id, j.company, j.title
                FROM application_events e
                JOIN applications a ON e.application_id = a.application_id
                JOIN discovered_jobs j ON a.job_id = j.job_id
                ORDER BY e.created_at DESC, e.id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def list_interviews(self) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM interviews ORDER BY interview_date DESC").fetchall()
        return [dict(r) for r in rows]

    # --- Execution history & pending tasks ---
    def start_run(self, command: str) -> str:
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO execution_history (run_id, command, started_at, status) VALUES (?, ?, ?, 'RUNNING')",
                (run_id, command, utc_now_iso()),
            )
        return run_id

    def finish_run(self, run_id: str, status: str, stats: dict[str, Any]) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE execution_history
                SET finished_at = ?, status = ?,
                    jobs_discovered = ?, jobs_new = ?, jobs_updated = ?, jobs_eligible = ?,
                    resumes_generated = ?, apps_prepared = ?, apps_submitted = ?,
                    apps_verified = ?, apps_failed = ?, summary_json = ?
                WHERE run_id = ?
                """,
                (
                    utc_now_iso(),
                    status,
                    int(stats.get("jobs_discovered", 0)),
                    int(stats.get("jobs_new", 0)),
                    int(stats.get("jobs_updated", 0)),
                    int(stats.get("jobs_eligible", 0)),
                    int(stats.get("resumes_generated", 0)),
                    int(stats.get("apps_prepared", 0)),
                    int(stats.get("apps_submitted", 0)),
                    int(stats.get("apps_verified", 0)),
                    int(stats.get("apps_failed", 0)),
                    json.dumps(stats),
                    run_id,
                ),
            )

    def recover_interrupted_tasks(self) -> int:
        """Reset tasks/applications left in SUBMITTING or RUNNING after a crash/restart."""
        now = utc_now_iso()
        recovered = 0
        with self.transaction() as conn:
            cur1 = conn.execute(
                "UPDATE execution_history SET status = 'INTERRUPTED', finished_at = ? WHERE status = 'RUNNING'",
                (now,),
            )
            cur2 = conn.execute(
                """
                UPDATE applications
                SET status = 'SUBMISSION_UNVERIFIED',
                    last_error = 'Process interrupted during SUBMITTING; manual/verification check required before retry.',
                    updated_at = ?
                WHERE status = 'SUBMITTING' AND submission_verified = 0
                """,
                (now,),
            )
            cur3 = conn.execute(
                """
                UPDATE pending_tasks SET status = 'PENDING', updated_at = ?
                WHERE status = 'IN_PROGRESS' AND attempts < max_attempts
                """,
                (now,),
            )
            recovered = (cur1.rowcount or 0) + (cur2.rowcount or 0) + (cur3.rowcount or 0)
        return recovered

    def enqueue_task(
        self,
        task_type: str,
        payload: dict[str, Any],
        job_id: str | None = None,
        application_id: str | None = None,
    ) -> str:
        task_id = f"task_{uuid.uuid4().hex[:10]}"
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO pending_tasks (task_id, task_type, job_id, application_id, payload_json, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (task_id, task_type, job_id, application_id, json.dumps(payload), now, now),
            )
        return task_id

    def get_analytics(self) -> dict[str, Any]:
        with self.transaction() as conn:
            total_jobs = conn.execute("SELECT COUNT(*) FROM discovered_jobs").fetchone()[0]
            canonical_jobs = conn.execute(
                "SELECT COUNT(*) FROM discovered_jobs WHERE canonical_job_id = job_id OR canonical_job_id IS NULL"
            ).fetchone()[0]
            score_eligible_total = conn.execute("SELECT COUNT(*) FROM job_scores WHERE eligible = 1").fetchone()[0]
            score_not_eligible_total = conn.execute("SELECT COUNT(*) FROM job_scores WHERE eligible = 0").fetchone()[0]
            apps_eligible = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status = 'ELIGIBLE'"
            ).fetchone()[0]
            apps_not_eligible = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status = 'NOT_ELIGIBLE'"
            ).fetchone()[0]
            apps_rejected = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status = 'REJECTED'"
            ).fetchone()[0]
            apps_closed = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status IN ('CLOSED', 'EXPIRED')"
            ).fetchone()[0]
            apps_email_sent = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status IN ('EMAIL_SENT', 'DELIVERY_CONFIRMED')"
            ).fetchone()[0]
            apps_prepared = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status IN ('PREPARED','READY_FOR_SUBMISSION','WAITING_FOR_CLEVER','HUMANIZED','CONTENT_VALIDATED')"
            ).fetchone()[0]
            tailored_packages_valid = conn.execute(
                "SELECT COUNT(*) FROM resume_versions WHERE validation_passed = 1"
            ).fetchone()[0]
            tailored_packages_total = conn.execute(
                "SELECT COUNT(*) FROM resume_versions"
            ).fetchone()[0]
            apps_verified = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status = 'APPLIED' AND submission_verified = 1"
            ).fetchone()[0]
            apps_failed = conn.execute("SELECT COUNT(*) FROM applications WHERE status = 'FAILED'").fetchone()[0]
            apps_pending_user = conn.execute(
                "SELECT COUNT(*) FROM applications WHERE status IN ('AWAITING_USER_INPUT', 'PAUSED_FOR_HUMAN_ACTION')"
            ).fetchone()[0]
            # Active actionable Clever queue ONLY (exclude NOT_ELIGIBLE, REJECTED, CLOSED, EXPIRED, APPLIED, EMAIL_SENT, DELIVERY_CONFIRMED)
            hum_active_row = conn.execute(
                """
                SELECT COUNT(*) AS items, COUNT(DISTINCT h.application_id) AS apps
                FROM humanization_records h
                LEFT JOIN applications a ON h.application_id = a.application_id
                WHERE h.content_type != 'application_exception_record'
                  AND h.status IN ('WAITING_FOR_CLEVER', 'CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE', 'GENERATED')
                  AND (a.status IS NULL OR a.status NOT IN ('NOT_ELIGIBLE','REJECTED','CLOSED','EXPIRED','APPLIED','EMAIL_SENT','DELIVERY_CONFIRMED'))
                """
            ).fetchone()
            apps_waiting_clever = int(hum_active_row["items"] or 0)
            humanization_pending_apps = int(hum_active_row["apps"] or 0)
            humanization_skipped = conn.execute(
                "SELECT COUNT(*) FROM humanization_records WHERE status IN ('SKIPPED_NOT_ELIGIBLE','SKIPPED_ALREADY_SUBMITTED')"
            ).fetchone()[0]
            interviews_count = conn.execute("SELECT COUNT(*) FROM interviews").fetchone()[0]
            by_source = conn.execute(
                "SELECT source_name, COUNT(*) AS cnt FROM discovered_jobs GROUP BY source_name ORDER BY cnt DESC"
            ).fetchall()
            by_category = conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM discovered_jobs GROUP BY category ORDER BY cnt DESC"
            ).fetchall()
            by_status = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM applications GROUP BY status ORDER BY cnt DESC"
            ).fetchall()
            last_run = conn.execute(
                "SELECT * FROM execution_history ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        return {
            "total_jobs_discovered": total_jobs,
            "unique_jobs": canonical_jobs,
            # Clearly defined populations:
            "eligible_jobs": apps_eligible,                  # applications.status = 'ELIGIBLE' (unprepared eligible)
            "score_eligible_total": score_eligible_total,    # job_scores.eligible = 1 across ALL app statuses
            "rejected_jobs": score_not_eligible_total,       # job_scores.eligible = 0
            "apps_not_eligible": apps_not_eligible,
            "apps_rejected": apps_rejected,
            "apps_closed": apps_closed,
            "apps_email_sent": apps_email_sent,
            "apps_prepared": apps_prepared,                  # actionable prepared queue (WAITING_FOR_CLEVER/PREPARED/etc.)
            "tailored_packages_total": tailored_packages_total,
            "tailored_packages_valid": tailored_packages_valid,
            "apps_verified": apps_verified,
            "apps_failed": apps_failed,
            "apps_pending_user": apps_pending_user,
            "humanization_pending": apps_waiting_clever,     # active Clever items (non-excluded/non-sent apps ONLY)
            "humanization_pending_apps": humanization_pending_apps,
            "humanization_skipped": humanization_skipped,
            "interviews": interviews_count,
            "conversion_rate_applied": round((apps_verified / score_eligible_total * 100.0), 1) if score_eligible_total else 0.0,
            "by_source": {r["source_name"]: r["cnt"] for r in by_source},
            "by_category": {r["category"]: r["cnt"] for r in by_category},
            "by_status": {r["status"]: r["cnt"] for r in by_status},
            "last_run": dict(last_run) if last_run else None,
        }
