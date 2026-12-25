# Configuration Reference

## Environment Variables (`.env`)

| Variable | Purpose | Default | Required | Sensitive |
|---|---|---|---|---|
| `TZ` | Timezone for 6-hour IST reporting windows | `Asia/Kolkata` | No | No |
| `EXECUTION_MODE` | Execution ownership mode (`LOCAL`, `CLOUD`, `CLOUD_WITH_LOCAL_FALLBACK`) | `LOCAL` | No | No |
| `DASHBOARD_HOST` | FastAPI bind host (keep `127.0.0.1` for local-only use) | `127.0.0.1` | No | No |
| `DASHBOARD_PORT` | FastAPI HTTP port | `8787` | No | No |
| `DASHBOARD_AUTH_TOKEN` | Bearer / `X-API-Key` token required on `/api/*` when set | *(unset)* | Only if non-loopback | **Yes** |
| `GMAIL_EXPECTED_EMAIL` | Your Gmail account used for OAuth verification, notifications & reports | `candidate@example.com` | For Gmail | Personal |
| `SIWC_TOKEN_VAULT_PATH` | Encrypted SIWC OAuth token vault path | `database/vault/siwc_tokens.enc` | No | **Yes (file)** |
| `JOBHUNTER_VAULT_KEY` | Optional Fernet encryption key (auto-generated if omitted) | *(auto)* | No | **Yes** |
| `OPENAI_API_KEY` | Optional OpenAI API key fallback | *(unset)* | No | **Yes** |
| `CLEVER_WIDGET_SNIPPET_PATH` | Optional local HTML file containing your official Clever widget embed | *(unset)* | No | No |

## YAML Files (`config/`)
- `sources.yaml`: Enabled public ATS boards (Greenhouse, Lever, Ashby) and feed toggles.
- `application_policy.yaml`: Authorization mode (`MODE_1_PREPARE_ONLY`, `MODE_2_BATCH_APPROVAL`, `MODE_3_AUTONOMOUS_AUTHORIZED`, `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION`), score threshold (`min_match_score`), caps (`max_submissions_per_run`, `max_submissions_per_day`), `hold_unknown_international_work_auth`, `persist_browser_sessions`, `allowed_ats_platforms`, and `email_automation`.
- `notification_policy.yaml`: `policy_mode: LOW_NOISE_TWO_CATEGORY`, consolidated digest settings, allowed email types, and suppressed routine event types.
- `answer_templates.yaml`: Candidate-approved reusable answers (all sensitive categories default blank).
- `job_roles.yaml`, `preferences.yaml`, `model_config.yaml`: Target role keywords, scheduling/discovery preferences, and AI provider preferences.
