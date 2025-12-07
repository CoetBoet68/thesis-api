from __future__ import annotations

from typing import Any

from fastapi import Response
from fastapi.responses import JSONResponse

from app.telemetry import log


async def passthrough_with_meta(
    body: Any,
    status_code: int,
    *,
    service: str,
    endpoint: str,
    upstream_ms: float,
    total_ms: float,
    retries: int,
    trace_id: str,
) -> Response:
    """
    Wrap upstream body + status into a standard envelope.

    - If body is bytes/str → return raw Response.
    - Otherwise → assume JSON-serializable and wrap into {"upstream": ..., "meta": ...}.
    """
    # Raw bytes
    if isinstance(body, (bytes, bytearray)):
        log.info(
            "upstream.nonjson_bytes",
            extra={"service": service, "endpoint": endpoint},
        )
        return Response(
            content=body,
            status_code=status_code,
            media_type="application/octet-stream",
        )

    # Raw text
    if isinstance(body, str):
        log.info(
            "upstream.nonjson_str",
            extra={"service": service, "endpoint": endpoint},
        )
        return Response(
            content=body,
            status_code=status_code,
            media_type="text/plain",
        )

    payload = {
        "upstream": body,
        "meta": {
            "service": service,
            "endpoint": endpoint,
            "status_code": status_code,
            "timings": {
                "upstream_ms": upstream_ms,
                "total_ms": total_ms,
            },
            "retries": retries,
            "trace_id": trace_id,
        },
    }
    return JSONResponse(payload, status_code=status_code)
