from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel, StrictBool, field_validator

from app.core.personal import PersonalAccess, Provider
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()


def _base_url(access: PersonalAccess) -> str:
    return "https://api.atlassian.com/ex/jira/" + access.target["cloud_id"]


async def _load_issue(issue_id: str, access: PersonalAccess, fields: str):
    project = access.target["project"]
    # Numeric IDs and aliases cannot establish the selected project.
    key = re.fullmatch(r"([A-Za-z][A-Za-z0-9_]*)-[1-9][0-9]*", issue_id)
    if not key or key[1].upper() != project:
        raise HTTPException(403, "Issue key outside the selected project.")
    issue = f"{_base_url(access)}/rest/api/3/issue/{issue_id.upper()}"
    # A previous key can still resolve after an issue moves to another project.
    response, elapsed, retries = await call_upstream("GET", issue, access=access, params={"fields": fields})
    data = response.json()
    returned = data.get("fields")
    current = returned.get("project") if isinstance(returned, dict) else None
    if not isinstance(current, dict) or current.get("key") != project or data.get("key") != issue_id.upper():
        raise HTTPException(403, "Issue outside the selected project.")
    return issue, response, elapsed, retries


async def _comment_url(issue_id: str, access: PersonalAccess) -> str:
    issue, _, _, _ = await _load_issue(issue_id, access, "project")
    return issue + "/comment"


def _normalize_issuetype_for_create(name: str) -> str:
    key = (name or "").strip().lower()
    if key in ("story", "feature"):
        return key.capitalize()
    if key == "bug":
        return "Bug"
    if key == "task":
        return "Task"
    return "Task"


def _normalize_issue_types_for_search(values: Optional[List[str]]) -> Optional[List[str]]:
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
            result.append(key.capitalize())
        elif key == "bug":
            result.append("Bug")
        elif key == "task":
            result.append("Task")

    if not result:
        return None

    return sorted(set(result))


class SearchBody(BaseModel):
    issue_id: Optional[str] = None
    assigned_to_me: StrictBool = False
    work_view: Literal["outstanding", "unassigned_created", "recent"] | None = None
    text: Optional[str] = None
    created_from: Optional[date] = None
    created_to: Optional[date] = None
    issue_types: Optional[List[str]] = None

    maxResults: int = 50
    fields: Optional[List[str]] = None
    expand: Optional[List[str]] = None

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

    @field_validator("created_from", "created_to")
    @classmethod
    def support_next_day(cls, value: Optional[date]) -> Optional[date]:
        if value == date.max:
            raise ValueError("Date too large for an exclusive day boundary")
        return value

    @field_validator("maxResults")
    @classmethod
    def cap_max(cls, v: int) -> int:
        return min(max(v, 1), 100)


def _q(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _build_jql(b: SearchBody, access: PersonalAccess) -> str:
    created_from = b.created_from
    created_to = b.created_to
    if created_from and created_to and created_from > created_to:
        created_from, created_to = created_to, created_from

    clauses = [f"project = {_q(access.target['project'])}"]
    if "work_view" in b.model_fields_set:
        if (not b.work_view or b.model_fields_set - {"work_view", "maxResults"}):
            raise HTTPException(422, "Use a single personal work filter.")
        filters = {
            "outstanding": "assignee = currentUser() AND statusCategory != Done",
            "unassigned_created": "creator = currentUser() AND assignee is EMPTY AND statusCategory != Done",
            "recent": "(creator = currentUser() OR assignee = currentUser()) AND updated >= -14d",
        }
        return f"{clauses[0]} AND {filters[b.work_view]} ORDER BY updated DESC, key DESC"
    if b.assigned_to_me:
        # Resolved by Jira against the grant of the selected connection.
        clauses.append("assignee = currentUser()")
    if b.text:
        clauses.append(f"text ~ {_q(b.text)}")
    if created_from:
        clauses.append(f'created >= "{created_from.isoformat()}"')
    if created_to:
        # A date in JQL means midnight in the selected Jira account's time zone.
        end = created_to + timedelta(days=1)
        clauses.append(f'created < "{end.isoformat()}"')

    normalized_types = _normalize_issue_types_for_search(b.issue_types)
    if normalized_types:
        items = ", ".join(_q(x) for x in normalized_types)
        clauses.append(f"issuetype in ({items})")

    return " AND ".join(clauses) + " ORDER BY created DESC"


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
    if "issue_id" in body.model_fields_set:
        # A null key must never become an unfiltered project search.
        if not body.issue_id or any((
            "work_view" in body.model_fields_set, body.assigned_to_me, body.text, body.created_from, body.created_to,
            body.issue_types, body.fields, body.expand,
        )):
            raise HTTPException(422, "Specify one issue key without additional search filters.")
        _, response, elapsed, retries = await _load_issue(body.issue_id, access, "project,summary,status")
        key = body.issue_id.upper()
        fields = response.json()["fields"]
        status = fields.get("status")
        name = status.get("name") if isinstance(status, dict) else None
        if not all(isinstance(value, str) and value.strip() for value in (fields.get("summary"), name)):
            raise HTTPException(502, "Incomplete Jira issue response.")
        row = {"key": key, "summary": fields["summary"], "status": name}
        return await passthrough_with_meta(
            {"issue_id": key, "total": 1, "issues": [row]},
            response.status_code,
            service="jira",
            endpoint="issues:search",
            upstream_ms=elapsed,
            total_ms=elapsed,
            retries=retries,
            trace_id=request.headers.get("x-trace-id", ""),
        )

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

    upstream_resp, upstream_ms, retries = await call_upstream("GET", url, access=access, params=params)

    raw = upstream_resp.json()
    if body.work_view and (not isinstance(raw, dict) or "issues" not in raw or raw.get("errorMessages")):
        raise HTTPException(502, "Jira could not confirm the requested work list.")

    # Enhanced search can omit a global total. Count this page in that case.
    issues = raw.get("issues", [])
    if not isinstance(issues, list) or any(
        not isinstance(issue, dict)
        or not isinstance(issue.get("key"), str)
        or not re.fullmatch(access.target["project"] + r"-[1-9][0-9]*", issue["key"])
        for issue in issues
    ):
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

    if body.assigned_to_me:
        filtered["assigned_to_me"] = True
    if body.work_view:
        filtered["work_view"] = body.work_view
        filtered["more"] = bool(raw.get("nextPageToken") or raw.get("isLast") is False)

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
    project_key = access.target["project"]
    url = f"{_base_url(access)}/rest/api/3/issue"

    normalized_type = _normalize_issuetype_for_create(body.issuetype)

    fields: Dict[str, Any] = {
        "project": {"key": project_key},
        "summary": body.summary,
        "issuetype": {"name": normalized_type},
    }

    payload = {"fields": fields}

    upstream_resp, upstream_ms, retries = await call_upstream("POST", url, access=access, json=payload)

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

    @field_validator("orderBy")
    @classmethod
    def comment_order(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        order = " ".join(value.casefold().split())
        if order in ("created", "created asc", "+created"):
            return "created"
        if order in ("-created", "created desc"):
            return "-created"
        raise ValueError("Choose created ASC or created DESC")


@router.post("/issues/comments:list", summary="List comments for an issue")
async def list_comments(request: Request, access: Provider, body: CommentsListBody = Body(...)):
    url = await _comment_url(body.issue_id, access)
    params: Dict[str, Any] = {}

    if body.orderBy:
        params["orderBy"] = body.orderBy
    if body.startAt is not None:
        params["startAt"] = str(body.startAt)
    if body.maxResults is not None:
        params["maxResults"] = str(body.maxResults)
    if body.expand is not None:
        params["expand"] = body.expand

    upstream_resp, upstream_ms, retries = await call_upstream("GET", url, access=access, params=params)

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
        "POST", url, access=access, json={"body": body}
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
