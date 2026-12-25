from __future__ import annotations

from typing import Any

from database.models import CandidateProfile


def build_candidate_value_map(profile: CandidateProfile, cover_letter_text: str = "") -> dict[str, str]:
    parts = (profile.name or "").strip().split()
    first = parts[0] if parts else ""
    last = " ".join(parts[1:]) if len(parts) > 1 else ""
    return {
        "name": profile.name.strip(),
        "first_name": first,
        "last_name": last,
        "email": profile.email.strip(),
        "phone": profile.phone.strip(),
        "location": profile.location.strip(),
        "linkedin_url": profile.linkedin_url.strip(),
        "github_url": profile.github_url.strip(),
        "portfolio_url": profile.portfolio_url.strip(),
        "cover_letter": cover_letter_text.strip(),
    }


def _selector_for_field(field: dict[str, Any]) -> str | None:
    if field.get("id"):
        escaped = str(field["id"]).replace('"', '\\"')
        return f'[id="{escaped}"]'
    if field.get("name"):
        escaped = str(field["name"]).replace('"', '\\"')
        return f'{field["tag"]}[name="{escaped}"]'
    return None


def fill_form_fields(
    page: Any,
    fields: list[dict[str, Any]],
    profile: CandidateProfile,
    cover_letter_text: str = "",
) -> dict[str, Any]:
    """Fill matched form inputs using verified candidate data ONLY; flag pauses honestly."""
    val_map = build_candidate_value_map(profile, cover_letter_text)
    filled: list[str] = []
    pause_reasons: list[str] = []
    skipped_optional: list[str] = []

    for f in fields:
        if f["type"] == "file":
            continue
        if f.get("sensitive"):
            if f.get("required"):
                pause_reasons.append(f"{f['sensitive']}: {f['label'] or f['name']}")
            continue

        canonical = f.get("canonical")
        if not canonical:
            if f.get("required") and not f.get("value"):
                pause_reasons.append(f"unfamiliar_mandatory_question: {f['label'] or f['name']}")
            else:
                skipped_optional.append(f["label"] or f["name"])
            continue

        value = val_map.get(canonical, "")
        if not value:
            if f.get("required"):
                pause_reasons.append(f"missing_candidate_info: {canonical}")
            continue

        sel = _selector_for_field(f)
        if not sel:
            if f.get("required"):
                pause_reasons.append(f"unsupported_field: {f['label'] or canonical}")
            continue

        try:
            if f["tag"] == "select":
                page.locator(sel).first.select_option(label=value)
            else:
                page.locator(sel).first.fill(value)
            filled.append(canonical)
        except Exception:
            if f.get("required"):
                pause_reasons.append(f"unsupported_field: {f['label'] or canonical}")

    return {
        "filled": filled,
        "pause_reasons": pause_reasons,
        "skipped_optional": skipped_optional,
    }
