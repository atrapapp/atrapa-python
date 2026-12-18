"""Cursor pagination: one page on demand, every item when iterated."""

import asyncio
from typing import Any, Dict, List
from urllib.parse import parse_qsl

import httpx
import pytest

from atrapa import AsyncPager, SyncPager

from .helpers import Recorder, empty_list, json_response


def _pages() -> List[httpx.Response]:
    return [
        json_response(empty_list(True, "cur_2", [{"id": "inv_1"}, {"id": "inv_2"}])),
        json_response(empty_list(True, "cur_3", [{"id": "inv_3"}])),
        json_response(empty_list(False, None, [{"id": "inv_4"}])),
    ]


def _query(rec: Recorder) -> List[Dict[str, str]]:
    return [dict(parse_qsl(r.url.query.decode())) for r in rec.requests]


def test_nothing_is_requested_until_used() -> None:
    rec = Recorder(*_pages())
    pager = rec.sync_client().invoices.list(limit=2)
    assert isinstance(pager, SyncPager)
    assert rec.requests == []


def test_iteration_walks_every_page_with_the_same_filters() -> None:
    rec = Recorder(*_pages())
    ids = [inv["id"] for inv in rec.sync_client().invoices.list(limit=2, user_id="self")]
    assert ids == ["inv_1", "inv_2", "inv_3", "inv_4"]
    assert _query(rec) == [
        {"limit": "2", "user_id": "self"},
        {"limit": "2", "user_id": "self", "cursor": "cur_2"},
        {"limit": "2", "user_id": "self", "cursor": "cur_3"},
    ]


def test_page_returns_the_first_page_once() -> None:
    rec = Recorder(*_pages())
    pager = rec.sync_client().invoices.list()
    first = pager.page()
    assert first["has_more"] is True
    assert pager.page() is first
    assert [p["next_cursor"] for p in pager.pages()] == ["cur_2", "cur_3", None]
    assert len(rec.requests) == 3  # the cached first page was reused


def test_explicit_cursor_starts_there() -> None:
    rec = Recorder(json_response(empty_list(False, None, [{"id": "x"}])))
    users: List[Any] = list(rec.sync_client().users.list(cursor="cur_9"))
    assert users == [{"id": "x"}]
    assert _query(rec) == [{"cursor": "cur_9"}]


@pytest.mark.parametrize("page", [empty_list(True, None), empty_list(False, "cur_x")])
def test_stops_without_cursor_or_has_more(page: Any) -> None:
    rec = Recorder(json_response(page))
    assert list(rec.sync_client().connections.list()) == []
    assert len(rec.requests) == 1


def test_nested_resource_pagination() -> None:
    rec = Recorder(
        json_response(empty_list(True, "c2", [{"id": "d1"}])), json_response(empty_list(False, None, [{"id": "d2"}]))
    )
    assert [d["id"] for d in rec.sync_client().users.destinations.list("usr_1", limit=1)] == ["d1", "d2"]
    assert all(r.url.path.endswith("/users/usr_1/destinations") for r in rec.requests)


def test_async_pagination() -> None:
    async def run() -> None:
        rec = Recorder(*_pages())
        client = rec.async_client()
        pager = client.events.list(limit=2)
        assert isinstance(pager, AsyncPager)
        assert rec.requests == []
        ids = [e["id"] async for e in pager]
        assert ids == ["inv_1", "inv_2", "inv_3", "inv_4"]
        rec2 = Recorder(*_pages())
        pager2 = rec2.async_client().event_subscriptions.list()
        first = await pager2
        assert first is await pager2.page()
        assert [p["next_cursor"] async for p in pager2.pages()] == ["cur_2", "cur_3", None]
        assert len(rec2.requests) == 3

    asyncio.run(run())
