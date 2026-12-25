# Security Policy

## Reporting a Vulnerability
Do **not** open a public GitHub issue for security vulnerabilities, exposed credentials, or token-handling defects. Report vulnerabilities privately via GitHub Security Advisories on the repository.

## Core Security Guarantees
- Secrets, OAuth client JSONs, encrypted Fernet vaults, browser profiles, resumes, Excel trackers, and SQLite databases are excluded via `.gitignore`.
- Action links use opaque 32-byte tokens stored **only as SHA-256 hashes**, 72-hour expiration, atomic single-use consumption, read-only GET handlers, and rotated CSRF nonces on POST.
- Optional `DASHBOARD_AUTH_TOKEN` protects `/api/*` when binding beyond `127.0.0.1`.
- CAPTCHAs, MFA challenges, login walls, NDAs, and unknown international work authorizations are never bypassed.

See [docs/SECURITY.md](docs/SECURITY.md) for the full threat model.
