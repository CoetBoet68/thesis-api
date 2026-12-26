from __future__ import annotations
import base64
import os
import secrets
import time
import uuid
from typing import Callable, Awaitable
from fastapi import FastAPI, Request, Response, HTTPException, status, Depends
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.openapi.utils import get_openapi

from app.routers.jira import router as jira_router
from app.routers.github import router as github_router
from app.routers.gcal import router as gcal_router
from app.telemetry import log, bind_req_ctx, clear_req_ctx, configure_logging

configure_logging()
BASIC_USER = os.getenv("API_BASIC_USER")
BASIC_PASS = os.getenv("API_BASIC_PASS")

def verify_basic_auth(request: Request):
    if not BASIC_USER or not BASIC_PASS:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API Basic authentication is not configured",
        )
    auth = request.headers.get("Authorization")
    if not auth or not auth.startswith("Basic "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Auth required", headers={"WWW-Authenticate": "Basic"})
    try:
        decoded = base64.b64decode(auth.split(" ", 1)[1], validate=True).decode()
        user, passwd = decoded.split(":", 1)
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid auth header")
    user_ok = secrets.compare_digest(user.encode(), BASIC_USER.encode())
    password_ok = secrets.compare_digest(passwd.encode(), BASIC_PASS.encode())
    if not (user_ok and password_ok):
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
    # Keep the caller's trace header in the response only. Logs use a local ID.
    request_id = str(uuid.uuid4())
    trace_id = request.headers.get("x-trace-id", request_id)
    start = time.perf_counter()
    bind_req_ctx(request_id=request_id, method=request.method)
    try:
        log.info("req.start")
        resp = await call_next(request)
        route = getattr(request.scope.get("route"), "path", "unmatched")
        total_ms = round((time.perf_counter() - start) * 1000, 2)
        log.info("req.end", route=route, status_code=resp.status_code, total_ms=total_ms)
        resp.headers["x-trace-id"] = trace_id
        if route.startswith("/personal/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp
    except Exception as e:
        total_ms = round((time.perf_counter() - start) * 1000, 2)
        # Provider exception text can include private URLs and response data.
        log.error("req.error", error_type=type(e).__name__, total_ms=total_ms)
        return JSONResponse(
            {"error": "internal_error", "detail": "Internal server error", "meta": {"trace_id": trace_id, "total_ms": total_ms}},
            status_code=500,
        )
    finally:
        clear_req_ctx()

@app.get("/healthz", include_in_schema=False)
async def healthz():
    return PlainTextResponse("ok")

@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/personal/"):
        return JSONResponse({"detail": "Invalid provider request."}, status_code=422)
    return await request_validation_exception_handler(request, exc)


for provider, router in (("jira", jira_router), ("github", github_router), ("gcal", gcal_router)):
    for prefix in ("", "/personal"):
        app.include_router(
            router, prefix=f"{prefix}/{provider}", tags=[provider],
            dependencies=[Depends(verify_basic_auth)], include_in_schema=not prefix,
        )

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
