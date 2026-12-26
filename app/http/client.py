from __future__ import annotations
import time
from typing import Any, Dict, Optional
import httpx
from fastapi import HTTPException
from tenacity import retry, stop_after_attempt, wait_exponential_jitter, retry_if_result

from app.core.personal import PersonalAccess
from app.telemetry import log

_client: Optional[httpx.AsyncClient] = None

def get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0),
            limits=httpx.Limits(max_keepalive_connections=100, max_connections=200),
            headers={"Accept": "application/json"},
        )
    return _client

def _retryable(resp: httpx.Response) -> bool:
    return resp.status_code in (429, 500, 502, 503, 504)

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential_jitter(initial=0.2, max=2.5),
    retry=retry_if_result(_retryable),
    reraise=True,
)
async def _request_with_retry(client: httpx.AsyncClient, method: str, url: str, **kw) -> httpx.Response:
    resp = await client.request(method, url, **kw)
    return resp

async def _personal_request(access: PersonalAccess, method, url, params, payload):
    # Never share provider cookies with another account. In particular a write
    # with a lost response must not be replayed by the owner's retry policy.
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
        try:
            response = await client.request(method, url, headers=access.headers(), params=params, json=payload)
        except httpx.HTTPError:
            raise HTTPException(502, "Provider could not be reached.") from None
    if not response.is_success:
        code = response.status_code if response.is_error else 502
        raise HTTPException(code, "Provider request failed.")
    try:
        data = response.json()
    except (ValueError, RecursionError):
        raise HTTPException(502, "Invalid provider response.") from None
    listing = access.service == "github" and method == "GET" and url.endswith("/pulls")
    if not isinstance(data, list if listing else dict) or access.token in response.text:
        raise HTTPException(502, "Invalid provider response.")
    return response


async def call_upstream(method: str, url: str, *, headers: Dict[str, str] | PersonalAccess, params: Dict[str, Any] | None = None, json: Any | None = None):
    if isinstance(headers, PersonalAccess):
        started = time.perf_counter()
        resp = await _personal_request(headers, method, url, params, json)
        return resp, round((time.perf_counter() - started) * 1000, 2), 0
    client = get_client()
    t0 = time.perf_counter()
    resp = await _request_with_retry(client, method, url, headers=headers, params=params, json=json)
    upstream_ms = round((time.perf_counter() - t0) * 1000, 2)
    retries = int(resp.headers.get("x-retry-attempts", "0")) if "x-retry-attempts" in resp.headers else 0
    log.info("upstream.done", method=method, status=resp.status_code, upstream_ms=upstream_ms, retries=retries)
    return resp, upstream_ms, retries
