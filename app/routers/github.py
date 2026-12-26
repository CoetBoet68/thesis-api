from __future__ import annotations

import os
import time
from typing import Optional, Dict, Any

import httpx
from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, Field, field_validator, validator

from app.core import config
from app.core.config import github_headers
from app.core.personal import PersonalAccess, Provider
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta
from app.telemetry import log

router = APIRouter()

PUBLIC_REPOS = frozenset({
    "thesis-api", "thesis-bert", "thesis-fe", "thesis-history",
    "thesis-infra", "thesis-llm", "thesis-mappers",
})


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


class PRCommentCreateBody(PRGetBody):
    body: str


async def _read_pulls(body: PRGetBody | PRListBody, access: PersonalAccess | None, params=None):
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/pulls"
    if isinstance(body, PRGetBody):
        url += f"/{body.pull_number}"
    if access:
        response, elapsed, retries = await call_upstream("GET", url, headers=access, params=params)
        return response, elapsed, retries, "authenticated"
    public_allowed = (
        os.getenv("THESIS_PUBLIC_GITHUB_READS") == "1"
        and body.owner.lower() == "coetboet68"
        and body.repo.lower() in PUBLIC_REPOS
    )
    elapsed, retries, mode = 0.0, 0, "public-no-token"
    if config.GITHUB_TOKEN or not public_allowed:
        response, elapsed, retries = await call_upstream(
            "GET", url, headers=github_headers(), params=params
        )
        if response.status_code != 401 or not public_allowed:
            return response, elapsed, retries, "authenticated"
        mode = "public-after-401"
        retries += 1

    # A fresh client cannot inherit authenticated headers, cookies or redirects.
    start = time.perf_counter()
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        response = await client.get(url, params=params, headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
    elapsed += round((time.perf_counter() - start) * 1000, 2)
    log.info("github.public_read", mode=mode, status=response.status_code)
    return response, elapsed, retries, mode


async def _read_response(*args, mode: str, **kwargs):
    response = await passthrough_with_meta(*args, **kwargs)
    response.headers["X-GitHub-Read-Mode"] = mode
    return response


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
async def get_pull(request: Request, access: Provider, body: PRGetBody = Body(...)):
    upstream_resp, upstream_ms, retries, mode = await _read_pulls(body, access)

    raw = _safe_json(upstream_resp)
    if raw is None:
        # fall back to raw passthrough
        return await _read_response(
            upstream_resp.content,
            upstream_resp.status_code,
            mode=mode,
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

    return await _read_response(
        filtered,
        upstream_resp.status_code,
        mode=mode,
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

    upstream_resp, upstream_ms, retries, mode = await _read_pulls(body, access, params)

    raw = _safe_json(upstream_resp)
    if raw is None or not isinstance(raw, list):
        return await _read_response(
            upstream_resp.content,
            upstream_resp.status_code,
            mode=mode,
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

    return await _read_response(
        filtered_list,
        upstream_resp.status_code,
        mode=mode,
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
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/issues/{body.pull_number}/comments"
    data = {"body": body.body}

    upstream_resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=access or github_headers(), json=data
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
