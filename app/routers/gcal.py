from __future__ import annotations
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, Body, Request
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
    singleEvents: Optional[bool] = None
    orderBy: Optional[str] = None
    maxResults: Optional[int] = Field(None, ge=1, le=2500)
    pageToken: Optional[str] = None

class When(BaseModel):
    dateTime: str = Field(..., example="2025-10-01T10:00:00Z")

class GCalEventCreate(BaseModel):
    calendarId: str = Field("primary")
    summary: str = Field(..., example="Team Sync")
    start: When
    end: When
    location: Optional[str] = None
    attendees: Optional[List[Dict[str, str]]] = None

class GCalDeleteBody(BaseModel):
    calendarId: str = Field("primary")
    eventId: str
    sendUpdates: Optional[str] = Field(None, description="all|externalOnly|none")

@router.post("/events:list", summary="List events (POST body)")
async def list_events(request: Request, body: GCalListBody = Body(...)):
    url = f"https://www.googleapis.com/calendar/v3/calendars/{body.calendarId}/events"
    params: Dict[str, Any] = {}
    for key in ("timeMin","timeMax","q","orderBy","pageToken"):
        v = getattr(body, key)
        if v is not None:
            params[key] = v
    if body.singleEvents is not None: params["singleEvents"] = str(body.singleEvents).lower()
    if body.maxResults is not None:   params["maxResults"]  = str(body.maxResults)

    headers = await gcal_headers()
    resp, upstream_ms, retries = await call_upstream("GET", url, headers=headers, params=params)
    total_ms = request.state.__dict__.get("total_ms_hint", upstream_ms)  # fallback
    trace_id = request.headers.get("x-trace-id", "")
    return await passthrough_with_meta(resp, service="gcal", endpoint="events:list",
                                       upstream_ms=upstream_ms, total_ms=total_ms,
                                       retries=retries, trace_id=trace_id)

@router.post("/events:create", summary="Create event (POST)")
async def create_event(request: Request, body: GCalEventCreate = Body(...)):
    url = f"https://www.googleapis.com/calendar/v3/calendars/{body.calendarId}/events"
    headers = await gcal_headers()
    payload = body.dict(exclude={"calendarId"})
    resp, upstream_ms, retries = await call_upstream("POST", url, headers=headers, json=payload)
    total_ms = upstream_ms
    trace_id = request.headers.get("x-trace-id", "")
    return await passthrough_with_meta(resp, service="gcal", endpoint="events:create",
                                       upstream_ms=upstream_ms, total_ms=total_ms,
                                       retries=retries, trace_id=trace_id)

@router.post("/events:delete", summary="Delete event (POST body)")
async def delete_event(request: Request, body: GCalDeleteBody = Body(...)):
    url = f"https://www.googleapis.com/calendar/v3/calendars/{body.calendarId}/events/{body.eventId}"
    params: Dict[str, Any] = {}
    if body.sendUpdates is not None: params["sendUpdates"] = body.sendUpdates
    headers = await gcal_headers()
    resp, upstream_ms, retries = await call_upstream("DELETE", url, headers=headers, params=params)
    total_ms = upstream_ms
    trace_id = request.headers.get("x-trace-id", "")
    return await passthrough_with_meta(resp, service="gcal", endpoint="events:delete",
                                       upstream_ms=upstream_ms, total_ms=total_ms,
                                       retries=retries, trace_id=trace_id)
