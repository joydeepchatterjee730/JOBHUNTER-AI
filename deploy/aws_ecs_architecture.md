# Cloud Deployment Guide (PC-Off Independence)

> **Status: `BLOCKED_EXTERNAL`** — Docker image and Compose scheduler stack are ready locally (`docker` CLI detected), but **no cloud CLI/credentials (`aws`, `gcloud`, `az`, `terraform`, `flyctl`) or billing approval** are configured. Live cloud deployment has **NOT** occurred.

## Recommended Cost-Conscious Architecture (Single Persistent VM)
- **Host:** 1× small Linux VM (e.g., AWS Lightsail / EC2 `t3.small`, Oracle Always-Free ARM, or Hetzner CX22) — keeps SQLite single-writer safe without paying for RDS immediately.
- **Containers:** `dashboard` (FastAPI bound to localhost / behind TLS reverse proxy or VPN) + `scheduler-worker` (`deploy/worker_scheduler.py` running `PT2H` discovery, `PT2H` Gmail/portal monitoring, and `PT6H` Excel email report in `Asia/Kolkata`).
- **Storage:** Persistent encrypted block volume for `database/jobs.db`, `output/`, `tracker/`, and nightly backup snapshot to S3 / Backblaze B2.
- **Multi-node future scale:** Migrate `database/jobs.db` to managed PostgreSQL before running >1 concurrent writer container.
- **Auth & Human Checkpoints:** Mount `secrets/google-oauth-client.json` and `database/vault/*.enc` read-only via host secrets manager; websites requiring interactive CAPTCHA / MFA / login / NDA continue pausing as `AWAITING_USER_INPUT` for human completion.

## Manual Deployment Steps (Run Only After Authorizing a Cloud Account)
1. Provision VM with Docker & Docker Compose and firewall port `8787` to private VPN / SSH tunnel only.
2. Copy repository (excluding `.env`, `secrets/`, `database/vault/`, `browser_data/`).
3. Transfer `.env`, `secrets/google-oauth-client.json`, `database/vault/*.enc`, and `database/jobs.db` securely via `scp`/Secrets Manager (never commit to Git).
4. Run `docker compose up -d --build`.
5. Verify heartbeat: `docker compose logs -f scheduler-worker` and check `logs/worker_heartbeat.txt`.
