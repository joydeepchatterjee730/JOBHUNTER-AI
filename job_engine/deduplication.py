from __future__ import annotations

from typing import Any


def deduplicate_batch(jobs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate an in-memory batch of normalized job dicts by dedup_key.

    Prefers direct ATS APIs over aggregator listings.
    """
    priority = {
        "greenhouse": 1,
        "lever": 1,
        "ashby": 1,
        "direct_career": 2,
        "ycombinator": 3,
        "hn_hiring": 4,
        "manual_import": 5,
    }
    by_key: dict[str, dict[str, Any]] = {}
    duplicates = 0
    for job in jobs:
        key = job.get("dedup_key") or f"{job.get('source_name')}:{job.get('source_job_id')}"
        if key not in by_key:
            by_key[key] = job
            continue
        duplicates += 1
        cur_p = priority.get(by_key[key].get("source_name", ""), 99)
        new_p = priority.get(job.get("source_name", ""), 99)
        if new_p < cur_p:
            by_key[key] = job
    return list(by_key.values()), duplicates
