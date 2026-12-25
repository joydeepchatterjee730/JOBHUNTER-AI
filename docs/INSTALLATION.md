# Installation Guide (Windows 11)

## Prerequisites
- **Windows 11** (Windows PowerShell 5.1 or newer)
- **Python 3.13** (`py -3.13 --version`)
- **Git** (`git --version`)
- *(Optional)* Google Chrome installed for standalone Clever AI humanization
- *(Optional)* Google Cloud project with Gmail API enabled (see [GMAIL_SETUP.md](GMAIL_SETUP.md))

## Step-by-Step Setup

```powershell
# 1. Clone
git clone https://github.com/joydeepchatterjee730/JOBHUNTER-AI.git
cd JOBHUNTER-AI

# 2. Automated setup (.venv, requirements.txt, Playwright Chromium, fresh DB, health check)
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
```

Manual equivalent (if you prefer running each step yourself):

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
Copy-Item .env.example .env
Copy-Item profile\master_profile.example.json profile\master_profile.json
.\.venv\Scripts\python.exe main.py setup
.\.venv\Scripts\python.exe main.py health
```

## Configure Your Profile & Integrations
1. Edit `.env` with your `GMAIL_EXPECTED_EMAIL` (keep `DASHBOARD_HOST=127.0.0.1`).
2. Save your master resume to `profile/master_resume.pdf` and import it:
   ```powershell
   .\.venv\Scripts\python.exe main.py profile --resume profile\master_resume.pdf --github <your-github-username> --check
   ```
3. Configure Gmail OAuth following [GMAIL_SETUP.md](GMAIL_SETUP.md).
4. Optional OpenAI SIWC login: `.\.venv\Scripts\python.exe main.py auth siwc` (otherwise deterministic fallback runs locally).
5. Run a safe dry-run discovery and report validation:
   ```powershell
   .\.venv\Scripts\python.exe main.py search
   .\.venv\Scripts\python.exe main.py send-report --dry-run
   ```
6. Launch the dashboard:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\run_dashboard.ps1
   ```
   Open `http://127.0.0.1:8787`.

> The fresh repository defaults safely to **`MODE_1_PREPARE_ONLY`**. It will **not** submit applications until you explicitly change `config/application_policy.yaml`.
