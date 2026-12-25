# JOBHUNTER AI

[![Python 3.13](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Platform: Windows 11](https://img.shields.io/badge/platform-Windows%2011-0078D6.svg)]()
[![CI](https://img.shields.io/badge/tests-pytest-informational.svg)](.github/workflows/ci.yml)

**JOBHUNTER AI** is a zero-cost, local-first, AI-assisted job discovery and application automation platform for Windows 11. It discovers openings from public ATS APIs and feeds, evaluates eligibility and fit, generates factually validated tailored resumes and cover letters, supports browser-based humanization via Clever AI, automates supported Playwright application forms, pauses cleanly on CAPTCHAs/MFA/legal declarations with actionable Gmail links, monitors employer replies, maintains a persistent SQLite database and 8-sheet Excel tracker, and emails consolidated six-hour progress reports.

> **Safety First:** Fresh clones ship in **`MODE_1_PREPARE_ONLY`** (non-submitting). Users explicitly opt into `MODE_2_BATCH_APPROVAL` or `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION`. CAPTCHAs, MFA, login walls, NDAs, and unknown international work authorizations are **never** bypassed or fabricated.

---

## Table of Contents

1. [Project Introduction](#1-project-introduction)
2. [Feature Overview](#2-feature-overview)
3. [System Architecture](#3-system-architecture)
4. [Detailed End-to-End Workflow](#4-detailed-end-to-end-workflow)
5. [Automatic vs. Human Responsibilities](#5-automatic-vs-human-responsibilities)
6. [Technology Stack](#6-technology-stack)
7. [Repository Structure](#7-repository-structure)
8. [Database Design](#8-database-design)
9. [Gmail Integration & Low-Noise Notification Policy](#9-gmail-integration--low-noise-notification-policy)
10. [Local Dashboard](#10-local-dashboard)
11. [Windows Scheduling & Local Reliability](#11-windows-scheduling--local-reliability)
12. [Installation from Scratch (Windows 11)](#12-installation-from-scratch-windows-11)
13. [Configuration Reference](#13-configuration-reference)
14. [CLI Commands Reference](#14-cli-commands-reference)
15. [Security & Privacy](#15-security--privacy)
16. [Known Limitations](#16-known-limitations)
17. [Testing](#17-testing)
18. [Troubleshooting](#18-troubleshooting)
19. [Roadmap](#19-roadmap)
20. [Contributing & License](#20-contributing--license)

---

## 1. Project Introduction

- **Problem solved:** Manual job hunting requires repeatedly opening postings, checking eligibility, rewriting resumes, drafting cover letters, filling ATS forms, updating spreadsheets, and checking email for responses.
- **Why local-first:** Running on your own Windows 11 PC eliminates recurring cloud hosting fees (**\$0/month**), keeps OAuth credentials, browser profiles, resumes, and personal data strictly on your machine, and enables real browser interaction when CAPTCHAs or logins occur.
- **What makes it different:** Strict factual validation against a single master profile, explicit work-authorization safety guards (`UNKNOWN` never assumed eligible), honest submission status distinctions (`PREPARED` ≠ `EMAIL_SENT` ≠ `SUBMISSION_UNVERIFIED` ≠ `APPLIED`), SHA-256 hashed single-use localhost action links, and a **two-category low-noise Gmail policy** (immediate consolidated human-intervention digests + 6-hour Excel progress reports).

---

## 2. Feature Overview

| Feature | Description | Implementation | Status |
|---|---|---|---|
| **Automated Job Discovery** | Fetches public ATS APIs & feeds (Greenhouse, Lever, Ashby, YC, HN Who Is Hiring, direct JSON-LD, manual import) | `job_engine/discovery.py`, `job_engine/adapters/` | Implemented & Tested |
| **Deduplication & Versioning** | Canonical job keys, content hashes, JD version tracking, per-source `source_scan_logs` | `job_engine/deduplication.py`, `database/db.py` | Implemented & Tested |
| **Eligibility Filtering** | Hard checks for experience, degree, graduation year, location, remote scope, and `work_authorization=UNKNOWN` | `job_engine/eligibility.py`, `job_engine/freshness_filter.py` | Implemented & Tested |
| **Fit Scoring** | Explainable multi-factor match scoring against verified candidate profile | `job_engine/job_scoring.py`, `ai_engine/job_reasoning.py` | Implemented & Tested |
| **Candidate Profile Management** | Imports master PDF/DOCX + GitHub metadata with integrity cross-checks | `profile_engine/profile_manager.py`, `integrity_check.py` | Implemented & Tested |
| **Tailored Resume Generation** | Single-column ATS-readable DOCX + PDF export with factual validation | `resume_engine/`, `quality_engine/` | Implemented & Tested |
| **Cover-Letter Generation** | Job-specific cover letters grounded strictly in verified profile facts | `ai_engine/orchestrator.py`, `core/pipeline.py` | Implemented & Tested |
| **Clever AI Humanization** | Persistent Chrome Playwright automator + PII-redacted Workbench UI | `humanizer/clever_browser.py`, `clever_workbench.py` | Website workflow implemented; **public REST API `BLOCKED_EXTERNAL`** |
| **Playwright ATS Adapters** | Specialized adapters for Greenhouse, Lever, Ashby, Y Combinator, FabricHQ + generic HTML forms | `application_engine/adapters/`, `submission_controller.py` | Implemented & Tested (live fill-only verified on real ATS portals) |
| **Automated Submission Policy** | `MODE_1_PREPARE_ONLY` (public default), `MODE_2_BATCH_APPROVAL`, `MODE_3_AUTONOMOUS_AUTHORIZED`, `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION` | `config/application_policy.yaml`, `submission_controller.py` | Implemented & Tested on local HTML forms *(live 3rd-party ATS `APPLIED` depends on CAPTCHA/portal clearance)* |
| **Human Verification Workflow** | Pauses on CAPTCHA/reCAPTCHA/hCaptcha/MFA/login/legal/NDA; preserves persistent Playwright session | `application_engine/checkpoints.py`, `action_workflow.py` | Implemented & Tested |
| **Gmail Integration** | Official Desktop OAuth 2.0 (`gmail.send` + optional `gmail.readonly`), encrypted Fernet token vault | `application_engine/gmail_client.py` | Implemented & Tested |
| **Low-Noise Notification Policy** | Only Human Intervention digests + 6-hour Excel reports (+ deduplicated critical failures); suppresses routine spam into `Notification History` | `config/notification_policy.yaml`, `notifications.py` | Implemented & Tested |
| **Secure Local Action Links** | Single-use 72h SHA-256 hashed tokens, rotated CSRF nonces, strictly read-only GET pages | `application_engine/action_workflow.py`, `dashboard/local_server.py` | Implemented & Tested |
| **Gmail Employer Monitoring** | Strict sender/body classifier filtering newsletters, OAuth alerts, outgoing mail, and boilerplate acks | `application_engine/inbox_monitor.py` | Implemented & Tested |
| **Portal Monitoring** | Explicit 8-state access classification (`MONITORED_SUCCESSFULLY`, `MONITORED_VIA_EMAIL`, `AUTH_REQUIRED`, `CAPTCHA_REQUIRED`, `MFA_REQUIRED`, `PORTAL_UNAVAILABLE`, `NOT_SUPPORTED`, `MONITORING_FAILED`) | `application_engine/portal_monitor.py` | Implemented & Tested |
| **SQLite Database** | Authoritative persistence with WAL, foreign keys, and 7 sequential SQL migrations (`001`–`007`) | `database/db.py`, `database/migrations/` | Implemented & Tested |
| **8-Sheet Excel Tracker & 6h Report** | Atomic `.tmp.xlsx` → `os.replace` workbook + OpenPyXL reopen validation + IST window dedup | `tracker/excel_manager.py`, `six_hour_report.py` | Implemented & Tested |
| **Local Dashboard** | FastAPI UI on `127.0.0.1:8787` with optional `DASHBOARD_AUTH_TOKEN` middleware and ops controls | `dashboard/local_server.py` | Implemented & Tested |
| **Windows Scheduling & Recovery** | `PT2H` discovery, `PT2H` monitoring, `PT6H` report XMLs, Win32 PID locks, DB leases, missed-window recovery | `scheduler/`, `core/execution_lease.py`, `core/recovery.py` | Implemented & Tested |
| **Backups & Restoration** | Atomic SQLite backup + secrets-excluded ZIP archive + temp-copy integrity verifier | `core/recovery.py`, `scripts/backup_local.ps1` | Implemented & Tested |

---

## 3. System Architecture

```mermaid
flowchart TD
    TS["Windows Task Scheduler<br/>(PT2H Discovery, PT2H Monitor, PT6H Report)"] --> ORCH["JOBHUNTER AI Orchestrator<br/>(main.py / core/pipeline.py)"]
    ORCH --> LOCK["PID Locks + DB Execution Leases<br/>(core/process_lock.py, core/execution_lease.py)"]
    ORCH --> DISC["Job Discovery & Normalization<br/>(job_engine/discovery.py)"]
    ORCH --> MON["Gmail & Portal Monitoring<br/>(inbox_monitor.py, portal_monitor.py)"]

    DISC --> ELIG["Eligibility Engine<br/>(job_engine/eligibility.py)"]
    ELIG --> SCORE["Fit Scoring<br/>(job_engine/job_scoring.py)"]
    SCORE --> DOCS["Resume & Cover Letter Tailoring<br/>(resume_engine/, ai_engine/)"]
    DOCS --> VAL["Factual & Document Validation<br/>(resume_validator.py, quality_engine/)"]
    VAL --> HUM["Clever AI Browser Humanization<br/>(humanizer/clever_browser.py)"]
    HUM --> PW["Playwright Application Engine<br/>(submission_controller.py, adapters/)"]
    PW --> GATE{"Submission & Safety Gate<br/>(application_policy.yaml)"}

    GATE -->|All checks pass| SUB["Auto-Submit & Evidence Check<br/>(submission_verifier.py)"]
    GATE -->|CAPTCHA / MFA / Legal / Missing Info| INTV["Action Workflow Manager<br/>(action_workflow.py)"]
    INTV --> DIGEST["Consolidated Gmail Digest<br/>(notifications.py + notification_policy.yaml)"]
    DIGEST --> LOCAL["Localhost Action Pages<br/>(GET read-only, POST + CSRF)"]
    LOCAL --> RECHECK["Honest Recheck & Resumption"]
    RECHECK --> GATE

    SUB --> DB[("SQLite database/jobs.db<br/>(Migrations 001-007)")]
    MON --> DB
    INTV --> DB
    DB --> XL["8-Sheet Excel Tracker<br/>(tracker/excel_manager.py)"]
    DB --> DASH["FastAPI Local Dashboard<br/>(http://127.0.0.1:8787)"]
    XL --> RPT["Six-Hour Excel Report<br/>(six_hour_report.py)"]
    RPT --> GMAIL["Gmail API (OAuth 2.0)"]
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/PROJECT_AUDIT.md](docs/PROJECT_AUDIT.md) for module-by-module responsibilities and dependency boundaries.

---

## 4. Detailed End-to-End Workflow

1. **Stage 1 — Job Discovery (`job_engine/discovery.py`):** Scans configured public ATS boards (`config/sources.yaml`: Greenhouse, Lever, Ashby), Y Combinator, Hacker News Who Is Hiring, direct JSON-LD career pages, and optional local imports. Logs per-source scan metrics to `source_scan_logs` and deduplicates using canonical keys and content hashes.
2. **Stage 2 — Eligibility Assessment (`job_engine/eligibility.py`):** Evaluates degree, graduation year, experience ranges, location/remote scope (`freshness_filter.py`), and work authorization. When `work_authorization` is `UNKNOWN`, roles requiring international authorization or sponsorship are excluded/held.
3. **Stage 3 — Fit Scoring (`job_engine/job_scoring.py`):** Combines deterministic skill/category/experience/location matching with optional AI reasoning (`ai_engine/job_reasoning.py`) and enforces eligibility as a hard gate over high skill scores.
4. **Stage 4 — Document Generation (`resume_engine/`, `ai_engine/`):** Builds tailored single-column ATS DOCX + PDF resumes and cover letters grounded strictly in `profile/master_profile.json`. `resume_validator.py` rejects unverified skills, mismatched identity fields, or invented companies.
5. **Stage 5 — AI Humanization (`humanizer/`):** Uses Playwright with a dedicated installed Google Chrome persistent profile (`browser_data/clever_chrome_profile`) against the official standalone Clever AI website, plus a PII-redacted manual Workbench tab. The public Clever REST API is currently unavailable (`BLOCKED_EXTERNAL`).
6. **Stage 6 — Application Execution (`application_engine/submission_controller.py`):** Dispatches to specialized adapters (`greenhouse`, `lever`, `ashby`, `ycombinator`, `fabrichq`) or generic form analysis. Fills only verified fields, excludes prose textareas from contact-field matching, uploads the tailored PDF, and enforces policy caps and gates.
7. **Stage 7 — Human Intervention (`application_engine/action_workflow.py`):** When CAPTCHA/reCAPTCHA/hCaptcha/MFA/login/legal consent/NDA/unanswered mandatory fields appear, only that application pauses (`AWAITING_USER_INPUT`), its persistent Playwright session is kept under `browser_data/ats_sessions/<app_id>`, and a consolidated Gmail alert delivers the real official URL plus single-use localhost action links.
8. **Stage 8 — Submission Verification (`application_engine/submission_verifier.py`):** Distinguishes `PREPARED`, `CONTENT_VALIDATED`, `EMAIL_SENT` (Gmail HTTP 200 acceptance), `SUBMISSION_UNVERIFIED` (submit clicked without confirmation evidence), and `APPLIED` (verified confirmation evidence).
9. **Stage 9 — Employer Monitoring (`inbox_monitor.py`, `portal_monitor.py`):** Polls Gmail (`gmail.readonly`) using strict sender/body filtering and classifies lifecycle stages without mistaking newsletters, OAuth alerts, outgoing mail, or boilerplate acknowledgements for rejections. Checks supported portals with 8 explicit access states.
10. **Stage 10 — Reporting (`excel_manager.py`, `six_hour_report.py`):** Atomically rebuilds the 8-sheet Excel workbook (`tracker/Job_Application_Tracker.xlsx`), validates every sheet by reopening via OpenPyXL, and emails one consolidated report per 6-hour IST window.

---

## 5. Automatic vs. Human Responsibilities

| Automatic (under `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION`) | Requires Human Action |
|---|---|
| Public ATS/feed discovery & deduplication | Solving CAPTCHA, reCAPTCHA, hCaptcha, Turnstile |
| Eligibility checks & fit scoring | MFA / OTP / portal login walls |
| Tailored DOCX/PDF resume & cover letter creation | Signing NDAs, contracts, or legal/privacy declarations |
| Factual validation & Clever standalone browser queueing | Supplying unknown personal facts (CTC, notice period, Codeforces ratings, work auth) |
| Filling verified contact/education fields & uploading PDFs | Reviewing & approving role-specific personal essays |
| Submitting clean, authorized, eligible ATS forms | Opting into optional marketing/WhatsApp communications |
| Gmail/portal monitoring, Excel sync & 6h report emailing | Completing employer assessments & live interviews |

---

## 6. Technology Stack

| Technology | Responsibility | Primary Modules |
|---|---|---|
| **Python 3.13** | Core runtime | All packages, `main.py` |
| **SQLite (WAL + FK)** | Authoritative local persistence & migrations | `database/db.py`, `database/migrations/` |
| **Playwright** | Browser automation for ATS forms & Clever standalone site | `application_engine/`, `humanizer/clever_browser.py` |
| **OpenAI SDK / SIWC** | Job reasoning, resume summaries, cover letters | `ai_engine/` |
| **Google Gmail API & OAuth 2.0** | Outbound notifications, 6h reports, inbox monitoring | `application_engine/gmail_client.py`, `inbox_monitor.py` |
| **OpenPyXL** | Atomic 8-sheet Excel tracker & reopen validation | `tracker/excel_manager.py`, `six_hour_report.py` |
| **python-docx / PyMuPDF / ReportLab** | Resume parsing, ATS DOCX & PDF export | `resume_engine/` |
| **FastAPI / Uvicorn** | Local operational dashboard & CSRF-safe `/action/*` pages | `dashboard/local_server.py` |
| **Cryptography (Fernet)** | Encrypted local OAuth token vaults | `core/security.py` |
| **PyYAML / Pydantic / python-dotenv** | Policy, sources, schema validation, env loading | `config/`, `core/config.py`, `database/models.py` |
| **Windows Task Scheduler** | Recurring `PT2H` / `PT2H` / `PT6H` local execution | `scheduler/`, `scripts/` |
| **Pytest** | Automated unit, policy, security, and local-browser E2E tests | `tests/` |

---

## 7. Repository Structure

```text
JOBHUNTER-AI/
├── main.py                      # Unified CLI entry point
├── requirements.txt             # Verified Python dependencies (incl. Gmail API)
├── pyproject.toml               # Project metadata & pytest configuration
├── .env.example                 # Safe environment variable template
├── .gitignore                   # Excludes DBs, secrets, resumes, profiles, logs
├── config/                      # YAML configs (sources, policy, notifications, templates)
├── ai_engine/                   # Provider manager (SIWC / OpenAI API / deterministic fallback)
├── application_engine/          # ATS adapters, Gmail client, action workflow, monitors, 6h report
├── core/                        # Config, pipeline, PID locks, DB leases, recovery, statuses
├── dashboard/                   # FastAPI localhost UI (port 8787) + optional Streamlit mirror
├── database/                    # SQLite wrapper, models, sequential migrations (001-007)
├── humanizer/                   # Clever AI Playwright automator & PII-redacted Workbench
├── job_engine/                  # Discovery adapters, dedup, freshness, eligibility, scoring
├── profile_engine/              # Resume & GitHub profile import + integrity checker
├── quality_engine/              # Package & factual consistency validation
├── resume_engine/               # Tailoring, DOCX/PDF export, ATS & factual validator
├── scheduler/                   # Windows Task Scheduler XML generators
├── scripts/                     # Windows setup, single-instance dashboard, power, backup helpers
├── deploy/                      # Optional Docker/Compose reference (not required locally)
├── tests/                       # Synthetic & mocked pytest suite
├── docs/                        # 12 focused technical engineering manuals
└── .github/                     # CI workflow, issue templates, PR template
```

---

## 8. Database Design

- **Path:** `database/jobs.db` (auto-created and migrated from `database/migrations/001_*.sql` through `007_*.sql`).
- **Safety:** `PRAGMA foreign_keys = ON;`, `PRAGMA journal_mode = WAL;`.
- **Key tables:** `discovered_jobs`, `job_scores`, `applications`, `application_events`, `submission_evidence`, `resume_versions`, `humanization_records`, `processed_emails`, `application_monitoring`, `recruitment_events`, `notification_queue`, `notification_log`, `report_runs`, `source_scan_logs`, `execution_leases`, `idempotency_claims`, `human_interventions`, `action_tokens`.
- **Action-token security (`007_action_tokens_and_interventions.sql`):** Raw opaque tokens are **never** stored in SQLite; only SHA-256 hashes of tokens and per-token CSRF nonces are saved, with 72-hour expiration and atomic single-use consumption.

See [docs/DATABASE_DESIGN.md](docs/DATABASE_DESIGN.md) for full details.

---

## 9. Gmail Integration & Low-Noise Notification Policy

Configured in `config/notification_policy.yaml` (`policy_mode: LOW_NOISE_TWO_CATEGORY`):

- **Emails SENT immediately:**
  1. **Human Intervention Required** — consolidated digest when 2+ checkpoints block simultaneously (`[JOBHUNTER ACTION REQUIRED] N Applications Awaiting Your Verification`).
  2. **Critical System Failures** — deduplicated once per unresolved issue key.
- **Emails SENT every 6 hours:**
  3. **Scheduled Excel Progress Report** (`[JOBHUNTER AI REPORT] Job Search & Application Progress — [Date] [Time]`) with the complete 8-sheet `Job_Application_Tracker.xlsx` attached.
- **Suppressed into SQLite + Excel (`SUPPRESSED_BY_POLICY`):** All routine discovery, scoring, resume/cover-letter generation, Clever processing, form filling, uploads, submissions, individual employer updates, scheduler runs, health checks, and backups.

See [docs/GMAIL_SETUP.md](docs/GMAIL_SETUP.md) and [docs/NOTIFICATION_SYSTEM.md](docs/NOTIFICATION_SYSTEM.md).

---

## 10. Local Dashboard

Start the single-instance localhost dashboard (strictly bound to `127.0.0.1:8787`):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_dashboard.ps1
```

Key routes:
- `GET /` — Operational UI (Overview, My Applications, Upcoming Events, Human Checkpoints, Review Centre, Clever Workbench, Job Sources, Health & History)
- `GET /api/overview`, `/api/my-applications`, `/api/upcoming-events`, `/api/checkpoints`, `/api/interventions`, `/api/ops/status`
- `POST /api/ops/*` — PID-locked manual controls (`run-discovery`, `check-updates`, `check-gmail`, `check-portals`, `process-clever`, `recover-missed`, `generate-report`, `send-report`, `backup`)
- `GET /action/{recheck|complete_info|review_content|view_details}?token=...` — **strictly read-only** (safe against link scanners & email previews)
- `POST /action/{recheck|approve-content|save-info}` — validates single-use token + rotated CSRF nonce

---

## 11. Windows Scheduling & Local Reliability

Generate all three Task Scheduler XMLs (`PT2H` discovery, `PT2H` monitoring, `PT6H` report):

```powershell
py -3.13 main.py schedule-all
```

- Uses both Win32/POSIX PID locks (`logs/locks/*.lock`) and SQLite execution leases (`execution_leases`) to prevent duplicate overlapping runs.
- Missed-window recovery: `py -3.13 main.py recover-missed --dry-run`.
- **Honest PC-off behavior:** Because execution is local-first (**\$0/month**), all scheduled work pauses (`OFFLINE_PAUSED`) while Windows is off or sleeping and resumes cleanly when Windows wakes/logs on.

See [docs/WINDOWS_SCHEDULER.md](docs/WINDOWS_SCHEDULER.md).

---

## 12. Installation from Scratch (Windows 11)

```powershell
# 1. Clone the repository
git clone https://github.com/joydeepchatterjee730/JOBHUNTER-AI.git
cd JOBHUNTER-AI

# 2. Run reproducible Windows setup (creates .venv, installs deps & Playwright Chromium, initializes DB)
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1

# 3. Copy templates and fill in YOUR OWN details (never commit real secrets or profiles)
Copy-Item .env.example .env
Copy-Item profile\master_profile.example.json profile\master_profile.json

# 4. Initialize health check & import your master resume
.\.venv\Scripts\python.exe main.py profile --resume profile\master_resume.pdf --check
.\.venv\Scripts\python.exe main.py health

# 5. (Optional) Configure Gmail Desktop OAuth JSON at secrets\google-oauth-client.json
.\.venv\Scripts\python.exe main.py auth gmail --include-readonly

# 6. Run safe dry-run discovery & test dashboard
.\.venv\Scripts\python.exe main.py search
.\.venv\Scripts\python.exe main.py send-report --dry-run
powershell -ExecutionPolicy Bypass -File scripts\run_dashboard.ps1
```

See [docs/INSTALLATION.md](docs/INSTALLATION.md) for every step including optional OpenAI SIWC auth and Task Scheduler registration.

---

## 13. Configuration Reference

See [`.env.example`](.env.example) and [docs/CONFIGURATION.md](docs/CONFIGURATION.md) for every environment variable (`EXECUTION_MODE`, `DASHBOARD_HOST`, `DASHBOARD_PORT`, `DASHBOARD_AUTH_TOKEN`, `GMAIL_EXPECTED_EMAIL`, `SIWC_TOKEN_VAULT_PATH`, `JOBHUNTER_VAULT_KEY`, `OPENAI_API_KEY`, `CLEVER_WIDGET_SNIPPET_PATH`) and YAML file in `config/`.

---

## 14. CLI Commands Reference

Run `py -3.13 main.py --help` for the live parser. Core commands:
- **Setup & Health:** `setup`, `profile [--resume] [--github] [--check]`, `health`, `status`, `recover-missed [--dry-run]`
- **Auth:** `auth siwc|status|test-inference|gmail|gmail-status [--include-readonly]`
- **Discovery & Execution:** `search`, `refresh-db [--verify-live]`, `run [--skip-browser] [--batch-approved]`, `run-scheduled [--safe-only]`
- **Human Intervention:** `checkpoints`, `interventions`, `notify-checkpoints [--dry-run]`, `review-centre`, `review-queue`
- **Clever AI:** `clever-login`, `clever-run [--max-items]`, `clever-workbench`, `humanize status|export|import`
- **Gmail, Email & Reports:** `email test-send|preview|send|dry-run|process-queue`, `monitor-applications [--dry-run]`, `send-report [--dry-run] [--force] [--test]`
- **Data, Backup & Scheduling:** `applications`, `tracker`, `backup`, `backup-all`, `queue`, `retry`, `schedule`, `schedule-all`, `schedule-monitor`

---

## 15. Security & Privacy

- Encrypted Fernet token vaults (`database/vault/*.enc`) store OAuth credentials; secrets are never logged or committed.
- `.gitignore` excludes `.env`, `secrets/`, `database/*.db`, `database/vault/`, `database/backups/`, `profile/master_profile.json`, `profile/master_resume.pdf`, `tracker/*.xlsx`, `output/*`, `logs/*`, and `browser_data/`.
- Action links use SHA-256 hashed single-use 72h tokens, rotated CSRF nonces, and strictly read-only GET handlers.
- Optional `DASHBOARD_AUTH_TOKEN` enforces Bearer / `X-API-Key` authentication if bound outside `127.0.0.1`.

See [SECURITY.md](SECURITY.md) and [docs/SECURITY.md](docs/SECURITY.md).

---

## 16. Known Limitations

- Local-first execution pauses (`OFFLINE_PAUSED`) while the PC is off or sleeping.
- CAPTCHA, reCAPTCHA, hCaptcha, MFA, and login walls require genuine human completion.
- Public Clever AI REST API is currently unavailable (`BLOCKED_EXTERNAL`); standalone Chrome automation depends on external site layout & user sign-in.
- Gmail API HTTP 200 acceptance does not guarantee downstream recipient inbox delivery.
- Not all third-party employer portals are supported; ATS layouts can change over time.
- Automated submission is verified on local Playwright HTML forms; live third-party ATS submission outcomes depend on employer-specific CAPTCHAs/questions/legal fields.

---

## 17. Testing

```powershell
# Run full synthetic & mocked regression suite (zero real employer submissions)
py -3.13 -m pytest -v --tb=short
```

All tests use temporary SQLite databases, mocked external APIs, and local HTML Playwright forms — never real employer submissions.

---

## 18. Troubleshooting

See [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) for verified fixes covering Gmail OAuth, PowerShell 5.1 UTF-8 BOM / stderr traps, Excel `WinError 5` locking, port `8787` conflicts, Task Scheduler elevation, Playwright Chromium, and expired action tokens.

---

## 19. Roadmap

- Optional PostgreSQL backend adapter for multi-node cloud deployment.
- Additional public ATS board connectors & JSON-LD parsing enhancements.
- Live authenticated session resumption helper UI for persistent Playwright CAPTCHA sessions.
- Official Clever AI REST API integration once publicly released.

---

## 20. Contributing & License

Contributions are welcome via feature branches and pull requests — see [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). Licensed under the **MIT License** — see [LICENSE](LICENSE).
