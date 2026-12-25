-- Migration 004: Recruitment lifecycle events and retryable notification queue
CREATE TABLE IF NOT EXISTS recruitment_events (
    event_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    previous_status TEXT NOT NULL DEFAULT '',
    new_status TEXT NOT NULL DEFAULT '',
    evidence_source TEXT NOT NULL DEFAULT '',
    evidence_ref TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    event_datetime TEXT,
    deadline TEXT,
    venue TEXT,
    meeting_url TEXT,
    next_action TEXT,
    human_required INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(application_id, event_type, evidence_ref),
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_rec_events_app ON recruitment_events(application_id);
CREATE INDEX IF NOT EXISTS idx_rec_events_deadline ON recruitment_events(deadline);

CREATE TABLE IF NOT EXISTS notification_queue (
    notification_key TEXT PRIMARY KEY,
    application_id TEXT,
    notification_type TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    job_title TEXT NOT NULL DEFAULT '',
    previous_status TEXT NOT NULL DEFAULT '',
    new_status TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'PENDING_RETRY',
    attempts INTEGER NOT NULL DEFAULT 0,
    gmail_message_id TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notif_queue_status ON notification_queue(delivery_status);
CREATE INDEX IF NOT EXISTS idx_notif_queue_app ON notification_queue(application_id);
