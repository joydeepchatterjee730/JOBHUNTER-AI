CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candidate_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_json TEXT NOT NULL,
    verified_facts_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_sources (
    source_name TEXT PRIMARY KEY,
    source_type TEXT NOT NULL,
    classification TEXT NOT NULL,
    apply_classification TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    config_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_sync_states (
    source_name TEXT PRIMARY KEY,
    last_attempt_at TEXT,
    last_success_at TEXT,
    last_status TEXT NOT NULL DEFAULT 'NEVER_RUN',
    jobs_found INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    FOREIGN KEY (source_name) REFERENCES job_sources(source_name) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS discovered_jobs (
    job_id TEXT PRIMARY KEY,
    source_name TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    ats_platform TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    description TEXT NOT NULL DEFAULT '',
    description_html TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    work_mode TEXT NOT NULL DEFAULT 'Unknown',
    employment_type TEXT NOT NULL DEFAULT 'Unknown',
    experience_requirement TEXT NOT NULL DEFAULT '',
    min_years_exp REAL,
    max_years_exp REAL,
    salary TEXT NOT NULL DEFAULT '',
    posting_date TEXT,
    posting_date_source TEXT NOT NULL DEFAULT 'unknown',
    discovery_date TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    application_deadline TEXT,
    original_url TEXT NOT NULL DEFAULT '',
    application_url TEXT NOT NULL DEFAULT '',
    skills_json TEXT NOT NULL DEFAULT '[]',
    eligibility_notes TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL,
    canonical_job_id TEXT,
    content_hash TEXT NOT NULL,
    jd_version INTEGER NOT NULL DEFAULT 1,
    UNIQUE(source_name, source_job_id)
);

CREATE INDEX IF NOT EXISTS idx_jobs_dedup_key ON discovered_jobs(dedup_key);
CREATE INDEX IF NOT EXISTS idx_jobs_discovery_date ON discovered_jobs(discovery_date);
CREATE INDEX IF NOT EXISTS idx_jobs_source ON discovered_jobs(source_name);
CREATE INDEX IF NOT EXISTS idx_jobs_canonical ON discovered_jobs(canonical_job_id);

CREATE TABLE IF NOT EXISTS job_description_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    description TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE(job_id, version),
    FOREIGN KEY (job_id) REFERENCES discovered_jobs(job_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS job_requirements (
    job_id TEXT PRIMARY KEY,
    mandatory_skills_json TEXT NOT NULL DEFAULT '[]',
    preferred_skills_json TEXT NOT NULL DEFAULT '[]',
    education_req TEXT NOT NULL DEFAULT '',
    experience_req TEXT NOT NULL DEFAULT '',
    work_auth_req TEXT NOT NULL DEFAULT '',
    extracted_by TEXT NOT NULL DEFAULT 'deterministic',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES discovered_jobs(job_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS job_scores (
    job_id TEXT PRIMARY KEY,
    overall_score REAL NOT NULL,
    classification TEXT NOT NULL,
    eligible INTEGER NOT NULL,
    eligibility_reasons_json TEXT NOT NULL DEFAULT '[]',
    component_scores_json TEXT NOT NULL DEFAULT '{}',
    matched_skills_json TEXT NOT NULL DEFAULT '[]',
    missing_mandatory_json TEXT NOT NULL DEFAULT '[]',
    missing_preferred_json TEXT NOT NULL DEFAULT '[]',
    explanation TEXT NOT NULL DEFAULT '',
    recommendation TEXT NOT NULL DEFAULT '',
    scored_by TEXT NOT NULL DEFAULT 'deterministic',
    scored_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES discovered_jobs(job_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_scores_overall ON job_scores(overall_score);

CREATE TABLE IF NOT EXISTS resume_versions (
    resume_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    docx_path TEXT,
    pdf_path TEXT,
    ats_score REAL NOT NULL DEFAULT 0.0,
    matched_keywords_json TEXT NOT NULL DEFAULT '[]',
    missing_keywords_json TEXT NOT NULL DEFAULT '[]',
    validation_passed INTEGER NOT NULL DEFAULT 0,
    validation_issues_json TEXT NOT NULL DEFAULT '[]',
    source_provider TEXT NOT NULL DEFAULT 'deterministic_fallback',
    created_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES discovered_jobs(job_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS humanization_records (
    record_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    application_id TEXT,
    content_type TEXT NOT NULL,
    original_text TEXT NOT NULL,
    humanized_text TEXT,
    integration_mode TEXT NOT NULL,
    integration_version TEXT NOT NULL DEFAULT 'v1',
    status TEXT NOT NULL,
    error_details TEXT,
    validation_passed INTEGER,
    validation_issues_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    humanized_at TEXT,
    FOREIGN KEY (job_id) REFERENCES discovered_jobs(job_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_humanization_status ON humanization_records(status);
CREATE INDEX IF NOT EXISTS idx_humanization_job ON humanization_records(job_id);

CREATE TABLE IF NOT EXISTS applications (
    application_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE,
    resume_id TEXT,
    cover_letter_path TEXT,
    answers_json TEXT NOT NULL DEFAULT '{}',
    humanization_status TEXT NOT NULL DEFAULT 'WAITING_FOR_CLEVER',
    content_validated INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'DISCOVERED',
    authorization_mode TEXT NOT NULL DEFAULT 'MODE_1_PREPARE_ONLY',
    submission_verified INTEGER NOT NULL DEFAULT 0,
    confirmation_reference TEXT,
    confirmation_url TEXT,
    application_date TEXT,
    follow_up_date TEXT,
    notes TEXT NOT NULL DEFAULT '',
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES discovered_jobs(job_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);

CREATE TABLE IF NOT EXISTS application_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_events_app ON application_events(application_id);

CREATE TABLE IF NOT EXISTS submission_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL,
    evidence_type TEXT NOT NULL,
    value TEXT NOT NULL,
    screenshot_path TEXT,
    captured_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS execution_history (
    run_id TEXT PRIMARY KEY,
    command TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    jobs_discovered INTEGER NOT NULL DEFAULT 0,
    jobs_new INTEGER NOT NULL DEFAULT 0,
    jobs_updated INTEGER NOT NULL DEFAULT 0,
    jobs_eligible INTEGER NOT NULL DEFAULT 0,
    resumes_generated INTEGER NOT NULL DEFAULT 0,
    apps_prepared INTEGER NOT NULL DEFAULT 0,
    apps_submitted INTEGER NOT NULL DEFAULT 0,
    apps_verified INTEGER NOT NULL DEFAULT 0,
    apps_failed INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS pending_tasks (
    task_id TEXT PRIMARY KEY,
    task_type TEXT NOT NULL,
    job_id TEXT,
    application_id TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON pending_tasks(status);

CREATE TABLE IF NOT EXISTS interviews (
    interview_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    round_name TEXT NOT NULL DEFAULT '',
    interview_date TEXT,
    result TEXT NOT NULL DEFAULT 'Scheduled',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
