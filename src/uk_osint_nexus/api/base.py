"""Shared HTTP client primitive with rate limiting, retries, timeouts, and circuit breaker."""

import asyncio
import json
import time
from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Optional

import httpx
from pydantic import BaseModel

from ..primitives.resilience import (
    CircuitBreaker,
    CircuitBreakerConfig,
    ErrorCode,
    classify_http_status,
    compute_backoff_seconds,
    parse_retry_after,
    should_retry,
)


class RateLimiter:
    """Reservation-based async rate limiter (does not hold lock across sleep)."""

    def __init__(
        self,
        calls_per_second: float = 2.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        if calls_per_second <= 0:
            raise ValueError("calls_per_second must be positive")
        self.min_interval = 1.0 / calls_per_second
        self._clock = clock
        self._sleeper = sleeper
        self._next_allowed: Optional[float] = None
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Reserve the next available slot and sleep outside the lock if needed."""
        async with self._lock:
            now = self._clock()
            if self._next_allowed is None or now >= self._next_allowed:
                wait_for = 0.0
                self._next_allowed = now + self.min_interval
            else:
                wait_for = self._next_allowed - now
                self._next_allowed += self.min_interval

        if wait_for > 0.0:
            await self._sleeper(wait_for)


class APIError(Exception):
    """Structured exception for upstream HTTP, timeout, parse, and circuit-breaker errors."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        response: Any = None,
        *,
        error_code: Optional[ErrorCode] = None,
        source: Optional[str] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.response = response
        self.source = source
        if error_code is not None:
            self.error_code = error_code
        elif status_code is not None:
            self.error_code = classify_http_status(status_code)
        else:
            self.error_code = ErrorCode.UNKNOWN


class BaseAPIClient(ABC):
    """Abstract base class for all UK OSINT HTTP/API/scraper clients."""

    def __init__(
        self,
        base_url: str,
        api_key: Optional[str] = None,
        rate_limit: float = 2.0,
        timeout: float = 30.0,
        *,
        max_retries: int = 2,
        backoff_base: float = 0.25,
        backoff_max: float = 4.0,
        circuit_breaker_config: Optional[CircuitBreakerConfig] = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max(0, max_retries)
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self._clock = clock
        self._sleeper = sleeper
        self._transport = transport
        self.rate_limiter = RateLimiter(rate_limit, clock=clock, sleeper=sleeper)
        self.circuit_breaker = CircuitBreaker(
            config=circuit_breaker_config,
            clock=clock,
        )
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def source_name(self) -> str:
        """Canonical snake_case name for this data source."""
        return self.__class__.__name__.replace("Client", "")

    def _get_headers(self) -> dict[str, str]:
        """Get default headers for requests."""
        headers = {
            "Accept": "application/json",
            "User-Agent": "UK-OSINT-Nexus/0.1.0",
        }
        if self.api_key:
            headers["Authorization"] = f"Basic {self.api_key}"
        return headers

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or lazily construct the pooled HTTP client."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers=self._get_headers(),
                timeout=self.timeout,
                follow_redirects=True,
                transport=self._transport,
            )
        return self._client

    async def close(self) -> None:
        """Close the HTTP client."""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    async def _send_with_resilience(
        self,
        method: str,
        endpoint: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_data: Optional[dict[str, Any]] = None,
        form_data: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> httpx.Response:
        """Execute an HTTP request with circuit breaker, rate limiting, and bounded retries."""
        allowed, is_probe = self.circuit_breaker.acquire()
        if not allowed:
            raise APIError(
                f"{self.source_name}: circuit breaker is open",
                error_code=ErrorCode.CIRCUIT_OPEN,
                source=self.source_name,
            )

        last_error: Optional[APIError] = None
        settled = False

        try:
            client = await self._get_client()
            for attempt in range(self.max_retries + 1):
                await self.rate_limiter.acquire()
                try:
                    response = await client.request(
                        method=method,
                        url=endpoint,
                        params=params,
                        json=json_data,
                        data=form_data,
                        headers=headers,
                        timeout=timeout if timeout is not None else self.timeout,
                    )
                except httpx.TimeoutException as exc:
                    err = APIError(
                        f"{self.source_name}: request timed out: {exc}",
                        error_code=ErrorCode.TIMEOUT,
                        source=self.source_name,
                    )
                    last_error = err
                    if should_retry(err.error_code, attempt, self.max_retries):
                        await self._sleeper(
                            compute_backoff_seconds(
                                attempt,
                                base_delay=self.backoff_base,
                                max_delay=self.backoff_max,
                            )
                        )
                        continue
                    self.circuit_breaker.record_failure(err.error_code)
                    settled = True
                    raise err from exc
                except httpx.RequestError as exc:
                    err = APIError(
                        f"{self.source_name}: network request failed: {exc}",
                        error_code=ErrorCode.NETWORK_ERROR,
                        source=self.source_name,
                    )
                    last_error = err
                    if should_retry(err.error_code, attempt, self.max_retries):
                        await self._sleeper(
                            compute_backoff_seconds(
                                attempt,
                                base_delay=self.backoff_base,
                                max_delay=self.backoff_max,
                            )
                        )
                        continue
                    self.circuit_breaker.record_failure(err.error_code)
                    settled = True
                    raise err from exc

                if response.status_code >= 400:
                    code = classify_http_status(response.status_code)
                    snippet = response.text[:200].strip().replace("\n", " ")
                    err = APIError(
                        f"HTTP {response.status_code}: {snippet}",
                        status_code=response.status_code,
                        response=response,
                        error_code=code,
                        source=self.source_name,
                    )
                    last_error = err
                    if should_retry(code, attempt, self.max_retries):
                        retry_after = parse_retry_after(response.headers.get("Retry-After"))
                        await self._sleeper(
                            compute_backoff_seconds(
                                attempt,
                                base_delay=self.backoff_base,
                                max_delay=self.backoff_max,
                                retry_after=retry_after,
                            )
                        )
                        continue
                    self.circuit_breaker.record_failure(code)
                    settled = True
                    raise err

                self.circuit_breaker.record_success()
                settled = True
                return response

            # Defensive fallback (unreachable while loop executes >= 1 time)
            assert last_error is not None
            self.circuit_breaker.record_failure(last_error.error_code)
            settled = True
            raise last_error
        finally:
            if is_probe and not settled:
                self.circuit_breaker.cancel_probe()

    async def _request(
        self,
        method: str,
        endpoint: str,
        params: Optional[dict[str, Any]] = None,
        json_data: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Make an HTTP request and parse its JSON body safely."""
        response = await self._send_with_resilience(
            method,
            endpoint,
            params=params,
            json_data=json_data,
            headers=headers,
            timeout=timeout,
        )
        if not response.content:
            return {}
        try:
            return response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            snippet = response.text[:160].strip().replace("\n", " ")
            raise APIError(
                f"{self.source_name}: invalid JSON response (status {response.status_code}): "
                f"{snippet}",
                status_code=response.status_code,
                response=response,
                error_code=ErrorCode.PARSE_ERROR,
                source=self.source_name,
            ) from exc

    async def get(
        self,
        endpoint: str,
        params: Optional[dict[str, Any]] = None,
        *,
        headers: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Make a JSON GET request."""
        return await self._request(
            "GET",
            endpoint,
            params=params,
            headers=headers,
            timeout=timeout,
        )

    async def post(
        self,
        endpoint: str,
        json_data: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        *,
        headers: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        """Make a JSON POST request."""
        return await self._request(
            "POST",
            endpoint,
            params=params,
            json_data=json_data,
            headers=headers,
            timeout=timeout,
        )

    async def get_text(
        self,
        endpoint: str,
        params: Optional[dict[str, Any]] = None,
        *,
        headers: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """Make a GET request returning response text (HTML/XML/Atom)."""
        response = await self._send_with_resilience(
            "GET",
            endpoint,
            params=params,
            headers=headers,
            timeout=timeout,
        )
        return response.text

    async def post_form(
        self,
        endpoint: str,
        form_data: dict[str, Any],
        *,
        headers: Optional[dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """Make a form-encoded POST request preserving session cookies and returning text."""
        req_headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if headers:
            req_headers.update(headers)
        response = await self._send_with_resilience(
            "POST",
            endpoint,
            form_data=form_data,
            headers=req_headers,
            timeout=timeout,
        )
        return response.text

    @abstractmethod
    async def search(self, query: str, **kwargs: Any) -> list[Any]:
        """Search this data source. Must be implemented by subclasses."""
        raise NotImplementedError

    async def __aenter__(self) -> "BaseAPIClient":
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()


# Keep BaseModel referenced for subclasses or type aliases if imported from base
__all__ = ["APIError", "BaseAPIClient", "BaseModel", "RateLimiter"]
