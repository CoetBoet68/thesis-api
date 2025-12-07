from __future__ import annotations

from typing import Optional, Dict, Any

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, Field, validator

from app.core.config import github_headers
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()

class PRGetBody(BaseModel):
    owner: str
    repo: str
    pull_number: int


class PRListBody(BaseModel):
    owner: str
    repo: str
    state: Optional[str] = "open"
    head: Optional[str] = None
    base: Optional[str] = None
    sort: Optional[str] = "created"
    direction: Optional[str] = "desc"
    per_page: Optional[int] = Field(30, ge=1, le=100)
    page: Optional[int] = Field(1, ge=1)

    @validator("state", pre=True, always=True)
    def normalize_state(cls, v: Any) -> str:
        allowed = {"open", "closed", "all"}
        return v if isinstance(v, str) and v in allowed else "open"

    @validator("sort", pre=True, always=True)
    def normalize_sort(cls, v: Any) -> str:
        allowed = {"created", "updated", "popularity", "long-running"}
        return v if isinstance(v, str) and v in allowed else "created"

    @validator("direction", pre=True, always=True)
    def normalize_direction(cls, v: Any) -> str:
        allowed = {"asc", "desc"}
        return v if isinstance(v, str) and v in allowed else "desc"


class PRCommentCreateBody(BaseModel):
    owner: str
    repo: str
    pull_number: int
    body: str

def _safe_json(resp):
    try:
        return resp.json()
    except Exception:
        return None


def _pr_labels(pr: Dict[str, Any]) -> list[str]:
    labels = pr.get("labels") or []
    return [lbl.get("name") for lbl in labels if isinstance(lbl, dict)]


def _pr_assignees(pr: Dict[str, Any]) -> list[str]:
    assignees = pr.get("assignees") or []
    return [u.get("login") for u in assignees if isinstance(u, dict)]

@router.post("/pulls:get", summary="Get pull request")
async def get_pull(request: Request, body: PRGetBody = Body(...)):
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/pulls/{body.pull_number}"

    upstream_resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=github_headers()
    )

    raw = _safe_json(upstream_resp)
    if raw is None:
        # fall back to raw passthrough
        return await passthrough_with_meta(
            upstream_resp.content,
            upstream_resp.status_code,
            service="github",
            endpoint="pulls:get",
            upstream_ms=upstream_ms,
            total_ms=upstream_ms,
            retries=retries,
            trace_id=request.headers.get("x-trace-id", ""),
        )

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

    return await passthrough_with_meta(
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
async def list_pulls(request: Request, body: PRListBody = Body(...)):
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/pulls"

    params: Dict[str, Any] = {}
    for k in ("state", "head", "base", "sort", "direction", "per_page", "page"):
        v = getattr(body, k)
        if v is not None:
            params[k] = v

    upstream_resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=github_headers(), params=params
    )

    raw = _safe_json(upstream_resp)
    if raw is None or not isinstance(raw, list):
        return await passthrough_with_meta(
            upstream_resp.content,
            upstream_resp.status_code,
            service="github",
            endpoint="pulls:list",
            upstream_ms=upstream_ms,
            total_ms=upstream_ms,
            retries=retries,
            trace_id=request.headers.get("x-trace-id", ""),
        )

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

    return await passthrough_with_meta(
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
    body: PRCommentCreateBody = Body(...),
):
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/issues/{body.pull_number}/comments"
    data = {"body": body.body}

    upstream_resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=github_headers(), json=data
    )

    raw = _safe_json(upstream_resp)
    if raw is None:
        return await passthrough_with_meta(
            upstream_resp.content,
            upstream_resp.status_code,
            service="github",
            endpoint="pulls/comments:create",
            upstream_ms=upstream_ms,
            total_ms=upstream_ms,
            retries=retries,
            trace_id=request.headers.get("x-trace-id", ""),
        )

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
