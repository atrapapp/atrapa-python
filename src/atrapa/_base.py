"""Transport shared by the sync and async clients: request building, retries, timeouts, errors."""

import datetime as _dt
import ipaddress
import json
import math
import os
import random
import re
import sys
import time
import uuid
from typing import Any, Callable, Dict, Iterator, Mapping, Optional, Tuple, Union, cast
from urllib.parse import quote, urlencode

import httpx

from ._errors import (
    APIConnectionError,
    APITimeoutError,
    AtrapaError,
    IdempotencyError,
    ValidationError,
    error_from_response,
    parse_retry_after,
    scrub_secrets,
)
from ._operations import OPERATIONS
from ._version import __version__

DEFAULT_BASE_URL = "https://vualapp.com/atrapapp/api/v1"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_RETRY_TIME = 60.0
"""The retry budget of one call, in seconds: the sleeps between its attempts and, once the API has answered 409
``request_in_progress``, also the time every later attempt takes."""
# The retry arithmetic is in milliseconds, like the JS SDK (same constants, same operations): both SDKs agree at the
# exact budget boundaries. Only the sleeps are converted to seconds.
INITIAL_RETRY_DELAY_MS = 500
MAX_RETRY_DELAY_MS = 8000
MAX_JITTER_FRACTION = 0.25
"""Each backoff delay is shortened by a random 0 to 25 %."""
_MAX_BACKOFF_EXPONENT = 10
"""Backoff exponent cap: 2**10 x 500 ms is past MAX_RETRY_DELAY_MS, and no attempt count can overflow."""
MIN_IN_PROGRESS_WAIT_MS = 1000
"""Shortest wait before asking again about a 409 ``request_in_progress``, whatever ``Retry-After`` says (0, a
past date, a fraction). With less than this left of the budget the wait ends (IdempotencyError) instead."""
MAX_ID_LENGTH = 256
"""Longest accepted path id, in characters (code points)."""

QueryValue = Union[str, int, float, bool, _dt.datetime, None]
Headers = Mapping[str, str]

# Headers the SDK sets itself; default_headers / extra_headers cannot replace them (any letter case).
_SDK_OWNED_HEADERS = frozenset({"authorization", "user-agent", "accept", "content-type", "idempotency-key"})
# Methods that are safe to repeat without an idempotency key.
_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "DELETE", "PUT", "OPTIONS"})
# Answers that mean "not executed, try again": a POST (any method not in _IDEMPOTENT_METHODS) that
# carries an Idempotency-Key is retried on these, on any 409 or 5xx (except 501) that carries Retry-After, on 409
# request_in_progress (waited for within max_retry_time) and on transport failures. Never on a plain 500:
# the API stores it for the key (its outcome is unknown), so a retry would only replay it. 502/504 come from the
# vualapp.com edge (API unreachable / no answer in time); while the first attempt still runs the key is locked, so a
# retry is replayed or told request_in_progress, never run twice. 503 always carries Retry-After (API and edge).
# Same set as the JS SDK.
POST_RETRY_STATUSES = frozenset({408, 425, 429, 502, 503, 504})
# 4xx answers that mean "not executed, try again" for the read-type methods too. Same set as the JS SDK.
_READ_RETRY_4XX = frozenset({408, 425})
# An API key is printable ASCII without whitespace (what an HTTP header can carry unchanged).
_API_KEY_SHAPE = re.compile(r"[\x21-\x7e]+")
# Never in a path id: controls, whitespace, separators that change the URL. Same set as the JS SDK.
_FORBIDDEN_ID_CHARS = re.compile(r"[\x00-\x20\x7f-\xa0\u1680\u2000-\u200b\u2028\u2029\u202f\u205f\u3000\ufeff/\\?#]")
_SURROGATE = re.compile(r"[\ud800-\udfff]")
# encodeURIComponent leaves A-Z a-z 0-9 - _ . ! ~ * ' ( ) unescaped; quote() always keeps the first seven.
_SEGMENT_SAFE = "!*'()"
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
_URL_SHAPE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)(.*)$", re.DOTALL)
_HOST_NAME = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.?$")
_PORT = re.compile(r"^:[0-9]{1,5}$")
# Every exception httpx raises while sending a request or reading its response, plus the TimeoutError of the
# async client's total deadline (anyio.fail_after). Each is turned into an SDK error that keeps nothing of
# the original (its .request holds the headers, Authorization included).
TRANSPORT_FAILURES = (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, TimeoutError)
# Failures after which the request may be sent again (under the retry rules): the network, a timeout, or a
# body that could not be decoded (the same as a body read that failed in the JS SDK).
_RETRYABLE_FAILURES = (httpx.TransportError, httpx.DecodingError, TimeoutError)
_monotonic = time.monotonic  # overridable in tests


def _running_in_browser() -> bool:
    # Pyodide / PyScript run CPython compiled to WebAssembly inside a web page.
    return sys.platform == "emscripten"


def invalid_id_reason(value: Any) -> Optional[str]:
    """Why ``value`` cannot be a path id, or None when it can. Same rules as the JS SDK."""
    if not isinstance(value, str):
        return "must be a string"
    if not value:
        return "must not be empty"
    if value in (".", ".."):
        return 'must not be "." or ".."'
    if len(value) > MAX_ID_LENGTH:
        return f"must be at most {MAX_ID_LENGTH} characters"
    if _FORBIDDEN_ID_CHARS.search(value):
        return 'must not contain "/", "\\", "?", "#", whitespace or control characters'
    if _SURROGATE.search(value):
        return "must be valid Unicode"
    return None


def seg(value: Any, param: str) -> str:
    """Validate and encode one path segment, or raise ValidationError before any request.

    ``.`` and ``..`` survive percent-encoding and URL normalisation would turn ``/users/x/destinations/..``
    into ``/users/x``; separators and whitespace are refused for the same reason.
    """
    reason = invalid_id_reason(value)
    if reason is not None:
        raise ValidationError(f"Invalid {param}: {reason}.", code="invalid_id", param=param)
    return quote(value, safe=_SEGMENT_SAFE)


def normalize_base_url(value: Any) -> str:
    """Check and normalise a base URL (same rules as the JS SDK).

    ``https:``, or ``http:`` for ``localhost`` / ``127.0.0.1`` / ``[::1]`` only; no user info, query or
    fragment; trailing slashes removed. Raises ValidationError otherwise.
    """

    def fail(why: str) -> ValidationError:
        return ValidationError(f"Invalid base_url: {why}.", code="invalid_base_url", param="base_url")

    if not isinstance(value, str) or not value:
        raise fail("expected a non-empty string")
    if re.search(r"[\x00-\x20\x7f]", value):
        raise fail("whitespace and control characters are not allowed")
    if "?" in value or "#" in value:
        raise fail("a query or fragment is not allowed")
    m = _URL_SHAPE.match(value)
    if not m:
        raise fail("expected an absolute URL such as https://vualapp.com/atrapapp/api/v1")
    raw_scheme, authority, rest = m.groups()
    scheme = raw_scheme.lower()
    if "@" in authority:
        raise fail("user info (user:password@) is not allowed")
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise fail("malformed IPv6 host")
        host, port = authority[: end + 1], authority[end + 1 :]
    else:
        host, _, port_digits = authority.partition(":")
        port = ":" + port_digits if ":" in authority else ""
    host = host.lower()
    if host in ("", "[]"):
        raise fail("missing host")
    if host.startswith("["):
        try:
            ipaddress.IPv6Address(host[1:-1])
        except ValueError:
            raise fail("not a valid URL") from None
    elif not _HOST_NAME.match(host):
        raise fail("invalid host")
    if port and (not _PORT.match(port) or int(port[1:]) > 65535):
        raise fail("invalid port")
    if scheme == "http":
        if host not in _LOCAL_HOSTS:
            raise fail("http is only allowed for localhost, 127.0.0.1 or [::1]; use https")
    elif scheme != "https":
        raise fail("the scheme must be https")
    return f"{raw_scheme}://{authority}{rest}".rstrip("/")


def _non_negative(value: Optional[float], fallback: float, param: str) -> float:
    if value is None:
        return fallback
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValidationError(f"Invalid {param}: expected a finite number >= 0.", code="invalid_option", param=param)
    return float(value)


def _retry_count(value: Optional[int], fallback: int) -> int:
    """Retries: a finite number; negatives mean 0 (no retries); fractions are floored."""
    if value is None:
        return fallback
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValidationError(
            "Invalid max_retries: expected a finite number.", code="invalid_option", param="max_retries"
        )
    return max(0, math.floor(value))


class _SecretKey:
    """Holds the API key out of sight.

    ``vars(client)``, ``repr`` and ``str`` show ``'[REDACTED]'``; the key itself lives in a closure, not in an
    attribute. Pickling refuses (a pickle would carry the key); ``copy`` / ``deepcopy`` share the same holder.
    """

    __slots__ = ("_reveal",)

    def __init__(self, value: str) -> None:
        def reveal() -> str:
            return value

        self._reveal: Callable[[], str] = reveal

    def reveal(self) -> str:
        return self._reveal()

    def __repr__(self) -> str:
        return "'[REDACTED]'"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("An Atrapa client cannot be pickled (it holds the API key); build a new client instead.")

    def __copy__(self) -> "_SecretKey":
        return self

    def __deepcopy__(self, memo: Dict[int, Any]) -> "_SecretKey":
        return self


def in_progress_error(error: AtrapaError, used_ms: float, opted_out: bool) -> IdempotencyError:
    """The error raised when a 409 ``request_in_progress`` is final for the call.

    The wait budget (``max_retry_time``) is spent, or the caller opted out of retries (``max_retries=0``). The first
    request with the key may still complete. Same rule as the JS SDK. ``used_ms`` is the part of the call's retry
    budget that was used: every sleep of the call (also those before the first ``request_in_progress`` answer)
    plus the time of the attempts counted from that answer on. It is not the time slept, and it can exceed
    ``max_retry_time`` by the last attempt's time.
    """
    how_long = (
        "the SDK did not wait (max_retries is 0)"
        if opted_out
        else f"the SDK gave up after using {format_waited(used_ms)} s of its retry budget"
    )
    return IdempotencyError(
        f"The first request with this Idempotency-Key is still running (409 request_in_progress); {how_long}. "
        "It may still complete: check its result with a GET before calling again (a new call uses a new "
        "Idempotency-Key unless you pass the same idempotency_key=).",
        status=error.status,
        type=error.type,
        code="request_in_progress",
        request_id=error.request_id,
        param=error.param,
        headers=error.headers,
        raw=error.raw,
    )


def format_waited(ms: float) -> str:
    """Milliseconds as seconds for the ``request_in_progress`` message (pinned by ``client.json``
    ``in_progress_waited``).

    Rounded half up to whole milliseconds, then ``<seconds>[.<1 to 3 digits>]`` without trailing zeros and without an
    exponent (60000 -> "60", 1234567 -> "1234.567", 1500.4 -> "1.5"). Byte-identical to the JS SDK's
    ``formatWaitedSeconds`` for every finite input.
    """
    whole, frac = divmod(math.floor(ms + 0.5), 1000)
    return str(whole) if frac == 0 else f"{whole}.{frac:03d}".rstrip("0")


def _to_ms(seconds: float) -> float:
    """Seconds as milliseconds, rounded half up to whole microseconds.

    The retry budget is kept in milliseconds, like the JS SDK (``usedMs``), with the same operations in the same order,
    so both SDKs agree at the exact boundaries (pinned by ``client.json`` ``retries`` ``*_budget_boundary_*``). Seconds
    (the budget option and the clock) are converted here: the rounding removes the binary noise of the conversion
    (2.3 s - 1.3 s is 0.9999999999999998 s, but 2300 ms - 1300 ms is 1000 ms). JS ``wholeMicroseconds`` does the same
    for its attempt times.
    """
    return math.floor(seconds * 1_000_000 + 0.5) / 1000


def _describe_failure(exc: BaseException, api_key: str) -> str:
    """Short, secret-free description of a transport failure (class name + message, and its cause)."""

    def one(e: BaseException) -> str:
        return f"{type(e).__name__}: {e}"

    text = one(exc)
    cause = exc.__cause__ or exc.__context__
    if cause is not None:
        text += f" (cause: {one(cause)})"
    return scrub_secrets(text, api_key)


class RequestPlan:
    """Everything needed to send (and re-send) one API call."""

    __slots__ = (
        "accept_redirect",
        "body",
        "has_key",
        "headers",
        "max_retries",
        "method",
        "repeatable",
        "timeout",
        "url",
    )

    def __init__(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes],
        timeout: float,
        max_retries: int,
        accept_redirect: bool,
    ) -> None:
        self.method = method
        self.url = url
        self.headers = headers
        self.body = body
        self.timeout = timeout
        self.max_retries = max_retries
        self.accept_redirect = accept_redirect
        self.has_key = "Idempotency-Key" in headers
        # Transport failures: repeating is safe for idempotent methods and for a request that carries an
        # Idempotency-Key (the key is locked while the first attempt runs; a finished one is replayed). A POST
        # without a key is retried only when the API certainly did not run it (429).
        self.repeatable = method in _IDEMPOTENT_METHODS or self.has_key


class BaseClient:
    """Configuration and retry policy. Holds the API key privately (never in repr or errors)."""

    def __init__(
        self,
        *,
        api_key: Optional[str],
        base_url: Optional[str],
        timeout: Optional[float],
        max_retries: Optional[int],
        max_retry_time: Optional[float],
        auto_idempotency_key: bool,
        default_headers: Optional[Headers],
        dangerously_allow_browser: bool,
    ) -> None:
        if _running_in_browser() and not dangerously_allow_browser:
            raise AtrapaError(
                "The Atrapa SDK is server-side only: running it in a browser would expose your secret API key. "
                "Call the Atrapa API from your backend. (Override with dangerously_allow_browser=True only if "
                "the key cannot leak.)"
            )
        key = api_key if api_key is not None else os.environ.get("ATRAPA_API_KEY")
        if not key:
            raise AtrapaError("Missing API key: pass api_key=... or set the ATRAPA_API_KEY environment variable.")
        # Checked here, never by the HTTP layer: httpx/h11 reject a header value with a non-ASCII character or a
        # newline with an error that can quote the value, i.e. the key. The message never contains the key, and
        # the error is raised outside any except block (no __cause__ / __context__).
        if not isinstance(key, str) or not _API_KEY_SHAPE.fullmatch(key):
            raise ValidationError(
                "Invalid API key: it must be printable ASCII without spaces, tabs or line breaks "
                "(check for a stray newline or quote).",
                code="invalid_api_key",
                param="api_key",
            )
        self._api_key = _SecretKey(key)
        self.base_url = normalize_base_url(DEFAULT_BASE_URL if base_url is None else base_url)
        self.timeout = _non_negative(timeout, DEFAULT_TIMEOUT, "timeout")
        self.max_retries = _retry_count(max_retries, DEFAULT_MAX_RETRIES)
        self.max_retry_time = _non_negative(max_retry_time, DEFAULT_MAX_RETRY_TIME, "max_retry_time")
        self.auto_idempotency_key = bool(auto_idempotency_key)
        self._default_headers: Dict[str, str] = dict(default_headers or {})
        self._random: Callable[[], float] = random.random  # overridable in tests (deterministic jitter)
        self._clock: Callable[[], float] = time.monotonic  # times attempts; overridable in tests

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self.base_url!r}, api_key='[REDACTED]')"

    # ------------------------------------------------------------------------------------------
    # Request building
    # ------------------------------------------------------------------------------------------

    def _build_headers(
        self, method: str, has_body: bool, idempotency_key: Optional[str], extra_headers: Optional[Headers]
    ) -> Dict[str, str]:
        """Headers in a fixed precedence: default_headers, then extra_headers, then the SDK's own headers.

        Names are matched case-insensitively; the SDK's headers always win. An ``Idempotency-Key`` in
        ``extra_headers`` (any case) is treated as the ``idempotency_key`` option, which wins over it.
        """
        merged: Dict[str, Tuple[str, str]] = {}
        header_key: Optional[str] = None
        for source, per_request in ((self._default_headers, False), (extra_headers or {}, True)):
            for name, value in source.items():
                lower = name.lower()
                if lower == "idempotency-key":
                    if per_request:
                        header_key = value
                    continue
                if lower in _SDK_OWNED_HEADERS:
                    continue
                merged[lower] = (name, value)
        headers = {name: value for name, value in merged.values()}
        headers["Accept"] = "application/json"
        headers["User-Agent"] = f"atrapa-python/{__version__}"
        headers["Authorization"] = f"Bearer {self._api_key.reveal()}"
        if has_body:
            headers["Content-Type"] = "application/json"
        if method == "POST":
            # One key for every attempt of this call. The SDK retries a POST only on answers that mean "not
            # executed" and on transport failures (see POST_RETRY_STATUSES), never on a plain 500.
            key = idempotency_key if idempotency_key is not None else header_key
            if key is None and self.auto_idempotency_key:
                key = str(uuid.uuid4())
            if key is not None:
                headers["Idempotency-Key"] = key
        return headers

    def _check_path_params(self, path_params: Optional[Mapping[str, Any]]) -> None:
        for name, value in (path_params or {}).items():
            seg(value, name)

    def _plan(
        self,
        operation_id: str,
        *,
        path_params: Optional[Mapping[str, str]] = None,
        query: Optional[Mapping[str, Any]] = None,
        body: Any = None,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> RequestPlan:
        op = OPERATIONS[operation_id]
        path = op.path[len("/v1") :]
        for name, value in (path_params or {}).items():
            path = path.replace("{" + name + "}", seg(value, name))
        url = self.base_url + path
        params = [(k, query_value(k, v)) for k, v in (query or {}).items() if v is not None]
        if params:
            url += "?" + urlencode(params, quote_via=quote)
        payload: Optional[bytes] = None
        if body is not None:
            payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        headers = self._build_headers(op.method, payload is not None, idempotency_key, extra_headers)
        return RequestPlan(
            op.method,
            url,
            headers,
            payload,
            _non_negative(timeout, self.timeout, "timeout"),
            _retry_count(max_retries, self.max_retries),
            operation_id == "getInvoiceFile",
        )

    # ------------------------------------------------------------------------------------------
    # Retry policy
    # ------------------------------------------------------------------------------------------

    def _backoff_ms(self, attempt: int) -> float:
        # The exponent is capped: 2**1025 * 0.5 raised OverflowError; the result is that of the uncapped rule.
        # Milliseconds, the same operations as the JS SDK's #backoffMs.
        base: float = min(MAX_RETRY_DELAY_MS, INITIAL_RETRY_DELAY_MS * (2 ** min(attempt, _MAX_BACKOFF_EXPONENT)))
        return base * (1 - MAX_JITTER_FRACTION * self._random())

    @staticmethod
    def _should_retry(status: int, error: AtrapaError, plan: RequestPlan, has_retry_after: bool) -> bool:
        replayed = error.headers is not None and is_replayed(error.headers)
        return should_retry_response(plan.method, plan.has_key, status, error.code, has_retry_after, replayed)

    def _retry_delay(
        self, attempt: int, response: httpx.Response, error: AtrapaError, plan: RequestPlan
    ) -> Optional[float]:
        """Milliseconds before the next attempt (not yet clamped to the budget), or None: do not retry."""
        if not self._should_retry(response.status_code, error, plan, "retry-after" in response.headers):
            return None
        return self._wanted_delay_ms(attempt, response)

    def _wanted_delay_ms(self, attempt: int, response: httpx.Response) -> float:
        """``Retry-After`` in milliseconds when the answer has one, else the backoff (same as JS ``nextDelay``)."""
        retry_after = parse_retry_after(response.headers.get("retry-after"))
        return retry_after * 1000 if retry_after is not None else self._backoff_ms(attempt)

    @staticmethod
    def _is_in_progress(response: httpx.Response, error: AtrapaError, plan: RequestPlan) -> bool:
        """A 409 ``request_in_progress`` of a request with an Idempotency-Key."""
        return plan.has_key and response.status_code == 409 and error.code == "request_in_progress"

    def _in_progress_wait(
        self,
        attempt: int,
        response: httpx.Response,
        error: AtrapaError,
        plan: RequestPlan,
        used_ms: float,
        remaining_ms: float,
    ) -> float:
        """Milliseconds to wait before asking again about a request whose key is locked (``_is_in_progress``).

        The first request with this key still runs (up to 30 s; its lock lasts 120 s): the SDK keeps asking with the
        SAME key, honouring ``Retry-After``, whatever ``max_retries`` allows, until the budget is used (``used_ms``:
        the sleeps and, from the first such answer on, the attempts' time). Each wait is at least
        ``MIN_IN_PROGRESS_WAIT_MS``. With less than that left (or at once with ``max_retries=0``, the caller's
        opt-out) it raises ``IdempotencyError``.
        """
        if plan.max_retries > 0 and remaining_ms >= MIN_IN_PROGRESS_WAIT_MS:
            return max(min(self._wanted_delay_ms(attempt, response), remaining_ms), MIN_IN_PROGRESS_WAIT_MS)
        raise in_progress_error(error, used_ms, plan.max_retries == 0)

    def _connection_error(self, exc: BaseException, timeout: float) -> Tuple[APIConnectionError, bool]:
        """``(error, retryable)`` for one of ``TRANSPORT_FAILURES``.

        The new error carries only the failure's class name and (scrubbed) message, never the original or its
        request. The caller raises it outside its ``except`` block, so it has no ``__cause__`` / ``__context__``.
        """
        if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
            return APITimeoutError(f"Request to the Atrapa API timed out after {timeout} s."), True
        error = APIConnectionError(
            f"Request to the Atrapa API failed: {_describe_failure(exc, self._api_key.reveal())}"
        )
        return error, isinstance(exc, _RETRYABLE_FAILURES)

    # ------------------------------------------------------------------------------------------
    # Responses
    # ------------------------------------------------------------------------------------------

    @staticmethod
    def _parse_body(response: httpx.Response) -> Any:
        text = response.text
        if text == "":
            return None
        content_type = response.headers.get("content-type", "")
        if "json" in content_type or text.lstrip()[:1] in ("{", "["):
            try:
                return json.loads(text)
            except ValueError:
                if response.is_success:
                    raise AtrapaError(
                        "The Atrapa API returned invalid JSON.",
                        status=response.status_code,
                        headers=response.headers,
                        request_id=response.headers.get("x-request-id"),
                        raw=text,
                    ) from None
        return text

    def _result(self, plan: RequestPlan, response: httpx.Response) -> Tuple[bool, Any]:
        """``(True, data)`` on success; ``(False, error)`` otherwise."""
        status = response.status_code
        if plan.accept_redirect and (300 <= status < 400 or response.is_success):
            return self._file_link(response)
        if response.is_success:
            return True, self._parse_body(response)
        try:
            body = self._parse_body(response)
        except AtrapaError:  # pragma: no cover - _parse_body only raises on 2xx
            body = None
        return False, error_from_response(status, response.headers, body)

    def _file_link(self, response: httpx.Response) -> Tuple[bool, Any]:
        """``GET /invoices/{id}/file``: the JSON ``{url, expires_at}``, or a 3xx Location (never followed)."""
        status = response.status_code

        def fail(what: str, raw: Any = None) -> Tuple[bool, Any]:
            return False, AtrapaError(
                f"Expected {what} from GET /invoices/{{id}}/file, got HTTP {status}.",
                status=status,
                headers=response.headers,
                request_id=response.headers.get("x-request-id"),
                raw=raw,
            )

        if 300 <= status < 400:
            location = response.headers.get("location")
            return (
                (True, {"url": location, "expires_at": None}) if location else fail("a redirect with a Location header")
            )
        data = self._parse_body(response)
        if not isinstance(data, dict) or not isinstance(data.get("url"), str):
            return fail("a JSON body with `url`", data)
        expires_at = data.get("expires_at")
        return True, {"url": data["url"], "expires_at": expires_at if isinstance(expires_at, str) else None}


def is_replayed(headers: httpx.Headers) -> bool:
    """True for an answer the API replayed from its idempotency store (``Idempotent-Replayed: true``)."""
    value: str = headers.get("idempotent-replayed") or ""
    return value.strip().lower() == "true"


def should_retry_response(
    method: str,
    has_idempotency_key: bool,
    status: int,
    code: Optional[str],
    has_retry_after: bool,
    replayed: bool = False,
) -> bool:
    """Whether an error response is retried (same rule as the JS SDK, pinned by ``client.json`` ``retries``).

    - every method: 429 (rejected before it ran) and 409 ``request_in_progress`` (the first attempt with this key
      still runs: wait, then get its stored answer; with a key this wait is not bounded by max_retries, see
      ``BaseClient._in_progress_wait``);
    - GET, HEAD, PUT, DELETE, OPTIONS: also 408, 425 and every 5xx except 501;
    - any other method (POST) with an Idempotency-Key: also 408, 425, 502, 503, 504, and any 409 or
      5xx except 501 that carries ``Retry-After``. A plain 500 is final for the key and is not retried;
    - a POST without a key: nothing else (it may already have run).

    An answer with ``Idempotent-Replayed: true`` is never retried: it is the stored answer for the key (for example
    a stored 504 of a request that ran past its time limit), and every retry with the same key would get it again.
    """
    if replayed:
        return False
    if status == 429:
        return True
    if status == 409 and code == "request_in_progress":
        return True
    if method in _IDEMPOTENT_METHODS:
        return status in _READ_RETRY_4XX or (status >= 500 and status != 501)
    if not has_idempotency_key:
        return False
    if status in POST_RETRY_STATUSES:
        return True
    return has_retry_after and (status == 409 or (status >= 500 and status != 501))


def query_value(param: str, value: Any) -> str:
    """One query value as text (same rules as the JS SDK, pinned by ``client.json`` ``query_values``).

    A timezone-aware ``datetime`` is sent in UTC with milliseconds and ``Z`` (``2026-12-01T00:00:00.000Z``, what
    JS ``Date.toISOString()`` sends). A naive ``datetime``, a ``date`` or a ``time`` has no offset (the API refuses
    it with 400): ``ValidationError`` (``invalid_query``, also a ``ValueError``) before any request. Strings are
    sent unchanged, booleans as ``true`` / ``false``.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, _dt.datetime):
        if value.utcoffset() is None:
            raise ValidationError(
                f"Invalid {param}: pass a timezone-aware datetime (for example "
                "datetime(2026, 12, 1, tzinfo=timezone.utc)); a naive datetime has no offset.",
                code="invalid_query",
                param=param,
            )
        try:
            utc = value.astimezone(_dt.timezone.utc)
        except OverflowError:
            raise ValidationError(
                f"Invalid {param}: the datetime is out of range in UTC.", code="invalid_query", param=param
            ) from None
        return (
            f"{utc.year:04d}-{utc.month:02d}-{utc.day:02d}T{utc.hour:02d}:{utc.minute:02d}:{utc.second:02d}"
            f".{utc.microsecond // 1000:03d}Z"
        )
    if isinstance(value, (_dt.date, _dt.time)):
        raise ValidationError(
            f"Invalid {param}: a {type(value).__name__} has no time zone; pass a timezone-aware datetime "
            "or an ISO 8601 date-time string with an offset.",
            code="invalid_query",
            param=param,
        )
    return str(value)


class _DeadlineStream(httpx.SyncByteStream):
    """Response body of the sync client with a deadline for the whole attempt.

    httpx's ``timeout`` bounds each network read, not the total, so a body that trickles in one byte at a time
    could keep a call alive for ever. The deadline is checked as each chunk arrives and at the end of the body:
    the attempt fails at most one read wait (itself bounded by ``timeout``) after the deadline. The async
    client enforces the deadline exactly (``anyio.fail_after``).
    """

    def __init__(self, inner: httpx.SyncByteStream, deadline: float, timeout: float, request: httpx.Request) -> None:
        self._inner = inner
        self._deadline = deadline
        self._timeout = timeout
        self._request = request

    def _check(self) -> None:
        if _monotonic() > self._deadline:
            raise httpx.ReadTimeout(f"response not complete after {self._timeout} s", request=self._request)

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._inner:
            self._check()
            yield chunk
        self._check()

    def close(self) -> None:
        self._inner.close()


def send_sync(http: httpx.Client, plan: RequestPlan) -> httpx.Response:
    """Send one attempt and read the whole body within ``plan.timeout``; redirects are never followed.

    ``follow_redirects=False`` is passed on every send, so a user-supplied ``httpx.Client(follow_redirects=True)``
    cannot carry the API key to another host. Raises one of ``TRANSPORT_FAILURES``.
    """
    deadline = _monotonic() + plan.timeout
    request = http.build_request(plan.method, plan.url, headers=plan.headers, content=plan.body, timeout=plan.timeout)
    response = http.send(request, stream=True, follow_redirects=False)
    try:
        response.stream = _DeadlineStream(cast(httpx.SyncByteStream, response.stream), deadline, plan.timeout, request)
        response.read()
    finally:
        response.close()
    return response


def sleep_sync(seconds: float) -> None:
    time.sleep(seconds)
