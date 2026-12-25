from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
import urllib.parse
import uuid
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import jwt
from jwt import PyJWKClient

from ai_engine.providers.base import LLMProvider
from core.logging_utils import get_logger
from core.security import SecretVault

DYNAMIC_REGISTRATION_CLIENT_ID = "dynamic_agent_client"
PLAN_USAGE_REQUIRED_SCOPES = ("resource.invoke", "chatgpt.tokens.use.direct")
DEFAULT_SCOPES = [
    "openid",
    "profile",
    "email",
    "offline_access",
    "resource.invoke",
    "chatgpt.tokens.use.direct",
]
DEFAULT_RESOURCE = "https://api.openai.com/v1"
DEFAULT_AGENT_NAME_HINT = "JOBHUNTER AI"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate_pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def _is_valid_host_id(host_id: str) -> bool:
    if not host_id:
        return False
    if host_id.startswith("urn:uuid:"):
        try:
            uuid.UUID(host_id[len("urn:uuid:") :])
            return True
        except ValueError:
            return False
    return host_id.startswith("urn:ietf:params:oauth:jwk-thumbprint:")


def _format_client_id_type(client_id: str) -> str:
    if client_id == DYNAMIC_REGISTRATION_CLIENT_ID:
        return "dynamic_agent_client"
    if client_id.startswith("oaiapp_"):
        return "issued_client_id(oaiapp_*)"
    return "issued_client_id"


@dataclass
class AuthorizationRequest:
    url: str
    redirect_uri: str
    client_id_sent: str
    is_initial_registration: bool
    state: str
    nonce: str
    code_verifier: str
    code_challenge: str
    scopes: list[str]
    resource: str
    host_id: str
    param_names: list[str]


def validate_id_token(
    id_token: str,
    *,
    issuer: str,
    expected_audience: str,
    expected_nonce: str,
    jwks_uri: str,
    jwk_client: Any | None = None,
    signing_key: Any | None = None,
) -> dict[str, Any]:
    """Validate OIDC ID token signature, issuer, audience, expiration, and nonce.

    Never accepts unverified JWT payloads.
    """
    if not id_token:
        return {"valid": False, "error": "Missing id_token in token response."}
    try:
        key = signing_key
        if key is None:
            client = jwk_client or PyJWKClient(jwks_uri)
            key = client.get_signing_key_from_jwt(id_token).key

        claims = jwt.decode(
            id_token,
            key=key,
            algorithms=["RS256", "RS384", "RS512", "ES256", "ES384", "ES512"],
            audience=expected_audience,
            issuer=issuer.rstrip("/"),
            options={"require": ["iss", "aud", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError:
        return {"valid": False, "error": "ID token has expired."}
    except jwt.InvalidIssuerError:
        return {"valid": False, "error": "ID token issuer mismatch."}
    except jwt.InvalidAudienceError:
        return {"valid": False, "error": "ID token audience mismatch."}
    except jwt.InvalidSignatureError:
        return {"valid": False, "error": "ID token signature verification failed."}
    except Exception as exc:
        return {"valid": False, "error": f"ID token validation error: {type(exc).__name__}: {exc}"}

    token_nonce = str(claims.get("nonce") or "")
    if not token_nonce or not secrets.compare_digest(token_nonce, expected_nonce):
        return {"valid": False, "error": "ID token nonce mismatch."}

    return {
        "valid": True,
        "claims": {
            "sub": claims.get("sub"),
            "email": claims.get("email"),
            "email_verified": claims.get("email_verified"),
            "name": claims.get("name"),
            "iss": claims.get("iss"),
            "aud": claims.get("aud"),
            "exp": claims.get("exp"),
        },
    }


def evaluate_granted_scopes(raw_scope: str | None) -> dict[str, Any]:
    """Inspect granted OAuth scopes without assuming plan usage is enabled."""
    scopes = sorted({s.strip() for s in (raw_scope or "").split() if s.strip()})
    scope_set = set(scopes)
    has_identity = "openid" in scope_set
    has_offline = "offline_access" in scope_set
    missing_plan_scopes = [s for s in PLAN_USAGE_REQUIRED_SCOPES if s not in scope_set]
    plan_usage_enabled = len(missing_plan_scopes) == 0
    return {
        "granted_scopes": scopes,
        "identity_scope_granted": has_identity,
        "offline_access_granted": has_offline,
        "plan_usage_enabled": plan_usage_enabled,
        "missing_plan_scopes": missing_plan_scopes,
    }


class SIWCProvider(LLMProvider):
    """Official Sign in with ChatGPT (SIWC) open-source registration & token-sharing client.

    Follows:
    - https://developers.openai.com/siwc/token-sharing-open-source/sign-in
    - https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt

    Safety guarantees:
    - Never extracts browser cookies or automates consumer ChatGPT web UI.
    - First registration uses `client_id=dynamic_agent_client` + `agent_name_hint` + `ext_agent_host_id` (`urn:uuid:...`).
    - Saves and reuses the issued `client_id` returned in the callback; never keeps `dynamic_agent_client`.
    - Starts loopback callback listener BEFORE opening the browser and reuses the exact bound `redirect_uri`.
    - Validates `state`, `id_token` (signature, iss, aud, exp, nonce), and inspects returned granted scopes.
    - Never logs authorization codes, access tokens, refresh tokens, ID tokens, PKCE verifiers, or secrets.
    """

    provider_name = "siwc"

    def __init__(self, vault_path: Path, cfg: dict[str, Any], logs_dir: Path | None = None) -> None:
        self.cfg = cfg or {}
        self.vault = SecretVault(vault_path)
        self.host_state_path = Path(vault_path).parent / "chatgpt_host.json"
        self.logger: logging.Logger = get_logger("ai_engine.siwc", logs_dir)
        self.issuer = str(self.cfg.get("issuer", "https://auth.openai.com")).rstrip("/")
        self.discovery_url = str(
            self.cfg.get("discovery_url", f"{self.issuer}/.well-known/openid-configuration")
        )
        self.authorize_endpoint = str(
            self.cfg.get("authorize_endpoint", f"{self.issuer}/api/accounts/authorize")
        )
        self.token_endpoint = str(
            self.cfg.get("token_endpoint", f"{self.issuer}/api/accounts/oauth/token")
        )
        self.jwks_uri = str(
            self.cfg.get("jwks_uri", f"{self.issuer}/.well-known/jwks.json")
        )
        self.models_endpoint = str(
            self.cfg.get("models_endpoint", "https://api.openai.com/v1/models")
        )
        self.responses_endpoint = str(
            self.cfg.get("responses_endpoint", "https://api.openai.com/v1/responses")
        )
        self.resource = str(self.cfg.get("resource", DEFAULT_RESOURCE))
        self.agent_name_hint = str(self.cfg.get("agent_name_hint", DEFAULT_AGENT_NAME_HINT))
        self.registration_client_id = str(
            self.cfg.get("registration_client_id", DYNAMIC_REGISTRATION_CLIENT_ID)
        )
        configured_scopes = list(self.cfg.get("scopes", DEFAULT_SCOPES))
        # Ensure required open-source token-sharing scopes are present
        for req in DEFAULT_SCOPES:
            if req not in configured_scopes:
                configured_scopes.append(req)
        self.scopes = configured_scopes
        self.redirect_host = str(self.cfg.get("redirect_host", "127.0.0.1"))
        self.redirect_port = int(self.cfg.get("redirect_port", 1455))
        self.redirect_path = str(self.cfg.get("redirect_path", "/auth/callback"))
        if not self.redirect_path.startswith("/"):
            self.redirect_path = "/" + self.redirect_path

    # --- Host identity & issued client_id persistence ---
    def _load_host_state(self) -> dict[str, Any]:
        if not self.host_state_path.exists():
            return {}
        try:
            data = json.loads(self.host_state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    def _save_host_state(self, state: dict[str, Any]) -> None:
        self.host_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.host_state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")

    def get_or_create_host_id(self) -> str:
        """Persist a spec-compliant `urn:uuid:<uuid4>` ext_agent_host_id.

        Migrates legacy invalid formats (e.g., `jobhunter-...`) automatically.
        """
        state = self._load_host_state()
        current = str(state.get("ext_agent_host_id") or "")
        if _is_valid_host_id(current):
            return current
        new_host_id = f"urn:uuid:{uuid.uuid4()}"
        if current:
            self.logger.info(
                "Migrating legacy invalid ext_agent_host_id format to spec-compliant urn:uuid:<uuid4>."
            )
            state["legacy_host_id_migrated"] = True
        state["ext_agent_host_id"] = new_host_id
        # Clear any client_id bound to an invalid host_id format
        if current and state.get("issued_client_id"):
            state.pop("issued_client_id", None)
        self._save_host_state(state)
        return new_host_id

    def get_issued_client_id(self) -> str | None:
        state = self._load_host_state()
        cid = str(state.get("issued_client_id") or "").strip()
        if not cid or cid == DYNAMIC_REGISTRATION_CLIENT_ID:
            return None
        return cid

    def save_issued_client_id(self, client_id: str) -> None:
        cid = (client_id or "").strip()
        if not cid or cid == DYNAMIC_REGISTRATION_CLIENT_ID:
            raise ValueError("Refusing to persist dynamic_agent_client or empty value as issued client_id.")
        state = self._load_host_state()
        state["ext_agent_host_id"] = self.get_or_create_host_id()
        state["issued_client_id"] = cid
        state["registered_at"] = time.time()
        self._save_host_state(state)

    def reset_registration(self) -> None:
        """Clear saved issued_client_id and tokens so the next login performs fresh registration."""
        state = self._load_host_state()
        state.pop("issued_client_id", None)
        state.pop("registered_at", None)
        self._save_host_state(state)
        self.vault.clear()

    def discover_oidc_metadata(self) -> dict[str, Any]:
        """Refresh OIDC endpoints from the official discovery document when reachable."""
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(self.discovery_url)
                if resp.status_code != 200:
                    return {"ok": False, "error": f"Discovery HTTP {resp.status_code}"}
                meta = resp.json()
                if meta.get("issuer"):
                    self.issuer = str(meta["issuer"]).rstrip("/")
                if meta.get("authorization_endpoint"):
                    self.authorize_endpoint = str(meta["authorization_endpoint"])
                if meta.get("token_endpoint"):
                    self.token_endpoint = str(meta["token_endpoint"])
                if meta.get("jwks_uri"):
                    self.jwks_uri = str(meta["jwks_uri"])
                return {
                    "ok": True,
                    "issuer": self.issuer,
                    "authorization_endpoint": self.authorize_endpoint,
                    "token_endpoint": self.token_endpoint,
                    "jwks_uri": self.jwks_uri,
                }
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # --- Status & availability ---
    def is_available(self) -> bool:
        if not self.cfg.get("enabled", True):
            return False
        tokens = self.vault.load()
        if not tokens or not tokens.get("access_token"):
            return False
        # Only report SIWC available for inference when plan-usage scopes were actually granted
        return bool(tokens.get("plan_usage_enabled", False))

    def status(self) -> dict[str, Any]:
        host_state = self._load_host_state()
        host_id = str(host_state.get("ext_agent_host_id") or "")
        issued_cid = self.get_issued_client_id()
        tokens = self.vault.load()

        base_info = {
            "provider": self.provider_name,
            "authorize_endpoint": self.authorize_endpoint,
            "token_endpoint": self.token_endpoint,
            "resource": self.resource,
            "requested_scopes": list(self.scopes),
            "host_id_format": "urn:uuid" if host_id.startswith("urn:uuid:") else ("legacy_invalid" if host_id else "not_initialized"),
            "issued_client_id_saved": bool(issued_cid),
            "client_id_type": _format_client_id_type(issued_cid) if issued_cid else "dynamic_agent_client",
        }
        if not tokens or not tokens.get("access_token"):
            return {
                **base_info,
                "authenticated": False,
                "identity_authenticated": False,
                "plan_usage_enabled": False,
                "granted_scopes": [],
                "status": "AWAITING_USER_AUTHORIZATION",
                "message": "Run `py -3.13 main.py auth siwc` with an eligible ChatGPT Plus/Pro account.",
                "billing": "Uses ChatGPT Plus/Pro plan allowance ONLY when eligible and plan scopes are granted.",
            }

        expires_at = float(tokens.get("expires_at", 0))
        expired = expires_at > 0 and time.time() >= expires_at
        plan_enabled = bool(tokens.get("plan_usage_enabled", False))
        identity_ok = bool(tokens.get("identity_authenticated", False))
        if expired:
            status_str = "TOKEN_EXPIRED_NEEDS_REFRESH"
        elif identity_ok and plan_enabled:
            status_str = "CONNECTED"
        elif identity_ok and not plan_enabled:
            status_str = "IDENTITY_ONLY_PLAN_USAGE_NOT_GRANTED"
        else:
            status_str = "CONNECTED_UNVERIFIED_IDENTITY"

        return {
            **base_info,
            "authenticated": True,
            "identity_authenticated": identity_ok,
            "plan_usage_enabled": plan_enabled,
            "granted_scopes": tokens.get("granted_scopes", []),
            "token_expired": expired,
            "status": status_str,
            "email": tokens.get("email"),
            "billing": (
                "ChatGPT plan usage scopes granted (plan caps apply)."
                if plan_enabled
                else "Plan usage scopes NOT granted; inference requires eligible Plus/Pro plan or OPENAI_API_KEY."
            ),
        }

    # --- Authorization URL construction ---
    def build_authorization_request(
        self,
        redirect_uri: str,
        *,
        force_initial_registration: bool = False,
    ) -> AuthorizationRequest:
        host_id = self.get_or_create_host_id()
        issued_cid = None if force_initial_registration else self.get_issued_client_id()
        is_initial = issued_cid is None
        client_id = self.registration_client_id if is_initial else str(issued_cid)

        verifier, challenge = generate_pkce_pair()
        state = _b64url(secrets.token_bytes(24))
        nonce = _b64url(secrets.token_bytes(24))

        params: dict[str, str] = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(self.scopes),
            "resource": self.resource,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "ext_agent_host_id": host_id,
        }
        if is_initial:
            params["agent_name_hint"] = self.agent_name_hint

        url = f"{self.authorize_endpoint}?{urllib.parse.urlencode(params)}"
        return AuthorizationRequest(
            url=url,
            redirect_uri=redirect_uri,
            client_id_sent=client_id,
            is_initial_registration=is_initial,
            state=state,
            nonce=nonce,
            code_verifier=verifier,
            code_challenge=challenge,
            scopes=list(self.scopes),
            resource=self.resource,
            host_id=host_id,
            param_names=list(params.keys()),
        )

    def build_authorization_url(self, redirect_uri: str | None = None) -> tuple[str, str, str]:
        """Backwards-compatible helper returning (url, code_verifier, state)."""
        ru = redirect_uri or f"http://{self.redirect_host}:{self.redirect_port}{self.redirect_path}"
        req = self.build_authorization_request(ru)
        return req.url, req.code_verifier, req.state

    # --- Loopback callback server ---
    def _bind_callback_server(self, handler_cls: type[BaseHTTPRequestHandler]) -> tuple[HTTPServer, str]:
        try:
            server = HTTPServer((self.redirect_host, self.redirect_port), handler_cls)
        except OSError:
            # Port busy -> bind an OS-assigned available loopback port
            server = HTTPServer((self.redirect_host, 0), handler_cls)
        bound_port = server.server_address[1]
        redirect_uri = f"http://{self.redirect_host}:{bound_port}{self.redirect_path}"
        return server, redirect_uri

    def process_callback_params(
        self,
        qs: dict[str, list[str]],
        auth_req: AuthorizationRequest,
    ) -> dict[str, Any]:
        """Validate callback query params and distinguish initial registration from re-auth."""
        received_keys = sorted(qs.keys())
        error = (qs.get("error") or [""])[0]
        error_desc = (qs.get("error_description") or [""])[0]
        returned_state = (qs.get("state") or [""])[0]
        returned_code = (qs.get("code") or [""])[0]
        returned_client_id = (qs.get("client_id") or [""])[0].strip()

        self.logger.info(
            "SIWC callback received: param_names=%s has_error=%s has_code=%s has_client_id=%s",
            received_keys,
            bool(error),
            bool(returned_code),
            bool(returned_client_id),
        )

        if error:
            return {
                "ok": False,
                "stage": "callback",
                "error": error,
                "error_description": error_desc,
                "received_param_names": received_keys,
            }

        if not returned_state or not secrets.compare_digest(returned_state, auth_req.state):
            return {
                "ok": False,
                "stage": "callback",
                "error": "invalid_state",
                "error_description": "OAuth state parameter missing or did not match request.",
            }

        if not returned_code:
            return {
                "ok": False,
                "stage": "callback",
                "error": "missing_code",
                "error_description": "Callback did not include an authorization code.",
            }

        if auth_req.is_initial_registration:
            if not returned_client_id or returned_client_id == DYNAMIC_REGISTRATION_CLIENT_ID:
                return {
                    "ok": False,
                    "stage": "callback",
                    "error": "missing_issued_client_id",
                    "error_description": (
                        "Initial dynamic registration callback did not return an issued client_id "
                        "(refusing to retain dynamic_agent_client)."
                    ),
                }
            effective_client_id = returned_client_id
            self.save_issued_client_id(effective_client_id)
        else:
            effective_client_id = returned_client_id or auth_req.client_id_sent
            if returned_client_id and returned_client_id != auth_req.client_id_sent:
                if returned_client_id != DYNAMIC_REGISTRATION_CLIENT_ID:
                    self.save_issued_client_id(returned_client_id)

        return {
            "ok": True,
            "code": returned_code,
            "effective_client_id": effective_client_id,
            "issued_client_id_saved": True,
        }

    def interactive_login(
        self,
        timeout_seconds: int = 240,
        force_reregister: bool = False,
        open_browser: bool = True,
    ) -> dict[str, Any]:
        """Execute full SIWC flow: bind listener -> build URL -> open browser -> callback -> token -> validate."""
        if force_reregister:
            self.reset_registration()

        # Refresh OIDC metadata from discovery document if reachable
        disc = self.discover_oidc_metadata()
        self.logger.info("SIWC OIDC discovery: ok=%s issuer=%s", disc.get("ok"), self.issuer)

        callback_done = threading.Event()
        callback_qs: dict[str, list[str]] = {}
        expected_path = self.redirect_path

        class _CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != expected_path:
                    # Ignore browser side requests such as /favicon.ico
                    self.send_response(404)
                    self.end_headers()
                    return
                callback_qs.update(urllib.parse.parse_qs(parsed.query))
                has_err = bool(callback_qs.get("error"))
                body = (
                    b"<h3>JOBHUNTER AI authorization returned an error. Return to the terminal for details.</h3>"
                    if has_err
                    else b"<h3>JOBHUNTER AI authorization received. You may close this tab and return to the terminal.</h3>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
                callback_done.set()

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        # 1. Start callback listener BEFORE opening the browser
        server, redirect_uri = self._bind_callback_server(_CallbackHandler)
        server.timeout = 1.0

        def _serve() -> None:
            deadline = time.time() + timeout_seconds
            while not callback_done.is_set() and time.time() < deadline:
                server.handle_request()

        listener_thread = threading.Thread(target=_serve, daemon=True)
        listener_thread.start()

        try:
            # 2. Build authorization request using EXACT bound redirect_uri
            auth_req = self.build_authorization_request(
                redirect_uri,
                force_initial_registration=force_reregister,
            )
            self.logger.info(
                "SIWC authorize start: endpoint=%s params=%s redirect_uri=%s client_id_type=%s "
                "initial_registration=%s host_id_format=urn:uuid scopes=%s resource=%s",
                self.authorize_endpoint,
                auth_req.param_names,
                auth_req.redirect_uri,
                _format_client_id_type(auth_req.client_id_sent),
                auth_req.is_initial_registration,
                auth_req.scopes,
                auth_req.resource,
            )

            print("\n=== OpenAI Sign in with ChatGPT (SIWC) ===")
            print(f"Authorize endpoint : {self.authorize_endpoint}")
            print(f"Mode               : {'Initial dynamic registration' if auth_req.is_initial_registration else 'Returning client re-auth'}")
            print(f"Client ID type     : {_format_client_id_type(auth_req.client_id_sent)}")
            print(f"Redirect URI       : {auth_req.redirect_uri}")
            print(f"Requested scopes   : {' '.join(auth_req.scopes)}")
            print(f"Resource           : {auth_req.resource}")
            print(f"Parameter names    : {', '.join(auth_req.param_names)}")
            print("Callback listener is READY. Opening browser...\n")

            if open_browser:
                webbrowser.open(auth_req.url)

            if not callback_done.wait(timeout=timeout_seconds):
                return {
                    "ok": False,
                    "stage": "callback",
                    "error": "timeout",
                    "error_description": f"No callback received at {redirect_uri} within {timeout_seconds}s.",
                    "redirect_uri": redirect_uri,
                    "authorize_endpoint": self.authorize_endpoint,
                    "param_names": auth_req.param_names,
                }
        finally:
            callback_done.set()
            server.server_close()
            listener_thread.join(timeout=2.0)

        # 3. Validate callback & persist issued client_id
        cb = self.process_callback_params(callback_qs, auth_req)
        if not cb.get("ok"):
            return {
                **cb,
                "redirect_uri": auth_req.redirect_uri,
                "authorize_endpoint": self.authorize_endpoint,
                "param_names": auth_req.param_names,
            }

        # 4. Exchange code using issued client_id, exact original verifier, redirect_uri, and resource
        return self.exchange_code(
            code=cb["code"],
            code_verifier=auth_req.code_verifier,
            redirect_uri=auth_req.redirect_uri,
            client_id=cb["effective_client_id"],
            expected_nonce=auth_req.nonce,
        )

    def exchange_code(
        self,
        code: str,
        code_verifier: str,
        redirect_uri: str | None = None,
        client_id: str | None = None,
        expected_nonce: str | None = None,
        jwk_client: Any | None = None,
        signing_key: Any | None = None,
    ) -> dict[str, Any]:
        eff_client_id = client_id or self.get_issued_client_id()
        if not eff_client_id or eff_client_id == DYNAMIC_REGISTRATION_CLIENT_ID:
            return {
                "ok": False,
                "stage": "token_exchange",
                "error": "invalid_client_id",
                "error_description": "Token exchange requires the issued client_id (not dynamic_agent_client).",
            }
        eff_redirect = redirect_uri or f"http://{self.redirect_host}:{self.redirect_port}{self.redirect_path}"

        form_data = {
            "grant_type": "authorization_code",
            "client_id": eff_client_id,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": eff_redirect,
            "resource": self.resource,
        }
        self.logger.info(
            "SIWC token exchange start: endpoint=%s client_id_type=%s redirect_uri=%s resource=%s params=%s",
            self.token_endpoint,
            _format_client_id_type(eff_client_id),
            eff_redirect,
            self.resource,
            sorted(form_data.keys()),
        )

        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                self.token_endpoint,
                data=form_data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )

        if resp.status_code != 200:
            err_body = ""
            try:
                err_json = resp.json()
                err_body = str(err_json.get("error_description") or err_json.get("error") or "")
            except Exception:
                err_body = ""
            self.logger.warning(
                "SIWC token exchange failed: http_status=%s error=%s",
                resp.status_code,
                err_body[:200],
            )
            return {
                "ok": False,
                "stage": "token_exchange",
                "http_status": resp.status_code,
                "error": err_body or f"Token exchange failed (HTTP {resp.status_code})",
            }

        payload = resp.json()
        raw_scope = str(payload.get("scope") or "")
        scope_info = evaluate_granted_scopes(raw_scope)

        # Validate ID token when returned (signature, issuer, audience, expiration, nonce)
        id_token_result: dict[str, Any] = {"valid": False, "error": "No id_token returned."}
        if payload.get("id_token") and expected_nonce:
            id_token_result = validate_id_token(
                str(payload["id_token"]),
                issuer=self.issuer,
                expected_audience=eff_client_id,
                expected_nonce=expected_nonce,
                jwks_uri=self.jwks_uri,
                jwk_client=jwk_client,
                signing_key=signing_key,
            )
        elif payload.get("id_token") and not expected_nonce:
            id_token_result = {"valid": False, "error": "Missing expected nonce for ID token validation."}

        if not id_token_result.get("valid"):
            self.logger.warning(
                "SIWC ID token validation failed: %s", id_token_result.get("error")
            )
            return {
                "ok": False,
                "stage": "id_token_validation",
                "error": id_token_result.get("error"),
                "granted_scopes": scope_info["granted_scopes"],
                "plan_usage_enabled": scope_info["plan_usage_enabled"],
            }

        expires_in = float(payload.get("expires_in", 3600))
        claims = id_token_result.get("claims") or {}
        vault_record = {
            "access_token": payload.get("access_token"),
            "refresh_token": payload.get("refresh_token"),
            "id_token": payload.get("id_token"),
            "token_type": payload.get("token_type", "Bearer"),
            "expires_in": expires_in,
            "expires_at": time.time() + expires_in - 60,
            "issued_client_id": eff_client_id,
            "resource": self.resource,
            "granted_scopes": scope_info["granted_scopes"],
            "identity_authenticated": True,
            "plan_usage_enabled": scope_info["plan_usage_enabled"],
            "missing_plan_scopes": scope_info["missing_plan_scopes"],
            "sub": claims.get("sub"),
            "email": claims.get("email"),
            "authenticated_at": time.time(),
        }
        self.vault.save(vault_record)

        self.logger.info(
            "SIWC token exchange succeeded: http_status=200 id_token_valid=True "
            "granted_scopes=%s plan_usage_enabled=%s missing_plan_scopes=%s",
            scope_info["granted_scopes"],
            scope_info["plan_usage_enabled"],
            scope_info["missing_plan_scopes"],
        )

        return {
            "ok": True,
            "stage": "completed",
            "status": (
                "CONNECTED"
                if scope_info["plan_usage_enabled"]
                else "IDENTITY_ONLY_PLAN_USAGE_NOT_GRANTED"
            ),
            "identity_authenticated": True,
            "plan_usage_enabled": scope_info["plan_usage_enabled"],
            "granted_scopes": scope_info["granted_scopes"],
            "missing_plan_scopes": scope_info["missing_plan_scopes"],
            "client_id_type": _format_client_id_type(eff_client_id),
            "expires_in": expires_in,
            "email": claims.get("email"),
        }

    # --- Token refresh & inference ---
    def refresh_access_token(self) -> dict[str, Any]:
        tokens = self.vault.load()
        if not tokens or not tokens.get("refresh_token"):
            return {"ok": False, "error": "No refresh token available."}
        client_id = tokens.get("issued_client_id") or self.get_issued_client_id()
        if not client_id or client_id == DYNAMIC_REGISTRATION_CLIENT_ID:
            return {"ok": False, "error": "Missing issued client_id for token refresh."}

        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                self.token_endpoint,
                data={
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": tokens["refresh_token"],
                    "resource": self.resource,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        if resp.status_code != 200:
            self.logger.warning("SIWC token refresh failed: http_status=%s", resp.status_code)
            return {"ok": False, "http_status": resp.status_code, "error": "Refresh token rejected."}

        refreshed = resp.json()
        expires_in = float(refreshed.get("expires_in", 3600))
        scope_str = str(refreshed.get("scope") or " ".join(tokens.get("granted_scopes", [])))
        scope_info = evaluate_granted_scopes(scope_str)
        updated = dict(tokens)
        updated.update({
            "access_token": refreshed.get("access_token", tokens.get("access_token")),
            "refresh_token": refreshed.get("refresh_token", tokens.get("refresh_token")),
            "expires_in": expires_in,
            "expires_at": time.time() + expires_in - 60,
            "granted_scopes": scope_info["granted_scopes"],
            "plan_usage_enabled": scope_info["plan_usage_enabled"],
            "missing_plan_scopes": scope_info["missing_plan_scopes"],
        })
        self.vault.save(updated)
        self.logger.info("SIWC token refresh succeeded: plan_usage_enabled=%s", scope_info["plan_usage_enabled"])
        return {"ok": True, "expires_in": expires_in, "plan_usage_enabled": scope_info["plan_usage_enabled"]}

    def _get_access_token(self) -> str:
        tokens = self.vault.load()
        if not tokens or not tokens.get("access_token"):
            raise RuntimeError("SIWC not authenticated. Run `py -3.13 main.py auth siwc`.")
        if not tokens.get("plan_usage_enabled", False):
            raise RuntimeError(
                "SIWC identity succeeded, but ChatGPT plan usage scopes "
                f"({', '.join(PLAN_USAGE_REQUIRED_SCOPES)}) were NOT granted. "
                "Your subscription may not be eligible for token sharing; use OPENAI_API_KEY instead."
            )
        expires_at = float(tokens.get("expires_at", 0))
        if expires_at > 0 and time.time() >= expires_at and tokens.get("refresh_token"):
            res = self.refresh_access_token()
            if not res.get("ok"):
                raise RuntimeError(f"SIWC token refresh failed: {res.get('error')}")
            tokens = self.vault.load() or {}
        return str(tokens["access_token"])

    def list_models(self) -> list[str]:
        token = self._get_access_token()
        with httpx.Client(timeout=20.0) as client:
            r = client.get(self.models_endpoint, headers={"Authorization": f"Bearer {token}"})
            if r.status_code != 200:
                self.logger.warning("SIWC /v1/models failed: http_status=%s", r.status_code)
                return []
            payload = r.json()
            # SIWC returns {"models": [{"slug": ..., "visibility": "list"|"hide"}]}
            # Standard OpenAI API returns {"data": [{"id": ...}]}
            items = payload.get("models") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                items = payload.get("data", []) if isinstance(payload, dict) else []
            visible: list[str] = []
            for m in items:
                if not isinstance(m, dict):
                    continue
                if m.get("visibility", "list") != "list":
                    continue
                model_id = m.get("slug") or m.get("id")
                if model_id:
                    visible.append(str(model_id))
            return sorted(set(visible))

    def _pick_model(self, requested: str | None) -> str:
        if requested:
            return requested
        available = self.list_models()
        if not available:
            raise RuntimeError("No visible models returned by SIWC /v1/models.")
        for fam in self.cfg.get("preferred_model_families", []):
            for model_id in available:
                if model_id.startswith(fam):
                    return model_id
        return available[0]

    @staticmethod
    def _parse_api_error(status_code: int, body: str) -> str:
        code = ""
        message = ""
        try:
            parsed = json.loads(body)
            err = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(err, dict):
                code = str(err.get("code") or err.get("type") or "")
                message = str(err.get("message") or "")
        except (ValueError, TypeError):
            message = body[:250]

        if code == "subscription_sharing_usage_limit_exceeded" or status_code == 429:
            return (
                f"SIWC usage limit reached (HTTP {status_code}, code={code or 'rate_limit'}): "
                f"{message or 'ChatGPT subscription sharing allowance exceeded.'}"
            )
        return f"SIWC Responses API error HTTP {status_code}" + (
            f" (code={code}): {message}" if code or message else ""
        )

    def generate_text(
        self,
        prompt: str,
        system_prompt: str = "",
        model: str | None = None,
        temperature: float = 0.2,
    ) -> tuple[str, dict[str, Any]]:
        token = self._get_access_token()
        chosen_model = self._pick_model(model)
        inp: list[dict[str, Any]] = []
        if system_prompt:
            inp.append({"role": "system", "content": system_prompt})
        inp.append({"role": "user", "content": prompt})

        payload = {
            "model": chosen_model,
            "input": inp,
            "store": False,
            "stream": True,
        }
        chunks: list[str] = []
        returned_model: str | None = None
        response_id: str | None = None
        total_tokens = 0
        input_tokens = 0
        output_tokens = 0
        stream_error: str | None = None

        with httpx.Client(timeout=90.0) as client:
            with client.stream(
                "POST",
                self.responses_endpoint,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=payload,
            ) as resp:
                if resp.status_code != 200:
                    body = resp.read().decode("utf-8", errors="ignore")[:500]
                    err_msg = self._parse_api_error(resp.status_code, body)
                    self.logger.warning(err_msg)
                    raise RuntimeError(err_msg)
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        evt = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    evt_type = evt.get("type", "")
                    if evt_type in ("response.created", "response.completed"):
                        resp_obj = evt.get("response") or {}
                        if resp_obj.get("model"):
                            returned_model = str(resp_obj["model"])
                        if resp_obj.get("id"):
                            response_id = str(resp_obj["id"])
                        usage = resp_obj.get("usage") or {}
                        if usage:
                            input_tokens = int(usage.get("input_tokens") or 0)
                            output_tokens = int(usage.get("output_tokens") or 0)
                            total_tokens = int(usage.get("total_tokens") or (input_tokens + output_tokens))
                    elif evt_type == "response.output_text.delta":
                        chunks.append(str(evt.get("delta", "")))
                    elif evt_type == "response.failed":
                        err = (evt.get("response") or {}).get("error") or {}
                        stream_error = f"SIWC stream failed (code={err.get('code')}): {err.get('message')}"
                    elif evt_type == "error":
                        err = evt.get("error") or evt
                        stream_error = f"SIWC stream error (code={err.get('code')}): {err.get('message')}"

        if stream_error:
            self.logger.warning(stream_error)
            raise RuntimeError(stream_error)

        meta = {
            "provider": self.provider_name,
            "requested_model": chosen_model,
            "model": returned_model or chosen_model,
            "returned_model": returned_model,
            "response_id": response_id,
            "tokens": total_tokens,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        }
        self.logger.info(
            "SIWC inference succeeded: requested_model=%s returned_model=%s tokens=%s",
            chosen_model,
            returned_model or "(not returned)",
            total_tokens,
        )
        return "".join(chunks).strip(), meta
