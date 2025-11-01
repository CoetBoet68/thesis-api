from __future__ import annotations
from typing import Optional, Dict, Any, Literal, Union
from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, Field
from app.core.config import github_headers
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()

class PRGetBody(BaseModel):
    owner: str
    repo: str
    pull_number: int

class RepoFileGetBody(BaseModel):
    owner: str
    repo: str
    path: str
    ref: Optional[str] = None

class PRCommentTop(BaseModel):
    kind: Literal["top"] = "top"
    body: str

class PRCommentDiff(BaseModel):
    kind: Literal["diff"] = "diff"
    body: str
    commit_id: str
    path: str
    side: Literal["LEFT","RIGHT"] = "RIGHT"
    line: int

class PRListBody(BaseModel):
    owner: str
    repo: str
    state: Optional[Literal["open", "closed", "all"]] = "open"
    head: Optional[str] = None
    base: Optional[str] = None
    sort: Optional[Literal["created", "updated", "popularity", "long-running"]] = "created"
    direction: Optional[Literal["asc", "desc"]] = "desc"
    per_page: Optional[int] = Field(30, ge=1, le=100)
    page: Optional[int] = Field(1, ge=1)

PRCommentBody = Union[PRCommentTop, PRCommentDiff]

@router.post("/pulls:get", summary="Get pull request")
async def get_pull(request: Request, body: PRGetBody = Body(...)):
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/pulls/{body.pull_number}"
    resp, upstream_ms, retries = await call_upstream("GET", url, headers=github_headers())
    return await passthrough_with_meta(resp, service="github", endpoint="pulls:get",
                                       upstream_ms=upstream_ms, total_ms=upstream_ms,
                                       retries=retries, trace_id=request.headers.get("x-trace-id",""))

@router.post("/pulls:list", summary="List pull requests")
async def list_pulls(request: Request, body: PRListBody = Body(...)):
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/pulls"
    params: Dict[str, Any] = {}
    for k in ("state", "head", "base", "sort", "direction", "per_page", "page"):
        v = getattr(body, k)
        if v is not None:
            params[k] = v
    resp, upstream_ms, retries = await call_upstream("GET", url, headers=github_headers(), params=params)
    return await passthrough_with_meta(
        resp,
        service="github",
        endpoint="pulls:list",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )

@router.post("/repos/file:get", summary="Get repository file contents")
async def repo_file(request: Request, body: RepoFileGetBody = Body(...)):
    url = f"https://api.github.com/repos/{body.owner}/{body.repo}/contents/{body.path}"
    params: Dict[str, Any] = {}
    if body.ref is not None: params["ref"] = body.ref
    resp, upstream_ms, retries = await call_upstream("GET", url, headers=github_headers(), params=params)
    return await passthrough_with_meta(resp, service="github", endpoint="repos/file:get",
                                       upstream_ms=upstream_ms, total_ms=upstream_ms,
                                       retries=retries, trace_id=request.headers.get("x-trace-id",""))

@router.post("/pulls/comments:create", summary="Comment on PR")
async def comment_on_pr(request: Request, owner: str = Body(...), repo: str = Body(...), pull_number: int = Body(...), payload: PRCommentBody = Body(...)):
    data = payload.dict()
    if data.get("kind") == "diff":
        data.pop("kind", None)
        url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pull_number}/comments"
    else:
        data = {"body": data["body"]}
        url = f"https://api.github.com/repos/{owner}/{repo}/issues/{pull_number}/comments"
    resp, upstream_ms, retries = await call_upstream("POST", url, headers=github_headers(), json=data)
    return await passthrough_with_meta(resp, service="github", endpoint="pulls/comments:create",
                                       upstream_ms=upstream_ms, total_ms=upstream_ms,
                                       retries=retries, trace_id=request.headers.get("x-trace-id",""))
