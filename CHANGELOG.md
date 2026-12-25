# Changelog

## v1.0.0 — 2026-12-25 (Initial Public Release)
- Multi-source public job discovery (Greenhouse, Lever, Ashby, Y Combinator, HN Who Is Hiring, direct JSON-LD, manual import) with `source_scan_logs`.
- Strict eligibility engine (`UNKNOWN` international work authorization guard) and explainable fit scoring.
- Tailored single-column ATS DOCX/PDF resume generation, cover letters, and factual validator blocking unverified skills.
- Standalone Chrome Playwright Clever AI integration plus PII-redacted Workbench UI (public Clever REST API remains unavailable).
- Playwright application engine with specialized Greenhouse, Lever, Ashby, Y Combinator, and FabricHQ adapters.
- Authorization policies: `MODE_1_PREPARE_ONLY` (safe public default), `MODE_2_BATCH_APPROVAL`, `MODE_3_AUTONOMOUS_AUTHORIZED`, and `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION`.
- Gmail OAuth 2.0 integration (`gmail.send` + optional `gmail.readonly`), strict employer-email classifier, and 8-state portal monitor.
- Secure human-intervention workflow with SHA-256 hashed single-use action tokens, rotated CSRF nonces, and strictly read-only GET pages (`007_action_tokens_and_interventions.sql`).
- Low-noise two-category email policy (`LOW_NOISE_TWO_CATEGORY`): consolidated human-intervention digests + 6-hour 8-sheet Excel progress reports.
- Atomic 8-sheet Excel tracker (`tracker/Job_Application_Tracker.xlsx`) and FastAPI local operational dashboard (`127.0.0.1:8787`).
- Zero-cost local-first Windows reliability: PID locks, SQLite execution leases, missed-window recovery, PowerShell 5.1 safe scripts, and secrets-excluded backups.
