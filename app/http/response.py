from __future__ import annotations

from typing import Any

from fastapi import Response
from fastapi.responses import JSONResponse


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
