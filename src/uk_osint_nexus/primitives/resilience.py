"""Pure HTTP resilience core: error classification, retry policy, and circuit breaker (zero I/O)."""

import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional


class ErrorCode(str, Enum):
    """Canonical error codes across all OSINT sources and HTTP clients."""

    AUTH_ERROR = "auth_error"
    NOT_FOUND = "not_found"
    CLIENT_ERROR = "client_error"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    TIMEOUT = "timeout"
    NETWORK_ERROR = "network_error"
    PARSE_ERROR = "parse_error"
    CIRCUIT_OPEN = "circuit_open"
    UNKNOWN = "unknown"


class CircuitState(str, Enum):
    """Circuit breaker states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


# Canonical finite classification tables (exported directly to Lean 4 for formal proof).
RETRYABLE_ERROR_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.RATE_LIMITED,
        ErrorCode.SERVER_ERROR,
        ErrorCode.TIMEOUT,
        ErrorCode.NETWORK_ERROR,
    }
)

CIRCUIT_TRIPPING_ERROR_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.RATE_LIMITED,
        ErrorCode.SERVER_ERROR,
        ErrorCode.TIMEOUT,
        ErrorCode.NETWORK_ERROR,
    }
)


def classify_http_status(status_code: int) -> ErrorCode:
    """Map an HTTP status code to a canonical ``ErrorCode``."""
    if status_code in (401, 403):
        return ErrorCode.AUTH_ERROR
    if status_code == 404:
        return ErrorCode.NOT_FOUND
    if status_code == 429:
        return ErrorCode.RATE_LIMITED
    if status_code in (408, 504):
        return ErrorCode.TIMEOUT
    if 400 <= status_code < 500:
        return ErrorCode.CLIENT_ERROR
    if 500 <= status_code < 600:
        return ErrorCode.SERVER_ERROR
    return ErrorCode.UNKNOWN


def is_retryable_error(error_code: ErrorCode) -> bool:
    """Return True iff ``error_code`` represents a transient retryable failure."""
    return error_code in RETRYABLE_ERROR_CODES


def trips_circuit_breaker(error_code: ErrorCode) -> bool:
    """Return True iff ``error_code`` should count toward opening the circuit breaker."""
    return error_code in CIRCUIT_TRIPPING_ERROR_CODES


def should_retry(error_code: ErrorCode, attempt: int, max_retries: int) -> bool:
    """Decide whether to retry after ``attempt`` (0-indexed) given ``max_retries``."""
    return attempt < max_retries and is_retryable_error(error_code)


def parse_retry_after(header_value: Optional[str]) -> Optional[float]:
    """Parse a numeric ``Retry-After`` header into bounded seconds (or None)."""
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
    except ValueError:
        return None
    return max(0.0, seconds)


def compute_backoff_seconds(
    attempt: int,
    *,
    base_delay: float = 0.25,
    max_delay: float = 5.0,
    retry_after: Optional[float] = None,
) -> float:
    """Compute deterministic exponential backoff delay, honoring bounded ``retry_after``."""
    if retry_after is not None and retry_after >= 0.0:
        return min(retry_after, max_delay)
    exponent = max(0, attempt)
    return min(base_delay * (2**exponent), max_delay)


@dataclass(frozen=True)
class CircuitBreakerConfig:
    """Configuration for per-source circuit breaker."""

    failure_threshold: int = 3
    recovery_timeout_seconds: float = 30.0


class CircuitBreaker:
    """Deterministic per-source circuit breaker with injectable monotonic clock.

    State transitions:
    - ``CLOSED`` -> ``OPEN`` when consecutive trippable failures reach ``failure_threshold``.
    - ``OPEN`` -> ``HALF_OPEN`` once ``recovery_timeout_seconds`` elapses (allows 1 probe).
    - ``HALF_OPEN`` -> ``CLOSED`` on probe success; ``HALF_OPEN`` -> ``OPEN`` on probe failure.
    """

    def __init__(
        self,
        config: Optional[CircuitBreakerConfig] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.config = config or CircuitBreakerConfig()
        self._clock = clock
        self._state: CircuitState = CircuitState.CLOSED
        self._consecutive_failures: int = 0
        self._opened_at: Optional[float] = None
        self._probe_in_flight: bool = False

    @property
    def state(self) -> CircuitState:
        """Current effective state (accounting for elapsed recovery timeout)."""
        if self._state == CircuitState.OPEN and self._opened_at is not None:
            if (self._clock() - self._opened_at) >= self.config.recovery_timeout_seconds:
                return CircuitState.HALF_OPEN
        return self._state

    @property
    def consecutive_failures(self) -> int:
        """Number of consecutive trippable failures."""
        return self._consecutive_failures

    def acquire(self) -> tuple[bool, bool]:
        """Return ``(allowed, is_probe)`` reserving a half-open probe slot if needed."""
        effective = self.state
        if effective == CircuitState.CLOSED:
            return True, False
        if effective == CircuitState.OPEN:
            return False, False
        # HALF_OPEN: permit exactly one probe request at a time
        if not self._probe_in_flight:
            self._state = CircuitState.HALF_OPEN
            self._probe_in_flight = True
            return True, True
        return False, False

    def allow_request(self) -> bool:
        """Return True and reserve a probe slot if a request is permitted."""
        allowed, _ = self.acquire()
        return allowed

    def record_success(self) -> None:
        """Record a successful upstream response (or non-failure like 404)."""
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at = None
        self._probe_in_flight = False

    def record_failure(self, error_code: ErrorCode) -> None:
        """Record an upstream error; only trippable error codes advance the breaker."""
        if not trips_circuit_breaker(error_code):
            # Non-trippable error (e.g. 404/400/401) releases any half-open probe cleanly
            if self._state == CircuitState.HALF_OPEN:
                self._state = CircuitState.CLOSED
                self._consecutive_failures = 0
                self._opened_at = None
                self._probe_in_flight = False
            return

        if self._state == CircuitState.HALF_OPEN:
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()
            self._probe_in_flight = False
            self._consecutive_failures += 1
            return

        self._consecutive_failures += 1
        if self._consecutive_failures >= self.config.failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = self._clock()
            self._probe_in_flight = False

    def cancel_probe(self) -> None:
        """Release a half-open probe slot if the probing request is cancelled."""
        if self._state == CircuitState.HALF_OPEN and self._probe_in_flight:
            self._probe_in_flight = False
            self._state = CircuitState.OPEN

    def reset(self) -> None:
        """Reset breaker back to CLOSED."""
        self.record_success()
