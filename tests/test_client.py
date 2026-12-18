"""Client configuration, headers, key hygiene, idempotency keys, paths and transport errors."""

import asyncio
import copy
import datetime
import json
import pickle
import re
import sys
import uuid
from typing import Any

import httpx
import pytest

import atrapa
from atrapa import (
    DEFAULT_BASE_URL,
    APIConnectionError,
    APITimeoutError,
    AsyncAtrapa,
    Atrapa,
    AtrapaError,
    ValidationError,
    __version__,
    _base,
)

from .helpers import ROOT, TEST_API_KEY, TEST_BASE_URL, Recorder, empty_list, json_response

USER: Any = {"id": "usr_1", "object": "user"}


def test_version_matches_pyproject() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
    assert match is not None
    assert __version__ == match.group(1) == "0.1.0"


def test_default_headers_and_user_agent() -> None:
    rec = Recorder(json_response(USER))
    rec.sync_client().users.get("usr_1")
    headers = rec.last.headers
    assert headers["user-agent"] == f"atrapa-python/{__version__}"
    assert headers["authorization"] == f"Bearer {TEST_API_KEY}"
    assert headers["accept"] == "application/json"
    assert "content-type" not in headers
    assert str(rec.last.url) == f"{TEST_BASE_URL}/users/usr_1"


def test_default_base_url_and_trailing_slash() -> None:
    assert DEFAULT_BASE_URL == "https://vualapp.com/atrapapp/api/v1"
    assert Atrapa(api_key=TEST_API_KEY).base_url == DEFAULT_BASE_URL
    rec = Recorder(json_response(USER))
    rec.sync_client(base_url=TEST_BASE_URL + "/").users.get("usr_1")
    assert str(rec.last.url) == f"{TEST_BASE_URL}/users/usr_1"


def test_api_key_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATRAPA_API_KEY", "atr_live_from_env")
    rec = Recorder(json_response(USER))
    client = Atrapa(http_client=httpx.Client(transport=httpx.MockTransport(rec._next)))
    client.users.get("usr_1")
    assert rec.last.headers["authorization"] == "Bearer atr_live_from_env"


def test_missing_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ATRAPA_API_KEY", raising=False)
    with pytest.raises(AtrapaError, match="Missing API key"):
        Atrapa()
    with pytest.raises(AtrapaError, match="Missing API key"):
        AsyncAtrapa(api_key="")


def test_refuses_to_run_in_a_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "emscripten")
    with pytest.raises(AtrapaError, match="server-side only"):
        Atrapa(api_key=TEST_API_KEY)
    assert Atrapa(api_key=TEST_API_KEY, dangerously_allow_browser=True).base_url == DEFAULT_BASE_URL


def test_api_key_never_leaks() -> None:
    client = Atrapa(api_key=TEST_API_KEY)
    assert TEST_API_KEY not in repr(client)
    assert "[REDACTED]" in repr(client)
    assert TEST_API_KEY not in str(client)
    assert "api_key" not in vars(client)  # only a holder with a masked repr: _api_key
    rec = Recorder(json_response({"error": {"message": "nope"}}, status=401))
    with pytest.raises(AtrapaError) as info:
        rec.sync_client(max_retries=0).users.get("usr_1")
    assert TEST_API_KEY not in str(info.value)
    assert TEST_API_KEY not in repr(info.value.__dict__)


@pytest.mark.parametrize("cls", [Atrapa, AsyncAtrapa])
def test_api_key_not_visible_in_vars_pickle_or_copy(cls: Any) -> None:
    """The key used to sit in ``vars(client)`` as ``_BaseClient__api_key``."""
    client = cls(api_key=TEST_API_KEY)
    shown = [repr(vars(client)), str(vars(client)), repr(client), str(client), repr(client.__dict__)]
    shown += [repr(value) for value in vars(client).values()] + [str(value) for value in vars(client).values()]
    for text in shown:
        assert TEST_API_KEY not in text
    assert "[REDACTED]" in repr(vars(client))
    with pytest.raises(Exception) as info:  # noqa: PT011 - any refusal; it must not quote the key
        pickle.dumps(client)
    assert TEST_API_KEY not in repr(info.value) + str(info.value)
    with pytest.raises(TypeError, match="cannot be pickled"):
        pickle.dumps(client._api_key)
    twin = copy.copy(client)
    assert TEST_API_KEY not in repr(vars(twin))
    assert twin._build_headers("GET", False, None, None)["Authorization"] == f"Bearer {TEST_API_KEY}"
    assert copy.deepcopy(client._api_key) is client._api_key
    assert client._build_headers("GET", False, None, None)["Authorization"] == f"Bearer {TEST_API_KEY}"


def test_header_precedence_cannot_override_authorization() -> None:
    rec = Recorder(json_response(USER))
    client = rec.sync_client(default_headers={"X-Default": "d", "Authorization": "Bearer hijack"})
    client.users.get("usr_1", extra_headers={"X-Extra": "e", "authorization": "Bearer hijack2"})
    headers = rec.last.headers
    assert headers["x-default"] == "d"
    assert headers["x-extra"] == "e"
    assert headers.get_list("authorization") == [f"Bearer {TEST_API_KEY}"]


def test_auto_idempotency_key_only_on_post() -> None:
    rec = Recorder(json_response(USER))
    client = rec.sync_client()
    client.users.disable("usr_1")
    first = rec.last.headers["idempotency-key"]
    assert uuid.UUID(first).version == 4
    client.users.disable("usr_1")
    assert rec.last.headers["idempotency-key"] != first
    client.users.disable("usr_1", idempotency_key="my-key")
    assert rec.last.headers["idempotency-key"] == "my-key"
    client.users.get("usr_1")
    assert "idempotency-key" not in rec.last.headers
    client.users.delete("usr_1")
    assert "idempotency-key" not in rec.last.headers


def test_path_segments_are_encoded_and_route_changing_ids_are_refused() -> None:
    rec = Recorder(json_response(USER))
    client = rec.sync_client()
    client.users.get("it's:b")
    assert rec.last.url.raw_path == b"/atrapapp/api/v1/users/it's%3Ab"
    for bad in ["", ".", "..", "../admin?x=1", "a/b"]:
        with pytest.raises(ValidationError) as info:
            client.users.get(bad)
        assert info.value.code == "invalid_id"
        assert info.value.param == "user_id"
    with pytest.raises(ValidationError):
        client.users.destinations.list("..")
    assert len(rec.requests) == 1


def test_query_values() -> None:
    rec = Recorder(json_response(empty_list()))
    client = rec.sync_client()
    after = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
    list_invoices: Any = client.invoices.list  # None is accepted at runtime (skipped), not in the types
    list_invoices(limit=5, created_after=after, details_status=None).page()
    # Aware datetimes are sent in UTC with milliseconds and Z (what JS Date.toISOString() sends).
    assert dict(rec.last.url.params) == {"limit": "5", "created_after": "2026-12-01T00:00:00.000Z"}
    client.users.list(external_user_id="a b&c").page()
    assert rec.last.url.query == b"external_user_id=a%20b%26c"
    assert _base.query_value("x", True) == "true"
    assert _base.query_value("x", False) == "false"


def test_invoice_file_asks_for_json_and_returns_url_and_expiry() -> None:
    link = {"url": "https://storage.example/signed?token=t", "expires_at": "2026-12-15T11:00:00Z"}
    rec = Recorder(json_response(link))
    assert rec.sync_client().invoices.file("inv_1") == link
    assert len(rec.requests) == 1
    assert rec.last.headers["accept"] == "application/json"
    partial = Recorder(json_response({"url": link["url"]}))
    assert partial.sync_client().invoices.file("inv_1") == {"url": link["url"], "expires_at": None}
    bad = Recorder(json_response({"nope": True}))
    with pytest.raises(AtrapaError, match="url") as info:
        bad.sync_client().invoices.file("inv_1")
    assert info.value.request_id == "req_test0000001"


def test_invoice_file_falls_back_to_the_location_of_a_302_never_followed() -> None:
    location = "https://storage.example/signed?token=t"
    rec = Recorder(httpx.Response(302, headers={"location": location}))
    assert rec.sync_client().invoices.file("inv_1") == {"url": location, "expires_at": None}
    assert len(rec.requests) == 1
    missing = Recorder(httpx.Response(302, headers={"x-request-id": "req_noloc000001"}))
    with pytest.raises(AtrapaError, match="Location") as info:
        missing.sync_client().invoices.file("inv_1")
    assert info.value.request_id == "req_noloc000001"


def test_delete_sends_purge_only_when_true() -> None:
    rec = Recorder(json_response(USER))
    client = rec.sync_client()
    client.users.delete("usr_1")
    client.users.delete("usr_1", purge=False)
    client.users.delete("usr_1", purge=True)
    client.connections.delete("con_1", purge=True)
    assert [r.url.query for r in rec.requests] == [b"", b"", b"purge=true", b"purge=true"]
    assert all("idempotency-key" not in r.headers for r in rec.requests)

    async def run() -> None:
        arec = Recorder(json_response(USER))
        aclient = arec.async_client()
        await aclient.users.delete("usr_1", purge=True)
        await aclient.connections.delete("con_1")
        assert [r.url.query for r in arec.requests] == [b"purge=true", b""]

    asyncio.run(run())


def test_real_default_http_client_does_not_follow_redirects() -> None:
    client = Atrapa(api_key=TEST_API_KEY)
    assert client._http.follow_redirects is False
    client.close()
    aclient = AsyncAtrapa(api_key=TEST_API_KEY)
    assert aclient._http.follow_redirects is False
    asyncio.run(aclient.close())


def test_context_managers_close_owned_clients_only() -> None:
    with Atrapa(api_key=TEST_API_KEY) as client:
        http = client._http
    assert http.is_closed
    external = httpx.Client()
    with Atrapa(api_key=TEST_API_KEY, http_client=external):
        pass
    assert not external.is_closed
    external.close()

    async def run() -> None:
        async with AsyncAtrapa(api_key=TEST_API_KEY) as aclient:
            ahttp = aclient._http
        assert ahttp.is_closed

    asyncio.run(run())


def test_empty_and_non_json_success_bodies() -> None:
    rec = Recorder(httpx.Response(200), httpx.Response(200, text="plain", headers={"content-type": "text/plain"}))
    client = rec.sync_client()
    get: Any = client.users.get
    assert get("usr_1") is None
    assert get("usr_1") == "plain"


def test_invalid_json_on_success_raises() -> None:
    rec = Recorder(
        httpx.Response(200, text="{oops", headers={"content-type": "application/json", "x-request-id": "r1"})
    )
    with pytest.raises(AtrapaError, match="invalid JSON") as info:
        rec.sync_client().users.get("usr_1")
    assert info.value.request_id == "r1"
    assert info.value.status == 200


def test_network_error_becomes_api_connection_error() -> None:
    rec = Recorder(httpx.ConnectError("boom"))
    with pytest.raises(APIConnectionError, match="ConnectError: boom") as info:
        rec.sync_client(max_retries=0).users.get("usr_1")
    assert not isinstance(info.value, APITimeoutError)
    # The httpx exception (it holds the request and its headers) is not kept, not even as context.
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


def test_timeout_becomes_api_timeout_error_and_is_passed_to_httpx() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        raise httpx.ReadTimeout("slow", request=request)

    rec = Recorder(handler)
    with pytest.raises(APITimeoutError, match=r"2\.5 s"):
        rec.sync_client(max_retries=0, timeout=2.5).users.get("usr_1")
    with pytest.raises(APITimeoutError, match=r"0\.5 s"):
        rec.sync_client(max_retries=0, timeout=2.5).users.get("usr_1", timeout=0.5)
    assert seen[0]["read"] == 2.5
    assert seen[1]["read"] == 0.5


def test_async_client_basics() -> None:
    async def run() -> None:
        rec = Recorder(json_response(USER), httpx.ConnectError("down"))
        client = rec.async_client(max_retries=0)
        assert await client.users.get("usr_1") == USER
        assert rec.last.headers["user-agent"] == f"atrapa-python/{__version__}"
        with pytest.raises(APIConnectionError):
            await client.users.get("usr_1")
        await client._http.aclose()

    asyncio.run(run())


def test_post_body_is_compact_json() -> None:
    rec = Recorder(json_response({"id": "cs_1"}, status=201))
    rec.sync_client().connect_sessions.create(external_user_id="ext-1", return_url="https://app.example/r", name="Acme")
    assert rec.last.content == b'{"external_user_id":"ext-1","return_url":"https://app.example/r","name":"Acme"}'
    assert json.loads(rec.last.content)["name"] == "Acme"
    assert rec.last.headers["content-type"] == "application/json"


def test_public_exports() -> None:
    for name in atrapa.__all__:
        assert hasattr(atrapa, name), name


# ------------------------------------------------------------------- Never follow a redirect


def test_redirects_are_not_followed_even_by_a_client_that_follows_them() -> None:
    location = "https://evil.example/steal"
    for status in (301, 302, 303, 307, 308):
        rec = Recorder(httpx.Response(status, headers={"location": location}), json_response(USER))
        with pytest.raises(AtrapaError) as info:
            rec.sync_client(follow_redirects=True, max_retries=0).users.get("usr_1")
        assert info.value.status == status
        assert [str(r.url.host) for r in rec.requests] == ["vualapp.test"]
    # invoices.file returns the Location instead of following it.
    rec = Recorder(httpx.Response(302, headers={"location": location}), json_response(USER))
    assert rec.sync_client(follow_redirects=True).invoices.file("inv_1") == {"url": location, "expires_at": None}
    assert len(rec.requests) == 1

    async def run() -> None:
        arec = Recorder(
            httpx.Response(307, headers={"location": location}), httpx.Response(302, headers={"location": location})
        )
        aclient = arec.async_client(follow_redirects=True, max_retries=0)
        with pytest.raises(AtrapaError) as ainfo:
            await aclient.connections.delete("con_1")
        assert ainfo.value.status == 307
        assert await aclient.invoices.file("inv_1") == {"url": location, "expires_at": None}
        assert [str(r.url.host) for r in arec.requests] == ["vualapp.test", "vualapp.test"]

    asyncio.run(run())


# ------------------------------------------------------------------- Date-time query values


def test_naive_datetimes_dates_and_times_are_refused_with_a_clear_message() -> None:
    rec = Recorder(json_response(empty_list()))
    list_invoices: Any = rec.sync_client().invoices.list
    with pytest.raises(ValueError, match="timezone-aware datetime") as naive:
        list_invoices(created_after=datetime.datetime(2026, 12, 1)).page()
    assert isinstance(naive.value, ValidationError)
    assert (naive.value.code, naive.value.param) == ("invalid_query", "created_after")
    with pytest.raises(ValidationError, match="a date has no time zone"):
        list_invoices(created_before=datetime.date(2026, 12, 1)).page()
    with pytest.raises(ValidationError, match="a time has no time zone"):
        list_invoices(created_before=datetime.time(10, 0)).page()
    # An aware datetime that does not exist in UTC (year 0) is refused too.
    early = datetime.datetime(1, 1, 1, tzinfo=datetime.timezone(datetime.timedelta(hours=1)))
    with pytest.raises(ValidationError, match="out of range"):
        list_invoices(created_after=early).page()
    assert rec.requests == []


def test_aware_datetimes_in_any_zone_become_utc_milliseconds() -> None:
    cet = datetime.timezone(datetime.timedelta(hours=1))
    assert _base.query_value("x", datetime.datetime(2026, 12, 1, 1, 0, 0, 987654, cet)) == "2026-12-01T00:00:00.987Z"
    assert _base.query_value("x", "2026-12-01T00:00:00+01:00") == "2026-12-01T00:00:00+01:00"
