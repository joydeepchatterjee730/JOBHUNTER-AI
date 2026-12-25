from __future__ import annotations

import base64
import json
import logging
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from core.logging_utils import get_logger
from core.security import SecretVault
from core.utils import utc_now_iso

GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_SEND_ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
DEFAULT_CLIENT_SECRETS_PATH = Path("secrets/google-oauth-client.json")
import os as _os
DEFAULT_EXPECTED_EMAIL = _os.environ.get("GMAIL_EXPECTED_EMAIL", "candidate@example.com")


def validate_desktop_oauth_client(client_secrets_path: Path) -> dict[str, Any]:
    """Validate Google Desktop OAuth client JSON structure WITHOUT returning or logging secrets."""
    path = Path(client_secrets_path)
    if not path.exists():
        return {"valid": False, "error": f"OAuth client file not found: {path}"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        return {"valid": False, "error": f"Failed to parse OAuth client JSON: {type(exc).__name__}"}

    if not isinstance(data, dict) or "installed" not in data or not isinstance(data["installed"], dict):
        return {
            "valid": False,
            "error": "JSON is not a Desktop ('installed') Google OAuth client configuration.",
        }
    inst = data["installed"]
    required = ("client_id", "auth_uri", "token_uri", "redirect_uris")
    missing = [k for k in required if not inst.get(k)]
    if missing:
        return {"valid": False, "error": f"Missing required Desktop OAuth keys: {', '.join(missing)}"}

    if "accounts.google.com" not in str(inst["auth_uri"]) or "oauth2.googleapis.com" not in str(inst["token_uri"]):
        return {"valid": False, "error": "OAuth URIs do not match official Google endpoints."}

    return {
        "valid": True,
        "client_type": "installed (Desktop)",
        "has_client_secret": bool(inst.get("client_secret")),
        "redirect_uri_count": len(inst.get("redirect_uris") or []),
    }


class GmailClient:
    """Official Google OAuth 2.0 Gmail API sender requesting ONLY `gmail.send` scope.

    Uses official `google-auth` and `google-auth-oauthlib` libraries directly against
    `POST https://gmail.googleapis.com/gmail/v1/users/me/messages/send` (no extra installs needed).

    Safety guarantees:
    - Requests strictly `https://www.googleapis.com/auth/gmail.send`.
    - Never prints or logs client secrets, access tokens, refresh tokens, or authorization codes.
    - Persists OAuth tokens inside Fernet-encrypted `SecretVault`.
    - Distinguishes definitive pre-send/HTTP-4xx failures (`retry_safe=True`) from uncertain
      network/timeout/HTTP-5xx errors after dispatch (`uncertain_outcome=True`, never blind-retried).
    """

    def __init__(
        self,
        *,
        client_secrets_path: Path = DEFAULT_CLIENT_SECRETS_PATH,
        vault_path: Path,
        expected_email: str = DEFAULT_EXPECTED_EMAIL,
        logs_dir: Path | None = None,
    ) -> None:
        self.client_secrets_path = Path(client_secrets_path)
        self.vault = SecretVault(vault_path)
        self.expected_email = expected_email.strip().lower()
        self.logger: logging.Logger = get_logger("application_engine.gmail", logs_dir)

    def _serialize_credentials(self, creds: Any, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "token": creds.token,
            "refresh_token": creds.refresh_token,
            "token_uri": creds.token_uri,
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
            "scopes": sorted(set(creds.scopes or [GMAIL_SEND_SCOPE])),
            "expiry": creds.expiry.isoformat() if getattr(creds, "expiry", None) else None,
            "expected_email": self.expected_email,
            "saved_at": utc_now_iso(),
        }
        if extra:
            payload.update(extra)
        return payload

    def _load_credentials(self) -> tuple[Any | None, dict[str, Any] | None]:
        stored = self.vault.load()
        if not stored or not stored.get("token"):
            return None, None
        from google.oauth2.credentials import Credentials

        expiry_dt = None
        if stored.get("expiry"):
            from datetime import datetime, timezone

            try:
                expiry_dt = datetime.fromisoformat(str(stored["expiry"]))
                if expiry_dt.tzinfo is not None:
                    # google-auth compares against naive UTC internally
                    expiry_dt = expiry_dt.astimezone(timezone.utc).replace(tzinfo=None)
            except ValueError:
                expiry_dt = None

        creds = Credentials(
            token=stored.get("token"),
            refresh_token=stored.get("refresh_token"),
            token_uri=stored.get("token_uri"),
            client_id=stored.get("client_id"),
            client_secret=stored.get("client_secret"),
            scopes=stored.get("scopes") or [GMAIL_SEND_SCOPE],
            expiry=expiry_dt,
        )
        return creds, stored

    def status(self) -> dict[str, Any]:
        client_check = validate_desktop_oauth_client(self.client_secrets_path)
        creds, stored = self._load_credentials()
        if not creds or not stored:
            return {
                "provider": "gmail_api",
                "client_config_valid": bool(client_check.get("valid")),
                "authenticated": False,
                "expected_email": self.expected_email,
                "requested_scopes": [GMAIL_SEND_SCOPE],
                "granted_scopes": [],
                "account_verification": "NOT_AUTHENTICATED",
                "status": "AWAITING_USER_AUTHORIZATION",
                "message": "Run `py -3.13 main.py gmail auth` to authorize Gmail send access.",
            }

        scopes = list(stored.get("scopes") or [])
        only_send_scope = set(scopes) == {GMAIL_SEND_SCOPE}
        expired = bool(getattr(creds, "expired", False))
        has_refresh = bool(creds.refresh_token)
        if expired and has_refresh:
            auth_status = "TOKEN_EXPIRED_REFRESH_AVAILABLE"
        elif expired:
            auth_status = "TOKEN_EXPIRED_REAUTH_REQUIRED"
        else:
            auth_status = "AUTHENTICATED"

        return {
            "provider": "gmail_api",
            "client_config_valid": bool(client_check.get("valid")),
            "authenticated": True,
            "expected_email": self.expected_email,
            "requested_scopes": [GMAIL_SEND_SCOPE],
            "granted_scopes": scopes,
            "strict_send_only_scope": only_send_scope,
            "has_readonly_scope": GMAIL_READONLY_SCOPE in scopes,
            "token_expired": expired,
            "has_refresh_token": has_refresh,
            "account_verification": (
                "READONLY_SCOPE_GRANTED (profile readable via Gmail API)"
                if GMAIL_READONLY_SCOPE in scopes
                else "UNVERIFIED_WITH_SEND_ONLY_SCOPE "
                "(Google users.getProfile requires gmail.readonly; confirm via test email to "
                f"{self.expected_email})"
            ),
            "last_test_email_sent_at": stored.get("last_test_email_sent_at"),
            "last_test_gmail_message_id": stored.get("last_test_gmail_message_id"),
            "status": auth_status,
        }

    def build_service(self) -> Any:
        """Build an authorized official googleapiclient Gmail v1 service (refreshes token if needed)."""
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build

        creds, stored = self._load_credentials()
        if not creds or not stored:
            raise RuntimeError("Gmail OAuth credentials missing. Run `py -3.13 main.py auth gmail`.")
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            self.vault.save(self._serialize_credentials(creds, extra={
                k: stored.get(k) for k in ("last_test_email_sent_at", "last_test_gmail_message_id")
            }))
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def interactive_login(self, port: int = 0, *, include_readonly: bool = False) -> dict[str, Any]:
        """Run official InstalledAppFlow Desktop OAuth requesting `gmail.send` (+ optional `gmail.readonly`)."""
        check = validate_desktop_oauth_client(self.client_secrets_path)
        if not check.get("valid"):
            return {"ok": False, "error": check.get("error")}

        from google_auth_oauthlib.flow import InstalledAppFlow

        req_scopes = [GMAIL_SEND_SCOPE] + ([GMAIL_READONLY_SCOPE] if include_readonly else [])
        flow = InstalledAppFlow.from_client_secrets_file(
            str(self.client_secrets_path),
            scopes=req_scopes,
        )
        self.logger.info(
            "Starting Gmail Desktop OAuth flow: scopes=%s login_hint=%s",
            req_scopes,
            self.expected_email,
        )
        creds = flow.run_local_server(
            host="127.0.0.1",
            port=port,
            authorization_prompt_message=f"Opening browser for Gmail OAuth (scopes: {', '.join(req_scopes)})...",
            success_message="JOBHUNTER AI Gmail authorization complete. You may close this tab.",
            open_browser=True,
            access_type="offline",
            prompt="consent",
            login_hint=self.expected_email,
        )

        granted = sorted(set(creds.scopes or []))
        if GMAIL_SEND_SCOPE not in granted:
            return {
                "ok": False,
                "error": f"Required scope {GMAIL_SEND_SCOPE} was not granted (granted={granted}).",
            }

        self.vault.save(
            self._serialize_credentials(
                creds,
                extra={
                    "account_verification": "UNVERIFIED_WITH_SEND_ONLY_SCOPE",
                    "authenticated_at": utc_now_iso(),
                },
            )
        )
        self.logger.info(
            "Gmail OAuth tokens persisted (encrypted): granted_scopes=%s has_refresh_token=%s",
            granted,
            bool(creds.refresh_token),
        )
        return {
            "ok": True,
            "granted_scopes": granted,
            "strict_send_only_scope": set(granted) == {GMAIL_SEND_SCOPE},
            "has_refresh_token": bool(creds.refresh_token),
            "expected_email": self.expected_email,
            "account_verification_note": (
                "Because ONLY gmail.send is requested, Gmail's profile lookup API is not accessible. "
                f"Run `py -3.13 main.py gmail test-self` and confirm receipt from {self.expected_email}."
            ),
        }

    def get_valid_credentials(self) -> tuple[Any, dict[str, Any]]:
        creds, stored = self._load_credentials()
        if not creds or not stored:
            raise RuntimeError("Gmail not authenticated. Run `py -3.13 main.py gmail auth`.")
        if creds.expired:
            if not creds.refresh_token:
                raise RuntimeError("Gmail token expired and no refresh token is stored. Re-run `main.py gmail auth`.")
            from google.auth.transport.requests import Request

            creds.refresh(Request())
            self.vault.save(self._serialize_credentials(creds, extra={
                "last_test_email_sent_at": stored.get("last_test_email_sent_at"),
                "last_test_gmail_message_id": stored.get("last_test_gmail_message_id"),
                "authenticated_at": stored.get("authenticated_at"),
            }))
            self.logger.info("Gmail OAuth access token refreshed successfully.")
        return creds, stored

    def _build_service(self, creds: Any) -> Any:
        from googleapiclient.discovery import build

        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def send_mime_message(
        self,
        message: EmailMessage,
        *,
        is_self_test: bool = False,
    ) -> dict[str, Any]:
        """Send an RFC 2822 EmailMessage via official Gmail API `users.messages.send(userId='me')`.

        Uses `googleapiclient.discovery.build('gmail', 'v1', ...)`.
        Returns:
          - On success with Gmail message id: `{"sent": True, "gmail_message_id": ..., ...}`
          - On HTTP 4xx before acceptance: `{"sent": False, "uncertain_outcome": False, "retry_safe": True, ...}`
          - On timeout / network error / HTTP 5xx: `{"sent": False, "uncertain_outcome": True, "retry_safe": False, ...}`
        """
        creds, stored = self.get_valid_credentials()
        from googleapiclient.errors import HttpError

        raw_b64 = base64.urlsafe_b64encode(bytes(message)).decode("ascii")
        try:
            service = self._build_service(creds)
            data = (
                service.users()
                .messages()
                .send(userId="me", body={"raw": raw_b64})
                .execute()
            )
        except HttpError as exc:
            status_code = int(getattr(exc.resp, "status", 0) or 0)
            err_msg = ""
            try:
                err_json = json.loads(exc.content.decode("utf-8", errors="ignore")) if exc.content else {}
                err_obj = err_json.get("error", {}) if isinstance(err_json, dict) else {}
                err_msg = str(err_obj.get("message") or err_obj.get("status") or "")
            except Exception:
                err_msg = ""
            if 400 <= status_code < 500:
                self.logger.warning(
                    "Gmail API rejected request: http_status=%s reason=%s",
                    status_code,
                    err_msg[:180],
                )
                return {
                    "sent": False,
                    "status": "FAILED",
                    "uncertain_outcome": False,
                    "retry_safe": True,
                    "http_status": status_code,
                    "error": err_msg or f"Gmail API HTTP {status_code}",
                }
            self.logger.warning("Gmail API server error (uncertain outcome): http_status=%s", status_code)
            return {
                "sent": False,
                "status": "SUBMISSION_UNVERIFIED",
                "uncertain_outcome": True,
                "retry_safe": False,
                "http_status": status_code,
                "error": f"Gmail API HTTP {status_code} (uncertain outcome): verify Sent folder before retrying.",
            }
        except Exception as exc:
            self.logger.warning("Gmail API send uncertain due to transport exception: %s", type(exc).__name__)
            return {
                "sent": False,
                "status": "SUBMISSION_UNVERIFIED",
                "uncertain_outcome": True,
                "retry_safe": False,
                "error": f"Uncertain send outcome ({type(exc).__name__}): check Gmail Sent folder before retrying.",
            }

        gmail_id = (data or {}).get("id") if isinstance(data, dict) else None
        thread_id = (data or {}).get("threadId") if isinstance(data, dict) else None
        if not gmail_id:
            return {
                "sent": False,
                "status": "SUBMISSION_UNVERIFIED",
                "uncertain_outcome": True,
                "retry_safe": False,
                "http_status": 200,
                "error": "Gmail returned success without message ID; verify Sent folder before retrying.",
            }
        sent_at = utc_now_iso()
        if is_self_test:
            updated = dict(stored)
            updated["last_test_email_sent_at"] = sent_at
            updated["last_test_gmail_message_id"] = gmail_id
            self.vault.save(updated)
        self.logger.info(
            "Gmail API send accepted: http_status=200 gmail_message_id=%s self_test=%s",
            gmail_id,
            is_self_test,
        )
        return {
            "sent": True,
            "status": "ACCEPTED_BY_GMAIL",
            "uncertain_outcome": False,
            "retry_safe": False,
            "http_status": 200,
            "gmail_message_id": gmail_id,
            "thread_id": thread_id,
            "label_ids": data.get("labelIds", []) if isinstance(data, dict) else [],
            "sent_at": sent_at,
        }

    def send_self_test(self) -> dict[str, Any]:
        """Send a minimal verification email strictly to the user's own Gmail address."""
        msg = EmailMessage()
        msg["From"] = self.expected_email
        msg["To"] = self.expected_email
        msg["Subject"] = "JOBHUNTER AI — Gmail API Send Test"
        msg.set_content(
            "This is a minimal self-test email from JOBHUNTER AI verifying official Gmail API "
            "(gmail.send scope only) integration. Confirm the From header matches "
            f"{self.expected_email}.\n\nTimestamp (UTC): {utc_now_iso()}\n"
        )
        res = self.send_mime_message(msg, is_self_test=True)
        res["recipient"] = self.expected_email
        return res
