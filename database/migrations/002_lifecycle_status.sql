-- Phase 2: Listing lifecycle classification & verification tracking (non-destructive)
ALTER TABLE discovered_jobs ADD COLUMN listing_status TEXT NOT NULL DEFAULT 'OPEN_NEEDS_VERIFICATION';
ALTER TABLE discovered_jobs ADD COLUMN last_verified_at TEXT;
ALTER TABLE discovered_jobs ADD COLUMN application_channel TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE discovered_jobs ADD COLUMN is_worldwide_remote INTEGER NOT NULL DEFAULT 0;
ALTER TABLE discovered_jobs ADD COLUMN remote_scope TEXT NOT NULL DEFAULT 'unknown';

CREATE INDEX IF NOT EXISTS idx_jobs_listing_status ON discovered_jobs(listing_status);
CREATE INDEX IF NOT EXISTS idx_jobs_app_channel ON discovered_jobs(application_channel);

CREATE TABLE IF NOT EXISTS listing_status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    http_status INTEGER,
    checked_at TEXT NOT NULL,
    FOREIGN KEY (job_id) REFERENCES discovered_jobs(job_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_listing_hist_job ON listing_status_history(job_id);
