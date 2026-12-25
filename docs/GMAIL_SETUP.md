# Gmail OAuth Setup Guide

JOBHUNTER AI uses Google's **official Gmail API** and Desktop OAuth 2.0 flow (`google-api-python-client`, `google-auth-oauthlib`). It does **not** use SMTP passwords or IMAP scraping.

## 1. Create Google Cloud OAuth Desktop Credentials
1. Open Google Cloud Console and create a project (no billing required for personal Gmail API usage within free quotas).
2. Enable **Gmail API**.
3. Configure **OAuth consent screen** (External → Testing, add your own Gmail address as a Test User).
4. Create **Credentials → OAuth client ID → Desktop app**.
5. Download the JSON file and save it locally at:
   ```text
   secrets/google-oauth-client.json
   ```
   *(Already excluded by `.gitignore` — never commit this file.)*

## 2. Authorize Locally
Set `GMAIL_EXPECTED_EMAIL=your-address@gmail.com` in `.env`, then run:

```powershell
# Send-only scope:
py -3.13 main.py auth gmail

# Send + read-only scope (recommended for inbox monitoring & Sent-folder verification):
py -3.13 main.py auth gmail --include-readonly

# Inspect status (never prints tokens):
py -3.13 main.py auth gmail-status
```

## 3. Scopes Requested
- `https://www.googleapis.com/auth/gmail.send` — outbound action digests, 6-hour Excel reports, and authorized email applications.
- `https://www.googleapis.com/auth/gmail.readonly` *(optional via `--include-readonly`)* — read-only employer reply monitoring and Sent-folder verification.

## 4. Test Self-Send
```powershell
py -3.13 main.py email test-send
```
Tokens are encrypted via Fernet inside `database/vault/gmail_tokens.enc` and refreshed automatically.

## 5. Honest Delivery Note
Gmail API HTTP `200` acceptance confirms Gmail accepted the message (`ACCEPTED_BY_GMAIL` / `EMAIL_SENT`), **not** downstream recipient inbox delivery.
