"""HTTP errors map to typed exceptions carrying the uniform error body."""

import asyncio
import email.utils
import traceback
from typing import Any, Dict, List, Optional, Type

import httpx
import pytest

from atrapa import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    Atrapa,
    AtrapaError,
    AuthenticationError,
    ConflictError,
    IdempotencyError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServiceUnavailableError,
    ValidationError,
)
from atrapa._errors import error_from_response, parse_retry_after, scrub_secrets

from .helpers import TEST_API_KEY, Recorder, api_error, assert_valid, json_response

CASES = [
    (400, "invalid_request_error", "parameter_invalid", InvalidRequestError),
    (401, "authentication_error", "api_key_invalid", AuthenticationError),
    (403, "permission_error", "forbidden", PermissionDeniedError),
    (404, "not_found_error", "resource_missing", NotFoundError),
    (409, "conflict_error", "sync_in_progress", ConflictError),
    (409, "idempotency_error", "request_in_progress", IdempotencyError),
    (422, "idempotency_error", "key_reuse_mismatch", IdempotencyError),
    (429, "rate_limit_error", "rate_limited", RateLimitError),
    (500, "api_error", "internal_error", APIError),
    (501, "api_error", "not_implemented", APIError),
    (503, "service_unavailable", "service_unavailable", ServiceUnavailableError),
]


@pytest.mark.parametrize(("status", "type_", "code", "cls"), CASES)
def test_maps_error_body(status: int, type_: str, code: str, cls: Type[AtrapaError]) -> None:
    response = api_error(status, type_, code, message="Readable message.", param="limit")
    rec = Recorder(response)
    with pytest.raises(cls) as info:
        rec.sync_client(max_retries=0).users.get("usr_1")
    err = info.value
    assert type(err) is cls
    assert (err.status, err.type, err.code, err.message) == (status, type_, code, "Readable message.")
    assert err.request_id == "req_err000000001"
    assert err.param == "limit"
    assert err.headers is not None
    assert err.raw["error"]["code"] == code
    assert "Readable message." in str(err)
    assert "code=" + code in str(err)
    assert "req_err000000001" in str(err)
    assert_valid("#/components/schemas/Error", err.raw)


@pytest.mark.parametrize(
    ("status", "cls"),
    [
        (400, InvalidRequestError),
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (409, ConflictError),
        (422, IdempotencyError),
        (429, RateLimitError),
        (503, ServiceUnavailableError),
        (502, APIError),
        (418, AtrapaError),
    ],
)
def test_falls_back_to_status_without_uniform_body(status: int, cls: Type[AtrapaError]) -> None:
    headers = httpx.Headers({"x-request-id": "req_hdr000000001"})
    err = error_from_response(status, headers, "<html>bad gateway</html>")
    assert type(err) is cls
    assert err.message == f"HTTP {status} from the Atrapa API"
    assert err.request_id == "req_hdr000000001"
    assert err.code is None
    assert str(err) == f"HTTP {status} from the Atrapa API [request_id=req_hdr000000001]"


def test_unknown_error_type_uses_status() -> None:
    body: Dict[str, Any] = {"error": {"type": "brand_new_error", "code": "x", "message": "m"}}
    err = error_from_response(409, httpx.Headers(), body)
    assert type(err) is ConflictError
    assert err.type == "brand_new_error"


def test_type_wins_over_status() -> None:
    err = error_from_response(400, httpx.Headers(), {"error": {"type": "not_found_error", "message": "m"}})
    assert type(err) is NotFoundError


def test_non_string_fields_are_ignored() -> None:
    err = error_from_response(400, httpx.Headers(), {"error": {"type": 3, "code": [], "message": None}})
    assert type(err) is InvalidRequestError
    assert err.code is None
    assert err.message == "HTTP 400 from the Atrapa API"


def test_rate_limit_error_carries_retry_after() -> None:
    rec = Recorder(api_error(429, "rate_limit_error", "rate_limited", headers={"Retry-After": "7"}))
    with pytest.raises(RateLimitError) as info:
        rec.sync_client(max_retries=0).users.get("usr_1")
    assert info.value.retry_after == 7


def test_empty_and_invalid_json_error_bodies() -> None:
    rec = Recorder(
        httpx.Response(500),
        httpx.Response(500, text="{not json", headers={"content-type": "application/json"}),
    )
    client = rec.sync_client(max_retries=0)
    with pytest.raises(APIError, match="HTTP 500"):
        client.users.get("usr_1")
    with pytest.raises(APIError, match="HTTP 500") as info:
        client.users.get("usr_1")
    assert info.value.raw == "{not json"


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, None), ("", None), ("  ", None), ("3", 3.0), ("1.5", 1.5), ("-1", None), ("abc", None), ("1e3", None)],
)
def test_parse_retry_after_seconds(value: Optional[str], expected: Optional[float]) -> None:
    assert parse_retry_after(value) == expected


def test_parse_retry_after_http_date() -> None:
    now = 1_765_792_800.0
    assert parse_retry_after(email.utils.formatdate(now + 30, usegmt=True), now=now) == 30
    assert parse_retry_after(email.utils.formatdate(now - 30, usegmt=True), now=now) == 0
    assert parse_retry_after("Mon, 99 Foo 2026 00:00:00 GMT", now=now) is None
    assert parse_retry_after(email.utils.formatdate(usegmt=True)) is not None


def test_success_after_error_is_not_affected() -> None:
    rec = Recorder(json_response({"id": "usr_1"}))
    user: Any = rec.sync_client().users.get("usr_1")
    assert user == {"id": "usr_1"}


# --------------------------------------------------------------------------------------- No key leaks


def _serialisations(err: BaseException) -> List[str]:
    """Every way an application might log an error."""
    return [
        str(err),
        repr(err),
        repr(vars(err)),
        "".join(traceback.format_exception(type(err), err, err.__traceback__)),
        repr(err.__cause__),
        repr(err.__context__),
        repr(getattr(err, "headers", None)),
        repr(getattr(err, "raw", None)),
    ]


class _LeakyTransportError(httpx.ConnectError):
    """A transport error whose message and cause mention the key (as some proxies/libraries do)."""


def test_connection_error_is_scrubbed_and_drops_the_original() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        try:
            raise OSError(f"socket closed, key {TEST_API_KEY}")
        except OSError as inner:
            raise _LeakyTransportError(
                f"connect failed: {request.headers['authorization']}", request=request
            ) from inner

    rec = Recorder(handler)
    with pytest.raises(APIConnectionError) as info:
        rec.sync_client(max_retries=0).users.get("usr_1")
    err = info.value
    assert "_LeakyTransportError: connect failed" in str(err)
    assert "OSError: socket closed" in str(err)
    assert "[REDACTED]" in str(err)
    assert err.__cause__ is None
    assert err.__context__ is None
    for text in _serialisations(err):
        assert TEST_API_KEY not in text


def test_connection_error_async_is_scrubbed_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {request.headers['authorization']}", request=request)

    rec = Recorder(handler)

    async def run() -> BaseException:
        try:
            await rec.async_client(max_retries=0).users.get("usr_1")
        except APIConnectionError as exc:
            return exc
        raise AssertionError("no error")

    err = asyncio.run(run())
    assert err.__cause__ is None
    assert err.__context__ is None
    for text in _serialisations(err):
        assert TEST_API_KEY not in text


def test_key_with_another_prefix_is_removed_by_value() -> None:
    custom = "sk_custom_value_without_atr_prefix_1234"
    rec = Recorder(httpx.ConnectError(f"boom {custom}"))
    client = Atrapa(
        api_key=custom,
        base_url="https://vualapp.test/atrapapp/api/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(rec._next)),
    )
    with pytest.raises(APIConnectionError) as info:
        client.users.get("usr_1")
    for text in _serialisations(info.value):
        assert custom not in text


def test_http_and_local_errors_carry_no_key() -> None:
    rec = Recorder(api_error(401, "authentication_error", "invalid_api_key"))
    client = rec.sync_client(max_retries=0)
    with pytest.raises(AuthenticationError) as info:
        client.users.get("usr_1")
    for text in _serialisations(info.value):
        assert TEST_API_KEY not in text
    assert set(vars(info.value)) == {"message", "status", "type", "code", "request_id", "param", "headers", "raw"}
    with pytest.raises(ValidationError) as invalid:
        client.users.get("..")
    for text in _serialisations(invalid.value):
        assert TEST_API_KEY not in text

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"slow {request.headers['authorization']}", request=request)

    with pytest.raises(APITimeoutError) as timeout:
        Recorder(slow).sync_client(max_retries=0).users.get("usr_1")
    assert timeout.value.__cause__ is None
    assert timeout.value.__context__ is None
    for text in _serialisations(timeout.value):
        assert TEST_API_KEY not in text


def test_scrub_secrets() -> None:
    assert (
        scrub_secrets("x atr_live_abc123 y atr_test_Z9 z Bearer tok.en")
        == "x [REDACTED] y [REDACTED] z Bearer [REDACTED]"
    )
    assert scrub_secrets("k=secret!", "secret!") == "k=[REDACTED]"


# ------------------------------------------------------ Every httpx failure is scrubbed and dropped


def _leaky_failures(request: httpx.Request) -> Dict[str, BaseException]:
    """httpx exceptions that are NOT TransportError, each holding the request (Authorization included)."""
    auth = request.headers["authorization"]
    return {
        "decoding": httpx.DecodingError(f"bad gzip near {auth}", request=request),
        "too_many_redirects": httpx.TooManyRedirects(f"redirects with {auth}", request=request),
        "invalid_url": httpx.InvalidURL(f"invalid url ?key={TEST_API_KEY}"),
        "stream_consumed": httpx.StreamConsumed(),
        "status_error": httpx.HTTPStatusError(
            f"status for {auth}", request=request, response=httpx.Response(500, request=request)
        ),
    }


# name -> (attempts with the default 2 retries on a GET, SDK class)
_EXPECTED = {
    "decoding": (3, APIConnectionError),  # a body broken in transit: like a failed body read, retried
    "too_many_redirects": (1, APIConnectionError),
    "invalid_url": (1, APIConnectionError),
    "stream_consumed": (1, APIConnectionError),
    "status_error": (1, APIConnectionError),
}


def _assert_clean(err: BaseException) -> None:
    assert isinstance(err, APIConnectionError)
    assert not isinstance(err, httpx.HTTPError)
    assert err.__cause__ is None
    assert err.__context__ is None
    assert "request" not in vars(err)
    for text in _serialisations(err):
        assert TEST_API_KEY not in text
        assert "Bearer atr_" not in text


@pytest.mark.parametrize("name", sorted(_EXPECTED))
def test_non_transport_httpx_errors_are_wrapped_and_scrubbed(name: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise _leaky_failures(request)[name]

    attempts, cls = _EXPECTED[name]
    rec = Recorder(handler)
    with pytest.raises(cls) as info:
        rec.sync_client().users.get("usr_1")
    _assert_clean(info.value)
    assert len(rec.requests) == attempts

    arec = Recorder(handler)

    async def run() -> BaseException:
        try:
            await arec.async_client().users.get("usr_1")
        except AtrapaError as exc:
            return exc
        raise AssertionError("no error")

    _assert_clean(asyncio.run(run()))
    assert len(arec.requests) == attempts


def test_a_real_undecodable_body_is_a_scrubbed_api_connection_error() -> None:
    def garbage(request: httpx.Request) -> httpx.Response:
        # gzip announced, not gzip sent: httpx raises DecodingError (it holds the request) while reading.
        return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip"))

    rec = Recorder(garbage)
    with pytest.raises(APIConnectionError, match="DecodingError") as info:
        rec.sync_client(max_retries=0).users.get("usr_1")
    _assert_clean(info.value)

    async def run() -> BaseException:
        try:
            await Recorder(garbage).async_client(max_retries=0).users.get("usr_1")
        except APIConnectionError as exc:
            return exc
        raise AssertionError("no error")

    _assert_clean(asyncio.run(run()))


def test_a_post_without_key_is_not_resent_after_a_decoding_error() -> None:
    def garbage(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip"))

    rec = Recorder(garbage)
    with pytest.raises(APIConnectionError):
        rec.sync_client(auto_idempotency_key=False).users.disable("usr_1")
    assert len(rec.requests) == 1


def test_validation_error_is_also_a_value_error() -> None:
    assert issubclass(ValidationError, ValueError)
    assert issubclass(ValidationError, AtrapaError)
