"""GitHub App user requests, restricted to the selected installation on every call."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import AfterValidator, BaseModel, Field, field_validator

from app.core.personal import PersonalAccess, Provider
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()
_API = "https://api.github.com"
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_HTML_PR = re.compile(
    r"https://github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})/pull/([1-9][0-9]*)"
)
_PAGE_SIZE = 100
_MAX_MEMBERSHIP_PAGES = 100
# The selected installation may belong to a team. GitHub resolves @me from
# the user's OAuth token, independently of the installation owner.
_FILTERS = {
    "required": "review:required",
    "requested": "user-review-requested:@me",
    "unreviewed": "review:none",
    "authored": "author:@me",
    "recent_authored": "author:@me",
    "assigned": "assignee:@me",
}


def _repo_name(value: str) -> str:
    if value in {".", ".."} or not _REPO.fullmatch(value):
        raise ValueError("Invalid repository name")
    return value


Repository = Annotated[str, AfterValidator(_repo_name)]


class Account(BaseModel):
    owner: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")


class PRGetBody(Account):
    repo: Repository
    pull_number: int = Field(strict=True, gt=0)


class PRListBody(Account):
    repo: Repository | None = None
    pull_filter: Literal["required", "requested", "unreviewed", "authored", "assigned", "recent_authored"] | None = None
    state: str = "open"
    head: str | None = None
    base: str | None = None
    sort: str = "updated"
    direction: str = "desc"
    per_page: int | None = Field(30, ge=1, le=100)
    page: int | None = Field(1, ge=1)

    @field_validator("state", mode="before")
    @classmethod
    def normalize_state(cls, value: Any) -> str:
        return value if value in ("open", "closed", "all") else "open"

    @field_validator("sort", mode="before")
    @classmethod
    def normalize_sort(cls, value: Any) -> str:
        return value if value in ("created", "updated", "popularity", "long-running") else "updated"

    @field_validator("direction", mode="before")
    @classmethod
    def normalize_direction(cls, value: Any) -> str:
        return value if value in ("asc", "desc") else "desc"


class PRCommentCreateBody(PRGetBody):
    body: str


def _invalid():
    return HTTPException(502, "Invalid or incomplete GitHub response.")


def _records(data: dict, key: str, page: int, expected: int | None = None):
    total = data.get("total_count")
    rows = data.get(key)
    if (
        type(total) is not int
        or total < 0
        or (expected is not None and total != expected)
        or not isinstance(rows, list)
        or len(rows) != min(_PAGE_SIZE, max(0, total - _PAGE_SIZE * (page - 1)))
        or not all(isinstance(row, dict) for row in rows)
    ):
        raise _invalid()
    return total, rows


@dataclass
class Installation:
    owner: str
    qualifier: str = ""
    names: dict[str, str] = field(default_factory=dict)
    total: int | None = None

    async def load_page(self, access: PersonalAccess, page: int):
        url = f"{_API}/user/installations/{access.target['installation_id']}/repositories"
        response, _, _ = await call_upstream(
            "GET", url, access=access, params={"per_page": _PAGE_SIZE, "page": page}
        )
        self.total, rows = _records(response.json(), "repositories", page, self.total)
        if self.total > _MAX_MEMBERSHIP_PAGES * _PAGE_SIZE:
            raise _invalid()
        for row in rows:
            owner = row.get("owner")
            name = row.get("name")
            if (
                not isinstance(owner, dict)
                or not isinstance(owner.get("login"), str)
                or owner.get("type") not in ("User", "Organization")
                or not isinstance(name, str)
                or not _REPO.fullmatch(name)
                or name in (".", "..")
                or type(row.get("id")) is not int
                or row["id"] < 1
            ):
                raise _invalid()
            if owner["login"].lower() != self.owner.lower():
                raise HTTPException(403, "GitHub installation does not match the selected account.")
            qualifier = "org" if owner["type"] == "Organization" else "user"
            if self.qualifier and self.qualifier != qualifier:
                raise _invalid()
            self.qualifier = qualifier
            if row.get("disabled"):
                continue
            if name.lower() in self.names:
                raise _invalid()
            self.names[name.lower()] = name

    async def load_remaining(self, access: PersonalAccess):
        for page in range(2, 1 + ((self.total or 0) + _PAGE_SIZE - 1) // _PAGE_SIZE):
            await self.load_page(access, page)

    def require(self, name: str) -> str:
        if name.lower() not in self.names:
            raise HTTPException(403, "Repository outside the selected GitHub installation.")
        return self.names[name.lower()]


async def _repository(access: PersonalAccess, name: str) -> str:
    installation = Installation(access.target["owner"])
    await installation.load_page(access, 1)
    await installation.load_remaining(access)
    return installation.require(name)


def _labels(pr: dict) -> list[str]:
    return [
        label["name"]
        for label in pr.get("labels") or []
        if isinstance(label, dict) and isinstance(label.get("name"), str)
    ]


def _summary(pr: dict, repo: str):
    return {
        "html_url": pr["html_url"],
        "state": pr.get("state"),
        "user": (pr.get("user") or {}).get("login"),
        "title": pr.get("title"),
        "labels": _labels(pr),
        "repo": repo,
    }


def _matches(pr: dict, owner: str, repo: str, number: int):
    # A fork's head repository is not the repository that would receive the comment.
    base = pr.get("base")
    base_repo = base.get("repo") if isinstance(base, dict) else None
    return (
        type(pr.get("number")) is int
        and pr["number"] == number
        and number > 0
        and isinstance(pr.get("html_url"), str)
        and pr["html_url"].lower() == f"https://github.com/{owner}/{repo}/pull/{number}".lower()
        and isinstance(base_repo, dict)
        and isinstance(base_repo.get("full_name"), str)
        and base_repo["full_name"].lower() == f"{owner}/{repo}".lower()
    )


async def _pull(access: PersonalAccess, body: PRGetBody):
    repo = await _repository(access, body.repo)
    owner = access.target["owner"]
    base = f"{_API}/repos/{owner}/{repo}"
    response, _, _ = await call_upstream("GET", f"{base}/pulls/{body.pull_number}", access=access)
    pr = response.json()
    if not _matches(pr, owner, repo, body.pull_number):
        raise _invalid()
    return pr, repo, base


def _search_params(body: PRListBody, installation: Installation):
    scope = f"{installation.qualifier}:{installation.owner}"
    if body.repo:
        scope = f"repo:{installation.owner}/{installation.require(body.repo)}"
    parts = ["is:pr", scope]
    if body.state != "all":
        parts.append(f"is:{body.state}")
    if body.pull_filter:
        parts.append(_FILTERS[body.pull_filter])
        if body.pull_filter == "recent_authored":
            since = datetime.now(timezone.utc) - timedelta(days=14)
            parts.append("updated:>=" + since.strftime("%Y-%m-%dT%H:%M:%SZ"))
    for branch in ("head", "base"):
        value = getattr(body, branch)
        if value is not None:
            if not re.fullmatch(r"[A-Za-z0-9_./-]{1,100}", value):
                raise HTTPException(422, "Invalid GitHub branch filter.")
            parts.append(f"{branch}:{value}")
    if body.sort not in ("created", "updated"):
        raise HTTPException(422, "Choose created or updated for account-wide search.")
    return {"q": " ".join(parts), "sort": body.sort, "order": body.direction, "per_page": _PAGE_SIZE}


def _search_row(item: dict, installation: Installation, state: str):
    # Search can see public repositories that this installation cannot access.
    url = item.get("html_url")
    match = _HTML_PR.fullmatch(url) if isinstance(url, str) else None
    if not match:
        raise _invalid()
    if match[1].lower() != installation.owner.lower():
        return None
    repo = installation.names.get(match[2].lower())
    if not repo:
        return None
    pull = item.get("pull_request")
    resource = f"{_API}/repos/{installation.owner}/{repo}".lower()
    if (
        type(item.get("number")) is not int
        or str(item["number"]) != match[3]
        or not isinstance(pull, dict)
        or not isinstance(pull.get("url"), str)
        or pull["url"].lower() != resource + "/pulls/" + match[3]
        or not isinstance(item.get("repository_url"), str)
        or item["repository_url"].lower() != resource
        or item.get("state") not in ("open", "closed")
        or (state != "all" and item["state"] != state)
    ):
        raise _invalid()
    return _summary(item, repo)


async def _account_pulls(access: PersonalAccess, body: PRListBody):
    installation = Installation(access.target["owner"])
    await installation.load_page(access, 1)
    if not installation.total:
        raise HTTPException(403, "No repositories available in this GitHub installation.")
    if body.repo:
        # A filtered single-repository search requires confirmed membership
        # before the query, even if the repository is public.
        await installation.load_remaining(access)
    params = _search_params(body, installation)
    size, page = body.per_page or 30, body.page or 1
    end = size * page
    if end > 1000:
        raise HTTPException(422, "Narrow this GitHub search to a repository.")

    async def search(number):
        response, _, _ = await call_upstream(
            "GET", _API + "/search/issues", access=access, params={**params, "page": number}
        )
        data = response.json()
        if data.get("incomplete_results") is not False:
            raise _invalid()
        return data

    if body.repo:
        data = await search(1)
    else:
        # Page 1 establishes the owner type. Overlap the search with remaining membership pages.
        data, remaining = await asyncio.gather(
            search(1), installation.load_remaining(access), return_exceptions=True
        )
        for outcome in (data, remaining):
            if isinstance(outcome, BaseException):
                raise outcome
    if not installation.names:
        raise HTTPException(403, "No repositories available in this GitHub installation.")
    result = []
    total = None
    for number in range(1, 11):
        if number > 1:
            data = await search(number)
        total, items = _records(data, "items", number, total)
        for item in items:
            row = _search_row(item, installation, body.state)
            if row:
                if body.repo and row["repo"].lower() != body.repo.lower():
                    raise _invalid()
                result.append(row)
        # Apply pagination *after* filtering repositories outside the installation.
        if len(result) >= end or number * _PAGE_SIZE >= total:
            return result[end - size : end]
    raise HTTPException(422, "Narrow this GitHub search to a repository.")


async def _result(request: Request, endpoint: str, started: float, data, status: int = 200):
    elapsed = round((time.perf_counter() - started) * 1000, 2)
    result = await passthrough_with_meta(
        data,
        status,
        service="github",
        endpoint=endpoint,
        upstream_ms=elapsed,
        total_ms=elapsed,
        retries=0,
        trace_id=request.headers.get("x-trace-id", ""),
    )
    if endpoint != "pulls/comments:create":
        result.headers["X-GitHub-Read-Mode"] = "authenticated"
    return result


@router.post("/pulls:get")
async def get_pull(request: Request, access: Provider, body: PRGetBody):
    started = time.perf_counter()
    pr, repo, _ = await _pull(access, body)
    data = _summary(pr, repo)
    data.update(
        {
            key: pr.get(key)
            for key in (
                "body",
                "created_at",
                "updated_at",
                "closed_at",
                "merged_at",
                "merge_commit_sha",
                "comments",
                "commits",
                "additions",
                "deletions",
                "changed_files",
                "mergeable",
            )
        }
    )
    data["assignees"] = [user.get("login") for user in pr.get("assignees") or [] if isinstance(user, dict)]
    data["merged_by"] = (pr.get("merged_by") or {}).get("login")
    return await _result(request, "pulls:get", started, data)


@router.post("/pulls:list")
async def list_pulls(request: Request, access: Provider, body: PRListBody):
    started = time.perf_counter()
    if body.pull_filter == "recent_authored":
        if body.state != "all" or body.sort != "updated" or body.direction != "desc":
            raise HTTPException(422, "Use all states sorted by latest update for recent work.")
    elif body.pull_filter and body.state != "open":
        raise HTTPException(422, "Use an open pull request search with this filter.")
    if not body.repo or body.pull_filter:
        try:
            # Keep paginated work inside the workspace overview's five-second budget.
            async with asyncio.timeout(4.5):
                rows = await _account_pulls(access, body)
        except TimeoutError:
            raise HTTPException(504, "GitHub account search timed out.") from None
    else:
        repo = await _repository(access, body.repo)
        owner = access.target["owner"]
        params = body.model_dump(exclude={"owner", "repo"}, exclude_none=True)
        response, _, _ = await call_upstream(
            "GET", f"{_API}/repos/{owner}/{repo}/pulls", access=access, params=params
        )
        rows = []
        for pr in response.json():
            if not _matches(pr, owner, repo, pr.get("number")):
                raise _invalid()
            rows.append(_summary(pr, repo))
    # Distinguish acknowledged filtered replies from the legacy unfiltered
    # list, including empty pages, so an older API cannot broaden a query.
    data = {"pull_filter": body.pull_filter, "pulls": rows} if body.pull_filter else rows
    return await _result(request, "pulls:list", started, data)


@router.post("/pulls/comments:create")
async def comment_on_pr(request: Request, access: Provider, body: PRCommentCreateBody):
    started = time.perf_counter()
    # GitHub's issue-comment endpoint accepts ordinary issues too. Verify a PR first.
    _, _, base = await _pull(access, body)
    response, _, _ = await call_upstream(
        "POST", f"{base}/issues/{body.pull_number}/comments", access=access, json={"body": body.body}
    )
    raw = response.json()
    data = {"html_url": raw.get("html_url"), "body": raw.get("body")}
    return await _result(request, "pulls/comments:create", started, data, response.status_code)
