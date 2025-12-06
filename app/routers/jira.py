from __future__ import annotations

from datetime import date
from typing import Optional, Dict, Any, List

from fastapi import APIRouter, Body, Request, HTTPException
from pydantic import BaseModel
from pydantic.v1 import validator

from app.core.config import (
    JIRA_BASE_URL,
    jira_headers,
)
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()

# ----------------------------------------------------
# Issue type normalization rules (based on your Jira)
# ----------------------------------------------------
#
# Allowed types: Task, Bug, Feature
# - If we get "story"  -> map to "Feature"
# - Everything else    -> map to "Task"
#
# For search:
# - If we receive "all" (anywhere in the list) or no issue types,
#   then we DO NOT filter by issuetype.


_ALLOWED_SEARCH_TYPES = {"task", "bug", "feature"}


def _normalize_issuetype_for_create(name: str) -> str:
    """
    Normalize issuetype for creation:

    - story    -> Feature
    - bug      -> Bug
    - feature  -> Feature
    - task     -> Task
    - anything else -> Task
    """
    key = (name or "").strip().lower()
    if key == "story":
        return "Feature"
    if key == "bug":
        return "Bug"
    if key == "feature":
        return "Feature"
    if key == "task":
        return "Task"
    # everything else becomes Task
    return "Task"


def _normalize_issue_types_for_search(values: Optional[List[str]]) -> Optional[List[str]]:
    """
    Normalize issue_types for search:

    - If values is None/empty  -> no filter (return None)
    - If we see "all" anywhere -> no filter (return None)
    - Each element:
        * story   -> Feature
        * bug     -> Bug
        * feature -> Feature
        * task    -> Task
        * anything else -> Task
    - If after normalization the set is empty -> no filter (return None)
    """
    if not values:
        return None

    normalized: List[str] = []

    for raw in values:
        key = (raw or "").strip().lower()
        if not key:
            continue

        if key == "all":
            # "all" means do not filter by issuetype at all
            return None

        if key == "story":
            normalized.append("Feature")
        elif key == "bug":
            normalized.append("Bug")
        elif key == "feature":
            normalized.append("Feature")
        elif key == "task":
            normalized.append("Task")
        else:
            # everything else becomes Task
            normalized.append("Task")

    if not normalized:
        return None

    # dedupe
    return sorted(set(normalized))


# -----------------------
# Search
# -----------------------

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
    created_from = b.created_from
    created_to = b.created_to
    if created_from and created_to and created_from > created_to:
        created_from, created_to = created_to, created_from

    clauses: List[str] = []
    if b.text:
        clauses.append(f'text ~ {_q(b.text)}')
    if created_from:
        clauses.append(f'created >= "{created_from.isoformat()}"')
    if created_to:
        clauses.append(f'created <= "{created_to.isoformat()}"')

    # Normalize issue_types for search
    normalized_types = _normalize_issue_types_for_search(b.issue_types)

    if normalized_types:
        items = ", ".join(_q(x) for x in normalized_types)
        clauses.append(f'issuetype in ({items})')

    if clauses:
        return " AND ".join(clauses) + " ORDER BY created DESC"
    return "ORDER BY created DESC"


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
        params["fields"] = ",".join(body.fields)
    if body.expand:
        params["expand"] = ",".join(body.expand)

    resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=jira_headers(), params=params
    )

    return await passthrough_with_meta(
        resp,
        service="jira",
        endpoint="issues:search",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


# -----------------------
# Create issue
# -----------------------

class IssueCreateBody(BaseModel):
    project: Optional[str] = None
    summary: str
    issuetype: str


@router.post("/issues:create", summary="Create issue")
async def create_issue(request: Request, body: IssueCreateBody = Body(...)):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue"

    project_key = body.project
    if not project_key:
        raise HTTPException(
            status_code=400,
            detail="Project key must be provided or configured via JIRA_DEFAULT_PROJECT_KEY",
        )

    normalized_type = _normalize_issuetype_for_create(body.issuetype)

    fields: Dict[str, Any] = {
        "project": {"key": project_key},
        "summary": body.summary,
        "issuetype": {"name": normalized_type},
    }

    payload = {"fields": fields}

    resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=jira_headers(), json=payload
    )
    return await passthrough_with_meta(
        resp,
        service="jira",
        endpoint="issues:create",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


# -----------------------
# Comments
# -----------------------

class CommentBody(BaseModel):
    body: str | Dict[str, Any]


class CommentsListBody(BaseModel):
    issue_id: str
    orderBy: Optional[str] = None
    startAt: Optional[int] = None
    maxResults: Optional[int] = None
    expand: Optional[str] = None


def _normalize_comments_order(order_by: Optional[str]) -> Optional[str]:
    if not order_by:
        return None
    allowed = {"created"}
    if order_by not in allowed:
        return "created"
    return order_by


@router.post("/issues/comments:list", summary="List comments for an issue")
async def list_comments(request: Request, body: CommentsListBody = Body(...)):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue/{body.issue_id}/comment"
    params: Dict[str, Any] = {}

    orderBy = _normalize_comments_order(body.orderBy)
    if orderBy is not None:
        params["orderBy"] = orderBy
    if body.startAt is not None:
        params["startAt"] = str(body.startAt)
    if body.maxResults is not None:
        params["maxResults"] = str(body.maxResults)
    if body.expand is not None:
        params["expand"] = body.expand

    resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=jira_headers(), params=params
    )
    return await passthrough_with_meta(
        resp,
        service="jira",
        endpoint="issues/comments:list",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


@router.post("/issues/comments:add", summary="Add comment")
async def add_comment(
    request: Request,
    issue_id: str = Body(...),
    payload: CommentBody = Body(...),
):
    url = f"{JIRA_BASE_URL}/rest/api/3/issue/{issue_id}/comment"
    body = payload.body
    if isinstance(body, str):
        body = {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": body}],
                }
            ],
        }
    resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=jira_headers(), json={"body": body}
    )
    return await passthrough_with_meta(
        resp,
        service="jira",
        endpoint="issues/comments:add",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )
