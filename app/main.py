from __future__ import annotations

import base64
import os
import secrets
import time
import uuid
from typing import Awaitable, Callable

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse

from app.routers.gcal import router as gcal_router
from app.routers.github import router as github_router
from app.routers.jira import router as jira_router
from app.telemetry import bind_req_ctx, clear_req_ctx, configure_logging, log

configure_logging()
load_dotenv(dotenv_path=".env")
BASIC_USER = os.getenv("API_BASIC_USER")
BASIC_PASS = os.getenv("API_BASIC_PASS")


def verify_basic_auth(request: Request):
    if not BASIC_USER or not BASIC_PASS:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="API Basic authentication is not configured",
        )
    values = request.headers.getlist("Authorization")
    if len(values) != 1 or not values[0].startswith("Basic "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Auth required",
            headers={"WWW-Authenticate": "Basic"},
        )
    try:
        decoded = base64.b64decode(values[0].split(" ", 1)[1], validate=True).decode()
        user, passwd = decoded.split(":", 1)
    except ValueError:
        raise HTTPException(
            status_code=401, detail="Invalid auth header", headers={"WWW-Authenticate": "Basic"}
        ) from None
    user_ok = secrets.compare_digest(user.encode(), BASIC_USER.encode())
    password_ok = secrets.compare_digest(passwd.encode(), BASIC_PASS.encode())
    if not (user_ok and password_ok):
        raise HTTPException(
            status_code=401, detail="Bad credentials", headers={"WWW-Authenticate": "Basic"}
        )
    return True


app = FastAPI(title="Personal provider API", docs_url=None, redoc_url=None, openapi_url=None)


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
        resp.headers["Cache-Control"] = "no-store"
        return resp
    except Exception as e:
        total_ms = round((time.perf_counter() - start) * 1000, 2)
        # Provider exception text can include private URLs and response data.
        log.error("req.error", error_type=type(e).__name__, total_ms=total_ms)
        return JSONResponse(
            {
                "error": "internal_error",
                "detail": "Internal server error",
                "meta": {"trace_id": trace_id, "total_ms": total_ms},
            },
            status_code=500,
            headers={"Cache-Control": "no-store"},
        )
    finally:
        clear_req_ctx()


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return PlainTextResponse("ok")


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    return JSONResponse({"detail": "Invalid provider request."}, status_code=422)


for provider, router in (("jira", jira_router), ("github", github_router), ("gcal", gcal_router)):
    app.include_router(router, prefix=f"/personal/{provider}", dependencies=[Depends(verify_basic_auth)])
