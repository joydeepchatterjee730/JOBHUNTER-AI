from __future__ import annotations

import base64
import sys
from pathlib import Path
from unittest.mock import MagicMock

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.inbox_monitor import GmailInboxMonitor, classify_employer_email, is_relevant_employer_email
from application_engine.notifications import CandidateNotifier
from application_engine.portal_monitor import EmployerPortalMonitor
from core.statuses import HumanizationStatus
from database.db import Database
from database.models import CandidateProfile
from humanizer.clever_browser import CleverStandaloneBrowserAutomator
from scheduler.windows_task_scheduler import write_monitor_task_xml
from tracker.excel_manager import ExcelTrackerManager


def _prof() -> CandidateProfile:
    return CandidateProfile(
        name="Test Candidate",
        email="cand@example.com",
        phone="+91-9999900000",
        location="Chennai, India",
        university="SRM IST",
        branch="CSE",
        graduation_year="2027",
        cgpa="8.1",
        programming_languages=["Python", "TypeScript"],
        frameworks=["FastAPI", "React"],
    )


def _seed(db: Database, jid: str, comp: str, title: str, status: str = "WAITING_FOR_CLEVER") -> str:
    db.upsert_job({
        "job_id": jid,
        "source_name": "greenhouse",
        "source_job_id": jid,
        "ats_platform": "greenhouse",
        "company": comp,
        "title": title,
        "description": "Python FastAPI",
        "location": "Bengaluru, India",
        "work_mode": "Onsite",
        "employment_type": "Full-time",
        "original_url": f"https://example.com/{jid}",
        "application_url": f"https://example.com/{jid}/apply",
        "dedup_key": f"dk_{jid}",
        "content_hash": f"ch_{jid}",
    })
    return db.get_or_create_application(jid, initial_status=status)["application_id"]


def test_clever_browser_excludes_non_actionable_and_enforces_word_limit(tmp_path: Path):
    db = Database(tmp_path / "cb.db")
    prof = _prof()
    a_ok = _seed(db, "j1", "Acme", "SWE", "WAITING_FOR_CLEVER")
    a_sent = _seed(db, "j2", "Dreamshift", "SWE", "EMAIL_SENT")
    a_ne = _seed(db, "j3", "SkipCo", "Mgr", "NOT_ELIGIBLE")

    db.save_humanization_record({
        "record_id": "h_ok", "job_id": "j1", "application_id": a_ok,
        "content_type": "summary", "original_text": "Test Candidate built Python FastAPI APIs (2027, 8.1) at cand@example.com",
        "integration_mode": "manual_queue", "status": HumanizationStatus.WAITING_FOR_CLEVER.value,
    })
    db.save_humanization_record({
        "record_id": "h_sent", "job_id": "j2", "application_id": a_sent,
        "content_type": "summary", "original_text": "Already sent",
        "integration_mode": "manual_queue", "status": HumanizationStatus.WAITING_FOR_CLEVER.value,
    })
    db.save_humanization_record({
        "record_id": "h_ne", "job_id": "j3", "application_id": a_ne,
        "content_type": "summary", "original_text": "Excluded",
        "integration_mode": "manual_queue", "status": HumanizationStatus.WAITING_FOR_CLEVER.value,
    })

    auto = CleverStandaloneBrowserAutomator(db, tmp_path / "prof", word_limit=5)
    pending = auto.get_pending_items(prof)
    assert [p["record_id"] for p in pending] == ["h_ok"]
    assert "cand@example.com" not in pending[0]["pii_redacted_text"]

    # Word limit skip
    res = auto.run_queue(prof, page_override=MagicMock())
    assert res["skipped_word_limit"] == 1
    assert res["humanized_valid"] == 0


def test_clever_browser_validates_captured_output_and_rejects_fabrications(tmp_path: Path):
    db = Database(tmp_path / "cb2.db")
    prof = _prof()
    aid = _seed(db, "j1", "Acme", "SWE", "WAITING_FOR_CLEVER")
    db.save_humanization_record({
        "record_id": "h1", "job_id": "j1", "application_id": aid,
        "content_type": "summary",
        "original_text": "Test Candidate develops Python and FastAPI APIs, graduating in 2027 with 8.1 CGPA.",
        "integration_mode": "manual_queue", "status": HumanizationStatus.WAITING_FOR_CLEVER.value,
    })
    auto = CleverStandaloneBrowserAutomator(db, tmp_path / "prof")
    rec = auto.get_pending_items(prof)[0]

    bad = auto._update_record_and_app(rec, "Test Candidate built Rust Kubernetes APIs (2027, 8.1).", prof)
    assert bad["validation_passed"] is False
    assert bad["status"] == HumanizationStatus.HUMANIZATION_FAILED.value

    good = auto._update_record_and_app(
        rec, "Test Candidate creates Python and FastAPI backend APIs, graduating 2027 (CGPA 8.1).", prof
    )
    assert good["validation_passed"] is True
    assert good["status"] == HumanizationStatus.HUMANIZED.value
    assert good["app_all_sections_humanized"] is True
    assert db.get_application(aid)["humanization_status"] == HumanizationStatus.HUMANIZED.value
    assert db.get_application(aid)["content_validated"] == 1


def test_inbox_monitor_classifies_filters_deduplicates_and_updates_excel(tmp_path: Path):
    db = Database(tmp_path / "im.db")
    aid = _seed(db, "j1", "ALBERT", "AI Engineer", "EMAIL_SENT")

    assert is_relevant_employer_email("mom@gmail.com", "Dinner tonight", {"albert"}, {"dreamshift.dev"}) is False
    assert is_relevant_employer_email("recruiting@albert.com", "Interview Invitation", {"albert"}, {"dreamshift.dev"}) is True

    body_txt = (
        "Hi, you are invited to interview for AI Engineer on Jan 10, 2027 at 10:00 AM IST.\n"
        "Meeting: https://meet.google.com/abc-defg-hij\n"
        "Venue: Online\n"
        "Deadline: Jan 8, 2027"
    )
    msg = {
        "id": "gm_evt_1",
        "threadId": "th_1",
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "recruiting@albert.com"},
                {"name": "Subject", "value": "Interview Invitation — ALBERT AI Engineer"},
                {"name": "Date", "value": "Fri, 25 Dec 2026 10:00:00 +0530"},
            ],
            "body": {"data": base64.urlsafe_b64encode(body_txt.encode()).decode()},
        },
    }
    mock_gc = MagicMock()
    mock_gc.status.return_value = {"authenticated": True, "granted_scopes": ["https://www.googleapis.com/auth/gmail.send"]}
    mon = GmailInboxMonitor(db, mock_gc)
    assert mon.poll_inbox()["status"] == "READONLY_CONSENT_REQUIRED"

    tracked, comps, doms = mon._known_targets()
    ev = mon.process_message_dict(msg, tracked=tracked, companies=comps, domains=doms)
    assert ev is not None
    assert ev["event_type"] == "INTERVIEW_INVITATION"
    assert ev["application_id"] == aid
    assert ev["meeting_url"] == "https://meet.google.com/abc-defg-hij"
    # Duplicate message skipped
    assert mon.process_message_dict(msg, tracked=tracked, companies=comps, domains=doms) is None

    # Portal monitor treats EMAIL_SENT cleanly
    pm = EmployerPortalMonitor(db, tmp_path / "portals")
    pres = pm.run_monitor(dry_run=True)
    assert pres["results"][0]["status"] == "MONITORED_VIA_EMAIL"

    # Excel includes new monitoring columns
    xl = ExcelTrackerManager(db, tmp_path / "tracker.xlsx").sync()
    wb = load_workbook(str(xl))
    headers = [c.value for c in wb["Applications"][1]]
    for col in ("Last Monitoring Timestamp", "Latest Employer Update", "Assessment Status", "Interview Status", "GD Status", "Interview Date/Time", "Venue", "Meeting URL", "Deadline", "Next Action"):
        assert col in headers


def test_notifier_blocks_unverified_and_deduplicates(tmp_path: Path):
    db = Database(tmp_path / "n.db")
    aid = _seed(db, "j1", "Acme", "SWE", "PREPARED")
    mock_gc = MagicMock()
    mock_gc.send_mime_message.return_value = {"sent": True, "gmail_message_id": "gm_99"}
    n = CandidateNotifier(db, mock_gc, "cand@example.com", allow_individual_override=True)

    # Never sends success mail for non-APPLIED/unverified app
    blk = n.notify_verified_submission({"application_id": aid, "status": "PREPARED", "submission_verified": 0})
    assert blk["sent"] is False
    assert blk["status"] == "BLOCKED_NOT_VERIFIED_APPLIED"

    ok1 = n.notify_verified_submission({
        "application_id": aid, "status": "APPLIED", "submission_verified": 1,
        "company": "Acme", "title": "SWE", "confirmation_reference": "REF-1",
    })
    assert ok1["sent"] is True
    ok2 = n.notify_verified_submission({
        "application_id": aid, "status": "APPLIED", "submission_verified": 1,
        "company": "Acme", "title": "SWE", "confirmation_reference": "REF-1",
    })
    assert ok2["status"] == "DUPLICATE_SKIPPED"


def test_monitor_task_xml_6h(tmp_path: Path):
    out = write_monitor_task_xml(out_path=tmp_path / "JOBHUNTER_AI_MONITOR_task.xml", project_root=tmp_path, interval_hours=6)
    txt = out.read_text(encoding="utf-16")
    assert "<Interval>PT6H</Interval>" in txt
    assert "monitor-applications" in txt
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in txt
    assert "<StartWhenAvailable>true</StartWhenAvailable>" in txt


def test_clever_browser_rejects_ui_chrome_wrapper_text():
    from humanizer.clever_browser import _is_clean_humanized_output

    orig = "Dear ALBERT Recruiting Team, I am applying for the Software Engineer track."
    polluted = "AI Humanizer\nAI Detector\nNEW\nResult ready!\nOriginal text\nRemove text\n\n" + orig
    assert _is_clean_humanized_output(polluted, orig) is False
    assert _is_clean_humanized_output(orig, orig) is False
    assert _is_clean_humanized_output("Hello ALBERT Recruiting Team, I would love to apply for your New Grad Software & AI Engineer role.", orig) is True


def test_clever_browser_detects_guest_login_wall():
    from humanizer.clever_browser import _detect_clever_page_blocker

    html_held = '<div class="guest-preview-rest is-held">hidden</div>'
    txt_held = "Create a free account to see your result\nThe result is hidden. Sign in to see it."
    assert _detect_clever_page_blocker("https://cleverhumanizer.ai/", html_held, "result") == "LOGIN_REQUIRED"
    assert _detect_clever_page_blocker("https://cleverhumanizer.ai/", "<div></div>", txt_held) == "LOGIN_REQUIRED"
    assert _detect_clever_page_blocker("https://cleverhumanizer.ai/", "<div>ok</div>", "Words: 72 / 3,000") is None


def test_clever_browser_signed_in_detection_and_login_handoff_wait(tmp_path: Path):
    from humanizer.clever_browser import _is_page_signed_in

    # Guest state must NOT look signed in
    assert _is_page_signed_in(
        "https://cleverhumanizer.ai/",
        '<div class="guest-preview-rest is-held">hidden</div>',
        "Sign up for Free\nThe result is hidden. Sign in to see it.",
    ) is False
    # Signed-in state detected cleanly
    assert _is_page_signed_in(
        "https://cleverhumanizer.ai/",
        '<div class="user-menu">account</div>',
        "History | Sign out | Words: 72 / 3,000",
    ) is True

    # Simulate browser open waiting across 1 guest poll then 1 signed-in poll
    db = Database(tmp_path / "handoff.db")
    auto = CleverStandaloneBrowserAutomator(db, tmp_path / "prof")
    fake_page = MagicMock()
    fake_page.is_closed.return_value = False
    fake_page.url = "https://cleverhumanizer.ai/"
    fake_page.content.side_effect = [
        '<div class="guest-preview-rest is-held">hidden</div>',
        '<div class="user-menu">account</div>',
    ]
    fake_page.inner_text.side_effect = [
        "Sign in to see it. Sign up for Free.",
        "History | Sign out | Words: 0 / 3,000",
    ]
    assert auto._wait_for_manual_login(fake_page, timeout_seconds=10, poll_interval_seconds=0.01) is True
    assert fake_page.wait_for_timeout.call_count == 2


def test_clever_external_chrome_login_uses_dedicated_profile(tmp_path: Path):
    from unittest.mock import patch
    from humanizer.clever_browser import DEFAULT_CLEVER_CHROME_PROFILE, find_installed_chrome

    assert "clever_chrome_profile" in str(DEFAULT_CLEVER_CHROME_PROFILE)
    db = Database(tmp_path / "ext.db")
    dedicated = tmp_path / "browser_data" / "clever_chrome_profile"
    auto = CleverStandaloneBrowserAutomator(db, dedicated, channel="chrome")
    assert auto.channel == "chrome"
    assert auto.profile_dir == dedicated

    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_text("", encoding="utf-8")
    fake_proc = MagicMock(pid=1234, returncode=0)
    with patch("humanizer.clever_browser.find_installed_chrome", return_value=fake_chrome), patch(
        "humanizer.clever_browser.subprocess.Popen", return_value=fake_proc
    ) as mock_popen:
        res = auto.launch_external_chrome_for_login(wait_for_close=True, timeout_seconds=60)
        assert res["ok"] is True
        assert res["status"] == "EXTERNAL_CHROME_CLOSED_READY_FOR_PLAYWRIGHT"
        cmd = mock_popen.call_args[0][0]
        assert cmd[0] == str(fake_chrome)
        assert f"--user-data-dir={dedicated.resolve()}" in cmd
        assert "https://cleverhumanizer.ai/" in cmd
        # Ensure zero automation/stealth flags passed to external Chrome
        assert not any("remote-debugging" in a or "automation" in a.lower() for a in cmd)


def test_humanization_validator_accepts_narrative_backed_data_analysis():
    from humanizer.humanization_validator import validate_humanized_content
    from database.models import ExperienceItem

    prof = _prof()
    prof.internships = [ExperienceItem(company="CodexIntern", role="Intern", bullets=["Built Python data-analysis assignments."], is_internship=True)]
    ok, issues = validate_humanized_content(
        "Test Candidate builds Python FastAPI APIs (2027, 8.1).",
        "Test Candidate builds Python FastAPI APIs and data analysis workflows (2027, 8.1).",
        prof,
    )
    assert ok is True, f"Unexpected issues: {issues}"
    bad_ok, _ = validate_humanized_content(
        "Test Candidate builds Python FastAPI APIs (2027, 8.1).",
        "Test Candidate builds Rust and Kubernetes systems (2027, 8.1).",
        prof,
    )
    assert bad_ok is False


def test_strict_email_classifier_blocks_all_false_positives_and_acknowledgements(tmp_path: Path):
    # 1. NPTEL newsletter ("Early Bird Offer" + "AI Application") -> IRRELEVANT
    nptel = classify_employer_email(
        "Campaign Mailer <onlinecourses@nptel.iitm.ac.in>",
        "NPTEL Newsletter: Early Bird Offer!! Secure your spots before it ends!! Unlock AI Crafting & Build Your Own AI Application",
        "Register now for our upcoming online course with an early bird offer.",
        candidate_email="candidate@example.com",
        headers={"List-Unsubscribe": "<mailto:unsub@nptel.iitm.ac.in>"},
        known_companies={"albert", "dreamshift"},
        known_domains={"dreamshift.dev"},
    )
    assert nptel["event_type"] == "IRRELEVANT"

    # 2. GitHub OAuth security notification -> IRRELEVANT
    gh = classify_employer_email(
        "GitHub <noreply@github.com>",
        "[GitHub] A third-party OAuth application has been added to your account",
        "A third-party OAuth application was authorized on your GitHub account.",
        candidate_email="candidate@example.com",
        known_companies={"albert", "dreamshift"},
        known_domains={"dreamshift.dev"},
    )
    assert gh["event_type"] == "IRRELEVANT"

    # 3. Candidate's own sent email (by address OR SENT label) -> OUTGOING_MESSAGE (never an employer event)
    from application_engine.inbox_monitor import NOTIFIABLE_EVENT_TYPES

    self_addr = classify_employer_email(
        "Sample Candidate <candidate@example.com>",
        "Application: Student Software Engineer (Part-time) — Sample Candidate",
        "Please find my resume attached.",
        candidate_email="candidate@example.com",
        known_companies={"dreamshift"},
        known_domains={"dreamshift.dev"},
    )
    assert self_addr["event_type"] == "OUTGOING_MESSAGE"
    assert self_addr["event_type"] not in NOTIFIABLE_EVENT_TYPES
    self_lbl = classify_employer_email(
        "someone@acme.com",
        "Application for SWE",
        "Thank you for applying.",
        candidate_email="candidate@example.com",
        label_ids=["SENT"],
        known_companies={"acme"},
    )
    assert self_lbl["event_type"] == "OUTGOING_MESSAGE"
    assert self_lbl["event_type"] not in NOTIFIABLE_EVENT_TYPES

    # 4. Generic Microsoft acknowledgement with conditional boilerplate "not selected" -> NOT REJECTION!
    ms = classify_employer_email(
        "Microsoft Careers <donotreply@email.careers.microsoft.com>",
        "Thank you for your application!",
        (
            "Hi Joydeep, Thank you for taking the time to submit your application for Software Engineering. "
            "Please know that it's being evaluated, and you'll hear from us as soon as the review process is complete. "
            "If you see the job moved to an inactive state, that means the position is either no longer open, "
            "you withdrew from consideration, or you were not selected for the role."
        ),
        candidate_email="candidate@example.com",
        known_companies={"dreamshift", "albert"},
        known_domains={"dreamshift.dev"},
    )
    assert ms["event_type"] == "UNDER_REVIEW"
    assert ms["event_type"] != "REJECTION"

    # 5. Pure acknowledgement without review phrase -> APPLICATION_RECEIVED
    ack = classify_employer_email(
        "Microsoft Careers <donotreply@email.careers.microsoft.com>",
        "Thank you for your application!",
        "We received your application for Software Engineering Intern.",
        candidate_email="candidate@example.com",
    )
    assert ack["event_type"] == "APPLICATION_RECEIVED"

    # 6. Dreamshift founder reply -> UNDER_REVIEW
    ds = classify_employer_email(
        "Janik Sauerbier <hiring@dreamshift.dev>",
        "Re: Application: Student Software Engineer (Part-time) — Sample Candidate",
        "Thanks a lot for applying to Dreamshift! We received far more applications than we expected, so it will take us a little while to go through all of them. You'll hear back from us within the next four weeks.",
        candidate_email="candidate@example.com",
        known_companies={"taskdesk"},
        known_domains={"dreamshift.dev"},
    )
    assert ds["event_type"] == "UNDER_REVIEW"

    # 7. Genuine unconditional rejection -> REJECTION
    rej = classify_employer_email(
        "recruiting@albert.com",
        "Update on your application",
        "Thank you for applying. Unfortunately, we will not be moving forward with your application at this time.",
        candidate_email="candidate@example.com",
        known_companies={"albert"},
        known_domains={"albert.com"},
    )
    assert rej["event_type"] == "REJECTION"

    # 8. Genuine formal offer -> OFFER
    off = classify_employer_email(
        "recruiting@albert.com",
        "Offer Letter — Software Engineer",
        "Congratulations! We are pleased to offer you the position of Software Engineer. Attached is your offer letter.",
        candidate_email="candidate@example.com",
        known_companies={"albert"},
        known_domains={"albert.com"},
    )
    assert off["event_type"] == "OFFER"

    # 9. GD invitation -> GD_INVITATION; Assessment -> ASSESSMENT_INVITATION
    gd = classify_employer_email(
        "careers@acme.com", "GD Round Schedule", "You are invited to our Group Discussion round on Jan 12, 2027.",
        candidate_email="candidate@example.com",
    )
    assert gd["event_type"] == "GD_INVITATION"
    asmt = classify_employer_email(
        "noreply@hackerrank.com", "Coding Challenge Invitation", "Please complete the online assessment link before Jan 10, 2027.",
        candidate_email="candidate@example.com",
    )
    assert asmt["event_type"] == "ASSESSMENT_INVITATION"

    # 10. Notifier refuses to send for IRRELEVANT events
    db = Database(tmp_path / "notif_irr.db")
    mock_gc = MagicMock()
    n = CandidateNotifier(db, mock_gc, "candidate@example.com")
    res = n.notify_employer_event({"gmail_message_id": "m1", "event_type": "IRRELEVANT", "subject": "NPTEL"})
    assert res["sent"] is False
    assert res["status"] == "SKIPPED_IRRELEVANT_EVENT"
    mock_gc.send_mime_message.assert_not_called()
