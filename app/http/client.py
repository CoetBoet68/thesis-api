"""A separate OAuth request per call, without shared cookies, redirects or retries."""

import time
from json import dumps
from typing import Any

import httpx
from fastapi import HTTPException

from app.core.personal import PersonalAccess
from app.telemetry import log


async def call_upstream(
    method: str,
    url: str,
    *,
    access: PersonalAccess,
    params: dict[str, Any] | None = None,
    json: Any | None = None,
) -> tuple[httpx.Response, float, int]:
    started = time.perf_counter()
    # Keep every session isolated. Never replay a write after an uncertain result.
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
        try:
            response = await client.request(method, url, headers=access.headers(), params=params, json=json)
        except httpx.HTTPError:
            raise HTTPException(502, "Provider could not be reached.") from None
    elapsed = round((time.perf_counter() - started) * 1000, 2)
    log.info("upstream.done", method=method, status=response.status_code, upstream_ms=elapsed, retries=0)
    if not response.is_success:
        code = response.status_code if response.is_error else 502
        raise HTTPException(code, "Provider request failed.")
    try:
        data = response.json()
    except (ValueError, RecursionError):
        raise HTTPException(502, "Invalid provider response.") from None
    listing = access.service == "github" and method == "GET" and url.endswith("/pulls")
    # Inspect decoded strings as well, so JSON escaping cannot hide a reflected token.
    if (
        not isinstance(data, list if listing else dict)
        or (listing and not all(isinstance(item, dict) for item in data))
        or access.token in dumps(data)
    ):
        raise HTTPException(502, "Invalid provider response.")
    return response, elapsed, 0
