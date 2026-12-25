from __future__ import annotations

import base64
import os
import re
from typing import Any

import httpx

from database.models import ProjectItem


def extract_github_username(github_url_or_user: str) -> str:
    raw = (github_url_or_user or "").strip().rstrip("/")
    m = re.search(r"github\.com/([A-Za-z0-9\-_]+)", raw, re.IGNORECASE)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9\-_]+", raw):
        return raw
    return ""


class GitHubImporter:
    """Fetches verifiable public repository metadata and README excerpts via GitHub REST API."""

    BASE_URL = "https://api.github.com"

    def __init__(self, token: str | None = None, timeout: float = 20.0) -> None:
        self.token = token or os.environ.get("GITHUB_TOKEN", "").strip() or None
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "JOBHUNTER-AI/1.0",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def fetch_public_projects(
        self,
        github_url_or_user: str,
        max_repos: int = 12,
        include_readmes: bool = True,
    ) -> tuple[list[ProjectItem], dict[str, Any]]:
        username = extract_github_username(github_url_or_user)
        if not username:
            return [], {"status": "invalid_username", "username": ""}

        projects: list[ProjectItem] = []
        meta: dict[str, Any] = {"status": "ok", "username": username, "repos_fetched": 0}
        with httpx.Client(timeout=self.timeout, headers=self._headers()) as client:
            resp = client.get(
                f"{self.BASE_URL}/users/{username}/repos",
                params={"sort": "updated", "per_page": min(max_repos, 30), "type": "owner"},
            )
            if resp.status_code != 200:
                meta["status"] = f"http_{resp.status_code}"
                meta["error"] = resp.text[:300]
                return [], meta
            repos = resp.json()
            for repo in repos:
                if repo.get("fork"):
                    continue
                repo_name = repo.get("name", "")
                desc = (repo.get("description") or "").strip()
                langs: list[str] = []
                if repo.get("language"):
                    langs.append(repo["language"])
                topics = repo.get("topics") or []
                for t in topics[:6]:
                    if t not in langs:
                        langs.append(t)

                highlights: list[str] = []
                if include_readmes and repo_name:
                    readme_excerpt = self._fetch_readme_excerpt(client, username, repo_name)
                    if readme_excerpt and not desc:
                        desc = readme_excerpt[:240]
                    if readme_excerpt:
                        highlights.append(readme_excerpt[:300])

                projects.append(
                    ProjectItem(
                        name=repo_name,
                        description=desc,
                        url=repo.get("homepage") or repo.get("html_url", ""),
                        github_url=repo.get("html_url", ""),
                        technologies=langs,
                        highlights=highlights,
                        source="github",
                    )
                )
            meta["repos_fetched"] = len(projects)
        return projects, meta

    def _fetch_readme_excerpt(self, client: httpx.Client, owner: str, repo: str) -> str:
        try:
            resp = client.get(f"{self.BASE_URL}/repos/{owner}/{repo}/readme")
            if resp.status_code != 200:
                return ""
            data = resp.json()
            content = data.get("content", "")
            if data.get("encoding") == "base64" and content:
                decoded = base64.b64decode(content).decode("utf-8", errors="ignore")
                clean = re.sub(r"[#*`>\[\]!]", " ", decoded)
                clean = re.sub(r"\s+", " ", clean).strip()
                return clean[:500]
        except Exception:
            return ""
        return ""
