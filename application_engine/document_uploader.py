from __future__ import annotations

from pathlib import Path
from typing import Any


def upload_documents(
    page: Any,
    fields: list[dict[str, Any]],
    resume_path: str | None,
    cover_letter_path: str | None = None,
) -> dict[str, Any]:
    uploaded: list[str] = []
    errors: list[str] = []

    for f in fields:
        if f.get("type") != "file":
            continue
        canonical = f.get("canonical")
        target_path = resume_path if canonical == "resume_file" else cover_letter_path
        if not target_path or not Path(target_path).exists():
            if f.get("required"):
                errors.append(f"missing_required_document: {canonical}")
            continue
        if f.get("id"):
            escaped = str(f["id"]).replace('"', '\\"')
            selector = f'[id="{escaped}"]'
        elif f.get("name"):
            escaped = str(f["name"]).replace('"', '\\"')
            selector = f'input[name="{escaped}"]'
        else:
            selector = 'input[type="file"]'
        try:
            page.locator(selector).first.set_input_files(str(Path(target_path).resolve()))
            uploaded.append(f"{canonical}:{Path(target_path).name}")
        except Exception as exc:
            errors.append(f"upload_failed ({canonical}): {exc}")

    return {"uploaded": uploaded, "errors": errors}
