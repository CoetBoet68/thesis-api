from __future__ import annotations
import time, uuid, os, base64
from typing import Callable, Awaitable
from fastapi import FastAPI, Request, Response, HTTPException, status, Depends
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.openapi.utils import get_openapi

from app.routers.jira import router as jira_router
from app.routers.github import router as github_router
from app.routers.gcal import router as gcal_router
from app.telemetry import log, bind_req_ctx, clear_req_ctx, configure_logging
from app.http.client import get_client

configure_logging()
BASIC_USER = os.getenv("API_BASIC_USER", "admin")
BASIC_PASS = os.getenv("API_BASIC_PASS", "sandbox")

def verify_basic_auth(request: Request):
    auth = request.headers.get("Authorization")
    if not auth or not auth.startswith("Basic "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Auth required", headers={"WWW-Authenticate": "Basic"})
    try:
        decoded = base64.b64decode(auth.split(" ", 1)[1]).decode()
        user, passwd = decoded.split(":", 1)
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid auth header")
    if user != BASIC_USER or passwd != BASIC_PASS:
        raise HTTPException(status_code=401, detail="Bad credentials", headers={"WWW-Authenticate": "Basic"})
    return True


app = FastAPI(
    title="API Sandbox",
    version="2.0.0",
    description="POST-only proxy for Jira, GitHub, Google Calendar. Returns upstream payload plus meta timings.",
    contact={"name": "Thesis Sandbox", "email": "you@example.com"},
    license_info={"name": "MIT"},
    servers=[{"url": "http://localhost:8000", "description": "Local"}],
)

@app.middleware("http")
async def trace_and_time(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    trace_id = request.headers.get("x-trace-id", str(uuid.uuid4()))
    start = time.perf_counter()
    bind_req_ctx(trace_id=trace_id, method=request.method, path=request.url.path)
    log.info("req.start", headers=dict(request.headers), query=str(request.url.query))
    try:
        resp = await call_next(request)
    except Exception as e:
        total_ms = round((time.perf_counter() - start) * 1000, 2)
        log.exception("req.error", total_ms=total_ms)
        clear_req_ctx()
        return JSONResponse(
            {"error": "internal_error", "detail": str(e), "meta": {"trace_id": trace_id, "total_ms": total_ms}},
            status_code=500,
        )
    total_ms = round((time.perf_counter() - start) * 1000, 2)
    log.info("req.end", status_code=resp.status_code, total_ms=total_ms)
    resp.headers["x-trace-id"] = trace_id
    clear_req_ctx()
    return resp

@app.get("/healthz", include_in_schema=False)
async def healthz():
    client = get_client()
    return PlainTextResponse("ok")

app.include_router(jira_router, prefix="/jira", tags=["jira"], dependencies=[Depends(verify_basic_auth)])
app.include_router(github_router, prefix="/github", tags=["github"], dependencies=[Depends(verify_basic_auth)])
app.include_router(gcal_router, prefix="/gcal", tags=["gcal"], dependencies=[Depends(verify_basic_auth)])

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    schema.setdefault("components", {}).setdefault("securitySchemes", {}).update({
        "bearerAuth": {"type": "http", "scheme": "bearer"},
        "basicAuth": {"type": "http", "scheme": "basic"},
    })
    app.openapi_schema = schema
    return app.openapi_schema

app.openapi = custom_openapi
