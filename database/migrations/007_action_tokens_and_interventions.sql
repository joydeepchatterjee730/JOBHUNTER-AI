-- Migration 007: Secure single-use action tokens and Gmail human-intervention lifecycle tracking
CREATE TABLE IF NOT EXISTS human_interventions (
    intervention_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    checkpoint_key TEXT NOT NULL UNIQUE,
    action_type TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'BLOCKED_ON_HUMAN_ACTION',
    reason TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    application_url TEXT NOT NULL DEFAULT '',
    deadline TEXT,
    content_preview TEXT NOT NULL DEFAULT '',
    gmail_message_id TEXT,
    content_approved_at TEXT,
    verified_at TEXT,
    last_recheck_result TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_interventions_app ON human_interventions(application_id);
CREATE INDEX IF NOT EXISTS idx_interventions_state ON human_interventions(state);

CREATE TABLE IF NOT EXISTS action_tokens (
    token_hash TEXT PRIMARY KEY,
    intervention_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    csrf_token_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    consumed_result TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (intervention_id) REFERENCES human_interventions(intervention_id) ON DELETE CASCADE,
    FOREIGN KEY (application_id) REFERENCES applications(application_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_action_tokens_app ON action_tokens(application_id);
CREATE INDEX IF NOT EXISTS idx_action_tokens_int ON action_tokens(intervention_id);
