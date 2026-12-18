"""Cursor pagination: iterate a list to walk every item across pages, or take one page."""

from typing import Any, AsyncIterator, Awaitable, Callable, Generator, Generic, Iterator, Optional, Set, TypeVar, cast

from ._errors import AtrapaError

T = TypeVar("T")
P = TypeVar("P")  # the list TypedDict, e.g. InvoiceList


def _next_cursor(page: Any) -> Optional[str]:
    if page.get("has_more") and page.get("next_cursor"):
        return cast(str, page["next_cursor"])
    return None


class _LoopGuard:
    """Stops auto-pagination when the API repeats a cursor, or answers ``has_more`` with an empty page twice
    in a row, instead of looping forever. Raises ``AtrapaError`` with code ``pagination_loop``."""

    def __init__(self, start: Optional[str]) -> None:
        self._seen: Set[str] = {start} if start else set()
        self._empty_in_a_row = 0

    def check(self, page: Any, cursor: str) -> None:
        self._empty_in_a_row = self._empty_in_a_row + 1 if not page.get("data") else 0
        if self._empty_in_a_row >= 2:
            raise AtrapaError(
                "Pagination stopped: the API returned has_more=true with an empty page twice in a row.",
                code="pagination_loop",
            )
        if cursor in self._seen:
            raise AtrapaError(
                "Pagination stopped: the API returned a cursor it had already returned.", code="pagination_loop"
            )
        self._seen.add(cursor)


class SyncPager(Generic[T, P]):
    """Returned by every sync ``list()``. Nothing is requested until you use it.

    ``for item in client.invoices.list(...)`` walks every item (newest first); ``.page()`` returns the
    first page (the raw list dict); ``.pages()`` yields every page.
    """

    def __init__(self, fetch_page: Callable[[Optional[str]], P], cursor: Optional[str] = None) -> None:
        self._fetch_page = fetch_page
        self._cursor = cursor
        self._first: Optional[P] = None

    def page(self) -> P:
        if self._first is None:
            self._first = self._fetch_page(self._cursor)
        return self._first

    def pages(self) -> Iterator[P]:
        guard = _LoopGuard(self._cursor)
        page = self.page()
        yield page
        cursor = _next_cursor(page)
        while cursor is not None:
            guard.check(page, cursor)
            page = self._fetch_page(cursor)
            yield page
            cursor = _next_cursor(page)

    def __iter__(self) -> Iterator[T]:
        for page in self.pages():
            yield from cast(Any, page)["data"]


class AsyncPager(Generic[T, P]):
    """Returned by every async ``list()``. ``await`` it for one page, ``async for`` for every item."""

    def __init__(self, fetch_page: Callable[[Optional[str]], Awaitable[P]], cursor: Optional[str] = None) -> None:
        self._fetch_page = fetch_page
        self._cursor = cursor
        self._first: Optional[P] = None

    async def page(self) -> P:
        if self._first is None:
            self._first = await self._fetch_page(self._cursor)
        return self._first

    def __await__(self) -> Generator[Any, None, P]:
        return self.page().__await__()

    async def pages(self) -> AsyncIterator[P]:
        guard = _LoopGuard(self._cursor)
        page = await self.page()
        yield page
        cursor = _next_cursor(page)
        while cursor is not None:
            guard.check(page, cursor)
            page = await self._fetch_page(cursor)
            yield page
            cursor = _next_cursor(page)

    async def __aiter__(self) -> AsyncIterator[T]:
        async for page in self.pages():
            for item in cast(Any, page)["data"]:
                yield item
