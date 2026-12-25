# Automation Workflow

## Lifecycle Progression
```text
DISCOVERED -> ELIGIBLE / NOT_ELIGIBLE / REJECTED
           -> RESUME_GENERATED -> WAITING_FOR_CLEVER -> HUMANIZED / CONTENT_VALIDATED
           -> PREPARED / READY_FOR_SUBMISSION
           -> [Human Verification Branch if CAPTCHA / MFA / Login / Legal / Missing Info]
           -> SUBMITTING -> SUBMITTED / EMAIL_SENT / SUBMISSION_UNVERIFIED / APPLIED
           -> APPLICATION_RECEIVED -> UNDER_REVIEW -> SHORTLISTED -> ASSESSMENT_SCHEDULED
           -> INTERVIEW_SCHEDULED / GD_SCHEDULED -> OFFER_RECEIVED / REJECTED / WITHDRAWN / CLOSED
```

## Human Verification & Resumption Branch
1. Application hits CAPTCHA, reCAPTCHA, hCaptcha, MFA, expired login, legal declaration/NDA, or missing mandatory field.
2. Only that application pauses (`AWAITING_USER_INPUT`); persistent Playwright context is retained under `browser_data/ats_sessions/<app_id>` when `persist_browser_sessions: true`.
3. `ActionWorkflowManager` creates a `human_interventions` row, stores **only SHA-256 hashes** of opaque 32-byte single-use tokens (`action_tokens`), and sends a consolidated Gmail digest (`LOW_NOISE_TWO_CATEGORY`).
4. Candidate opens the official URL, completes the human-only action, then opens the localhost `/action/recheck?token=...` link:
   - `GET` is strictly **read-only** (safe against link scanners & email previews).
   - `POST` requires the single-use token + rotated CSRF nonce (`hmac.compare_digest`).
5. Recheck verifies **actual state** — a false completion claim stays `STILL_BLOCKED`; closed listings transition to `LISTING_UNAVAILABLE`; verified clearance transitions to `AUTHORIZED_RESUMPTION`.

## Clever AI Integration
- Uses standalone Google Chrome Playwright profile (`browser_data/clever_chrome_profile`, `channel="chrome"`) via `py -3.13 main.py clever-login` and `py -3.13 main.py clever-run`.
- Also provides a PII-redacted copy/paste **Clever AI Humanization Workbench** tab inside the local dashboard.
- Factual validator rejects any humanized output that introduces unverified skills or alters identity/dates/companies.
