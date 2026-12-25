# Database Design

JOBHUNTER AI stores all operational state in a single SQLite database (`database/jobs.db`), initialized automatically by `Database(db_path)` applying sequential SQL migrations from `database/migrations/`.

## Pragmas
- `PRAGMA foreign_keys = ON;`
- `PRAGMA journal_mode = WAL;`

## Migration History
1. `001_initial.sql`: Core schema (`user_settings`, `candidate_profiles`, `source_sync_states`, `discovered_jobs`, `job_scores`, `resume_versions`, `humanization_records`, `applications`, `application_events`, `submission_evidence`, `interviews`, `execution_history`, `pending_tasks`).
2. `002_lifecycle_status.sql`: Job listing lifecycle columns (`listing_status`, `remote_scope`, `last_verified_at`, `listing_status_history`).
3. `003_monitoring.sql`: Gmail/portal monitoring (`processed_emails`, `application_monitoring`, `notification_log`, `monitoring_checkpoints`).
4. `004_lifecycle_and_notifications.sql`: Verified recruitment lifecycle events (`recruitment_events`) and retryable `notification_queue`.
5. `005_reports_and_source_audits.sql`: Six-hour report deduplication/audit (`report_runs`) and per-source scan metrics (`source_scan_logs`).
6. `006_execution_leases.sql`: DB-backed mutual exclusion (`execution_leases`) and idempotency guards (`idempotency_claims`).
7. `007_action_tokens_and_interventions.sql`: Human intervention lifecycle (`human_interventions`) and SHA-256 hashed single-use action tokens (`action_tokens`).

## Action Token Security Schema
- `action_tokens.token_hash`: SHA-256 hex digest of an opaque 32-byte random URL-safe token. **Raw tokens are never stored.**
- `action_tokens.csrf_token_hash`: SHA-256 hex digest of a per-token CSRF nonce rotated on GET render.
- `expires_at` (72h default) + atomic `UPDATE ... WHERE used_at IS NULL` prevents replay and double consumption.

## Initialization, Backup & Restore
```powershell
# Fresh database created automatically from migrations:
py -3.13 main.py setup

# Atomic SQLite backup + secrets-excluded documents/config ZIP:
py -3.13 main.py backup-all
```
To restore, copy a `.db` snapshot from `database/backups/` to a temporary file, verify `PRAGMA integrity_check` returns `ok`, disable scheduled tasks, swap into `database/jobs.db`, run `main.py health`, and re-enable tasks.
