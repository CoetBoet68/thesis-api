from __future__ import annotations
from fastapi import Response
from fastapi.responses import JSONResponse
import httpx
from app.telemetry import log

async def passthrough_with_meta(
    resp: httpx.Response,
    *,
    service: str,
    endpoint: str,
    upstream_ms: float,
    total_ms: float,
    retries: int,
    trace_id: str,
) -> Response:
    try:
        body = resp.json()
        payload = {
            "upstream": body,
            "meta": {
                "service": service,
                "endpoint": endpoint,
                "status_code": resp.status_code,
                "timings": {"upstream_ms": upstream_ms, "total_ms": total_ms},
                "retries": retries,
                "trace_id": trace_id,
            },
        }
        return JSONResponse(payload, status_code=resp.status_code)
    except ValueError:
        log.info("upstream.nonjson")
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type"),
        )
