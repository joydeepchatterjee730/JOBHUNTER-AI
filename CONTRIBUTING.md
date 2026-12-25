# Contributing to JOBHUNTER AI

Thank you for contributing!

## Development Setup
1. Fork and clone the repository.
2. Create a feature branch: `git checkout -b feat/your-feature`.
3. Run `powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1`.
4. Ensure `config/application_policy.yaml` stays `MODE_1_PREPARE_ONLY` in all PRs.

## Testing & Privacy Rules
- Run `pytest -v --tb=short` before submitting a PR.
- Use **only** synthetic data, temporary SQLite databases, mocked external APIs, and local HTML Playwright fixtures.
- **Never** commit real `.env` files, OAuth credentials, tokens, browser sessions, personal resumes, Excel trackers, or SQLite databases.
- On Windows PowerShell scripts (`.ps1`), keep files strictly ASCII-only (or UTF-8 with BOM) and validate using `[System.Management.Automation.Language.Parser]::ParseFile`.
