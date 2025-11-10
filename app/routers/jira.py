from __future__ import annotations
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, Field
from pydantic.v1 import validator
from datetime import date

from app.core.config import JIRA_BASE_URL, jira_headers
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()

class SearchBody(BaseModel):
    text: Optional[str] = None
    created_from: Optional[date] = None
    created_to: Optional[date] = None
    issue_types: Optional[List[str]] = None

    nextPageToken: Optional[str] = None
    maxResults: int = 50

    fields: Optional[List[str]] = None
    expand: Optional[List[str]] = None

    @validator("maxResults")
    def cap_max(cls, v: int) -> int:
        return min(max(v, 1), 100)

def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

def _build_jql(b: SearchBody) -> str:
    clauses: List[str] = []
    if b.text:
        clauses.append(f'text ~ {_q(b.text)}')
    if b.created_from:
        clauses.append(f'created >= "{b.created_from.isoformat()}"')
    if b.created_to:
        clauses.append(f'created <= "{b.created_to.isoformat()}"')
    if b.issue_types:
        items = ", ".join(_q(x) for x in b.issue_types)
        clauses.append(f'issuetype in ({items})')
    if clauses:
        return " AND ".join(clauses) + " ORDER BY created DESC"
    return "ORDER BY created DESC"

class IssueCreateFields(BaseModel):
    project: Dict[str, str]
    summary: str
    issuetype: Dict[str, str]

class IssueCreateBody(BaseModel):
    fields: IssueCreateFields

class CommentBody(BaseModel):
    body: str | Dict[str, Any]

class CommentsListBody(BaseModel):
    issue_id: str
    orderBy: Optional[str] = None
    startAt: Optional[int] = None
    maxResults: Optional[int] = None
    expand: Optional[str] = None


@router.post("/issues:search", summary="Search issues (POST body)")
async def search(request: Request, body: SearchBody = Body(...)):
    url = f"{JIRA_BASE_URL}/rest/api/3/search/jql"
    jql = _build_jql(body)

    params: Dict[str, Any] = {
        "jql": jql,
        "maxResults": body.maxResults,
    }
    if body.nextPageToken:
        params["nextPageToken"] = body.nextPageToken
    if body.fields:
        params["fields"] = ",".join(body.fields)     # CSV per GET variant
    if body.expand:
        params["expand"] = ",".join(body.expand)     # CSV per GET variant

    resp, upstream_ms, retries = await call_upstream("GET", url, headers=jira_headers(), params=params)

    return await passthrough_with_meta(
        resp,
        service="jira",
        endpoint="issues:search",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


@router.post("/issues:create", summary="Create issue")
async def create_issue(request: Request, body: IssueCreateBody = Body(...)):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue"
    resp, upstream_ms, retries = await call_upstream("POST", url, headers=jira_headers(), json=body.dict())
    return await passthrough_with_meta(resp, service="jira", endpoint="issues:create",
                                       upstream_ms=upstream_ms, total_ms=upstream_ms,
                                       retries=retries, trace_id=request.headers.get("x-trace-id",""))

@router.post("/issues/comments:list", summary="List comments for an issue")
async def list_comments(request: Request, body: CommentsListBody = Body(...)):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue/{body.issue_id}/comment"
    params: Dict[str, Any] = {}
    if body.orderBy is not None: params["orderBy"] = body.orderBy
    if body.startAt is not None: params["startAt"] = str(body.startAt)
    if body.maxResults is not None: params["maxResults"] = str(body.maxResults)
    if body.expand is not None: params["expand"] = body.expand
    resp, upstream_ms, retries = await call_upstream("GET", url, headers=jira_headers(), params=params)
    return await passthrough_with_meta(resp, service="jira", endpoint="issues/comments:list",
                                       upstream_ms=upstream_ms, total_ms=upstream_ms,
                                       retries=retries, trace_id=request.headers.get("x-trace-id",""))

@router.post("/issues/comments:add", summary="Add comment")
async def add_comment(request: Request, issue_id: str = Body(...), payload: CommentBody = Body(...)):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue/{issue_id}/comment"
    body = payload.body
    if isinstance(body, str):
        body = {
            "type": "doc",
            "version": 1,
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": body}]}],
        }
    resp, upstream_ms, retries = await call_upstream("POST", url, headers=jira_headers(), json={"body": body})
    return await passthrough_with_meta(resp, service="jira", endpoint="issues/comments:add",
                                       upstream_ms=upstream_ms, total_ms=upstream_ms,
                                       retries=retries, trace_id=request.headers.get("x-trace-id",""))
