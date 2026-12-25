# Notification System

## Policy: `LOW_NOISE_TWO_CATEGORY` (`config/notification_policy.yaml`)
Gmail receives **only**:
1. **Human Intervention Required** — immediate, consolidated digest when 2+ checkpoints block simultaneously:
   - Subject: `[JOBHUNTER ACTION REQUIRED] N Applications Awaiting Your Verification`
   - Single-item subject: `[JOBHUNTER ACTION REQUIRED] Company – Job Title – Action Type`
   - Every entry keeps its exact official application URL and its own single-use hashed localhost links.
2. **Scheduled Six-Hour Excel Progress Report** — one email per 6-hour `Asia/Kolkata` window:
   - Subject: `[JOBHUNTER AI REPORT] Job Search & Application Progress — YYYY-MM-DD HH:MM IST`
   - Attaches the complete **8-sheet** `tracker/Job_Application_Tracker.xlsx`.
   - Includes window activity summary (`Jobs Discovered`, `Applications Submitted`, `New Recruitment Events`, `Routine Emails Suppressed`) and an explicit notice when no material changes occurred.
3. **Critical System Failures** *(exceptional)* — deduplicated once per unresolved `issue_key`.

## Suppressed Into SQLite + Excel (`SUPPRESSED_BY_POLICY`)
Routine job discovery, scoring, company additions, eligibility exclusions, closures/duplicates, resume/cover-letter generation, validation, Clever completion, form filling, uploads, submissions, individual employer-email updates, scheduler runs, health checks, and backups are **never emailed individually**. They are written to `notification_queue` as `SUPPRESSED_BY_POLICY` (visible in the Excel **`Notification History`** sheet) and summarized inside the next six-hour report.

## Centralized Enforcement
`CandidateNotifier.send_notification()` in `application_engine/notifications.py` enforces the policy across all notification call sites (`main.py`, `core/recovery.py`, `dashboard/local_server.py`, `submission_controller.py`, `action_workflow.py`).
