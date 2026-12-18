"""Shared client behaviour (test-vectors/client.json): the JS SDK runs the same vectors."""

import asyncio
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest

from atrapa import AsyncAtrapa, Atrapa, AtrapaError, ValidationError, __version__, _base, webhooks
from atrapa._base import format_waited, in_progress_error
from atrapa._errors import error_from_response, parse_retry_after

from .helpers import (
    CLIENT_VECTORS,
    REQUEST_VECTORS,
    TEST_API_KEY,
    Recorder,
    api_error,
    body_times_out,
    json_response,
)

POST_VECTOR: Dict[str, Any] = next(
    v for v in REQUEST_VECTORS["operations"] if v["operation_id"] == "createConnectSession"
)
CONN = "con_00000000000000000000000000002222"
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def _run(client: Atrapa, call: str, **options: Any) -> Any:
    if call == "get":
        return client.platforms.list(**options)
    if call == "post":
        return client.connect_sessions.create(**POST_VECTOR["call"]["body"], **options)
    if call == "delete":
        return client.connections.delete(CONN, **options)
    raise AssertionError(call)


def _ok_reply(call: str) -> httpx.Response:
    if call == "post":
        return json_response(POST_VECTOR["response"]["body"], status=201)
    return json_response({"object": "list", "data": [], "has_more": False, "next_cursor": None})


# ---------------------------------------------------------------------------------------------- API keys

API_KEYS: List[Dict[str, Any]] = CLIENT_VECTORS["api_keys"]


def _exposed(exc: BaseException) -> str:
    """Every text an error exposes: str, repr, args, vars, and the same for its cause / context chain."""
    parts: List[str] = []
    seen: Optional[BaseException] = exc
    depth = 0
    while seen is not None and depth < 5:
        parts += [str(seen), repr(seen), repr(seen.args), repr(vars(seen))]
        seen = seen.__cause__ or seen.__context__
        depth += 1
    return "\n".join(parts)


@pytest.mark.parametrize("case", API_KEYS, ids=[c.get("why", c["key"]) for c in API_KEYS])
@pytest.mark.parametrize("cls", [Atrapa, AsyncAtrapa])
def test_api_keys(case: Dict[str, Any], cls: Any) -> None:
    if case["valid"]:
        rec = Recorder(json_response({"object": "list", "data": [], "has_more": False, "next_cursor": None}))
        client = rec.sync_client(api_key=case["key"])
        client.platforms.list()
        assert rec.requests[0].headers["authorization"] == "Bearer " + case["key"]
        client.close()
        cls(api_key=case["key"])
        return
    with pytest.raises(ValidationError) as info:
        cls(api_key=case["key"])
    err = info.value
    assert err.code == "invalid_api_key"
    assert err.param == "api_key"
    assert err.__cause__ is None
    assert err.__context__ is None
    text = _exposed(err)
    assert case["key"] not in text
    assert "SECRET" not in text
    assert "PART123" not in text


def test_api_key_from_environment_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATRAPA_API_KEY", "atr_live_SECRETPART123\t")
    with pytest.raises(ValidationError):
        Atrapa()


def test_api_key_must_be_a_string() -> None:
    with pytest.raises(ValidationError) as info:
        Atrapa(api_key=b"atr_live_SECRETPART123")  # type: ignore[arg-type]
    assert "SECRET" not in _exposed(info.value)


# ---------------------------------------------------------------------------------------------- path ids

PATH_IDS: List[Dict[str, Any]] = CLIENT_VECTORS["path_ids"]
VALID_IDS = [c for c in PATH_IDS if c["valid"]]
INVALID_IDS = [c for c in PATH_IDS if not c["valid"]]


@pytest.mark.parametrize("case", VALID_IDS, ids=[repr(c["id"][:40]) for c in VALID_IDS])
def test_valid_path_ids_are_encoded_like_js(case: Dict[str, Any]) -> None:
    rec = Recorder(json_response({}))
    rec.sync_client().users.get(case["id"])
    assert len(rec.requests) == 1
    assert rec.last.url.raw_path.decode("ascii") == "/atrapapp/api/v1/users/" + case["encoded"]


@pytest.mark.parametrize("case", INVALID_IDS, ids=[c["why"] for c in INVALID_IDS])
def test_invalid_path_ids_are_refused_before_any_request(case: Dict[str, Any]) -> None:
    rec = Recorder(json_response({}))
    client = rec.sync_client()
    attempts: List[Callable[[], Any]] = [
        lambda: client.users.get(case["id"]),
        lambda: client.connections.delete(case["id"], purge=True),
        lambda: client.invoices.file(case["id"]),
        lambda: client.events.resend(case["id"]),
        lambda: client.users.destinations.delete("usr_00000000000000000000000000001111", case["id"]),
        lambda: client.users.destinations.list(case["id"]),
    ]
    for attempt in attempts:
        with pytest.raises(ValidationError) as info:
            attempt()
        assert info.value.code == "invalid_id"

    async def run_async() -> None:
        aclient = rec.async_client()
        with pytest.raises(ValidationError):
            await aclient.users.get(case["id"])
        with pytest.raises(ValidationError):
            aclient.users.destinations.list(case["id"])

    asyncio.run(run_async())
    assert rec.requests == []


def test_non_string_ids_are_refused() -> None:
    rec = Recorder(json_response({}))
    with pytest.raises(ValidationError):
        rec.sync_client().users.get(42)  # type: ignore[arg-type]
    assert rec.requests == []


# ---------------------------------------------------------------------------------------------- base URLs

BASE_URLS: List[Dict[str, Any]] = CLIENT_VECTORS["base_urls"]


@pytest.mark.parametrize("case", BASE_URLS, ids=[repr(c["input"]) for c in BASE_URLS])
def test_base_urls(case: Dict[str, Any]) -> None:
    if case["valid"]:
        assert Atrapa(api_key=TEST_API_KEY, base_url=case["input"]).base_url == case["normalized"]
        assert AsyncAtrapa(api_key=TEST_API_KEY, base_url=case["input"]).base_url == case["normalized"]
    else:
        with pytest.raises(ValidationError) as info:
            Atrapa(api_key=TEST_API_KEY, base_url=case["input"])
        assert info.value.code == "invalid_base_url"
        assert info.value.param == "base_url"


def test_non_string_base_url_is_refused() -> None:
    with pytest.raises(ValidationError):
        Atrapa(api_key=TEST_API_KEY, base_url=42)  # type: ignore[arg-type]


# ------------------------------------------------------------------------------------- header precedence

HEADER_CASES: List[Dict[str, Any]] = CLIENT_VECTORS["headers"]
SDK_VALUES = {
    "authorization": f"Bearer {TEST_API_KEY}",
    "user-agent": f"atrapa-python/{__version__}",
    "accept": "application/json",
}


@pytest.mark.parametrize("case", HEADER_CASES, ids=[c["name"] for c in HEADER_CASES])
def test_header_precedence(case: Dict[str, Any]) -> None:
    rec = Recorder(_ok_reply(case["call"]))
    options: Dict[str, Any] = {}
    if "default_headers" in case:
        options["default_headers"] = case["default_headers"]
    if "auto_idempotency_key" in case:
        options["auto_idempotency_key"] = case["auto_idempotency_key"]
    client = rec.sync_client(**options)
    call_options: Dict[str, Any] = {}
    if "request_headers" in case:
        call_options["extra_headers"] = case["request_headers"]
    if "idempotency_key" in case and case["call"] == "post":
        call_options["idempotency_key"] = case["idempotency_key"]
    _run(client, case["call"], **call_options)
    sent = rec.last.headers
    for name, value in case["expect"].items():
        assert len(sent.get_list(name)) == 1, f"{name} sent more than once"
        if value == "<sdk>":
            assert sent[name] == SDK_VALUES[name]
        elif value == "<auto>":
            assert UUID.match(sent[name])
            assert sent[name] not in (case.get("default_headers") or {}).values()
        else:
            assert sent[name] == value
    for name in case["absent"]:
        assert name not in sent


# ---------------------------------------------------------------------------- Retry-After and retry scenarios

RETRY_AFTER: List[Dict[str, Any]] = CLIENT_VECTORS["retry_after"]


@pytest.mark.parametrize("case", RETRY_AFTER, ids=[repr(c["value"]) for c in RETRY_AFTER])
def test_retry_after(case: Dict[str, Any]) -> None:
    assert parse_retry_after(case["value"], now=case["now"]) == case["expected"]


RETRIES: List[Dict[str, Any]] = CLIENT_VECTORS["retries"]


def _timed(reply: Any, seconds: float, clock: List[float]) -> Any:
    """``reply``, advancing the fake clock by ``seconds`` when the request is sent (``attempt_ms``)."""

    def handler(request: httpx.Request) -> httpx.Response:
        clock[0] += seconds
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        result: httpx.Response = reply(request)
        return result

    return handler


def _replies(case: Dict[str, Any], clock: List[float]) -> List[Any]:
    """The responses of a retry case; each advances ``clock`` by its ``attempt_ms`` (the sleeps never do)."""
    out: List[Any] = []
    for r in case["responses"]:
        if r.get("network_error"):
            out.append(httpx.ConnectError("connection refused"))
        elif r.get("timeout") == "headers":
            out.append(httpx.ReadTimeout("no response within the timeout"))
        elif r.get("timeout") == "body":
            out.append(body_times_out)  # a fresh streaming response for every attempt
        elif r["status"] < 300:
            out.append(_ok_reply(case["call"]))
        elif r["status"] < 400:
            out.append(httpx.Response(r["status"], headers={"location": r["location"]}))
        else:
            headers: Dict[str, str] = {}
            if "retry_after" in r:
                headers["Retry-After"] = r["retry_after"]
            if r.get("replayed"):
                headers["Idempotent-Replayed"] = "true"
            out.append(api_error(r["status"], r["type"], r["code"], headers=headers or None))
        if "attempt_ms" in r:
            out[-1] = _timed(out[-1], r["attempt_ms"] / 1000, clock)
    return out


def _client_options(case: Dict[str, Any]) -> Dict[str, Any]:
    options: Dict[str, Any] = {}
    if "max_retries" in case:
        options["max_retries"] = case["max_retries"]
    if "max_retry_time_ms" in case:
        options["max_retry_time"] = case["max_retry_time_ms"] / 1000
    if "auto_idempotency_key" in case:
        options["auto_idempotency_key"] = case["auto_idempotency_key"]
    # timeout_ms is for the JS runner (it waits for real timers); here the transport raises the timeout.
    options["follow_redirects"] = bool(case.get("client_follows_redirects"))
    return options


def _check_retry(case: Dict[str, Any], rec: Recorder, error: Optional[BaseException]) -> None:
    expect = case["expect"]
    assert len(rec.requests) == expect["attempts"]
    assert rec.sleeps == [ms / 1000 for ms in expect["sleeps_ms"]]
    if expect["outcome"] == "ok":
        assert error is None
    else:
        assert error is not None
        assert type(error).__name__ == expect["outcome"]["error"]
        assert isinstance(error, AtrapaError)
        if "status" in expect["outcome"]:
            assert error.status == expect["outcome"]["status"]
        if "code" in expect["outcome"]:
            assert error.code == expect["outcome"]["code"]
        if expect["outcome"].get("replayed"):
            assert error.headers is not None
            assert error.headers.get("idempotent-replayed") == "true"
        for part in expect["outcome"].get("message_includes", []):
            assert part in error.message
    keys = [r.headers.get("idempotency-key") for r in rec.requests]
    wanted = expect.get("idempotency_key")
    if wanted == "absent":
        assert all(k is None for k in keys)
    elif wanted == "same":
        assert keys[0] is not None
        assert UUID.match(keys[0])
        assert len(set(keys)) == 1
    elif wanted is not None:
        assert all(k == wanted for k in keys)


@pytest.mark.parametrize("case", RETRIES, ids=[c["name"] for c in RETRIES])
def test_retry_scenarios_sync(case: Dict[str, Any]) -> None:
    clock = [0.0]
    rec = Recorder(*_replies(case, clock))
    client = rec.sync_client(**_client_options(case))
    client._clock = lambda: clock[0]
    options = {"idempotency_key": case["idempotency_key"]} if "idempotency_key" in case else {}
    error: Optional[BaseException] = None
    try:
        _run(client, case["call"], **options)
    except AtrapaError as exc:
        error = exc
    _check_retry(case, rec, error)


@pytest.mark.parametrize("case", RETRIES, ids=[c["name"] for c in RETRIES])
def test_retry_scenarios_async(case: Dict[str, Any]) -> None:
    clock = [0.0]
    rec = Recorder(*_replies(case, clock))
    client = rec.async_client(**_client_options(case))
    client._clock = lambda: clock[0]
    options = {"idempotency_key": case["idempotency_key"]} if "idempotency_key" in case else {}

    async def run() -> Optional[BaseException]:
        try:
            call = case["call"]
            if call == "get":
                await client.platforms.list(**options)
            elif call == "post":
                await client.connect_sessions.create(**POST_VECTOR["call"]["body"], **options)
            else:
                await client.connections.delete(CONN, **options)
        except AtrapaError as exc:
            return exc
        return None

    _check_retry(case, rec, asyncio.run(run()))


# ------------------------------------------------------------------------- request_in_progress waited text

IN_PROGRESS_WAITED: List[Dict[str, Any]] = CLIENT_VECTORS["in_progress_waited"]


@pytest.mark.parametrize("case", IN_PROGRESS_WAITED, ids=[str(c["waited_ms"]) for c in IN_PROGRESS_WAITED])
def test_in_progress_waited_text(case: Dict[str, Any]) -> None:
    assert format_waited(case["waited_ms"]) == case["text"]
    err = in_progress_error(AtrapaError("m", status=409, code="request_in_progress"), case["waited_ms"], False)
    assert f"; the SDK gave up after using {case['text']} s of its retry budget. " in err.message


# --------------------------------------------------------------------------------------- auto-pagination

PAGINATION: List[Dict[str, Any]] = CLIENT_VECTORS["pagination"]


def _pages(case: Dict[str, Any]) -> List[httpx.Response]:
    out = []
    n = 0
    for page in case["pages"]:
        data = []
        for _ in range(page["items"]):
            n += 1
            data.append({"id": f"usr_{n:032d}"})
        out.append(
            json_response(
                {"object": "list", "data": data, "has_more": page["has_more"], "next_cursor": page["next_cursor"]}
            )
        )
    return out


@pytest.mark.parametrize("case", PAGINATION, ids=[c["name"] for c in PAGINATION])
def test_auto_pagination_sync(case: Dict[str, Any]) -> None:
    rec = Recorder(*_pages(case))
    client = rec.sync_client()
    params: Dict[str, Any] = {"cursor": case["start_cursor"]} if "start_cursor" in case else {}
    items: List[Any] = []
    error: Optional[AtrapaError] = None
    try:
        for user in client.users.list(**params):
            items.append(user)
    except AtrapaError as exc:
        error = exc
    assert len(items) == case["expect"]["items"]
    assert len(rec.requests) == case["expect"]["requests"]
    assert (error.code if error else None) == case["expect"]["error"]


@pytest.mark.parametrize("case", PAGINATION, ids=[c["name"] for c in PAGINATION])
def test_auto_pagination_async(case: Dict[str, Any]) -> None:
    rec = Recorder(*_pages(case))
    client = rec.async_client()
    params: Dict[str, Any] = {"cursor": case["start_cursor"]} if "start_cursor" in case else {}

    async def run() -> Any:
        items: List[Any] = []
        try:
            async for user in client.users.list(**params):
                items.append(user)
        except AtrapaError as exc:
            return items, exc.code
        return items, None

    items, code = asyncio.run(run())
    assert len(items) == case["expect"]["items"]
    assert len(rec.requests) == case["expect"]["requests"]
    assert code == case["expect"]["error"]


# ---------------------------------------------------------------------------------------------- options


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), "60", True])
def test_max_retry_time_must_be_finite_and_non_negative(bad: Any) -> None:
    with pytest.raises(ValidationError) as info:
        Atrapa(api_key=TEST_API_KEY, max_retry_time=bad)
    assert info.value.code == "invalid_option"
    assert info.value.param == "max_retry_time"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "2", True])
def test_max_retries_must_be_finite(bad: Any) -> None:
    with pytest.raises(ValidationError) as info:
        Atrapa(api_key=TEST_API_KEY, max_retries=bad)
    assert info.value.code == "invalid_option"


def test_negative_or_fractional_max_retries() -> None:
    assert Atrapa(api_key=TEST_API_KEY, max_retries=-3).max_retries == 0
    assert Atrapa(api_key=TEST_API_KEY, max_retries=2.7).max_retries == 2  # type: ignore[arg-type]


# ----------------------------------------------------------------------------------------- error classes

ERROR_MAPPING: List[Dict[str, Any]] = CLIENT_VECTORS["error_mapping"]


def _error_reply(case: Dict[str, Any]) -> httpx.Response:
    if case["body"] is None:
        return httpx.Response(case["status"])
    if case["body"] == "text":
        return httpx.Response(case["status"], text="<html>error</html>", headers={"content-type": "text/html"})
    return json_response({"error": {"message": "m", **case["body"]}}, status=case["status"])


@pytest.mark.parametrize("case", ERROR_MAPPING, ids=[f"{c['status']}-{json.dumps(c['body'])}" for c in ERROR_MAPPING])
def test_error_classes(case: Dict[str, Any]) -> None:
    reply = _error_reply(case)
    direct = error_from_response(case["status"], reply.headers, Atrapa._parse_body(reply))
    assert type(direct).__name__ == case["expect"]
    assert direct.status == case["status"]
    rec = Recorder(reply)
    with pytest.raises(AtrapaError) as info:
        rec.sync_client(max_retries=0).platforms.list()
    assert type(info.value).__name__ == case["expect"]


# ------------------------------------------------------------------------------------------ query values

QUERY_VALUES: List[Dict[str, Any]] = CLIENT_VECTORS["query_values"]


def _py_value(case: Dict[str, Any]) -> Any:
    """The Python value for a vector, or the marker _JS_ONLY when Python has no such value (invalid Date)."""
    kind, v = case["kind"], case["value"]
    if kind in ("aware_datetime", "naive_datetime"):
        tz = None if v["offset_minutes"] is None else timezone(timedelta(minutes=v["offset_minutes"]))
        return datetime(v["year"], v["month"], v["day"], v["hour"], v["minute"], v["second"], v["microsecond"], tz)
    if kind == "date":
        return date(v["year"], v["month"], v["day"])
    if kind in ("string", "number", "boolean"):
        return v
    return _JS_ONLY


_JS_ONLY = object()


def test_every_query_kind_except_the_js_only_one_runs_here() -> None:
    assert sorted({c["kind"] for c in QUERY_VALUES if _py_value(c) is _JS_ONLY}) == ["invalid_date"]


@pytest.mark.parametrize("case", QUERY_VALUES, ids=[c["name"] for c in QUERY_VALUES])
def test_query_values(case: Dict[str, Any]) -> None:
    value = _py_value(case)
    if value is _JS_ONLY:
        pytest.skip("JS only (an invalid Date)")
    rec = Recorder(json_response({"object": "list", "data": [], "has_more": False, "next_cursor": None}))
    list_invoices: Any = rec.sync_client().invoices.list  # the vectors pass dates, times and naive datetimes too
    if "error" in case:
        with pytest.raises(ValidationError) as info:
            list_invoices(created_after=value).page()
        assert info.value.code == case["error"]
        assert info.value.param == "created_after"
        assert isinstance(info.value, ValueError)
        assert rec.requests == []
    else:
        list_invoices(created_after=value).page()
        assert rec.last.url.query.decode("ascii") == case["expected"]

    async def run_async() -> None:
        arec = Recorder(json_response({"object": "list", "data": [], "has_more": False, "next_cursor": None}))
        alist: Any = arec.async_client().invoices.list
        if "error" in case:
            with pytest.raises(ValidationError):
                await alist(created_after=value)
            assert arec.requests == []
        else:
            await alist(created_after=value)
            assert arec.last.url.query.decode("ascii") == case["expected"]

    asyncio.run(run_async())


# --------------------------------------------------------------------------------------- first-page memo

FIRST_PAGE_MEMO: List[Dict[str, Any]] = CLIENT_VECTORS["first_page_memo"]


def _memo_replies(case: Dict[str, Any]) -> List[httpx.Response]:
    page = {"object": "list", "data": [], "has_more": False, "next_cursor": None}
    return [
        json_response(page) if r["status"] < 300 else api_error(r["status"], r["type"], r["code"])
        for r in case["responses"]
    ]


@pytest.mark.parametrize("case", FIRST_PAGE_MEMO, ids=[c["name"] for c in FIRST_PAGE_MEMO])
def test_first_page_memo_sync(case: Dict[str, Any]) -> None:
    rec = Recorder(*_memo_replies(case))
    pager = rec.sync_client(max_retries=0).users.list()
    for take in case["expect"]["takes"]:
        try:
            pager.page()
            got: Any = "ok"
        except AtrapaError as exc:
            got = {"error": type(exc).__name__}
        assert got == take
    assert len(rec.requests) == case["expect"]["requests"]


@pytest.mark.parametrize("case", FIRST_PAGE_MEMO, ids=[c["name"] for c in FIRST_PAGE_MEMO])
def test_first_page_memo_async(case: Dict[str, Any]) -> None:
    rec = Recorder(*_memo_replies(case))
    pager = rec.async_client(max_retries=0).users.list()

    async def run() -> List[Any]:
        out: List[Any] = []
        for _ in case["expect"]["takes"]:
            try:
                await pager
                out.append("ok")
            except AtrapaError as exc:
                out.append({"error": type(exc).__name__})
        return out

    assert asyncio.run(run()) == case["expect"]["takes"]
    assert len(rec.requests) == case["expect"]["requests"]


# ---------------------------------------------------------------------------------------------- parity sweep


def test_shared_defaults_match_this_sdk() -> None:
    d = CLIENT_VECTORS["defaults"]
    assert d["base_url"] == _base.DEFAULT_BASE_URL
    assert d["timeout_ms"] == _base.DEFAULT_TIMEOUT * 1000
    assert d["max_retries"] == _base.DEFAULT_MAX_RETRIES
    assert d["max_retry_time_ms"] == _base.DEFAULT_MAX_RETRY_TIME * 1000
    assert d["initial_retry_delay_ms"] == _base.INITIAL_RETRY_DELAY_MS
    assert d["max_retry_delay_ms"] == _base.MAX_RETRY_DELAY_MS
    assert d["max_jitter_fraction"] == _base.MAX_JITTER_FRACTION
    assert d["idempotent_methods"] == sorted(_base._IDEMPOTENT_METHODS)
    assert d["post_retry_statuses"] == sorted(_base.POST_RETRY_STATUSES)
    assert d["read_retry_4xx"] == sorted(_base._READ_RETRY_4XX)
    assert d["in_progress_wait_budget"] == "max_retry_time_ms"
    assert d["min_in_progress_wait_ms"] == _base.MIN_IN_PROGRESS_WAIT_MS
    assert d["max_id_length"] == _base.MAX_ID_LENGTH
    assert d["signature_tolerance_seconds"] == webhooks.DEFAULT_TOLERANCE
    client = Atrapa(api_key=TEST_API_KEY)
    assert client.auto_idempotency_key is d["auto_idempotency_key"]
    assert client.timeout == d["timeout_ms"] / 1000
    headers = client._build_headers("GET", False, None, None)
    assert headers["User-Agent"] == d["user_agent"]["python"].replace("<version>", __version__)
    client.close()
