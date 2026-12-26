from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, Field, field_validator

from app.core.personal import PersonalAccess, Provider
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()


class Repository(BaseModel):
    owner: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
    repo: str = Field(pattern=r"^[A-Za-z0-9._-]{1,100}$")

    @field_validator("repo")
    @classmethod
    def reject_dot_segments(cls, value: str) -> str:
        if value in {".", ".."}:
            raise ValueError("Invalid repository name")
        return value


class PRGetBody(Repository):
    pull_number: int = Field(gt=0)


class PRListBody(Repository):
    state: Optional[str] = "open"
    head: Optional[str] = None
    base: Optional[str] = None
    sort: Optional[str] = "created"
    direction: Optional[str] = "desc"
    per_page: Optional[int] = Field(30, ge=1, le=100)
    page: Optional[int] = Field(1, ge=1)

    @field_validator("state", mode="before")
    def normalize_state(cls, v: Any) -> str:
        allowed = {"open", "closed", "all"}
        return v if isinstance(v, str) and v in allowed else "open"

    @field_validator("sort", mode="before")
    def normalize_sort(cls, v: Any) -> str:
        allowed = {"created", "updated", "popularity", "long-running"}
        return v if isinstance(v, str) and v in allowed else "created"

    @field_validator("direction", mode="before")
    def normalize_direction(cls, v: Any) -> str:
        allowed = {"asc", "desc"}
        return v if isinstance(v, str) and v in allowed else "desc"


class PRCommentCreateBody(PRGetBody):
    body: str


async def _read_pulls(body: PRGetBody | PRListBody, access: PersonalAccess, params=None):
    url = f"https://api.github.com/repos/{access.target['owner']}/{access.target['repo']}/pulls"
    if isinstance(body, PRGetBody):
        url += f"/{body.pull_number}"
    return await call_upstream("GET", url, access=access, params=params)


async def _read_response(*args, **kwargs):
    response = await passthrough_with_meta(*args, **kwargs)
    response.headers["X-GitHub-Read-Mode"] = "authenticated"
    return response


def _pr_labels(pr: Dict[str, Any]) -> list[str]:
    labels = pr.get("labels") or []
    return [lbl.get("name") for lbl in labels if isinstance(lbl, dict)]


def _pr_assignees(pr: Dict[str, Any]) -> list[str]:
    assignees = pr.get("assignees") or []
    return [u.get("login") for u in assignees if isinstance(u, dict)]


@router.post("/pulls:get", summary="Get pull request")
async def get_pull(request: Request, access: Provider, body: PRGetBody = Body(...)):
    upstream_resp, upstream_ms, retries = await _read_pulls(body, access)

    raw = upstream_resp.json()
    repo_obj = (raw.get("base") or {}).get("repo") or raw.get("head", {}).get("repo", {})
    filtered = {
        "html_url": raw.get("html_url"),
        "state": raw.get("state"),
        "title": raw.get("title"),
        "user": (raw.get("user") or {}).get("login"),
        "body": raw.get("body"),
        "created_at": raw.get("created_at"),
        "updated_at": raw.get("updated_at"),
        "closed_at": raw.get("closed_at"),
        "merged_at": raw.get("merged_at"),
        "merge_commit_sha": raw.get("merge_commit_sha"),
        "assignees": _pr_assignees(raw),
        "labels": _pr_labels(raw),
        "repo": repo_obj.get("name"),
        "comments": raw.get("comments"),
        "commits": raw.get("commits"),
        "additions": raw.get("additions"),
        "deletions": raw.get("deletions"),
        "changed_files": raw.get("changed_files"),
        "mergeable": raw.get("mergeable"),
        "merged_by": (raw.get("merged_by") or {}).get("login") if raw.get("merged_by") else None,
    }

    return await _read_response(
        filtered,
        upstream_resp.status_code,
        service="github",
        endpoint="pulls:get",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


@router.post("/pulls:list", summary="List pull requests")
async def list_pulls(request: Request, access: Provider, body: PRListBody = Body(...)):
    params: Dict[str, Any] = {}
    for k in ("state", "head", "base", "sort", "direction", "per_page", "page"):
        v = getattr(body, k)
        if v is not None:
            params[k] = v

    upstream_resp, upstream_ms, retries = await _read_pulls(body, access, params)

    raw = upstream_resp.json()
    filtered_list = [
        {
            "html_url": pr.get("html_url"),
            "state": pr.get("state"),
            "user": (pr.get("user") or {}).get("login"),
            "title": pr.get("title"),
            "labels": _pr_labels(pr),
        }
        for pr in raw
    ]

    return await _read_response(
        filtered_list,
        upstream_resp.status_code,
        service="github",
        endpoint="pulls:list",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


@router.post("/pulls/comments:create", summary="Comment on PR")
async def comment_on_pr(
    request: Request,
    access: Provider,
    body: PRCommentCreateBody = Body(...),
):
    url = f"https://api.github.com/repos/{access.target['owner']}/{access.target['repo']}/issues/{body.pull_number}/comments"
    data = {"body": body.body}

    upstream_resp, upstream_ms, retries = await call_upstream("POST", url, access=access, json=data)

    raw = upstream_resp.json()
    filtered = {
        "html_url": raw.get("html_url"),
        "body": raw.get("body"),
    }

    return await passthrough_with_meta(
        filtered,
        upstream_resp.status_code,
        service="github",
        endpoint="pulls/comments:create",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )
