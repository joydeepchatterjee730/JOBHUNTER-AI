from __future__ import annotations

from enum import Enum


class ApplicationStatus(str, Enum):
    DISCOVERED = "DISCOVERED"
    ANALYZING = "ANALYZING"
    ELIGIBLE = "ELIGIBLE"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"
    REJECTED = "REJECTED"
    RESUME_GENERATED = "RESUME_GENERATED"
    WAITING_FOR_CLEVER = "WAITING_FOR_CLEVER"
    HUMANIZED = "HUMANIZED"
    HUMANIZATION_FAILED = "HUMANIZATION_FAILED"
    CONTENT_VALIDATED = "CONTENT_VALIDATED"
    PREPARED = "PREPARED"
    READY_FOR_SUBMISSION = "READY_FOR_SUBMISSION"
    AWAITING_USER_INPUT = "AWAITING_USER_INPUT"
    PAUSED_FOR_HUMAN_ACTION = "PAUSED_FOR_HUMAN_ACTION"
    SUBMITTING = "SUBMITTING"
    EMAIL_SENT = "EMAIL_SENT"
    DELIVERY_CONFIRMED = "DELIVERY_CONFIRMED"
    APPLIED = "APPLIED"
    APPLICATION_RECEIVED = "APPLICATION_RECEIVED"
    UNDER_REVIEW = "UNDER_REVIEW"
    SHORTLISTED = "SHORTLISTED"
    ASSESSMENT_SCHEDULED = "ASSESSMENT_SCHEDULED"
    INTERVIEW_SCHEDULED = "INTERVIEW_SCHEDULED"
    GD_SCHEDULED = "GD_SCHEDULED"
    ADDITIONAL_INFO_REQUESTED = "ADDITIONAL_INFO_REQUESTED"
    OFFER_RECEIVED = "OFFER_RECEIVED"
    WITHDRAWN = "WITHDRAWN"
    SUBMISSION_UNVERIFIED = "SUBMISSION_UNVERIFIED"
    FAILED = "FAILED"
    CLOSED = "CLOSED"
    EXPIRED = "EXPIRED"


class ListingStatus(str, Enum):
    OPEN_AND_ACTIONABLE = "OPEN_AND_ACTIONABLE"
    OPEN_NEEDS_VERIFICATION = "OPEN_NEEDS_VERIFICATION"
    CLOSED = "CLOSED"
    EXPIRED = "EXPIRED"
    STALE = "STALE"
    DUPLICATE = "DUPLICATE"
    SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"


class HumanizationStatus(str, Enum):
    GENERATED = "GENERATED"
    WAITING_FOR_CLEVER = "WAITING_FOR_CLEVER"
    HUMANIZED = "HUMANIZED"
    CLEVER_WIDGET_OUTPUT_USER_CONFIRMED = "CLEVER_WIDGET_OUTPUT_USER_CONFIRMED"
    USER_AUTHORIZED_EXCEPTION = "USER_AUTHORIZED_EXCEPTION"
    SKIPPED_NOT_ELIGIBLE = "SKIPPED_NOT_ELIGIBLE"
    SKIPPED_ALREADY_SUBMITTED = "SKIPPED_ALREADY_SUBMITTED"
    HUMANIZATION_FAILED = "HUMANIZATION_FAILED"
    FACTS_VALIDATED = "FACTS_VALIDATED"
    READY_FOR_APPLICATION = "READY_FOR_APPLICATION"
    CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE = (
        "CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE"
    )


# Application statuses that must NEVER appear in active pending Clever/submission queues
NON_ACTIONABLE_APPLICATION_STATUSES = {
    ApplicationStatus.NOT_ELIGIBLE.value,
    ApplicationStatus.REJECTED.value,
    ApplicationStatus.CLOSED.value,
    ApplicationStatus.EXPIRED.value,
    ApplicationStatus.APPLIED.value,
    ApplicationStatus.EMAIL_SENT.value,
    ApplicationStatus.DELIVERY_CONFIRMED.value,
}

# Humanization statuses considered terminal/excluded (not pending work)
TERMINAL_HUMANIZATION_STATUSES = {
    HumanizationStatus.HUMANIZED.value,
    HumanizationStatus.CLEVER_WIDGET_OUTPUT_USER_CONFIRMED.value,
    HumanizationStatus.FACTS_VALIDATED.value,
    HumanizationStatus.USER_AUTHORIZED_EXCEPTION.value,
    HumanizationStatus.SKIPPED_NOT_ELIGIBLE.value,
    HumanizationStatus.SKIPPED_ALREADY_SUBMITTED.value,
}

_EXCLUDED_APP_STATUSES = {
    ApplicationStatus.CLOSED.value,
    ApplicationStatus.EXPIRED.value,
    ApplicationStatus.NOT_ELIGIBLE.value,
    ApplicationStatus.REJECTED.value,
}
_SUBMITTED_APP_STATUSES = {
    ApplicationStatus.APPLIED.value,
    ApplicationStatus.EMAIL_SENT.value,
    ApplicationStatus.DELIVERY_CONFIRMED.value,
}
_ACTIVE_HUMANIZATION_PENDING_STATUSES = {
    HumanizationStatus.WAITING_FOR_CLEVER.value,
    HumanizationStatus.GENERATED.value,
    HumanizationStatus.CLEVER_AUTOMATION_BLOCKED_EXTERNAL_API_UNAVAILABLE.value,
}


def effective_humanization_status(app_status: str | None, raw_humanization_status: str | None) -> str:
    """Compute the reconciled display/effective Clever status without mutating historical rows."""
    ast = str(app_status or "")
    hst = str(raw_humanization_status or "")
    if ast in _EXCLUDED_APP_STATUSES:
        if hst in {
            HumanizationStatus.SKIPPED_NOT_ELIGIBLE.value,
            HumanizationStatus.SKIPPED_ALREADY_SUBMITTED.value,
        }:
            return hst
        return HumanizationStatus.SKIPPED_NOT_ELIGIBLE.value
    if ast in _SUBMITTED_APP_STATUSES:
        if hst in _ACTIVE_HUMANIZATION_PENDING_STATUSES or not hst:
            return HumanizationStatus.SKIPPED_ALREADY_SUBMITTED.value
        return hst
    return hst or HumanizationStatus.WAITING_FOR_CLEVER.value


# Humanization statuses allowed to pass the humanization gate (only after factual validation!)
PASSED_HUMANIZATION_STATUSES = {
    HumanizationStatus.HUMANIZED.value,
    HumanizationStatus.CLEVER_WIDGET_OUTPUT_USER_CONFIRMED.value,
}


class SourceClassification(str, Enum):
    FULLY_SUPPORTED = "FULLY_SUPPORTED"
    DISCOVERY_ONLY = "DISCOVERY_ONLY"
    LIMITED_BROWSER_AUTOMATION = "LIMITED_BROWSER_AUTOMATION"
    MANUAL_AUTHORIZATION_REQUIRED = "MANUAL_AUTHORIZATION_REQUIRED"
    NOT_SUPPORTED = "NOT_SUPPORTED"


class FitClassification(str, Enum):
    EXCELLENT_MATCH = "Excellent Match"
    STRONG_MATCH = "Strong Match"
    MODERATE_MATCH = "Moderate Match"
    WEAK_MATCH = "Weak Match"
    NOT_ELIGIBLE = "Not Eligible"


class AuthorizationMode(str, Enum):
    MODE_1_PREPARE_ONLY = "MODE_1_PREPARE_ONLY"
    MODE_2_BATCH_APPROVAL = "MODE_2_BATCH_APPROVAL"
    MODE_3_AUTONOMOUS_AUTHORIZED = "MODE_3_AUTONOMOUS_AUTHORIZED"
    AUTO_SUBMIT_WITH_HUMAN_VERIFICATION = "AUTO_SUBMIT_WITH_HUMAN_VERIFICATION"


# Terminal statuses that must never be re-submitted
TERMINAL_APPLIED_STATUSES = {
    ApplicationStatus.APPLIED.value,
    ApplicationStatus.APPLICATION_RECEIVED.value,
    ApplicationStatus.UNDER_REVIEW.value,
    ApplicationStatus.SHORTLISTED.value,
    ApplicationStatus.ASSESSMENT_SCHEDULED.value,
    ApplicationStatus.INTERVIEW_SCHEDULED.value,
    ApplicationStatus.GD_SCHEDULED.value,
    ApplicationStatus.OFFER_RECEIVED.value,
}

# Verified employer-event -> canonical recruitment lifecycle stage mapping
EVENT_TO_LIFECYCLE_STAGE = {
    "APPLICATION_RECEIVED": "Application Received",
    "UNDER_REVIEW": "Under Review",
    "SHORTLISTED": "Shortlisted",
    "ASSESSMENT_INVITATION": "Assessment / Coding Test",
    "INTERVIEW_INVITATION": "Interview Scheduled",
    "GD_INVITATION": "Group Discussion Scheduled",
    "ADDITIONAL_INFO_REQUESTED": "Additional Information Requested",
    "OFFER": "Offer Received / Selected",
    "REJECTION": "Rejected",
    "WITHDRAWN": "Withdrawn",
    "CLOSED": "Closed",
}

EVENT_TO_APP_STATUS = {
    "APPLICATION_RECEIVED": ApplicationStatus.APPLICATION_RECEIVED.value,
    "UNDER_REVIEW": ApplicationStatus.UNDER_REVIEW.value,
    "SHORTLISTED": ApplicationStatus.SHORTLISTED.value,
    "ASSESSMENT_INVITATION": ApplicationStatus.ASSESSMENT_SCHEDULED.value,
    "INTERVIEW_INVITATION": ApplicationStatus.INTERVIEW_SCHEDULED.value,
    "GD_INVITATION": ApplicationStatus.GD_SCHEDULED.value,
    "ADDITIONAL_INFO_REQUESTED": ApplicationStatus.ADDITIONAL_INFO_REQUESTED.value,
    "OFFER": ApplicationStatus.OFFER_RECEIVED.value,
    "REJECTION": ApplicationStatus.REJECTED.value,
    "WITHDRAWN": ApplicationStatus.WITHDRAWN.value,
    "CLOSED": ApplicationStatus.CLOSED.value,
}

# Ordered precedence so an older/weaker acknowledgement never overwrites a stronger stage
LIFECYCLE_PRECEDENCE = {
    "PREPARED": 1,
    "CONTENT_VALIDATED": 1,
    "WAITING_FOR_CLEVER": 1,
    "AWAITING_USER_INPUT": 1,
    "PAUSED_FOR_HUMAN_ACTION": 1,
    "EMAIL_SENT": 2,
    "DELIVERY_CONFIRMED": 2,
    "APPLIED": 3,
    "APPLICATION_RECEIVED": 4,
    "UNDER_REVIEW": 5,
    "ADDITIONAL_INFO_REQUESTED": 6,
    "SHORTLISTED": 7,
    "ASSESSMENT_SCHEDULED": 8,
    "INTERVIEW_SCHEDULED": 9,
    "GD_SCHEDULED": 9,
    "OFFER_RECEIVED": 11,
    "REJECTED": 10,
    "WITHDRAWN": 12,
    "CLOSED": 12,
}
