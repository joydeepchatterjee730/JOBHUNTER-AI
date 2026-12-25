-- Migration 003: Gmail inbox monitoring, employer portal monitoring, and notification dedup
CREATE TABLE IF NOT EXISTS processed_emails (
    gmail_message_id TEXT PRIMARY KEY,
    thread_id TEXT,
    application_id TEXT,
    sender TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT 'UNKNOWN',
    event_summary TEXT NOT NULL DEFAULT '',
    event_datetime TEXT,
    deadline TEXT,
    venue TEXT,
    meeting_url TEXT,
    next_action TEXT,
    received_at TEXT,
    processed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_proc_emails_app ON processed_emails(application_id);
CREATE INDEX IF NOT EXISTS idx_proc_emails_thread ON processed_emails(thread_id);

CREATE TABLE IF NOT EXISTS application_monitoring (
    application_id TEXT PRIMARY KEY,
    last_checked_at TEXT,
    last_portal_checked_at TEXT,
    latest_employer_update TEXT NOT NULL DEFAULT '',
    assessment_status TEXT NOT NULL DEFAULT '',
    interview_status TEXT NOT NULL DEFAULT '',
    gd_status TEXT NOT NULL DEFAULT '',
    interview_datetime TEXT,
    venue TEXT,
    meeting_url TEXT,
    deadline TEXT,
    next_action TEXT NOT NULL DEFAULT '',
    monitor_status TEXT NOT NULL DEFAULT 'PENDING',
    last_error TEXT,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notification_log (
    notification_key TEXT PRIMARY KEY,
    application_id TEXT,
    notification_type TEXT NOT NULL,
    subject TEXT NOT NULL,
    gmail_message_id TEXT,
    sent_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS monitoring_checkpoints (
    checkpoint_key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
