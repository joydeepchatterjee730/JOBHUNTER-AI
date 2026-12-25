from __future__ import annotations

import base64
import html as html_lib
import re
from email.utils import parseaddr
from typing import Any

from core.utils import utc_now_iso
from database.db import Database

# Exact 9 canonical classifications
EVENT_TYPES = (
    "APPLICATION_RECEIVED",
    "UNDER_REVIEW",
    "SHORTLISTED",
    "ASSESSMENT_INVITATION",
    "INTERVIEW_INVITATION",
    "GD_INVITATION",
    "ADDITIONAL_INFO_REQUESTED",
    "REJECTION",
    "OFFER",
    "OTHER_RELEVANT",
    "OUTGOING_MESSAGE",
    "NEEDS_REVIEW",
    "IRRELEVANT",
)

NOTIFIABLE_EVENT_TYPES = {
    "APPLICATION_RECEIVED",
    "UNDER_REVIEW",
    "SHORTLISTED",
    "ASSESSMENT_INVITATION",
    "INTERVIEW_INVITATION",
    "GD_INVITATION",
    "ADDITIONAL_INFO_REQUESTED",
    "REJECTION",
    "OFFER",
    "OTHER_RELEVANT",
}

_ATS_OR_CAREERS_DOMAIN_RE = re.compile(
    r"(?:@|\.)(?:greenhouse\.io|greenhouse-mail\.io|lever\.co|hire\.lever\.co|"
    r"ashbyhq\.com|myworkday\.com|smartrecruiters\.com|icims\.com|taleo\.net|"
    r"workablemail\.com|breezy\.hr|recruitee\.com|hackerrank\.com|codility\.com|"
    r"codesignal\.com|karat\.com|careers\.[a-z0-9.\-]+|jobs\.[a-z0-9.\-]+|talent\.[a-z0-9.\-]+|"
    r"dreamshift\.dev|albert\.com|taskdesk\.dev)\b",
    re.IGNORECASE,
)
_HIRING_LOCAL_RE = re.compile(
    r"^(?:hiring|recruiting|recruiters?|talent|careers?|jobs|peopleops|hr|interviews?|assessments?|noreply-careers|donotreply)(?:[.\-_+]|$)",
    re.IGNORECASE,
)

# Explicit non-employer sender / domain blocklist
_NON_EMPLOYER_SENDER_RE = re.compile(
    r"(?:@|\.)(?:github\.com|nptel\.iitm\.ac\.in|iitm\.ac\.in|udemy\.com|coursera\.org|"
    r"edx\.org|khanacademy\.org|accounts\.google\.com|noreply\.google\.com|"
    r"mail\.linkedin\.com|notifications\.github\.com|facebookmail\.com|instagram\.com|"
    r"x\.com|twitter\.com|discord\.com|youtube\.com|spotify\.com|amazon\.in|flipkart\.com|"
    r"swiggy\.in|zomato\.com|paytm\.com|bank|mailer|campaign)\b",
    re.IGNORECASE,
)
_NON_EMPLOYER_DISPLAY_RE = re.compile(
    r"\b(?:campaign\s+mailer|newsletter|early\s+bird|onlinecourses|security\s+alert|github)\b",
    re.IGNORECASE,
)
_NON_JOB_SUBJECT_RE = re.compile(
    r"(?:\boauth\b|third-party\s+oauth|added\s+to\s+your\s+account|\bnewsletter\b|"
    r"early\s+bird\s+offer|build\s+your\s+own\s+ai\s+application|course\s+enrollment|"
    r"webinar|workshop|discount|coupon|sale\s+ends|security\s+alert|password\s+reset|"
    r"verification\s+code|\botp\b|sign-in\s+attempt|pull\s+request|repository|commit)",
    re.IGNORECASE,
)

_MEETING_RE = re.compile(
    r"https?://(?:meet\.google\.com|[\w\-]+\.zoom\.us|teams\.microsoft\.com|calendly\.com)/[^\s<>\"]+",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})(?:\s+(?:at\s+)?\d{1,2}:\d{2}\s*(?:AM|PM|IST|UTC|EST|PST)?)?\b",
    re.IGNORECASE,
)

# Conditional / boilerplate phrases mentioning "not selected" etc. that must NEVER trigger REJECTION!
_CONDITIONAL_REJECTION_RE = re.compile(
    r"(?:if\s+you\s+(?:see\s+the\s+job|are|were|do\s+not|are\s+not)[^.]{0,180}(?:not\s+selected|withdrew|no\s+longer\s+open|inactive)|"
    r"should\s+you\s+not\s+be\s+selected|"
    r"whether\s+or\s+not\s+you\s+are\s+selected|"
    r"if\s+you\s+['’]?re\s+selected\s+for\s+an\s+interview|"
    r"inactive\s+state[^.]{0,120}not\s+selected)",
    re.IGNORECASE,
)

# Unconditional employer rejection phrases
_STRICT_REJECTION_RE = re.compile(
    r"(?:we\s+(?:regret|are\s+sorry)\s+to\s+(?:inform|let\s+you\s+know)|"
    r"unfortunately[^.]{0,120}(?:not\s+moving\s+forward|will\s+not\s+be\s+(?:moving|proceeding)|decided\s+not\s+to|other\s+candidates|not\s+selected|unable\s+to\s+offer)|"
    r"decided\s+(?:to\s+pursue|to\s+move\s+forward\s+with)\s+other\s+candidates|"
    r"we\s+(?:will\s+not|won['’]t)\s+be\s+(?:moving\s+forward|proceeding)|"
    r"your\s+application\s+(?:was|has\s+been)\s+(?:not\s+selected|declined|unsuccessful)|"
    r"we\s+have\s+decided\s+not\s+to\s+(?:move\s+forward|proceed))",
    re.IGNORECASE,
)

# Strict employment offer phrases (never matches "Early Bird Offer" or "special offer"!)
_STRICT_OFFER_RE = re.compile(
    r"(?:pleased\s+to\s+(?:extend|offer)\s+you\s+(?:a|an|the)\s+(?:position|role|offer|internship)|"
    r"formal\s+(?:job\s+)?offer\s+(?:letter|of\s+employment)|"
    r"attached\s+(?:is\s+)?your\s+offer\s+letter|"
    r"extend\s+an\s+offer\s+of\s+employment|"
    r"congratulations[^.]{0,80}(?:offer|position|role|selected\s+for))",
    re.IGNORECASE,
)

_GD_RE = re.compile(r"\b(?:group\s+discussion|gd\s+round|panel\s+discussion)\b", re.IGNORECASE)
_INTERVIEW_RE = re.compile(
    r"(?:interview\s+invitation|invited\s+to\s+(?:an?\s+)?interview|schedule\s+(?:an?\s+|your\s+)interview|"
    r"technical\s+interview|phone\s+screen|hiring\s+manager\s+call|book\s+a\s+time\s+to\s+(?:chat|speak|interview))",
    re.IGNORECASE,
)
_ASSESSMENT_RE = re.compile(
    r"(?:online\s+assessment|coding\s+challenge|coding\s+test|take-home\s+(?:assignment|project|challenge)|"
    r"assessment\s+link|complete\s+the\s+assessment|hackerrank|codility|codesignal)",
    re.IGNORECASE,
)
_SHORTLISTED_RE = re.compile(
    r"(?:you\s+have\s+been\s+shortlisted|pleased\s+to\s+inform\s+you[^.]{0,80}shortlisted|"
    r"selected\s+for\s+the\s+next\s+round|moving\s+you\s+forward\s+to\s+the\s+next\s+stage|"
    r"shortlisted\s+for\s+(?:this|the)\s+(?:role|position|internship))",
    re.IGNORECASE,
)
_ADDITIONAL_INFO_RE = re.compile(
    r"(?:additional\s+(?:information|documents?)\s+required|please\s+(?:provide|send|submit|upload)\s+(?:your|the)\s+(?:updated\s+)?(?:resume|transcript|portfolio|documents?|details)|"
    r"action\s+required[^.]{0,80}(?:upload|submit|provide|reply))",
    re.IGNORECASE,
)
_ASSESSMENT_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:hackerrank\.com|codility\.com|codesignal\.com|karat\.com|leetcode\.com)/[^\s<>\"]+",
    re.IGNORECASE,
)
_UNDER_REVIEW_RE = re.compile(
    r"(?:being\s+evaluated|review\s+process|currently\s+reviewing|go\s+through\s+all\s+of\s+them|"
    r"under\s+review|reviewing\s+your\s+application|hear\s+back\s+from\s+us\s+within|"
    r"application\s+is\s+under\s+consideration|carefully\s+reviewing)",
    re.IGNORECASE,
)
_RECEIVED_RE = re.compile(
    r"(?:thank\s+you\s+for\s+(?:applying|your\s+application|taking\s+the\s+time\s+to\s+(?:apply|submit\s+your\s+application))|"
    r"thanks\s+(?:a\s+lot\s+)?for\s+applying|"
    r"we\s+(?:have\s+)?received\s+your\s+application|"
    r"application\s+(?:was\s+)?successfully\s+submitted|"
    r"confirmation\s+of\s+your\s+application)",
    re.IGNORECASE,
)


def strip_html_to_text(raw: str) -> str:
    """Strip HTML tags/scripts/styles cleanly into plain readable text."""
    if not raw:
        return ""
    txt = re.sub(r"<style.*?</style>|<script.*?</script>", " ", raw, flags=re.S | re.I)
    txt = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    txt = html_lib.unescape(txt)
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt.strip()


def _extract_sender_email(sender: str) -> str:
    _, addr = parseaddr(sender or "")
    return (addr or "").strip().lower()


def is_self_sent_email(sender: str, candidate_email: str, label_ids: list[str] | None = None) -> bool:
    if label_ids and "SENT" in {str(l).upper() for l in label_ids}:
        return True
    addr = _extract_sender_email(sender)
    cand = (candidate_email or "").strip().lower()
    return bool(cand and addr and addr == cand)


def is_relevant_employer_email(
    sender: str,
    subject: str,
    known_companies: set[str],
    known_domains: set[str],
    *,
    candidate_email: str = "",
    label_ids: list[str] | None = None,
    body: str = "",
    headers: dict[str, str] | None = None,
) -> bool:
    """Strict employer-email filter blocking sent mail, OAuth/security alerts, and newsletters."""
    if is_self_sent_email(sender, candidate_email, label_ids):
        return False

    sender_addr = _extract_sender_email(sender)
    sender_low = (sender or "").lower()
    sub_low = (subject or "").lower()
    local_part = sender_addr.split("@", 1)[0] if "@" in sender_addr else ""

    # Block known non-employer senders / newsletters / security alerts
    if _NON_EMPLOYER_SENDER_RE.search(sender_addr) or _NON_EMPLOYER_DISPLAY_RE.search(sender_low):
        return False
    if _NON_JOB_SUBJECT_RE.search(sub_low):
        return False

    # Block marketing/bulk emails carrying List-Unsubscribe unless from ATS/careers/tracked domain
    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    is_ats_or_careers = bool(_ATS_OR_CAREERS_DOMAIN_RE.search(sender_addr))
    is_known_domain = any(dom and dom.lower() in sender_addr for dom in known_domains)
    is_known_company = any(len(c) >= 4 and c in f"{sender_addr} {sub_low}" for c in known_companies)
    is_hiring_local = bool(_HIRING_LOCAL_RE.match(local_part))
    if "list-unsubscribe" in hdrs and not (is_ats_or_careers or is_known_domain):
        return False

    # Positive employer identity required
    if is_ats_or_careers or is_known_domain:
        return True
    if is_known_company and (
        is_hiring_local
        or _RECEIVED_RE.search(f"{subject}\n{body}")
        or _INTERVIEW_RE.search(f"{subject}\n{body}")
        or _ASSESSMENT_RE.search(f"{subject}\n{body}")
        or _GD_RE.search(f"{subject}\n{body}")
        or _UNDER_REVIEW_RE.search(f"{subject}\n{body}")
        or _STRICT_REJECTION_RE.search(f"{subject}\n{body}")
        or _STRICT_OFFER_RE.search(f"{subject}\n{body}")
    ):
        return True
    # Only allow unmatched sender if subject+body clearly match real hiring communication from a hiring/careers address
    if is_hiring_local and (
        _RECEIVED_RE.search(f"{subject}\n{body}")
        or _INTERVIEW_RE.search(f"{subject}\n{body}")
        or _ASSESSMENT_RE.search(f"{subject}\n{body}")
        or _GD_RE.search(f"{subject}\n{body}")
        or _UNDER_REVIEW_RE.search(f"{subject}\n{body}")
        or _STRICT_OFFER_RE.search(f"{subject}\n{body}")
        or _STRICT_REJECTION_RE.search(f"{subject}\n{body}")
    ):
        return True
    return False


def classify_employer_email(
    sender: str,
    subject: str,
    body: str,
    *,
    candidate_email: str = "",
    label_ids: list[str] | None = None,
    headers: dict[str, str] | None = None,
    known_companies: set[str] | None = None,
    known_domains: set[str] | None = None,
) -> dict[str, Any]:
    """Classify an email strictly into one of the 9 canonical event types.

    Generic acknowledgements ("Thank you for your application!") are NEVER classified as REJECTION.
    Conditional boilerplate ("if you see the job moved to inactive... you were not selected") is stripped
    before checking unconditional rejection patterns.
    """
    plain_body = strip_html_to_text(body)
    if is_self_sent_email(sender, candidate_email, label_ids):
        return {
            "event_type": "OUTGOING_MESSAGE",
            "summary": f"OUTGOING_MESSAGE: {subject[:120]}",
            "confidence": 1.0,
            "classification_reason": "Sender matches candidate's own Gmail address or SENT label",
            "assessment_status": "",
            "interview_status": "",
            "gd_status": "",
            "event_datetime": None,
            "deadline": None,
            "venue": None,
            "meeting_url": None,
            "next_action": "Logged as outgoing message (not an employer response)",
        }
    if not is_relevant_employer_email(
        sender,
        subject,
        known_companies or set(),
        known_domains or set(),
        candidate_email=candidate_email,
        label_ids=label_ids,
        body=plain_body,
        headers=headers,
    ):
        return {
            "event_type": "IRRELEVANT",
            "summary": f"IRRELEVANT: {subject[:120]}",
            "confidence": 0.95,
            "classification_reason": "Non-employer sender, newsletter/bulk header, or unrelated notification subject",
            "assessment_status": "",
            "interview_status": "",
            "gd_status": "",
            "event_datetime": None,
            "deadline": None,
            "venue": None,
            "meeting_url": None,
            "next_action": "Ignored (non-employer/irrelevant email)",
        }

    # Analyze subject + body with conditional rejection disclaimers stripped out!
    combined = f"{subject}\n{plain_body}"
    combined_no_cond = _CONDITIONAL_REJECTION_RE.sub(" ", combined)

    event_type = "OTHER_RELEVANT"
    assessment_status = ""
    interview_status = ""
    gd_status = ""
    next_action = "Review employer message"

    if _STRICT_OFFER_RE.search(combined):
        event_type = "OFFER"
        next_action = "Review offer details immediately"
    elif _GD_RE.search(combined):
        event_type = "GD_INVITATION"
        gd_status = "INVITED"
        next_action = "Prepare for Group Discussion"
    elif _INTERVIEW_RE.search(combined):
        event_type = "INTERVIEW_INVITATION"
        interview_status = "INVITED"
        next_action = "Confirm interview slot & prepare"
    elif _ASSESSMENT_RE.search(combined):
        event_type = "ASSESSMENT_INVITATION"
        assessment_status = "INVITED"
        next_action = "Complete assessment before deadline"
    elif _STRICT_REJECTION_RE.search(combined_no_cond):
        event_type = "REJECTION"
        next_action = "Update notes & focus on active pipeline"
    elif _SHORTLISTED_RE.search(combined):
        event_type = "SHORTLISTED"
        next_action = "Watch for assessment or interview scheduling"
    elif _ADDITIONAL_INFO_RE.search(combined):
        event_type = "ADDITIONAL_INFO_REQUESTED"
        next_action = "Review request and respond with verified information"
    elif _UNDER_REVIEW_RE.search(combined):
        event_type = "UNDER_REVIEW"
        next_action = "Monitor for next update"
    elif _RECEIVED_RE.search(combined):
        event_type = "APPLICATION_RECEIVED"
        next_action = "Monitor for review update"

    meeting_match = _MEETING_RE.search(combined) or _ASSESSMENT_URL_RE.search(combined)
    date_match = _DATE_RE.search(combined)
    venue_match = re.search(r"(?:venue|location|address)\s*:\s*([^\n]{5,120})", plain_body, re.IGNORECASE)
    deadline_match = re.search(r"(?:deadline|due by|complete by|expires on)\s*[:\-]?\s*([^\n]{4,80})", plain_body, re.IGNORECASE)
    raw_deadline = deadline_match.group(1).strip() if deadline_match else None
    if raw_deadline:
        raw_deadline = re.sub(r"\s*https?://\S+.*$", "", raw_deadline).strip(" .,-;|") or None

    confidence = 0.9
    reason = f"Matched verified hiring pattern for {event_type}"
    if event_type == "OTHER_RELEVANT":
        confidence = 0.45
        reason = "Employer/ATS sender matched, but no decisive stage change phrase found"

    return {
        "event_type": event_type,
        "summary": f"{event_type}: {subject[:120]}",
        "confidence": confidence,
        "classification_reason": reason,
        "assessment_status": assessment_status,
        "interview_status": interview_status,
        "gd_status": gd_status,
        "event_datetime": date_match.group(0) if date_match else None,
        "deadline": raw_deadline,
        "venue": venue_match.group(1).strip() if venue_match else None,
        "meeting_url": meeting_match.group(0).rstrip(".,)") if meeting_match else None,
        "next_action": next_action,
    }


def _decode_gmail_body(payload: dict[str, Any]) -> str:
    if not payload:
        return ""
    body_data = (payload.get("body") or {}).get("data")
    mime = (payload.get("mimeType") or "").lower()
    if body_data and mime.startswith("text/plain"):
        return base64.urlsafe_b64decode(body_data.encode("ascii")).decode("utf-8", errors="replace")
    parts = payload.get("parts") or []
    plain_parts: list[str] = []
    html_parts: list[str] = []
    for part in parts:
        pmime = (part.get("mimeType") or "").lower()
        txt = _decode_gmail_body(part)
        if txt:
            if "text/html" in pmime:
                html_parts.append(txt)
            else:
                plain_parts.append(txt)
    if plain_parts:
        return "\n".join(plain_parts)
    if html_parts:
        return "\n".join(html_parts)
    if body_data:
        return base64.urlsafe_b64decode(body_data.encode("ascii")).decode("utf-8", errors="replace")
    return ""


class GmailInboxMonitor:
    """Strict read-only Gmail inbox monitor (`gmail.readonly` only, never modifies/deletes mail)."""

    def __init__(self, db: Database, gmail_client: Any) -> None:
        self.db = db
        self.gmail = gmail_client

    def _known_targets(self) -> tuple[list[dict[str, Any]], set[str], set[str]]:
        apps = self.db.list_applications()
        tracked = [
            a for a in apps
            if a.get("status") in {
                "EMAIL_SENT", "DELIVERY_CONFIRMED", "APPLIED", "SUBMISSION_UNVERIFIED",
                "APPLICATION_RECEIVED", "UNDER_REVIEW", "SHORTLISTED",
                "ASSESSMENT_SCHEDULED", "INTERVIEW_SCHEDULED", "GD_SCHEDULED",
                "ADDITIONAL_INFO_REQUESTED", "WAITING_FOR_CLEVER", "AWAITING_USER_INPUT",
            }
        ]
        companies = {str(a.get("company") or "").strip().lower() for a in tracked if len(str(a.get("company") or "").strip()) >= 3}
        domains = {"dreamshift.dev", "albert.com"}
        return tracked, companies, domains

    def _match_application(self, sender: str, subject: str, tracked: list[dict[str, Any]]) -> str | None:
        hay = f"{sender} {subject}".lower()
        for a in tracked:
            comp = str(a.get("company") or "").strip().lower()
            if comp and len(comp) >= 4 and comp in hay:
                return str(a["application_id"])
            if comp == "taskdesk" and "dreamshift" in hay:
                return str(a["application_id"])
        return None

    def process_message_dict(
        self,
        msg: dict[str, Any],
        *,
        tracked: list[dict[str, Any]],
        companies: set[str],
        domains: set[str],
        candidate_email: str = "",
        reprocess_existing: bool = False,
    ) -> dict[str, Any] | None:
        """Process a single Gmail `messages.get` payload strictly with deduplication."""
        gid = str(msg.get("id") or "")
        if not gid:
            return None
        if not reprocess_existing:
            with self.db.transaction() as conn:
                if conn.execute("SELECT 1 FROM processed_emails WHERE gmail_message_id = ?", (gid,)).fetchone():
                    return None

        cand_email = candidate_email or str(getattr(self.gmail, "expected_email", "") or "")
        labels = [str(l) for l in (msg.get("labelIds") or [])]
        headers = {
            str(h.get("name") or "").lower(): str(h.get("value") or "")
            for h in ((msg.get("payload") or {}).get("headers") or [])
        }
        sender = headers.get("from", "")
        subject = headers.get("subject", "")
        date_hdr = headers.get("date", "")
        body = _decode_gmail_body(msg.get("payload") or {}) or str(msg.get("snippet") or "")

        parsed = classify_employer_email(
            sender,
            subject,
            body,
            candidate_email=cand_email,
            label_ids=labels,
            headers=headers,
            known_companies=companies,
            known_domains=domains,
        )
        is_relevant = parsed["event_type"] not in {"IRRELEVANT", "OUTGOING_MESSAGE", "NEEDS_REVIEW"}
        app_id = self._match_application(sender, subject, tracked) if is_relevant else None
        now = utc_now_iso()

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO processed_emails (
                    gmail_message_id, thread_id, application_id, sender, subject,
                    event_type, event_summary, event_datetime, deadline, venue,
                    meeting_url, next_action, received_at, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(gmail_message_id) DO UPDATE SET
                    application_id=excluded.application_id,
                    event_type=excluded.event_type,
                    event_summary=excluded.event_summary,
                    event_datetime=excluded.event_datetime,
                    deadline=excluded.deadline,
                    venue=excluded.venue,
                    meeting_url=excluded.meeting_url,
                    next_action=excluded.next_action,
                    processed_at=excluded.processed_at
                """,
                (
                    gid,
                    msg.get("threadId"),
                    app_id,
                    sender,
                    subject,
                    parsed["event_type"],
                    parsed["summary"],
                    parsed["event_datetime"],
                    parsed["deadline"],
                    parsed["venue"],
                    parsed["meeting_url"],
                    parsed["next_action"],
                    date_hdr,
                    now,
                ),
            )
            if is_relevant and app_id:
                conn.execute(
                    """
                    INSERT INTO application_monitoring (
                        application_id, last_checked_at, latest_employer_update,
                        assessment_status, interview_status, gd_status,
                        interview_datetime, venue, meeting_url, deadline,
                        next_action, monitor_status, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'UPDATED', ?)
                    ON CONFLICT(application_id) DO UPDATE SET
                        last_checked_at = excluded.last_checked_at,
                        latest_employer_update = excluded.latest_employer_update,
                        assessment_status = CASE WHEN excluded.assessment_status != '' THEN excluded.assessment_status ELSE application_monitoring.assessment_status END,
                        interview_status = CASE WHEN excluded.interview_status != '' THEN excluded.interview_status ELSE application_monitoring.interview_status END,
                        gd_status = CASE WHEN excluded.gd_status != '' THEN excluded.gd_status ELSE application_monitoring.gd_status END,
                        interview_datetime = COALESCE(excluded.interview_datetime, application_monitoring.interview_datetime),
                        venue = COALESCE(excluded.venue, application_monitoring.venue),
                        meeting_url = COALESCE(excluded.meeting_url, application_monitoring.meeting_url),
                        deadline = COALESCE(excluded.deadline, application_monitoring.deadline),
                        next_action = excluded.next_action,
                        monitor_status = 'UPDATED',
                        updated_at = excluded.updated_at
                    """,
                    (
                        app_id, now, parsed["summary"],
                        parsed["assessment_status"], parsed["interview_status"], parsed["gd_status"],
                        parsed["event_datetime"], parsed["venue"], parsed["meeting_url"], parsed["deadline"],
                        parsed["next_action"], now,
                    ),
                )
        prev_status = ""
        new_status = ""
        company = ""
        job_title = ""
        if is_relevant and app_id:
            from core.statuses import EVENT_TO_APP_STATUS, LIFECYCLE_PRECEDENCE

            cur_app = self.db.get_application(app_id)
            if cur_app:
                prev_status = str(cur_app.get("status") or "")
                job_row = self.db.get_job(cur_app["job_id"]) or {}
                company = str(job_row.get("company") or "")
                job_title = str(job_row.get("title") or "")
                mapped = EVENT_TO_APP_STATUS.get(parsed["event_type"], "")
                human_req = parsed["event_type"] in {
                    "ASSESSMENT_INVITATION", "INTERVIEW_INVITATION", "GD_INVITATION",
                    "ADDITIONAL_INFO_REQUESTED", "OFFER",
                }
                # Only advance application status when supported by verified event & higher/equal precedence
                if mapped and LIFECYCLE_PRECEDENCE.get(mapped, 0) > LIFECYCLE_PRECEDENCE.get(prev_status, 0):
                    new_status = mapped
                    self.db.update_application_status(
                        app_id,
                        new_status,
                        details=f"Verified Gmail event {parsed['event_type']} ({gid}): {subject[:120]}",
                    )
                else:
                    new_status = mapped or prev_status

                with self.db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO recruitment_events (
                            event_id, application_id, event_type, previous_status, new_status,
                            evidence_source, evidence_ref, summary, event_datetime, deadline,
                            venue, meeting_url, next_action, human_required, created_at
                        ) VALUES (?, ?, ?, ?, ?, 'gmail_inbox', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            f"rev_{gid}", app_id, parsed["event_type"], prev_status, new_status,
                            gid, parsed["summary"], parsed["event_datetime"], parsed["deadline"],
                            parsed["venue"], parsed["meeting_url"], parsed["next_action"],
                            1 if human_req else 0, now,
                        ),
                    )
                    if parsed["event_type"] in {"ASSESSMENT_INVITATION", "INTERVIEW_INVITATION", "GD_INVITATION"}:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO interviews (
                                interview_id, application_id, company, role, round_name,
                                interview_date, result, notes, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'SCHEDULED', ?, ?)
                            """,
                            (
                                f"int_{gid}", app_id, company, job_title, parsed["event_type"],
                                parsed["event_datetime"] or parsed["deadline"] or "",
                                f"From Gmail ({gid}): {subject[:120]}", now,
                            ),
                        )

        if not is_relevant:
            return None
        return {
            "gmail_message_id": gid,
            "application_id": app_id,
            "company": company,
            "job_title": job_title,
            "previous_status": prev_status,
            "new_status": new_status or parsed["event_type"],
            "source": "gmail_inbox",
            "detected_at": now,
            "sender": sender,
            "subject": subject,
            **parsed,
        }

    def poll_inbox(
        self,
        *,
        max_results: int = 25,
        query: str = "newer_than:30d -from:me -in:sent (application OR interview OR assessment OR coding OR offer OR greenhouse OR lever OR ashby OR dreamshift OR albert OR careers)",
        reprocess_existing: bool = False,
    ) -> dict[str, Any]:
        """Poll Gmail read-only API safely; excludes sent mail, newsletters, and OAuth alerts."""
        st = self.gmail.status()
        if not st.get("authenticated"):
            return {"ok": False, "status": "GMAIL_NOT_AUTHENTICATED", "events": []}
        granted = set(st.get("granted_scopes") or [])
        if "https://www.googleapis.com/auth/gmail.readonly" not in granted:
            return {
                "ok": False,
                "status": "READONLY_CONSENT_REQUIRED",
                "message": "Run `py -3.13 main.py auth gmail --include-readonly` once to grant gmail.readonly alongside gmail.send.",
                "events": [],
            }
        try:
            service = self.gmail.build_service()
            listed = service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
            msgs = listed.get("messages") or []
            tracked, companies, domains = self._known_targets()
            events: list[dict[str, Any]] = []
            for item in msgs:
                full = service.users().messages().get(userId="me", id=item["id"], format="full").execute()
                ev = self.process_message_dict(
                    full,
                    tracked=tracked,
                    companies=companies,
                    domains=domains,
                    candidate_email=str(st.get("expected_email") or ""),
                    reprocess_existing=reprocess_existing,
                )
                if ev:
                    events.append(ev)
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO monitoring_checkpoints (checkpoint_key, value, updated_at)
                    VALUES ('gmail_inbox_last_poll', ?, ?)
                    ON CONFLICT(checkpoint_key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (utc_now_iso(), utc_now_iso()),
                )
            return {
                "ok": True,
                "status": "POLLED",
                "messages_scanned": len(msgs),
                "events_detected": len(events),
                "events": events,
            }
        except Exception as exc:
            return {"ok": False, "status": "POLL_ERROR", "error": f"{type(exc).__name__}: {exc}", "events": []}
