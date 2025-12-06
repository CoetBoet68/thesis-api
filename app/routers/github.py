from __future__ import annotations

from typing import Optional, Dict, Any

from dotenv import load_dotenv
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


class PRCommentTop(BaseModel):
    body: str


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
        if isinstance(v, str) and v in allowed:
            return v
        return "open"

    @validator("sort", pre=True, always=True)
    def normalize_sort(cls, v: Any) -> str:
        allowed = {"created", "updated", "popularity", "long-running"}
        if isinstance(v, str) and v in allowed:
            return v
        return "created"

    @validator("direction", pre=True, always=True)
    def normalize_direction(cls, v: Any) -> str:
        allowed = {"asc", "desc"}
        if isinstance(v, str) and v in allowed:
            return v
        return "desc"

@router.post("/pulls:get", summary="Get pull request")
async def get_pull(request: Request, body: PRGetBody = Body(...)):
    owner = body.owner
    repo = body.repo

    url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{body.pull_number}"
    resp, upstream_ms, retries = await call_upstream("GET", url, headers=github_headers())
    return await passthrough_with_meta(
        resp,
        service="github",
        endpoint="pulls:get",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


@router.post("/pulls:list", summary="List pull requests")
async def list_pulls(request: Request, body: PRListBody = Body(...)):
    owner = body.owner
    repo = body.repo

    url = f"https://api.github.com/repos/{owner}/{repo}/pulls"
    params: Dict[str, Any] = {}

    for k in ("state", "head", "base", "sort", "direction", "per_page", "page"):
        v = getattr(body, k)
        if v is not None:
            params[k] = v

    resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=github_headers(), params=params
    )
    return await passthrough_with_meta(
        resp,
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
    owner: str = Body(...),
    repo: str = Body(...),
    pull_number: int = Body(...),
    payload: PRCommentTop = Body(...),
):

    data = {"body": payload.dict()["body"]}
    url = f"https://api.github.com/repos/{owner}/{repo}/issues/{pull_number}/comments"

    resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=github_headers(), json=data
    )

    return await passthrough_with_meta(
        resp,
        service="github",
        endpoint="pulls/comments:create",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )
