"""
A small HTTP client for public job APIs.

- Identifies itself honestly (no fake browser headers, no user-agent rotation).
- Waits a minimum interval between requests to the same host.
- Retries 429 and 5xx responses with backoff, honouring Retry-After.
- Raises on failure instead of returning None, so callers cannot ignore errors.
"""
from __future__ import annotations

import logging
import random
import time
from typing import Any
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class NotFound(HttpError):
    """The resource does not exist (for a job board: the company slug is wrong or the board was removed)."""


class HttpClient:
    def __init__(
        self,
        user_agent: str,
        timeout_s: float = 30.0,
        max_retries: int = 3,
        per_host_interval_s: float = 1.0,
        transport: httpx.BaseTransport | None = None,
        sleep=time.sleep,
    ):
        self._client = httpx.Client(
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            timeout=timeout_s,
            follow_redirects=True,
            transport=transport,
        )
        self._max_retries = max_retries
        self._interval = per_host_interval_s
        self._last_request: dict[str, float] = {}
        self._sleep = sleep

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _pace(self, url: str) -> None:
        host = urlparse(url).netloc
        last = self._last_request.get(host)
        if last is not None:
            wait = self._interval - (time.monotonic() - last)
            if wait > 0:
                self._sleep(wait)
        self._last_request[host] = time.monotonic()

    @staticmethod
    def _retry_after(resp: httpx.Response, attempt: int) -> float:
        header = resp.headers.get("Retry-After")
        if header:
            try:
                return min(float(header), 120.0)
            except ValueError:
                pass
        return min(60.0, 2.0 * (2 ** attempt)) + random.uniform(0, 1)

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        return self._json(self._request("GET", url, params=params), url)

    def post_json(self, url: str, body: dict[str, Any]) -> Any:
        """POST a JSON body and parse the JSON answer (Workday's job search)."""
        return self._json(self._request("POST", url, json=body), url)

    def get_text(self, url: str) -> str | None:
        """Plain text (robots.txt). None when the file doesn't exist."""
        try:
            return self._request("GET", url, headers={"Accept": "text/plain, */*"}).text
        except NotFound:
            return None

    @staticmethod
    def _json(resp: httpx.Response, url: str) -> Any:
        try:
            return resp.json()
        except ValueError as e:
            raise HttpError(f"invalid JSON from {url}") from e

    def _request(self, method: str, url: str, params: dict[str, Any] | None = None,
                 json: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> httpx.Response:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            self._pace(url)
            try:
                resp = self._client.request(method, url, params=params, json=json, headers=headers)
            except httpx.TransportError as e:
                last_error = e
                if attempt < self._max_retries:
                    delay = min(30.0, 2.0 * (2 ** attempt))
                    log.warning("Network error for %s (attempt %d): %s; retrying in %.1fs",
                                url, attempt + 1, e, delay)
                    self._sleep(delay)
                    continue
                raise HttpError(f"network error for {url}: {e}") from e

            if resp.status_code == 404:
                raise NotFound(f"404 for {url}", status=404)
            if resp.status_code in RETRY_STATUSES and attempt < self._max_retries:
                delay = self._retry_after(resp, attempt)
                log.warning("HTTP %d for %s (attempt %d); retrying in %.1fs",
                            resp.status_code, url, attempt + 1, delay)
                self._sleep(delay)
                continue
            if resp.status_code >= 400:
                raise HttpError(f"HTTP {resp.status_code} for {url}", status=resp.status_code)
            return resp

        raise HttpError(f"giving up on {url}: {last_error}")
