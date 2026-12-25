# Security & Privacy Architecture

## Threat Model & Controls
- **Zero cloud exposure:** Runs locally on Windows 11 with SQLite (`database/jobs.db`) and FastAPI bound to `127.0.0.1:8787`.
- **Optional remote auth guard:** Setting `DASHBOARD_AUTH_TOKEN` enforces constant-time (`secrets.compare_digest`) Bearer / `X-API-Key` auth on all `/api/*` endpoints.
- **Secret isolation:** OAuth client JSONs (`secrets/`), `.env`, and encrypted Fernet vaults (`database/vault/*.enc`) are excluded by `.gitignore`, Docker build context, and `main.py backup-all` ZIP archives.
- **Action-token hardening:** Opaque 32-byte random tokens stored **only as SHA-256 hashes**, 72-hour expiry, atomic single-use consumption (`BEGIN IMMEDIATE`), strictly read-only GET handlers (scanner/preview safe), and rotated per-token CSRF nonces verified via `hmac.compare_digest` on POST.
- **PII minimization:** `CleverWorkbench` redacts email, phone, and address strings prior to manual copy/paste into external widgets.
- **SQL injection defense:** Parameterized `?` queries everywhere plus strict column allowlists on dynamic updates.
- **Non-bypass policy:** Never bypasses CAPTCHAs, MFA, OTP, login walls, or NDAs.
