"""HTTP with timeouts, bounded retries and error classification.

Error messages are written by us and never include the request URL, because provider credentials
travel in the URL (Adzuna query string, Jooble path).
"""

import logging
import time
from collections.abc import Callable
from typing import Any, Literal

import requests

log = logging.getLogger(__name__)

ErrorKind = Literal[
    "rate_limit", "auth", "timeout", "network", "server", "bad_request", "bad_response",
    "unsupported", "budget",
]  # fmt: skip

_RETRYABLE: set[str] = {"rate_limit", "timeout", "network", "server"}
_MAX_RETRY_AFTER = 10.0


class ProviderError(Exception):
    def __init__(self, provider: str, kind: ErrorKind, message: str, status: int | None = None):
        self.provider = provider
        self.kind = kind
        self.status = status
        super().__init__(f"{provider} {kind}: {message}")

    @property
    def retryable(self) -> bool:
        return self.kind in _RETRYABLE


def _retry_after(response: requests.Response) -> float | None:
    value = response.headers.get("Retry-After")
    try:
        return min(float(value), _MAX_RETRY_AFTER) if value else None
    except ValueError:
        return None


def request_json(
    session: requests.Session,
    method: str,
    url: str,
    *,
    provider: str,
    timeout: float,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    max_attempts: int = 3,
    base_delay: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    last: ProviderError | None = None
    for attempt in range(1, max_attempts + 1):
        delay = base_delay * 2 ** (attempt - 1)
        try:
            response = session.request(method, url, params=params, json=json_body, timeout=timeout)
        except requests.Timeout:
            last = ProviderError(provider, "timeout", f"no response within {timeout:.0f}s")
        except requests.RequestException as exc:
            last = ProviderError(provider, "network", type(exc).__name__)
        else:
            status = response.status_code
            if status == 200:
                try:
                    return response.json()
                except ValueError:
                    raise ProviderError(
                        provider, "bad_response", "body is not JSON", status
                    ) from None
            if status == 429:
                last = ProviderError(provider, "rate_limit", "HTTP 429 Too Many Requests", status)
                delay = _retry_after(response) or delay
            elif status in (401, 403):
                raise ProviderError(provider, "auth", f"HTTP {status} (check API key)", status)
            elif status >= 500:
                last = ProviderError(provider, "server", f"HTTP {status}", status)
            else:
                raise ProviderError(provider, "bad_request", f"HTTP {status}", status)

        if attempt < max_attempts:
            log.warning("%s; retrying in %.1fs (attempt %d/%d)", last, delay, attempt, max_attempts)
            sleep(delay)
    assert last is not None
    raise last
