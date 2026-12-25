from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from application_engine.adapters.fabrichq_app import (
    FabricHQApplicationAdapter,
    _local_phone_digits,
    parse_fabrichq_experience_range,
)
from application_engine.adapters.ycombinator_app import (
    YCombinatorApplicationAdapter,
    parse_yc_experience_min_years,
)
from application_engine.submission_controller import get_ats_adapter
from database.models import CandidateProfile
from job_engine.company_lookup import detect_ats_platform


def _student_profile() -> CandidateProfile:
    return CandidateProfile(
        name="SAMPLE CANDIDATE",
        email="candidate@example.com",
        phone="+91-9876543210",
        location="Chennai, India",
        university="SRM Institute of Science and Technology",
        branch="CSE (AI/ML)",
        graduation_year="2027",
        cgpa="8.1",
        employment_experience=[],
    )


def test_detect_ats_platform_recognizes_fabrichq_and_yc():
    assert detect_ats_platform("https://app.fabrichq.ai/jobs/47645a0e-134c-4ab0-8fbf-ee196c1ba1d8") == "fabrichq"
    assert detect_ats_platform("https://www.ycombinator.com/companies/infer/jobs/1DhbYdF-applied-ai-engineer") == "ycombinator"
    assert isinstance(get_ats_adapter("fabrichq"), FabricHQApplicationAdapter)
    assert isinstance(get_ats_adapter("ycombinator"), YCombinatorApplicationAdapter)


def test_experience_parsers():
    assert parse_yc_experience_min_years("3+ years") == 3
    assert parse_yc_experience_min_years("1-3 years") == 1
    assert parse_yc_experience_min_years("Any (new grads ok)") is None
    assert parse_fabrichq_experience_range("Gurgaon\nFull Time\n3 - 7 years experience") == (3, 7, "3 - 7 years experience")
    assert parse_fabrichq_experience_range("5+ years experience required") == (5, None, "5+ years experience")
    assert parse_fabrichq_experience_range("Entry level role") == (None, None, "")
    assert _local_phone_digits("+91-9876543210", True) == "9876543210"
    assert _local_phone_digits("+91-9876543210", False) == "919876543210"


def test_yc_adapter_pauses_for_auth_and_experience_mismatch(tmp_path: Path):
    page = MagicMock()
    page.evaluate.return_value = {
        "url": "https://www.ycombinator.com/companies/infer/jobs/1DhbYdF-applied-ai-engineer",
        "page_title": "Applied AI Engineer at Infer | Y Combinator",
        "job_heading": "Applied AI Engineer",
        "experience_label": "3+ years",
        "visa_label": "US citizenship/visa not required",
        "job_type_label": "Full-time",
        "role_label": "Engineering, Machine learning",
        "apply_link": "https://account.ycombinator.com/authenticate?continue=https%3A%2F%2Fwww.workatastartup.com%2Fapplication%3Fsignup_job_id%3D94746",
        "external_ats_url": "",
        "requires_yc_auth": True,
        "is_closed": False,
        "blockers": {
            "expired_login": True,
            "recaptcha": False,
            "hcaptcha": False,
            "closed_listing": False,
        },
        "fields": [],
    }
    res = YCombinatorApplicationAdapter().fill_application(
        page=page,
        profile=_student_profile(),
        resume_pdf_path=None,
        cover_letter_path=None,
        cover_letter_text="",
        job_title_expected="Applied AI Engineer",
        company_expected="Infer",
        out_dir=tmp_path,
        app_tag="app_yc_test",
        fill_only=True,
    )
    assert res["submitted"] is False
    assert res["vacancy_match_verified"] is True
    assert "expired_login" in res["blockers_detected"]
    assert "experience_mismatch_needs_review" in res["blockers_detected"]
    assert res["recommended_status"] == "AWAITING_USER_INPUT"


def test_fabrichq_adapter_never_checks_privacy_or_fabricates_yoe(tmp_path: Path):
    page = MagicMock()
    page.evaluate.return_value = {
        "url": "https://app.fabrichq.ai/jobs/47645a0e-134c-4ab0-8fbf-ee196c1ba1d8",
        "page_title": "Fabric | Fastest way to land your dream job",
        "job_heading": "Full Stack Developer – Cityfurnish",
        "body_text_snippet": "Full Stack Developer – Cityfurnish 3 - 7 years experience Take Interview",
        "has_india_prefix": True,
        "has_take_interview": True,
        "has_privacy_consent": True,
        "is_closed": False,
        "blockers": {
            "recaptcha": False,
            "hcaptcha": False,
            "legal_declaration": True,
            "multi_step_interview": True,
            "closed_listing": False,
        },
        "fields": [
            {"tag": "input", "type": "text", "id": ":r0:", "name": "name", "label": "Name *", "required": True, "value": ""},
            {"tag": "input", "type": "text", "id": ":r1:", "name": "email", "label": "Email *", "required": True, "value": ""},
            {"tag": "input", "type": "text", "id": ":r2:", "name": "phone", "label": "Phone *", "required": True, "value": ""},
            {"tag": "input", "type": "checkbox", "id": "", "name": "", "label": "Privacy Policy", "required": True, "value": ""},
        ],
    }
    mock_loc = MagicMock()
    page.locator.return_value = mock_loc

    res = FabricHQApplicationAdapter().fill_application(
        page=page,
        profile=_student_profile(),
        resume_pdf_path=None,
        cover_letter_path=None,
        cover_letter_text="",
        job_title_expected="Full Stack Engineer",
        company_expected="Cityfurnish",
        out_dir=tmp_path,
        app_tag="app_fq_test",
        fill_only=True,
    )
    assert res["submitted"] is False
    assert res["vacancy_match_verified"] is True
    assert res["min_years_exp"] == 3 and res["max_years_exp"] == 7
    assert {f["field"] for f in res["filled_fields"]} == {"name", "email", "phone"}
    assert any(f["field"] == "phone" and f["value_preview"] == "9876543210" for f in res["filled_fields"])
    assert "legal_declaration" in res["blockers_detected"]
    assert "multi_step_interview" in res["blockers_detected"]
    assert "experience_mismatch_needs_review" in res["blockers_detected"]
    assert res["recommended_status"] == "AWAITING_USER_INPUT"
    # Privacy checkbox must never have .check() or .click() called
    assert mock_loc.first.check.call_count == 0
    assert mock_loc.first.click.call_count == 0


def test_ats_adapters_never_map_prose_textarea_mentioning_email_to_email_field():
    from application_engine.adapters.ashby_app import _classify_ashby_field
    from application_engine.adapters.greenhouse_app import _classify_greenhouse_field
    from application_engine.adapters.lever_app import _classify_lever_field

    prose_label = (
        "In this role you will be interacting with clients via email. "
        "Could you share an example of a technical or complex problem you have solved for a client?*"
    )
    assert _classify_greenhouse_field(prose_label, "question_67350830", "", "textarea")["canonical"] is None
    assert _classify_lever_field(prose_label, "cards[x][field0]", "textarea")["canonical"] is None
    assert _classify_ashby_field(prose_label, "q1", "textarea")["canonical"] is None
    assert _classify_greenhouse_field("Email*", "email", "email", "text")["canonical"] == "email"
    assert _classify_lever_field("Email *", "email", "email")["canonical"] == "email"
    assert _classify_ashby_field("Email*", "email", "email")["canonical"] == "email"
