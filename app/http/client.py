from __future__ import annotations
import time
from typing import Any, Dict, Optional
import httpx
from tenacity import retry, stop_after_attempt, wait_exponential_jitter, retry_if_result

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

async def call_upstream(method: str, url: str, *, headers: Dict[str, str], params: Dict[str, Any] | None = None, json: Any | None = None):
    client = get_client()
    t0 = time.perf_counter()
    resp = await _request_with_retry(client, method, url, headers=headers, params=params, json=json)
    upstream_ms = round((time.perf_counter() - t0) * 1000, 2)
    retries = int(resp.headers.get("x-retry-attempts", "0")) if "x-retry-attempts" in resp.headers else 0
    log.info("upstream.done", method=method, url=url, status=resp.status_code, upstream_ms=upstream_ms, retries=retries)
    return resp, upstream_ms, retries
