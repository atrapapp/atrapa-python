"""Retries: which failures, how long to wait, and that POSTs keep one idempotency key."""

import asyncio
from typing import Any, List

import httpx
import pytest

from atrapa import APIConnectionError, APIError, APITimeoutError, ConflictError, IdempotencyError, RateLimitError, _base

from .helpers import Recorder, api_error, json_response

USER: Any = {"id": "usr_1", "object": "user"}


def test_5xx_is_retried_with_exponential_backoff() -> None:
    rec = Recorder(api_error(500, "api_error", "internal_error"), api_error(502, "api_error", "x"), json_response(USER))
    assert rec.sync_client().users.get("usr_1") == USER
    assert len(rec.requests) == 3
    assert rec.sleeps == [0.5, 1.0]


def test_gives_up_after_max_retries() -> None:
    rec = Recorder(api_error(503, "service_unavailable", "service_unavailable"))
    with pytest.raises(Exception, match="Something went wrong"):
        rec.sync_client().users.get("usr_1")
    assert len(rec.requests) == 3  # 1 + 2 retries (default)


def test_jitter_and_cap() -> None:
    client = Recorder().sync_client()
    client._random = lambda: 1.0
    assert client._backoff_ms(0) == 375
    client._random = lambda: 0.0
    assert [client._backoff_ms(n) for n in range(6)] == [500, 1000, 2000, 4000, 8000, 8000]
    assert _base.MAX_RETRY_DELAY_MS == 8000


def test_retry_after_is_honoured() -> None:
    rec = Recorder(
        api_error(429, "rate_limit_error", "rate_limited", headers={"Retry-After": "2"}), json_response(USER)
    )
    assert rec.sync_client().users.get("usr_1") == USER
    assert rec.sleeps == [2.0]


def test_long_retry_after_is_clamped_to_the_retry_budget() -> None:
    rec = Recorder(api_error(429, "rate_limit_error", "rate_limited", headers={"Retry-After": "3600"}))
    with pytest.raises(RateLimitError) as info:
        rec.sync_client().users.get("usr_1")
    assert rec.sleeps == [60.0]  # the default budget; then no time is left for a third attempt
    assert len(rec.requests) == 2
    assert info.value.retry_after == 3600


def test_429_without_retry_after_uses_backoff() -> None:
    rec = Recorder(api_error(429, "rate_limit_error", "rate_limited"), json_response(USER))
    rec.sync_client().users.get("usr_1")
    assert rec.sleeps == [0.5]


def test_post_retries_reuse_the_same_idempotency_key() -> None:
    rec = Recorder(
        api_error(502, "api_error", "upstream_unavailable"), httpx.ConnectError("reset"), json_response(USER)
    )
    rec.sync_client().users.disable("usr_1")
    keys = {r.headers["idempotency-key"] for r in rec.requests}
    assert len(rec.requests) == 3
    assert len(keys) == 1
    rec2 = Recorder(api_error(504, "api_error", "upstream_timeout"), json_response(USER))
    rec2.sync_client().users.disable("usr_1", idempotency_key="caller-key")
    assert [r.headers["idempotency-key"] for r in rec2.requests] == ["caller-key", "caller-key"]


def test_post_is_not_retried_after_a_plain_500() -> None:
    """The API stores a 500 for the key (outcome unknown); a retry would only replay it."""
    rec = Recorder(api_error(500, "api_error", "internal_error"), json_response(USER))
    with pytest.raises(APIError):
        rec.sync_client().users.disable("usr_1", idempotency_key="caller-key")
    assert len(rec.requests) == 1


def test_request_in_progress_is_retried_but_other_conflicts_are_not() -> None:
    rec = Recorder(api_error(409, "idempotency_error", "request_in_progress"), json_response(USER))
    assert rec.sync_client().users.disable("usr_1") == USER
    assert len(rec.requests) == 2
    rec2 = Recorder(api_error(409, "conflict_error", "sync_in_progress"))
    with pytest.raises(ConflictError):
        rec2.sync_client().connections.sync("conn_1")
    assert len(rec2.requests) == 1
    rec3 = Recorder(api_error(422, "idempotency_error", "key_reuse_mismatch"))
    with pytest.raises(IdempotencyError):
        rec3.sync_client().users.disable("usr_1")
    assert len(rec3.requests) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 501])
def test_non_retryable_statuses(status: int) -> None:
    rec = Recorder(api_error(status, "api_error" if status == 501 else "invalid_request_error", "x"))
    with pytest.raises(Exception, match="Something went wrong"):
        rec.sync_client().users.get("usr_1")
    assert len(rec.requests) == 1
    assert rec.sleeps == []


def test_max_retries_zero_and_per_request_override() -> None:
    rec = Recorder(api_error(500, "api_error", "internal_error"))
    with pytest.raises(APIError):
        rec.sync_client(max_retries=0).users.get("usr_1")
    assert len(rec.requests) == 1
    with pytest.raises(APIError):
        rec.sync_client(max_retries=0).users.get("usr_1", max_retries=1)
    assert len(rec.requests) == 3
    with pytest.raises(APIError):
        rec.sync_client(max_retries=-5).users.get("usr_1")
    assert len(rec.requests) == 4


def test_network_errors_and_timeouts_are_retried() -> None:
    rec = Recorder(httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), json_response(USER))
    assert rec.sync_client().users.get("usr_1") == USER
    assert rec.sleeps == [0.5, 1.0]
    rec2 = Recorder(httpx.ReadTimeout("slow"))
    with pytest.raises(APITimeoutError):
        rec2.sync_client(max_retries=1).users.get("usr_1")
    assert len(rec2.requests) == 2


def test_async_retries() -> None:
    async def run() -> List[float]:
        rec = Recorder(
            httpx.ConnectError("refused"),
            api_error(429, "rate_limit_error", "rate_limited", headers={"Retry-After": "1"}),
            api_error(503, "service_unavailable", "service_unavailable"),
            json_response(USER),
        )
        client = rec.async_client(max_retries=3)
        assert await client.users.disable("usr_1") == USER
        assert len({r.headers["idempotency-key"] for r in rec.requests}) == 1
        failing = Recorder(httpx.ConnectError("refused"))
        with pytest.raises(APIConnectionError):
            await failing.async_client(max_retries=1).users.get("usr_1")
        assert len(failing.requests) == 2
        bad = Recorder(api_error(404, "not_found_error", "resource_missing"))
        with pytest.raises(Exception, match="Something"):
            await bad.async_client().users.get("usr_1")
        assert len(bad.requests) == 1
        return rec.sleeps

    assert asyncio.run(run()) == [0.5, 1.0, 2.0]


def test_real_sleep_functions_are_used_by_default() -> None:
    from atrapa import AsyncAtrapa, Atrapa

    assert Atrapa(api_key="k")._sleep is _base.sleep_sync
    assert AsyncAtrapa(api_key="k")._sleep.__module__.startswith("anyio")
    _base.sleep_sync(0)


# ----------------------------------------------------------------------- Total deadline per attempt


class _Trickle(httpx.SyncByteStream, httpx.AsyncByteStream):
    """A JSON body that arrives in small chunks; `on_chunk` runs before each one (advances a clock or sleeps)."""

    def __init__(self, chunks: int, on_chunk: Any = None, async_delay: float = 0.0) -> None:
        self._body = b'{"id":"usr_1","object":"user","pad":"' + b"x" * chunks + b'"}'
        self._on_chunk = on_chunk
        self._async_delay = async_delay

    def __iter__(self) -> Any:
        for i in range(0, len(self._body), 4):
            if self._on_chunk is not None:
                self._on_chunk()
            yield self._body[i : i + 4]

    async def __aiter__(self) -> Any:
        for i in range(0, len(self._body), 4):
            await asyncio.sleep(self._async_delay)
            yield self._body[i : i + 4]


def test_sync_body_that_trickles_past_the_timeout_is_an_api_timeout_error(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(_base, "_monotonic", lambda: clock[0])

    def tick() -> None:
        clock[0] += 1.0  # each chunk arrives one second after the previous one (each read is under the timeout)

    rec = Recorder(lambda request: httpx.Response(200, stream=_Trickle(40, tick)))
    with pytest.raises(APITimeoutError, match=r"timed out after 5\.0 s") as info:
        rec.sync_client(timeout=5, max_retries=0).users.get("usr_1")
    assert len(rec.requests) == 1
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def test_sync_body_timeout_is_retried_like_any_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(_base, "_monotonic", lambda: clock[0])

    def tick() -> None:
        clock[0] += 1.0

    rec = Recorder(lambda request: httpx.Response(200, stream=_Trickle(40, tick)), json_response(USER))
    assert rec.sync_client(timeout=5).users.get("usr_1") == USER
    assert len(rec.requests) == 2
    assert rec.sleeps == [0.5]
    no_key = Recorder(lambda request: httpx.Response(200, stream=_Trickle(40, tick)), json_response(USER))
    with pytest.raises(APITimeoutError):
        no_key.sync_client(timeout=5, auto_idempotency_key=False).users.disable("usr_1")
    assert len(no_key.requests) == 1  # a POST without a key is never re-sent after it may have run


def test_sync_body_within_the_timeout_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(_base, "_monotonic", lambda: clock[0])

    def tick() -> None:
        clock[0] += 0.01

    rec = Recorder(lambda request: httpx.Response(200, stream=_Trickle(10, tick)))
    user: Any = rec.sync_client(timeout=5).users.get("usr_1")
    assert user["id"] == "usr_1"


def test_sync_response_complete_only_after_the_deadline_is_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    # Headers arrive after the deadline and the body is empty: still a timeout (the end of the body is checked).
    clock = [0.0]
    monkeypatch.setattr(_base, "_monotonic", lambda: clock[0])

    class _Empty(httpx.SyncByteStream):
        def __iter__(self) -> Any:
            return iter(())

    def late_empty(request: httpx.Request) -> httpx.Response:
        clock[0] += 10.0
        return httpx.Response(204, stream=_Empty())

    with pytest.raises(APITimeoutError):
        Recorder(late_empty).sync_client(timeout=5, max_retries=0).users.get("usr_1")


def test_async_body_that_trickles_past_the_timeout_is_an_api_timeout_error() -> None:
    # 40-byte body in 4-byte chunks, 30 ms apart: ~0.3 s in total, more than the 0.1 s timeout.
    rec = Recorder(lambda request: httpx.Response(200, stream=_Trickle(0, async_delay=0.03)))

    async def run() -> BaseException:
        try:
            await rec.async_client(timeout=0.1, max_retries=0).users.get("usr_1")
        except APITimeoutError as exc:
            return exc
        raise AssertionError("no timeout")

    err = asyncio.run(run())
    assert "timed out after 0.1 s" in str(err)
    assert err.__cause__ is None
    assert err.__context__ is None
    assert len(rec.requests) == 1


def test_async_body_timeout_is_retried_and_a_fast_body_is_returned() -> None:
    rec = Recorder(lambda request: httpx.Response(200, stream=_Trickle(0, async_delay=0.03)), json_response(USER))

    async def run() -> Any:
        return await rec.async_client(timeout=0.1).users.get("usr_1")

    assert asyncio.run(run()) == USER
    assert len(rec.requests) == 2
    assert rec.sleeps == [0.5]


# ------------------------------------------------------------ 409 request_in_progress: wait with the same key


def _in_progress() -> httpx.Response:
    return api_error(409, "idempotency_error", "request_in_progress", headers={"Retry-After": "2"})


def test_request_in_progress_is_waited_for_beyond_max_retries_and_the_caller_can_reuse_the_key() -> None:
    rec = Recorder(_in_progress())
    client = rec.sync_client(max_retry_time=6)
    with pytest.raises(IdempotencyError) as info:
        client.users.disable("usr_1", idempotency_key="key-1")
    assert info.value.code == "request_in_progress"
    assert info.value.status == 409
    assert "may still complete" in info.value.message
    assert "GET" in str(info.value)
    assert "gave up after using 6 s of its retry budget" in info.value.message
    assert rec.sleeps == [2.0, 2.0, 2.0]
    assert len(rec.requests) == 4  # max_retries is 2: the waits for request_in_progress are not counted
    # Later the caller asks again with the SAME key and gets the first request's stored answer.
    rec.replies = [json_response(USER)]
    assert client.users.disable("usr_1", idempotency_key="key-1") == USER
    assert {r.headers["idempotency-key"] for r in rec.requests} == {"key-1"}


def test_request_in_progress_per_request_max_retries_zero_does_not_wait() -> None:
    rec = Recorder(_in_progress(), json_response(USER))
    with pytest.raises(IdempotencyError) as info:
        rec.sync_client().users.disable("usr_1", max_retries=0)
    assert "did not wait" in info.value.message
    assert len(rec.requests) == 1
    assert rec.sleeps == []


def test_async_request_in_progress_wait() -> None:
    async def run() -> None:
        rec = Recorder(_in_progress(), _in_progress(), _in_progress(), _in_progress(), json_response(USER))
        assert await rec.async_client().users.disable("usr_1") == USER
        assert rec.sleeps == [2.0, 2.0, 2.0, 2.0]
        assert len({r.headers["idempotency-key"] for r in rec.requests}) == 1
        late = Recorder(_in_progress())
        with pytest.raises(IdempotencyError) as info:
            await late.async_client(max_retry_time=3).users.disable("usr_1")
        assert "may still complete" in info.value.message
        assert late.sleeps == [2.0, 1.0]
        opted_out = Recorder(_in_progress())
        with pytest.raises(IdempotencyError):
            await opted_out.async_client(max_retries=0).users.disable("usr_1")
        assert opted_out.sleeps == []

    asyncio.run(run())


def _flood_then_503() -> List[Any]:
    in_progress = api_error(409, "idempotency_error", "request_in_progress", headers={"Retry-After": "0"})
    return [*([in_progress] * 1100), api_error(503, "service_unavailable", "service_unavailable"), json_response(USER)]


def test_more_than_1024_in_progress_answers_then_a_503_without_retry_after() -> None:
    """The backoff exponent is capped: 2**1101 * 0.5 used to raise OverflowError; each wait has a 1 s floor."""
    assert Recorder().sync_client()._backoff_ms(5000) == 8000
    rec = Recorder(*_flood_then_503())
    assert rec.sync_client(max_retry_time=2000).users.disable("usr_1") == USER
    assert len(rec.requests) == 1102
    assert rec.sleeps == [1.0] * 1100 + [8.0]

    async def run() -> List[float]:
        arec = Recorder(*_flood_then_503())
        assert await arec.async_client(max_retry_time=2000).users.disable("usr_1") == USER
        assert len(arec.requests) == 1102
        return arec.sleeps

    assert asyncio.run(run()) == [1.0] * 1100 + [8.0]


def test_read_methods_are_retried_on_408_and_425() -> None:
    """The read-type methods are retried on 408 and 425 too ("not executed, try again")."""
    rec = Recorder(
        api_error(408, "invalid_request_error", "request_timeout"),
        api_error(425, "invalid_request_error", "too_early"),
        json_response(USER),
    )
    assert rec.sync_client().users.get("usr_1") == USER
    assert rec.sleeps == [0.5, 1.0]


def test_is_replayed_reads_the_header() -> None:
    assert _base.is_replayed(httpx.Headers({"Idempotent-Replayed": "true"}))
    assert _base.is_replayed(httpx.Headers({"idempotent-replayed": " TRUE "}))
    assert not _base.is_replayed(httpx.Headers({"idempotent-replayed": "false"}))
    assert not _base.is_replayed(httpx.Headers())


@pytest.mark.parametrize(
    ("status", "code", "retry_after"),
    [(504, "upstream_timeout", False), (503, "x", True), (500, "x", True), (429, "x", True), (502, "x", False)],
)
def test_a_replayed_answer_is_never_retried(status: int, code: str, retry_after: bool) -> None:
    assert not _base.should_retry_response("POST", True, status, code, retry_after, replayed=True)
    assert not _base.should_retry_response("GET", False, status, code, retry_after, replayed=True)


def test_a_replayed_504_is_surfaced_after_one_attempt() -> None:
    rec = Recorder(
        api_error(504, "api_error", "upstream_timeout", headers={"Idempotent-Replayed": "true"}),
        json_response({"id": "conn_1"}, status=202),
    )
    with pytest.raises(APIError) as info:
        rec.sync_client().connections.sync("conn_1", idempotency_key="k-1")
    assert info.value.status == 504
    assert info.value.headers is not None
    assert info.value.headers.get("idempotent-replayed") == "true"
    assert len(rec.requests) == 1
    assert rec.requests[0].headers.get("idempotency-key") == "k-1"
