from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List

from dotenv import load_dotenv
from fastapi import APIRouter, Body, Request, HTTPException, status
from pydantic import BaseModel, Field

from app.core.config import gcal_headers
from app.http.client import call_upstream
from app.http.response import passthrough_with_meta

router = APIRouter()

class GCalListBody(BaseModel):
    calendarId: str = Field("primary")
    timeMin: Optional[str] = Field(None, description="RFC3339")
    timeMax: Optional[str] = Field(None, description="RFC3339")
    q: Optional[str] = None
    singleEvents: Optional[bool] = True
    orderBy: Optional[str] = None
    maxResults: Optional[int] = 30
    pageToken: Optional[str] = None


class GCalEventCreate(BaseModel):
    calendarId: str = Field("primary")
    summary: str = Field(..., example="Team Sync")
    start: str = Field(..., example="2025-10-01T10:00:00Z")
    end: str = Field(..., example="2025-10-01T10:00:00Z")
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
        if tmin == tmax:
            tmax = tmax + timedelta(hours=1)
    elif tmin and not tmax:
        tmax = tmin + timedelta(hours=1)
    elif tmax and not tmin:
        tmin = tmax - timedelta(hours=1)

    if tmin and tmax:
        body.timeMin = _to_rfc3339(tmin)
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
        body.end= _to_rfc3339(end_dt)

    return body

@router.post("/events:list", summary="List events (POST body)")
async def list_events(request: Request, body: GCalListBody = Body(...)):

    body = _normalize_time_range(body)
    body.orderBy = _normalize_order_by(body.orderBy)

    url = f"https://www.googleapis.com/calendar/v3/calendars/{body.calendarId}/events"
    params: Dict[str, Any] = {}

    for key in ("timeMin", "timeMax", "q", "orderBy", "pageToken"):
        v = getattr(body, key)
        if v is not None:
            params[key] = v

    if body.singleEvents is not None:
        params["singleEvents"] = str(body.singleEvents).lower()
    if body.maxResults is not None:
        params["maxResults"] = str(body.maxResults)

    headers = await gcal_headers()
    resp, upstream_ms, retries = await call_upstream("GET", url, headers=headers, params=params)
    total_ms = request.state.__dict__.get("total_ms_hint", upstream_ms)  # fallback
    trace_id = request.headers.get("x-trace-id", "")
    return await passthrough_with_meta(
        resp,
        service="gcal",
        endpoint="events:list",
        upstream_ms=upstream_ms,
        total_ms=total_ms,
        retries=retries,
        trace_id=trace_id,
    )


@router.post("/events:create", summary="Create event (POST)")
async def create_event(request: Request, body: GCalEventCreate = Body(...)):
    body = _normalize_event_times(body)

    url = f"https://www.googleapis.com/calendar/v3/calendars/{body.calendarId}/events"
    headers = await gcal_headers()

    # Build payload in the shape Google expects
    payload: Dict[str, Any] = {
        "summary": body.summary,
        "start": {"dateTime": body.start},
        "end": {"dateTime": body.end},
    }

    # Optional fields – only include if present
    if body.location:
        payload["location"] = body.location
    if body.attendees:
        payload["attendees"] = body.attendees

    resp, upstream_ms, retries = await call_upstream(
        "POST", url, headers=headers, json=payload
    )
    total_ms = upstream_ms
    trace_id = request.headers.get("x-trace-id", "")
    return await passthrough_with_meta(
        resp,
        service="gcal",
        endpoint="events:create",
        upstream_ms=upstream_ms,
        total_ms=total_ms,
        retries=retries,
        trace_id=trace_id,
    )
