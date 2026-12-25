-- Migration 006: Persistent execution leases and idempotency claims (zero-cost local-first duplicate prevention)
CREATE TABLE IF NOT EXISTS execution_leases (
    lease_key TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    execution_mode TEXT NOT NULL DEFAULT 'LOCAL',
    host TEXT NOT NULL DEFAULT '',
    pid INTEGER NOT NULL DEFAULT 0,
    acquired_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_claims (
    claim_key TEXT PRIMARY KEY,
    task_name TEXT NOT NULL,
    owner TEXT NOT NULL,
    execution_mode TEXT NOT NULL DEFAULT 'LOCAL',
    status TEXT NOT NULL DEFAULT 'CLAIMED',
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_idempotency_task ON idempotency_claims(task_name, status);
