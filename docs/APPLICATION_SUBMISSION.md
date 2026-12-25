# Application Submission & Authorization

## Authorization Modes (`config/application_policy.yaml`)
- **`MODE_1_PREPARE_ONLY`** *(default in public release)* — Prepares documents, fills forms for preview, stops before clicking Submit.
- **`MODE_2_BATCH_APPROVAL`** — Submits eligible applications only when explicitly approved as a batch (`--batch-approved`).
- **`MODE_3_AUTONOMOUS_AUTHORIZED`** — Legacy autonomous mode.
- **`AUTO_SUBMIT_WITH_HUMAN_VERIFICATION`** — Standing user authorization for routine eligible applications; pauses and sends an exceptional Gmail alert only for CAPTCHA/MFA/login/legal declarations/NDAs or missing mandatory personal answers.

## Mandatory Gates (Never Bypassed)
1. **Duplicate guard:** Never resubmits `APPLIED` (verified), `EMAIL_SENT`, `DELIVERY_CONFIRMED`, `SUBMITTING`, or `SUBMISSION_UNVERIFIED`.
2. **Eligibility & score:** `eligible == True` and `overall_score >= min_match_score` (default `70.0`).
3. **Work authorization:** Non-India onsite/hybrid roles remain held while `work_authorization == "UNKNOWN"`.
4. **Content validation & humanization:** `content_validated == True` and `humanization_status in {"HUMANIZED", "CLEVER_WIDGET_OUTPUT_USER_CONFIRMED"}`.
5. **ATS platform allowlist & daily cap:** Defaults to `greenhouse`, `lever`, `ashby`, `direct_career`, `local_test_form` (max `25/day`).
6. **Legal & human-only boundaries:** Never bypasses CAPTCHA/MFA/login walls or signs NDAs/contracts/opt-in marketing.

## Honest Status Distinctions
- `PREPARED` / `CONTENT_VALIDATED`: documents ready, not submitted.
- `EMAIL_SENT`: Gmail API HTTP `200` accepted (delivery not confirmed, **not** `APPLIED`).
- `SUBMISSION_UNVERIFIED`: submit clicked or send timed out without confirmation evidence.
- `APPLIED`: ATS confirmation page/reference verified (`submission_verified = 1`).
