from __future__ import annotations

import json
import time
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from ai_engine.providers.siwc_provider import (
    DYNAMIC_REGISTRATION_CLIENT_ID,
    SIWCProvider,
    evaluate_granted_scopes,
    validate_id_token,
)
from core.security import redact_secrets


def _generate_rsa_keypair():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = priv.public_key()
    return priv, pub


def _make_siwc(tmp_path: Path) -> SIWCProvider:
    cfg = {
        "enabled": True,
        "issuer": "https://auth.openai.com",
        "authorize_endpoint": "https://auth.openai.com/api/accounts/authorize",
        "token_endpoint": "https://auth.openai.com/api/accounts/oauth/token",
        "jwks_uri": "https://auth.openai.com/.well-known/jwks.json",
        "resource": "https://api.openai.com/v1",
        "agent_name_hint": "JOBHUNTER AI",
        "scopes": [
            "openid",
            "profile",
            "email",
            "offline_access",
            "resource.invoke",
            "chatgpt.tokens.use.direct",
        ],
        "redirect_host": "127.0.0.1",
        "redirect_port": 0,
        "redirect_path": "/auth/callback",
    }
    return SIWCProvider(tmp_path / "vault" / "siwc_tokens.enc", cfg, logs_dir=tmp_path / "logs")


def test_first_registration_authorize_url_has_all_required_params(tmp_path: Path) -> None:
    siwc = _make_siwc(tmp_path)
    redirect_uri = "http://127.0.0.1:54321/auth/callback"
    req = siwc.build_authorization_request(redirect_uri)

    parsed = urllib.parse.urlparse(req.url)
    qs = urllib.parse.parse_qs(parsed.query)

    assert parsed.scheme == "https"
    assert parsed.netloc == "auth.openai.com"
    assert parsed.path == "/api/accounts/authorize"
    assert req.is_initial_registration is True
    assert qs["client_id"] == [DYNAMIC_REGISTRATION_CLIENT_ID]
    assert qs["agent_name_hint"] == ["JOBHUNTER AI"]
    assert qs["ext_agent_host_id"][0].startswith("urn:uuid:")
    assert qs["response_type"] == ["code"]
    assert qs["redirect_uri"] == [redirect_uri]
    assert qs["resource"] == ["https://api.openai.com/v1"]
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["state"][0]
    assert qs["nonce"][0]
    assert qs["code_challenge"][0]
    requested_scopes = set(qs["scope"][0].split())
    assert {
        "openid",
        "profile",
        "email",
        "offline_access",
        "resource.invoke",
        "chatgpt.tokens.use.direct",
    }.issubset(requested_scopes)


def test_legacy_host_id_migration_to_urn_uuid(tmp_path: Path) -> None:
    siwc = _make_siwc(tmp_path)
    siwc.host_state_path.parent.mkdir(parents=True, exist_ok=True)
    siwc.host_state_path.write_text(
        json.dumps({"ext_agent_host_id": "jobhunter-37c2d06f-1111-2222-3333-444455556666"}),
        encoding="utf-8",
    )
    migrated = siwc.get_or_create_host_id()
    assert migrated.startswith("urn:uuid:")
    # Stable across subsequent calls
    assert siwc.get_or_create_host_id() == migrated


def test_callback_saves_issued_client_id_and_subsequent_auth_reuses_it(tmp_path: Path) -> None:
    siwc = _make_siwc(tmp_path)
    req1 = siwc.build_authorization_request("http://127.0.0.1:50001/auth/callback")

    # Reject missing issued client_id on initial registration
    bad_cb = siwc.process_callback_params({"code": ["c1"], "state": [req1.state]}, req1)
    assert bad_cb["ok"] is False and bad_cb["error"] == "missing_issued_client_id"
    assert siwc.get_issued_client_id() is None

    # Reject literal dynamic_agent_client returned as issued ID
    bad_cb2 = siwc.process_callback_params(
        {"code": ["c1"], "state": [req1.state], "client_id": [DYNAMIC_REGISTRATION_CLIENT_ID]}, req1
    )
    assert bad_cb2["ok"] is False and bad_cb2["error"] == "missing_issued_client_id"

    # Reject invalid state
    bad_state = siwc.process_callback_params(
        {"code": ["c1"], "state": ["wrong"], "client_id": ["oaiapp_real123"]}, req1
    )
    assert bad_state["ok"] is False and bad_state["error"] == "invalid_state"

    # Accept valid callback with issued client_id
    ok_cb = siwc.process_callback_params(
        {"code": ["c1"], "state": [req1.state], "client_id": ["oaiapp_real123"]}, req1
    )
    assert ok_cb["ok"] is True
    assert ok_cb["effective_client_id"] == "oaiapp_real123"
    assert siwc.get_issued_client_id() == "oaiapp_real123"

    # Subsequent auth MUST reuse issued client_id and omit agent_name_hint
    req2 = siwc.build_authorization_request("http://127.0.0.1:50002/auth/callback")
    assert req2.is_initial_registration is False
    qs2 = urllib.parse.parse_qs(urllib.parse.urlparse(req2.url).query)
    assert qs2["client_id"] == ["oaiapp_real123"]
    assert "agent_name_hint" not in qs2
    assert qs2["ext_agent_host_id"] == [req1.host_id]


def test_id_token_validation_checks_signature_iss_aud_exp_nonce() -> None:
    priv, pub = _generate_rsa_keypair()
    now = int(time.time())
    good_claims = {
        "iss": "https://auth.openai.com",
        "aud": "oaiapp_test",
        "sub": "user_123",
        "email": "test@example.com",
        "iat": now,
        "exp": now + 3600,
        "nonce": "nonce_abc",
    }
    good_tok = jwt.encode(good_claims, priv, algorithm="RS256")
    res_ok = validate_id_token(
        good_tok,
        issuer="https://auth.openai.com",
        expected_audience="oaiapp_test",
        expected_nonce="nonce_abc",
        jwks_uri="https://auth.openai.com/.well-known/jwks.json",
        signing_key=pub,
    )
    assert res_ok["valid"] is True and res_ok["claims"]["sub"] == "user_123"

    # Wrong nonce
    res_nonce = validate_id_token(
        good_tok,
        issuer="https://auth.openai.com",
        expected_audience="oaiapp_test",
        expected_nonce="wrong_nonce",
        jwks_uri="https://auth.openai.com/.well-known/jwks.json",
        signing_key=pub,
    )
    assert res_nonce["valid"] is False and "nonce" in res_nonce["error"].lower()

    # Wrong audience
    res_aud = validate_id_token(
        good_tok,
        issuer="https://auth.openai.com",
        expected_audience="other_client",
        expected_nonce="nonce_abc",
        jwks_uri="https://auth.openai.com/.well-known/jwks.json",
        signing_key=pub,
    )
    assert res_aud["valid"] is False and "audience" in res_aud["error"].lower()

    # Expired
    exp_tok = jwt.encode({**good_claims, "iat": now - 7200, "exp": now - 3600}, priv, algorithm="RS256")
    res_exp = validate_id_token(
        exp_tok,
        issuer="https://auth.openai.com",
        expected_audience="oaiapp_test",
        expected_nonce="nonce_abc",
        jwks_uri="https://auth.openai.com/.well-known/jwks.json",
        signing_key=pub,
    )
    assert res_exp["valid"] is False and "expired" in res_exp["error"].lower()


def test_token_exchange_uses_issued_client_id_and_checks_plan_scopes(tmp_path: Path) -> None:
    siwc = _make_siwc(tmp_path)
    priv, pub = _generate_rsa_keypair()
    now = int(time.time())
    id_tok = jwt.encode(
        {
            "iss": "https://auth.openai.com",
            "aud": "oaiapp_issued_9",
            "sub": "u1",
            "email": "u@example.com",
            "iat": now,
            "exp": now + 3600,
            "nonce": "n_1",
        },
        priv,
        algorithm="RS256",
    )

    # Refuse token exchange with dynamic_agent_client
    bad = siwc.exchange_code("code_x", "ver_x", "http://127.0.0.1:9999/auth/callback", DYNAMIC_REGISTRATION_CLIENT_ID)
    assert bad["ok"] is False and bad["error"] == "invalid_client_id"

    captured_post: dict = {}

    def _fake_post(self, url, data=None, headers=None):
        captured_post["url"] = url
        captured_post["data"] = data
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        # Identity-only scope (no plan usage scopes!)
        mock_resp.json.return_value = {
            "access_token": "tok_secret_123",
            "refresh_token": "ref_secret_456",
            "id_token": id_tok,
            "expires_in": 3600,
            "scope": "openid profile email offline_access",
        }
        return mock_resp

    with patch("httpx.Client.post", _fake_post):
        res = siwc.exchange_code(
            code="code_secret_xyz",
            code_verifier="verifier_secret_xyz",
            redirect_uri="http://127.0.0.1:51234/auth/callback",
            client_id="oaiapp_issued_9",
            expected_nonce="n_1",
            signing_key=pub,
        )

    assert res["ok"] is True
    assert res["identity_authenticated"] is True
    assert res["plan_usage_enabled"] is False
    assert res["status"] == "IDENTITY_ONLY_PLAN_USAGE_NOT_GRANTED"
    assert siwc.is_available() is False  # must NOT report inference available!
    assert captured_post["data"]["client_id"] == "oaiapp_issued_9"
    assert captured_post["data"]["redirect_uri"] == "http://127.0.0.1:51234/auth/callback"
    assert captured_post["data"]["resource"] == "https://api.openai.com/v1"
    assert "client_secret" not in captured_post["data"]

    # Ensure logs never leaked secrets
    log_file = tmp_path / "logs" / "jobhunter.log"
    log_text = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
    for secret in ("code_secret_xyz", "verifier_secret_xyz", "tok_secret_123", "ref_secret_456"):
        assert secret not in log_text


def test_granted_scopes_evaluator_and_secret_redaction() -> None:
    full = evaluate_granted_scopes("openid profile email offline_access resource.invoke chatgpt.tokens.use.direct")
    assert full["plan_usage_enabled"] is True
    partial = evaluate_granted_scopes("openid profile email")
    assert partial["plan_usage_enabled"] is False
    assert set(partial["missing_plan_scopes"]) == {"resource.invoke", "chatgpt.tokens.use.direct"}

    red = redact_secrets("callback?code=abc123&code_verifier=ver456&id_token=jwt789")
    assert "abc123" not in red and "ver456" not in red and "jwt789" not in red


def test_list_models_parses_siwc_models_slug_schema_and_filters_hidden(tmp_path: Path) -> None:
    siwc = _make_siwc(tmp_path)
    siwc.vault.save({"access_token": "tok_test", "plan_usage_enabled": True, "expires_at": time.time() + 3600})

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "models": [
            {"slug": "gpt-reserve", "visibility": "hide"},
            {"slug": "gpt-6-luna", "visibility": "list"},
            {"slug": "gpt-5.6-luna", "visibility": "list"},
            {"slug": "codex-auto-review", "visibility": "hide"},
        ]
    }
    with patch("httpx.Client.get", return_value=mock_resp):
        models = siwc.list_models()
    assert models == ["gpt-5.6-luna", "gpt-6-luna"]


def test_parse_api_error_handles_usage_limit_and_rate_limit() -> None:
    limit_body = json.dumps({
        "error": {
            "code": "subscription_sharing_usage_limit_exceeded",
            "message": "Usage limit reached for this billing window.",
        }
    })
    msg = SIWCProvider._parse_api_error(429, limit_body)
    assert "usage limit reached" in msg.lower()
    assert "subscription_sharing_usage_limit_exceeded" in msg

    generic = SIWCProvider._parse_api_error(500, json.dumps({"error": {"code": "server_error", "message": "boom"}}))
    assert "HTTP 500" in generic and "server_error" in generic
