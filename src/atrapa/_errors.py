"""Typed errors. API errors carry the uniform error body (type, code, message, request_id, param)."""

import calendar
import re
import time
from typing import Any, Dict, Mapping, Optional, Type

import httpx

from ._text import js_trim


class AtrapaError(Exception):
    """Base class of every error the SDK raises."""

    status: Optional[int]
    """HTTP status; None for network and local errors."""
    type: Optional[str]
    """``error.type`` of the response (e.g. ``not_found_error``)."""
    code: Optional[str]
    """``error.code`` of the response (e.g. ``resource_missing``). Stable, safe to branch on."""
    request_id: Optional[str]
    """``x-request-id`` of the failed request (``req_...``): quote it to support."""
    param: Optional[str]
    headers: Optional[httpx.Headers]
    raw: Any

    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = None,
        type: Optional[str] = None,  # mirrors the API field name
        code: Optional[str] = None,
        request_id: Optional[str] = None,
        param: Optional[str] = None,
        headers: Optional[httpx.Headers] = None,
        raw: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.type = type
        self.code = code
        self.request_id = request_id
        self.param = param
        self.headers = headers
        self.raw = raw

    def __str__(self) -> str:
        parts = [self.message]
        if self.code:
            parts.append(f"(code={self.code})")
        if self.request_id:
            parts.append(f"[request_id={self.request_id}]")
        return " ".join(parts)


class InvalidRequestError(AtrapaError):
    """400 ``invalid_request_error``."""


class AuthenticationError(AtrapaError):
    """401 ``authentication_error``."""


class PermissionDeniedError(AtrapaError):
    """403 ``permission_error``."""


class NotFoundError(AtrapaError):
    """404 ``not_found_error`` (also for objects of another account)."""


class ConflictError(AtrapaError):
    """409 ``conflict_error``.

    Codes: sync_in_progress, sync_not_allowed, user_disabled, invalid_state, limit_reached, purge_unavailable.
    """


class IdempotencyError(AtrapaError):
    """409/422 ``idempotency_error``: request_in_progress, key_reuse_mismatch."""


class RateLimitError(AtrapaError):
    """429 ``rate_limit_error``."""

    retry_after: Optional[float]
    """Seconds from the ``Retry-After`` header, when present."""

    def __init__(self, message: str, *, retry_after: Optional[float] = None, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class APIError(AtrapaError):
    """Any 5xx except 503 (500, 502 ``upstream_unavailable``, 504 ``upstream_timeout``, ...), whatever its type."""


class ServiceUnavailableError(AtrapaError):
    """Every 503 (``atrapa_disabled``, ``service_unavailable``, ...), whatever ``error.type`` says."""


class APIConnectionError(AtrapaError):
    """The request never got a response (DNS, TCP, TLS, reset)."""


class APITimeoutError(APIConnectionError):
    """The request did not finish within ``timeout``."""


class SignatureVerificationError(AtrapaError):
    """``construct_event()`` could not verify the ``Atrapa-Signature`` header."""


class ValidationError(AtrapaError, ValueError):
    """A value was refused locally, before any request was sent (also a ``ValueError``).

    ``code`` is ``invalid_id`` (a path id), ``invalid_base_url``, ``invalid_api_key`` (not printable ASCII without
    whitespace; the message never contains the key), ``invalid_option`` (a client option), ``invalid_query`` (a
    query value, e.g. a naive ``datetime`` or a ``date``), ``invalid_tolerance`` (a signature tolerance) or
    ``invalid_now`` (the ``now`` of a signature check); ``param`` names the argument at fault.
    """


_KEY_PATTERN = re.compile(r"atr_(?:live|test)_[A-Za-z0-9]+")
_BEARER_PATTERN = re.compile(r"Bearer\s+\S+", re.IGNORECASE)


def scrub_secrets(text: str, api_key: Optional[str] = None) -> str:
    """Remove the API key (and anything that looks like an Atrapa key or a bearer token) from a text."""
    out = text
    if api_key:
        out = out.replace(api_key, "[REDACTED]")
    out = _KEY_PATTERN.sub("[REDACTED]", out)
    return _BEARER_PATTERN.sub("Bearer [REDACTED]", out)


_BY_TYPE: Dict[str, Type[AtrapaError]] = {
    "invalid_request_error": InvalidRequestError,
    "authentication_error": AuthenticationError,
    "permission_error": PermissionDeniedError,
    "not_found_error": NotFoundError,
    "conflict_error": ConflictError,
    "idempotency_error": IdempotencyError,
    "rate_limit_error": RateLimitError,
    "api_error": APIError,
    "service_unavailable": ServiceUnavailableError,
}

_BY_STATUS: Dict[int, Type[AtrapaError]] = {
    400: InvalidRequestError,
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    422: IdempotencyError,
    429: RateLimitError,
}


# IMF-fixdate and its close variants: ``[Day, ]DD Mon YYYY HH:MM:SS (GMT|UTC|UT|+HHMM|-HHMM)``.
# ASCII digits only ([0-9]: ``\d`` would also match other scripts' digits). Same grammar as the JS SDK.
_HTTP_DATE = re.compile(
    r"^(?:[A-Za-z]{3},[ \t]*)?([0-9]{1,2})[ \t]+([A-Za-z]{3})[ \t]+([0-9]{4})[ \t]+([0-9]{2}):([0-9]{2}):([0-9]{2})"
    r"[ \t]+(GMT|UTC|UT|[+-][0-9]{4})$",
    re.ASCII,
)
_SECONDS = re.compile(r"^[0-9]+(?:\.[0-9]+)?$", re.ASCII)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def parse_http_date(value: str) -> Optional[float]:
    """Unix seconds of an HTTP date, or None. ``-0000`` and ``+0000`` mean UTC (timezone-aware)."""
    m = _HTTP_DATE.fullmatch(value)
    if not m:
        return None
    day, mon, year, hh, mm, ss, zone = m.groups()
    if mon.lower() not in _MONTHS:
        return None
    month = _MONTHS.index(mon.lower()) + 1
    d, h, mi, sec = int(day), int(hh), int(mm), int(ss)
    if not 1 <= d <= calendar.monthrange(int(year), month)[1] or h > 23 or mi > 59 or sec > 60:
        return None
    offset = 0
    if zone[0] in "+-":
        offset = (1 if zone[0] == "+" else -1) * (int(zone[1:3]) * 60 + int(zone[3:5]))
    utc = calendar.timegm((int(year), month, d, h, mi, min(sec, 59), 0, 0, 0))
    return float(utc - offset * 60)


def parse_retry_after(value: Optional[str], now: Optional[float] = None) -> Optional[float]:
    """Seconds to wait from a ``Retry-After`` header, or None.

    Delta-seconds (ASCII digits, optional fraction) or an HTTP date (a date in the past means 0).
    Anything else is ignored.
    """
    if value is None:
        return None
    text = js_trim(value)
    if not text:
        return None
    if _SECONDS.fullmatch(text):
        return float(text)
    when = parse_http_date(text)
    if when is None:
        return None
    current = time.time() if now is None else now
    return max(0.0, when - current)


def _str(value: Any) -> Optional[str]:
    return value if isinstance(value, str) else None


def error_class_for(status: int, err_type: Optional[str]) -> Type[AtrapaError]:
    """The error class of a non-2xx response (same rule as the JS SDK, pinned by ``client.json`` ``error_mapping``).

    A 5xx is classed by its status alone: 503 is ``ServiceUnavailableError``, every other 5xx (including the
    edge's 502 ``upstream_unavailable`` and 504 ``upstream_timeout``) is ``APIError``, whatever ``error.type``
    says. Below 500 a known ``error.type`` wins, then the status, else ``AtrapaError``.
    """
    if status == 503:
        return ServiceUnavailableError
    if status >= 500:
        return APIError
    return (_BY_TYPE.get(err_type) if err_type else None) or _BY_STATUS.get(status) or AtrapaError


def error_from_response(status: int, headers: httpx.Headers, body: Any) -> AtrapaError:
    """Typed error for a non-2xx response (class: see ``error_class_for``)."""
    inner: Mapping[str, Any] = {}
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        inner = body["error"]
    err_type = _str(inner.get("type"))
    cls = error_class_for(status, err_type)
    message = _str(inner.get("message")) or f"HTTP {status} from the Atrapa API"
    kwargs: Dict[str, Any] = {
        "status": status,
        "type": err_type,
        "code": _str(inner.get("code")),
        "request_id": _str(inner.get("request_id")) or headers.get("x-request-id"),
        "param": _str(inner.get("param")),
        "headers": headers,
        "raw": body,
    }
    if cls is RateLimitError:
        return RateLimitError(message, retry_after=parse_retry_after(headers.get("retry-after")), **kwargs)
    return cls(message, **kwargs)
