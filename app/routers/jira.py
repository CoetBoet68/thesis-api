from __future__ import annotations

import os
import re
from datetime import date, datetime
from typing import Optional, Dict, Any, List

from fastapi import APIRouter, Body, Request, HTTPException
from pydantic import BaseModel, field_validator, model_validator

from app.core.config import (
    JIRA_BASE_URL,
    jira_headers,
)
from app.core.personal import PersonalAccess, Provider
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()


def _base_url(access: PersonalAccess | None) -> str:
    if access:
        return "https://api.atlassian.com/ex/jira/" + access.target["cloud_id"]
    return JIRA_BASE_URL


def _configured_project(access: PersonalAccess | None = None) -> Optional[str]:
    if access:
        return access.target["project"]
    project = os.getenv("JIRA_PROJECT_KEY")
    if not project:
        return None
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", project):
        raise HTTPException(status_code=503, detail="Invalid Jira project configuration.")
    return project.upper()


async def _comment_url(issue_id: str, access: PersonalAccess | None) -> str:
    project = _configured_project(access)
    # Numeric IDs don't identify the project and are only safe in unscoped mode.
    key = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)-[1-9][0-9]*", issue_id)
    if not key and not re.fullmatch(r"[1-9][0-9]*", issue_id):
        raise HTTPException(status_code=400, detail="Invalid Jira issue key or ID.")
    if project and (not key or key[1].upper() != project):
        raise HTTPException(status_code=403, detail="Issue key outside the configured project.")
    issue = f"{_base_url(access)}/rest/api/3/issue/{issue_id.upper()}"
    if access:
        # A previous key can still resolve after an issue moves to another project.
        check, _, _ = await call_upstream("GET", issue, headers=access, params={"fields": "project"})
        data = check.json()
        current = ((data.get("fields") or {}).get("project") or {}).get("key")
        if current != project or data.get("key") != issue_id.upper():
            raise HTTPException(403, "Issue outside the selected project.")
    return issue + "/comment"


def _story_type() -> str:
    name = (os.getenv("JIRA_STORY_TYPE") or "Feature").strip().capitalize()
    if name not in ("Feature", "Story"):
        raise HTTPException(status_code=503, detail="Invalid Jira story type configuration.")
    return name


def _normalize_issuetype_for_create(name: str, personal: bool = False) -> str:
    key = (name or "").strip().lower()
    if key in ("story", "feature"):
        return key.capitalize() if personal else _story_type()
    if key == "bug":
        return "Bug"
    if key == "task":
        return "Task"
    return "Task"


def _normalize_issue_types_for_search(values: Optional[List[str]], personal: bool = False) -> Optional[List[str]]:
    if not values:
        return None

    result: List[str] = []

    for raw in values:
        key = (raw or "").strip().lower()
        if not key:
            continue

        if key == "all":
            return None

        if key in ("story", "feature"):
            result.append(key.capitalize() if personal else _story_type())
        elif key == "bug":
            result.append("Bug")
        elif key == "task":
            result.append("Task")

    if not result:
        return None

    return sorted(set(result))


class SearchBody(BaseModel):
    text: Optional[str] = None
    created_from: Optional[date] = None
    created_to: Optional[date] = None
    issue_types: Optional[List[str]] = None

    maxResults: int = 50
    fields: Optional[List[str]] = None
    expand: Optional[List[str]] = None

    @model_validator(mode="before")
    @classmethod
    def handle_same_datetime(cls, values: Any) -> Any:
        """
        If the *raw* values for created_from and created_to are exactly the same,
        drop created_to so we only filter on created_from.
        This runs before field validation / type coercion.
        """
        if isinstance(values, dict):
            cf = values.get("created_from")
            ct = values.get("created_to")
            if cf and ct and cf == ct:
                values["created_to"] = None
        return values

    @field_validator("created_from", "created_to", mode="before")
    @classmethod
    def normalize_datetime_to_date(cls, v: Any) -> Any:
        """
        Allow full datetimes like `2025-12-07T23:59:59Z` and coerce them to dates,
        so Pydantic doesn't throw `date_from_datetime_inexact`.
        """
        if v is None:
            return v

        # Already a pure date (not datetime)
        if isinstance(v, date) and not isinstance(v, datetime):
            return v

        # Datetime -> date
        if isinstance(v, datetime):
            return v.date()

        # String input
        if isinstance(v, str):
            s = v
            # Handle trailing Z (UTC)
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"

            # Try full datetime first
            try:
                dt = datetime.fromisoformat(s)
                return dt.date()
            except ValueError:
                # Fall back to plain date string
                try:
                    return date.fromisoformat(v)
                except ValueError:
                    # Let Pydantic raise its own error
                    return v

        return v

    @field_validator("maxResults")
    @classmethod
    def cap_max(cls, v: int) -> int:
        return min(max(v, 1), 100)


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _build_jql(b: SearchBody, access: PersonalAccess | None = None) -> str:
    created_from = b.created_from
    created_to = b.created_to
    if created_from and created_to and created_from > created_to:
        created_from, created_to = created_to, created_from

    clauses: List[str] = []
    project = _configured_project(access)
    if project:
        clauses.append(f"project = {_q(project)}")
    if b.text:
        clauses.append(f'text ~ {_q(b.text)}')
    if created_from:
        clauses.append(f'created >= "{created_from.isoformat()}"')
    if created_to:
        clauses.append(f'created <= "{created_to.isoformat()}"')

    normalized_types = _normalize_issue_types_for_search(b.issue_types, personal=access is not None)
    if normalized_types:
        items = ", ".join(_q(x) for x in normalized_types)
        clauses.append(f'issuetype in ({items})')

    if clauses:
        return " AND ".join(clauses) + " ORDER BY created DESC"
    return "ORDER BY created DESC"


def _extract_comment_text(node: dict) -> Optional[str]:
    try:
        for blk in node.get("content", []):
            if blk.get("type") == "paragraph":
                return "".join(
                    seg.get("text", "")
                    for seg in blk.get("content", [])
                    if isinstance(seg, dict) and "text" in seg
                )
    except Exception:
        return None
    return None


@router.post("/issues:search", summary="Search issues (POST body)")
async def search(request: Request, access: Provider, body: SearchBody = Body(...)):
    url = f"{_base_url(access)}/rest/api/3/search/jql"
    jql = _build_jql(body, access)

    fields = body.fields or ["summary", "status"]

    params: Dict[str, Any] = {
        "jql": jql,
        "maxResults": body.maxResults,
        "fields": ",".join(fields),
    }
    if body.expand:
        params["expand"] = ",".join(body.expand)

    upstream_resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=access or jira_headers(), params=params
    )

    raw = upstream_resp.json()

    # Enhanced search can omit a global total. Count this page in that case.
    issues = raw.get("issues") or []
    if access and any(not re.fullmatch(access.target["project"] + r"-[1-9][0-9]*", issue.get("key", ""))
                      for issue in issues):
        raise HTTPException(502, "Unexpected project in provider response.")
    filtered = {
        "total": raw["total"] if raw.get("total") is not None else len(issues),
        "issues": [
            {
                "key": issue.get("key"),
                "summary": (issue.get("fields") or {}).get("summary"),
                "status": ((issue.get("fields") or {}).get("status") or {}).get("name"),
            }
            for issue in issues
        ],
    }

    return await passthrough_with_meta(
        filtered,
        upstream_resp.status_code,
        service="jira",
        endpoint="issues:search",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


class IssueCreateBody(BaseModel):
    project: Optional[str] = None
    summary: str
    issuetype: str


@router.post("/issues:create", summary="Create issue")
async def create_issue(request: Request, access: Provider, body: IssueCreateBody = Body(...)):
    project = _configured_project(access)
    if project and body.project is not None and body.project.upper() != project:
        raise HTTPException(status_code=403, detail="Project outside the configured scope.")
    project_key = project or body.project
    if not project_key:
        raise HTTPException(
            status_code=400,
            detail="Project key must be provided.",
        )

    url = f"{_base_url(access)}/rest/api/3/issue"

    normalized_type = _normalize_issuetype_for_create(body.issuetype, personal=access is not None)

    fields: Dict[str, Any] = {
        "project": {"key": project_key},
        "summary": body.summary,
        "issuetype": {"name": normalized_type},
    }

    payload = {"fields": fields}

    upstream_resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=access or jira_headers(), json=payload
    )

    raw = upstream_resp.json()

    filtered = {
        "key": raw.get("key"),
        "link": raw.get("self"),
    }

    return await passthrough_with_meta(
        filtered,
        upstream_resp.status_code,
        service="jira",
        endpoint="issues:create",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


class CommentsListBody(BaseModel):
    issue_id: str
    orderBy: Optional[str] = None
    startAt: Optional[int] = None
    maxResults: Optional[int] = None
    expand: Optional[str] = None


@router.post("/issues/comments:list", summary="List comments for an issue")
async def list_comments(request: Request, access: Provider, body: CommentsListBody = Body(...)):
    url = await _comment_url(body.issue_id, access)
    params: Dict[str, Any] = {}

    if body.orderBy:
        params["orderBy"] = "created"
    if body.startAt is not None:
        params["startAt"] = str(body.startAt)
    if body.maxResults is not None:
        params["maxResults"] = str(body.maxResults)
    if body.expand is not None:
        params["expand"] = body.expand

    upstream_resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=access or jira_headers(), params=params
    )

    raw = upstream_resp.json()

    filtered = {
        "total": raw.get("total", 0),
        "comments": [
            {
                "author": (c.get("author") or {}).get("displayName"),
                "body": _extract_comment_text(c.get("body") or {}),
                "created": c.get("created"),
                "updated": c.get("updated"),
            }
            for c in raw.get("comments", [])
        ],
    }

    return await passthrough_with_meta(
        filtered,
        upstream_resp.status_code,
        service="jira",
        endpoint="issues/comments:list",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


class CommentAddBody(BaseModel):
    issue_id: str
    body: str | Dict[str, Any]


@router.post("/issues/comments:add", summary="Add comment")
async def add_comment(
    request: Request,
    access: Provider,
    body_in: CommentAddBody = Body(...),
):
    url = await _comment_url(body_in.issue_id, access)

    body = body_in.body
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

    upstream_resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=access or jira_headers(), json={"body": body}
    )

    raw = upstream_resp.json()

    filtered = {
        "body": _extract_comment_text(raw.get("body") or {}),
        "link": raw.get("self"),
    }

    return await passthrough_with_meta(
        filtered,
        upstream_resp.status_code,
        service="jira",
        endpoint="issues/comments:add",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )
