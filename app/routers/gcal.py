from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List
from urllib.parse import quote

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, Field

from app.core.config import gcal_headers
from app.core.personal import Provider
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()


class GCalListBody(BaseModel):
    calendarId: str = Field("primary")
    timeMin: Optional[str] = None
    timeMax: Optional[str] = None
    q: Optional[str] = None
    singleEvents: Optional[bool] = True
    orderBy: Optional[str] = None
    maxResults: Optional[int] = 30
    pageToken: Optional[str] = None


class GCalEventCreate(BaseModel):
    calendarId: str = Field("primary")
    summary: str
    start: str
    end: str
    location: Optional[str] = None
    attendees: Optional[List[Dict[str, str]]] = None


_VALID_ORDER_BY = {"startTime", "updated"}


def _parse_rfc3339(value: str | None) -> Optional[datetime]:
    if not value:
        return None
    try:
        if value.endswith("Z"):
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _to_rfc3339(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalize_time_range(body: GCalListBody) -> GCalListBody:
    tmin = _parse_rfc3339(body.timeMin) if body.timeMin else None
    tmax = _parse_rfc3339(body.timeMax) if body.timeMax else None

    if tmin and tmax:
        if tmin > tmax:
            tmin, tmax = tmax, tmin
        if tmin == tmax:  # avoid zero-length interval
            tmax = tmax + timedelta(hours=1)

    elif tmin and not tmax:
        tmax = tmin + timedelta(hours=1)

    elif tmax and not tmin:
        tmin = tmax - timedelta(hours=1)

    if tmin:
        body.timeMin = _to_rfc3339(tmin)
    if tmax:
        body.timeMax = _to_rfc3339(tmax)

    return body


def _normalize_order_by(order_by: Optional[str]) -> Optional[str]:
    if not order_by:
        return None
    if order_by not in _VALID_ORDER_BY:
        return "startTime"
    return order_by


def _normalize_event_times(body: GCalEventCreate) -> GCalEventCreate:
    start_dt = _parse_rfc3339(body.start)
    end_dt = _parse_rfc3339(body.end)

    if start_dt and end_dt:
        if start_dt > end_dt:
            start_dt, end_dt = end_dt, start_dt
        if start_dt == end_dt:
            end_dt = end_dt + timedelta(hours=1)

        body.start = _to_rfc3339(start_dt)
        body.end = _to_rfc3339(end_dt)

    return body

def _filter_event(ev: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": ev.get("id"),
        "status": ev.get("status"),
        "htmlLink": ev.get("htmlLink"),
        "summary": ev.get("summary"),
        "location": ev.get("location"),
        "start": ev.get("start"),
        "end": ev.get("end")
    }

@router.post("/events:list", summary="List events")
async def list_events(request: Request, access: Provider, body: GCalListBody = Body(...)):
    body = _normalize_time_range(body)
    body.orderBy = _normalize_order_by(body.orderBy)

    calendar = quote(access.target["calendar_id"], safe="") if access else body.calendarId
    url = f"https://www.googleapis.com/calendar/v3/calendars/{calendar}/events"

    params: Dict[str, Any] = {}
    for key in ("timeMin", "timeMax", "q", "orderBy", "pageToken"):
        val = getattr(body, key)
        if val is not None:
            params[key] = val

    if body.singleEvents is not None:
        params["singleEvents"] = str(body.singleEvents).lower()

    if body.maxResults is not None:
        params["maxResults"] = str(body.maxResults)

    headers = access or await gcal_headers()
    upstream_resp, upstream_ms, retries = await call_upstream(
        "GET", url, headers=headers, params=params
    )

    try:
        raw = upstream_resp.json()
    except Exception:
        return await passthrough_with_meta(
            upstream_resp.content,
            upstream_resp.status_code,
            service="gcal",
            endpoint="events:list",
            upstream_ms=upstream_ms,
            total_ms=upstream_ms,
            retries=retries,
            trace_id=request.headers.get("x-trace-id", ""),
        )

    items = raw.get("items") or []

    filtered = {
        "events": [_filter_event(ev) for ev in items],
        "nextPageToken": raw.get("nextPageToken"),
    }

    return await passthrough_with_meta(
        filtered,
        upstream_resp.status_code,
        service="gcal",
        endpoint="events:list",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )


# ================================================================
# /events:create
# ================================================================

@router.post("/events:create", summary="Create event")
async def create_event(request: Request, access: Provider, body: GCalEventCreate = Body(...)):
    body = _normalize_event_times(body)

    calendar = quote(access.target["calendar_id"], safe="") if access else body.calendarId
    url = f"https://www.googleapis.com/calendar/v3/calendars/{calendar}/events"
    headers = access or await gcal_headers()

    payload: Dict[str, Any] = {
        "summary": body.summary,
        "start": {"dateTime": body.start},
        "end": {"dateTime": body.end},
    }

    if body.location:
        payload["location"] = body.location
    if body.attendees:
        payload["attendees"] = body.attendees

    upstream_resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=headers, json=payload
    )

    try:
        raw = upstream_resp.json()
    except Exception:
        return await passthrough_with_meta(
            upstream_resp.content,
            upstream_resp.status_code,
            service="gcal",
            endpoint="events:create",
            upstream_ms=upstream_ms,
            total_ms=upstream_ms,
            retries=retries,
            trace_id=request.headers.get("x-trace-id", ""),
        )

    filtered = {
        "id": raw.get("id"),
        "htmlLink": raw.get("htmlLink"),
        "status": raw.get("status"),
        "summary": raw.get("summary"),
        "start": raw.get("start"),
        "end": raw.get("end"),
    }

    return await passthrough_with_meta(
        filtered,
        upstream_resp.status_code,
        service="gcal",
        endpoint="events:create",
        upstream_ms=upstream_ms,
        total_ms=upstream_ms,
        retries=retries,
        trace_id=request.headers.get("x-trace-id", ""),
    )
