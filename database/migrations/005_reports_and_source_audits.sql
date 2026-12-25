-- Migration 005: Six-hour Excel email reports and per-source discovery scan logs
CREATE TABLE IF NOT EXISTS report_runs (
    report_id TEXT PRIMARY KEY,
    window_key TEXT NOT NULL UNIQUE,
    period_start_ist TEXT NOT NULL,
    period_end_ist TEXT NOT NULL,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    workbook_path TEXT NOT NULL,
    workbook_valid INTEGER NOT NULL DEFAULT 0,
    workbook_size_bytes INTEGER NOT NULL DEFAULT 0,
    gmail_message_id TEXT,
    delivery_status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_report_runs_status ON report_runs(delivery_status);

CREATE TABLE IF NOT EXISTS source_scan_logs (
    scan_id TEXT PRIMARY KEY,
    run_id TEXT,
    source_name TEXT NOT NULL,
    scan_start TEXT NOT NULL,
    scan_end TEXT NOT NULL,
    http_result TEXT NOT NULL,
    postings_discovered INTEGER NOT NULL DEFAULT 0,
    new_postings INTEGER NOT NULL DEFAULT 0,
    updated_postings INTEGER NOT NULL DEFAULT 0,
    duplicates INTEGER NOT NULL DEFAULT 0,
    failed_requests INTEGER NOT NULL DEFAULT 0,
    error_details TEXT
);

CREATE INDEX IF NOT EXISTS idx_source_scan_logs_src ON source_scan_logs(source_name);
CREATE INDEX IF NOT EXISTS idx_source_scan_logs_start ON source_scan_logs(scan_start);
