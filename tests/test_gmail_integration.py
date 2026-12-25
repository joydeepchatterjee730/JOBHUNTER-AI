from __future__ import annotations

import json
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock, patch

from application_engine.adapters.email_app import EmailApplicationAdapter
from application_engine.gmail_client import (
    GMAIL_SEND_SCOPE,
    GmailClient,
    validate_desktop_oauth_client,
)
from core.statuses import ApplicationStatus
from database.db import Database
from job_engine.job_normalizer import build_normalized_job


def _make_fake_client_json(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({
            "installed": {
                "client_id": "fake-id.apps.googleusercontent.com",
                "client_secret": "fake-secret-value",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": ["http://localhost"],
            }
        }),
        encoding="utf-8",
    )
    return path


def test_validate_desktop_oauth_client_never_exposes_secrets(tmp_path: Path) -> None:
    good = _make_fake_client_json(tmp_path / "client.json")
    res = validate_desktop_oauth_client(good)
    assert res["valid"] is True
    assert "fake-secret-value" not in json.dumps(res)
    assert "fake-id" not in json.dumps(res)

    web_file = tmp_path / "web.json"
    web_file.write_text(json.dumps({"web": {"client_id": "x"}}), encoding="utf-8")
    assert validate_desktop_oauth_client(web_file)["valid"] is False


def test_gmail_send_scope_only_and_uncertain_outcome_handling(tmp_path: Path) -> None:
    cjson = _make_fake_client_json(tmp_path / "client.json")
    gc = GmailClient(
        client_secrets_path=cjson,
        vault_path=tmp_path / "vault" / "gmail_tokens.enc",
        logs_dir=tmp_path / "logs",
    )
    assert gc.status()["requested_scopes"] == [GMAIL_SEND_SCOPE]
    assert gc.status()["authenticated"] is False

    # Seed encrypted tokens
    gc.vault.save({
        "token": "tok_secret_abc",
        "refresh_token": "ref_secret_xyz",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-id",
        "client_secret": "fake-secret",
        "scopes": [GMAIL_SEND_SCOPE],
        "expiry": None,
        "expected_email": "candidate@example.com",
    })
    st = gc.status()
    assert st["authenticated"] is True
    assert st["strict_send_only_scope"] is True
    assert "UNVERIFIED_WITH_SEND_ONLY_SCOPE" in st["account_verification"]

    msg = EmailMessage()
    msg["From"] = "candidate@example.com"
    msg["To"] = "candidate@example.com"
    msg["Subject"] = "Test"
    msg.set_content("Hello")

    # 1. Mock official googleapiclient users().messages().send(userId='me', ...) -> accepted
    mock_service = MagicMock()
    mock_send = mock_service.users.return_value.messages.return_value.send
    mock_send.return_value.execute.return_value = {"id": "gm_123", "threadId": "th_456", "labelIds": ["SENT"]}
    with patch.object(gc, "_build_service", return_value=mock_service):
        r_ok = gc.send_mime_message(msg, is_self_test=True)
    assert r_ok["sent"] is True and r_ok["gmail_message_id"] == "gm_123"
    assert mock_send.call_args.kwargs["userId"] == "me"

    # 2. HttpError 503 -> uncertain outcome (NEVER blind-retry!)
    from googleapiclient.errors import HttpError

    resp503 = MagicMock()
    resp503.status = 503
    mock_send.return_value.execute.side_effect = HttpError(resp=resp503, content=b'{"error":{"message":"unavailable"}}')
    with patch.object(gc, "_build_service", return_value=mock_service):
        r_503 = gc.send_mime_message(msg)
    assert r_503["sent"] is False and r_503["uncertain_outcome"] is True and r_503["retry_safe"] is False

    # 3. HttpError 400 -> definitive rejection (retry_safe=True)
    resp400 = MagicMock()
    resp400.status = 400
    mock_send.return_value.execute.side_effect = HttpError(resp=resp400, content=b'{"error":{"message":"bad request"}}')
    with patch.object(gc, "_build_service", return_value=mock_service):
        r_400 = gc.send_mime_message(msg)
    assert r_400["sent"] is False and r_400["uncertain_outcome"] is False and r_400["retry_safe"] is True

    # 4. Network timeout -> uncertain outcome
    mock_send.return_value.execute.side_effect = TimeoutError("timed out")
    with patch.object(gc, "_build_service", return_value=mock_service):
        r_to = gc.send_mime_message(msg)
    assert r_to["sent"] is False and r_to["uncertain_outcome"] is True and r_to["retry_safe"] is False

    # 5. Ensure logs never leaked secrets
    log_file = tmp_path / "logs" / "jobhunter.log"
    log_txt = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
    assert "tok_secret_abc" not in log_txt and "ref_secret_xyz" not in log_txt


def test_email_mime_supports_pdf_and_docx_and_preview(tmp_path: Path) -> None:
    from database.models import CandidateProfile
    from resume_engine.resume_exporter import export_docx, export_pdf

    db = Database(tmp_path / "jobs.db")
    job = build_normalized_job(
        source_name="hn_hiring", source_job_id="m1", ats_platform="direct_career",
        company="PreviewCo", title="SWE Intern", description_plain="Apply: hr@example.test", location="Remote",
    ).model_dump()
    db.upsert_job(job)
    app = db.get_or_create_application(job["job_id"])

    pdf = export_pdf({"name": "Joydeep", "email": "joydeep@example.com"}, tmp_path / "r.pdf")
    docx = export_docx({"name": "Joydeep", "email": "joydeep@example.com"}, tmp_path / "r.docx")
    ea = EmailApplicationAdapter(tmp_path / "drafts")
    draft = ea.prepare_draft(
        application_id=app["application_id"],
        recipient_email="hr@example.test",
        profile=CandidateProfile(name="SAMPLE CANDIDATE", email="joydeep@example.com"),
        company="PreviewCo",
        job_title="SWE Intern",
        body_text="Hello, attaching both PDF and DOCX.",
        resume_pdf_path=str(pdf),
        resume_docx_path=str(docx),
    )
    assert len(draft["attachments"]) == 2
    prev = ea.preview_application_email(db, app["application_id"])
    assert prev["ok"] is True
    assert prev["duplicate_guard_blocked"] is False
    names = {a["filename"] for a in prev["attachments"]}
    assert names == {"r.pdf", "r.docx"}


def test_gmail_duplicate_guard_and_gates(tmp_path: Path) -> None:
    db = Database(tmp_path / "jobs.db")
    ea = EmailApplicationAdapter(tmp_path / "drafts")
    fake_gc = MagicMock()

    job = build_normalized_job(
        source_name="hn_hiring", source_job_id="d1", ats_platform="direct_career",
        company="Dreamshift", title="Student SWE", description_plain="email", location="Remote",
    ).model_dump()
    db.upsert_job(job)
    app = db.get_or_create_application(job["job_id"])
    eml = tmp_path / "draft.eml"
    msg = EmailMessage()
    msg["From"] = "candidate@example.com"
    msg["To"] = "hiring@example.test"
    msg["Subject"] = "Test"
    msg.set_content("Hi")
    eml.write_bytes(bytes(msg))

    # Block unauthorized send
    r_unauth = ea.send_via_gmail(
        db=db, gmail_client=fake_gc, application_id=app["application_id"], eml_path=eml, explicit_send_authorized=False
    )
    assert r_unauth["sent"] is False and r_unauth["status"] == "AWAITING_USER_INPUT"

    # Block unresolved humanization
    db.update_application_status(
        app["application_id"], ApplicationStatus.PREPARED.value,
        extra_fields={"humanization_status": "WAITING_FOR_CLEVER", "content_validated": 1},
    )
    r_hum = ea.send_via_gmail(
        db=db, gmail_client=fake_gc, application_id=app["application_id"], eml_path=eml, explicit_send_authorized=True
    )
    assert r_hum["sent"] is False and "humanization_unresolved" in r_hum["reason"]

    # Block duplicate resend of already EMAIL_SENT application (e.g., Dreamshift!)
    db.update_application_status(
        app["application_id"], ApplicationStatus.EMAIL_SENT.value,
        extra_fields={"humanization_status": "USER_AUTHORIZED_EXCEPTION", "content_validated": 1},
    )
    r_dup = ea.send_via_gmail(
        db=db, gmail_client=fake_gc, application_id=app["application_id"], eml_path=eml, explicit_send_authorized=True
    )
    assert r_dup["sent"] is False and r_dup["status"] == "SKIPPED_DUPLICATE_GUARD"
    fake_gc.send_mime_message.assert_not_called()

    # Uncertain send transitions to SUBMISSION_UNVERIFIED and blocks future resend
    job2 = build_normalized_job(
        source_name="hn_hiring", source_job_id="d2", ats_platform="direct_career",
        company="UncertainCo", title="SWE", description_plain="email", location="Remote",
    ).model_dump()
    db.upsert_job(job2)
    app2 = db.get_or_create_application(job2["job_id"])
    db.update_application_status(
        app2["application_id"], ApplicationStatus.PREPARED.value,
        extra_fields={"humanization_status": "HUMANIZED", "content_validated": 1},
    )
    fake_gc.send_mime_message.return_value = {
        "sent": False, "status": "SUBMISSION_UNVERIFIED", "uncertain_outcome": True, "retry_safe": False, "error": "timeout"
    }
    r_unc = ea.send_via_gmail(
        db=db, gmail_client=fake_gc, application_id=app2["application_id"], eml_path=eml, explicit_send_authorized=True
    )
    assert r_unc["status"] == "SUBMISSION_UNVERIFIED"
    assert db.get_application(app2["application_id"])["status"] == "SUBMISSION_UNVERIFIED"

    r_retry_blocked = ea.send_via_gmail(
        db=db, gmail_client=fake_gc, application_id=app2["application_id"], eml_path=eml, explicit_send_authorized=True
    )
    assert r_retry_blocked["status"] == "SKIPPED_DUPLICATE_GUARD"
