from __future__ import annotations

from typing import Any

from core.config import AppConfig
from job_engine.adapters.ashby import AshbyAdapter
from job_engine.adapters.base import JobSourceAdapter
from job_engine.adapters.direct_career import DirectCareerAdapter
from job_engine.adapters.greenhouse import GreenhouseAdapter
from job_engine.adapters.hn_hiring import HNHiringAdapter
from job_engine.adapters.lever import LeverAdapter
from job_engine.adapters.manual_import import ManualImportAdapter
from job_engine.adapters.ycombinator import YCombinatorAdapter


def build_adapters(config: AppConfig) -> list[JobSourceAdapter]:
    sources_cfg = (config.sources or {}).get("sources") or {}
    delay = float((config.preferences.get("discovery") or {}).get("request_delay_seconds", 0.8))
    timeout = float((config.preferences.get("discovery") or {}).get("http_timeout_seconds", 20))
    adapters: list[JobSourceAdapter] = []

    if sources_cfg.get("greenhouse", {}).get("enabled"):
        adapters.append(
            GreenhouseAdapter(
                boards=sources_cfg["greenhouse"].get("boards", []),
                job_roles_cfg=config.job_roles,
                timeout=timeout,
                request_delay=delay,
            )
        )
    if sources_cfg.get("lever", {}).get("enabled"):
        adapters.append(
            LeverAdapter(
                boards=sources_cfg["lever"].get("boards", []),
                job_roles_cfg=config.job_roles,
                timeout=timeout,
                request_delay=delay,
            )
        )
    if sources_cfg.get("ashby", {}).get("enabled"):
        adapters.append(
            AshbyAdapter(
                boards=sources_cfg["ashby"].get("boards", []),
                job_roles_cfg=config.job_roles,
                timeout=timeout,
                request_delay=delay,
            )
        )
    if sources_cfg.get("ycombinator", {}).get("enabled"):
        adapters.append(
            YCombinatorAdapter(
                url=sources_cfg["ycombinator"].get("url", "https://www.ycombinator.com/jobs"),
                job_roles_cfg=config.job_roles,
                timeout=timeout,
            )
        )
    if sources_cfg.get("hn_hiring", {}).get("enabled"):
        adapters.append(
            HNHiringAdapter(
                api_url=sources_cfg["hn_hiring"].get("api_url", "https://hn.algolia.com/api/v1/search"),
                job_roles_cfg=config.job_roles,
                timeout=timeout,
            )
        )
    if sources_cfg.get("direct_career", {}).get("enabled"):
        urls = sources_cfg["direct_career"].get("urls", [])
        if urls:
            adapters.append(
                DirectCareerAdapter(urls=urls, job_roles_cfg=config.job_roles, timeout=timeout)
            )
    if sources_cfg.get("manual_import", {}).get("enabled"):
        rel = sources_cfg["manual_import"].get("import_path", "profile/imported_jobs.json")
        adapters.append(ManualImportAdapter(import_path=config.root / rel, job_roles_cfg=config.job_roles))

    return adapters
