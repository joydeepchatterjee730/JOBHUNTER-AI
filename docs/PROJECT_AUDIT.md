# Project Audit

This audit summarizes the actual implemented architecture of **JOBHUNTER AI** as inspected directly from source files, migrations, configuration schemas, scripts, and automated tests.

## Module Inventory

| Package / Module | Responsibility | Status |
|---|---|---|
| `main.py` | Unified CLI entry point (`setup`, `profile`, `auth`, `search`, `refresh-db`, `run`, `run-scheduled`, `monitor-applications`, `send-report`, `notify-checkpoints`, `interventions`, `checkpoints`, `health`, `recover-missed`, `backup`, `backup-all`, `schedule*`, `email`, `clever-*`, `humanize`, `tracker`) | Implemented & Tested |
| `core/config.py`, `core/statuses.py`, `core/pipeline.py` | Config loader, canonical enums (`ApplicationStatus`, `AuthorizationMode`, `HumanizationStatus`, `ListingStatus`), pipeline orchestrator (`run_full_workflow`, `run_scheduled_safe`, `run_scheduled_auto`) | Implemented & Tested |
| `core/process_lock.py`, `core/execution_lease.py`, `core/recovery.py` | Win32-safe PID locks, SQLite `execution_leases` + `idempotency_claims`, missed-window recovery, atomic backups, temp-restore verification | Implemented & Tested |
| `core/security.py`, `core/logging_utils.py`, `core/utils.py` | Fernet encrypted token vaults, secret redaction, structured logging, utilities | Implemented & Tested |
| `database/db.py`, `database/models.py`, `database/migrations/001..007.sql` | SQLite WAL + FK persistence, Pydantic models, 7 sequential schema migrations | Implemented & Tested |
| `job_engine/` | Official public API/feed adapters (Greenhouse, Lever, Ashby, YC, HN Who Is Hiring, direct JSON-LD, manual import), deduplication, remote-scope classification, eligibility engine, scoring, DB refresh | Implemented & Tested |
| `profile_engine/` | PDF/DOCX master resume import, GitHub enrichment, integrity checker | Implemented & Tested |
| `ai_engine/` | Provider abstraction (`siwc`, `openai_api`, `deterministic_fallback`), structured outputs, job reasoning, prompt templates | Implemented & Tested |
| `resume_engine/`, `quality_engine/` | Single-column ATS DOCX/PDF export, ATS keyword scoring, factual validator (blocks unverified skills/companies) | Implemented & Tested |
| `humanizer/` | Standalone Chrome Playwright automator (`clever_browser.py`), PII-redacted Workbench (`clever_workbench.py`), factual humanization validator | Website workflow implemented; **REST API `BLOCKED_EXTERNAL`** |
| `application_engine/adapters/` | Specialized Playwright adapters for Greenhouse, Lever, Ashby, Y Combinator, FabricHQ + email draft adapter | Implemented & Tested (fill-only verified on live portals) |
| `application_engine/submission_controller.py` | Policy enforcement (`MODE_1` / `MODE_2` / `MODE_3` / `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION`), persistent Playwright sessions, exceptional Gmail alerts, honest verification | Implemented & Tested (local HTML E2E) |
| `application_engine/gmail_client.py` | Official Desktop OAuth 2.0 Gmail client (`gmail.send` + optional `gmail.readonly`) with Fernet storage and auto-refresh | Implemented & Tested |
| `application_engine/inbox_monitor.py` | Strict employer-email classifier filtering newsletters, OAuth alerts, outgoing mail, and boilerplate acks | Implemented & Tested |
| `application_engine/portal_monitor.py` | 8-state portal access classifier (never bypasses MFA/CAPTCHA/login walls) | Implemented & Tested |
| `application_engine/notifications.py` | Centralized `LOW_NOISE_TWO_CATEGORY` gatekeeper, `notification_queue` retry/dedup, suppression audit log | Implemented & Tested |
| `application_engine/action_workflow.py` | Single-use SHA-256 hashed action tokens, CSRF nonces, consolidated digest emails, honest recheck lifecycle | Implemented & Tested |
| `application_engine/six_hour_report.py` | IST-window 8-sheet Excel report generator, OpenPyXL reopen validator, `report_runs` dedup/retry | Implemented & Tested |
| `tracker/excel_manager.py` | Atomic 8-sheet workbook sync (`Application Overview`, `Applications`, `Discovered Jobs`, `Application History`, `Resume Versions`, `Interview Tracker`, `Analytics`, `Notification History`) | Implemented & Tested |
| `dashboard/local_server.py` | FastAPI localhost dashboard (`127.0.0.1:8787`), optional `DASHBOARD_AUTH_TOKEN`, read-only GET `/action/*` + POST+CSRF handlers | Implemented & Tested |
| `scheduler/`, `scripts/` | Task Scheduler XML generators (`PT2H` / `PT2H` / `PT6H`), ASCII-only PowerShell 5.1 setup, dashboard launcher, power inspector, and backup scripts | Implemented & Tested |

## Verified vs. Externally Limited Components
- **Verified in automated tests & local Playwright:** Discovery normalization, eligibility/scoring, DOCX/PDF generation & validation, Clever browser validation logic, ATS adapters (including prose-textarea safety), `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION` on local HTML forms, Gmail OAuth mock & live API framing, action-token hashing/CSRF/replay/expiry, low-noise notification suppression & digest consolidation, 8-sheet Excel reporting, PID locks, DB leases, missed-window recovery, backup & temp restore.
- **Not verified end-to-end against live third-party employers:** Automated final `APPLIED` submission on real external ATS portals (real openings require live CAPTCHA, login, NDA/privacy, or missing mandatory fields).
- **Externally blocked:** Clever AI public REST JSON API (`https://cleverhumanizer.ai/api` reports `"Coming soon"`).
