# Architecture

JOBHUNTER AI uses a modular, local-first pipeline designed for **\$0/month** operation on Windows 11.

## Execution Boundaries
- **Authoritative Store:** Single SQLite database (`database/jobs.db`, WAL mode, foreign keys ON).
- **Concurrency Control:** Two-layer mutual exclusion prevents duplicate runs across scheduler triggers and manual dashboard actions:
  1. Win32/POSIX PID lock files (`core/process_lock.py`, `logs/locks/*.lock`, automatically reclaiming dead PIDs).
  2. Persistent SQLite leases and idempotency claims (`core/execution_lease.py`, `execution_leases`, `idempotency_claims`).
- **Policy Separation:**
  - `config/application_policy.yaml` governs application submission (`MODE_1_PREPARE_ONLY` default in public release).
  - `config/notification_policy.yaml` governs outbound Gmail notifications (`LOW_NOISE_TWO_CATEGORY`).
- **PC-Off Boundary:** When Windows is powered off or sleeping, scheduled tasks pause (`OFFLINE_PAUSED`). On wake/logon, `StartWhenAvailable=true` and `main.py recover-missed` recover only overdue safe windows without duplicating submissions, notifications, or reports.

## Module Dependency Flow

```mermaid
flowchart LR
    CLI[main.py] --> Pipe[core/pipeline.py]
    Dash[dashboard/local_server.py] --> Pipe
    Dash --> Action[application_engine/action_workflow.py]
    Pipe --> Disc[job_engine/]
    Pipe --> AI[ai_engine/]
    Pipe --> Res[resume_engine/]
    Pipe --> Hum[humanizer/]
    Pipe --> Sub[application_engine/submission_controller.py]
    Pipe --> Emp[application_engine/email_pipeline.py]
    Sub --> Action
    Action --> Notif[application_engine/notifications.py]
    Mon[inbox_monitor.py / portal_monitor.py] --> Notif
    Rpt[six_hour_report.py] --> XL[tracker/excel_manager.py]
    Rpt --> Gmail[gmail_client.py]
    Notif --> Gmail
    Emp --> Gmail
    Disc --> DB[(database/jobs.db)]
    Sub --> DB
    Action --> DB
    Notif --> DB
    XL --> DB
```
