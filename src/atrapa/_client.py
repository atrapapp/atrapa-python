"""Sync (``Atrapa``) and async (``AsyncAtrapa``) clients with one method per public API operation."""

import itertools
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, cast

import anyio
import httpx
from typing_extensions import Unpack

from ._base import TRANSPORT_FAILURES, BaseClient, Headers, RequestPlan, _to_ms, send_sync, sleep_sync
from ._errors import AtrapaError
from ._models import (
    Connection,
    ConnectionList,
    ConnectSession,
    ConnectSessionCreate,
    Destination,
    DestinationCreate,
    DestinationList,
    Event,
    EventList,
    EventSubscription,
    EventSubscriptionCreate,
    EventSubscriptionList,
    EventWithDeliveries,
    GetUsageParams,
    Invoice,
    InvoiceList,
    ListConnectionsParams,
    ListEventsParams,
    ListEventSubscriptionsParams,
    ListInvoicesParams,
    ListUserDestinationsParams,
    ListUsersParams,
    PlatformList,
    Usage,
    User,
    UserList,
)
from ._pagination import AsyncPager, SyncPager
from .types import EventSubscriptionCreateResult, InvoiceFile

# ================================================================================================
# Sync
# ================================================================================================


class Atrapa(BaseClient):
    """Atrapa API client (server-side only).

    >>> atrapa = Atrapa(api_key=os.environ["ATRAPA_API_KEY"])
    >>> session = atrapa.connect_sessions.create(external_user_id="u_42", return_url="https://app.example.com/done")
    >>> for invoice in atrapa.invoices.list(user_id="self"):
    ...     print(invoice["id"])
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        max_retry_time: Optional[float] = None,
        auto_idempotency_key: bool = True,
        default_headers: Optional[Headers] = None,
        http_client: Optional[httpx.Client] = None,
        dangerously_allow_browser: bool = False,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            max_retry_time=max_retry_time,
            auto_idempotency_key=auto_idempotency_key,
            default_headers=default_headers,
            dangerously_allow_browser=dangerously_allow_browser,
        )
        self._owns_http = http_client is None
        self._http = http_client if http_client is not None else httpx.Client(follow_redirects=False)
        self._sleep: Callable[[float], None] = sleep_sync
        self.connect_sessions = ConnectSessions(self)
        self.platforms = Platforms(self)
        self.users = Users(self)
        self.connections = Connections(self)
        self.invoices = Invoices(self)
        self.event_subscriptions = EventSubscriptions(self)
        self.events = Events(self)
        self.usage = UsageResource(self)

    def close(self) -> None:
        """Close the HTTP connection pool (only when the SDK created it)."""
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "Atrapa":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _call(self, operation_id: str, **kwargs: Any) -> Any:
        return self._send(self._plan(operation_id, **kwargs))

    def _send(self, plan: RequestPlan) -> Any:
        # The call's retry budget (max_retry_time) is used by every sleep between attempts and, once the API has
        # answered 409 request_in_progress, also by the time every later attempt takes: the wait for a
        # request in progress is bounded in wall-clock time, not only by the sum of its sleeps. Same rule as JS, in
        # milliseconds with the same operations (both SDKs agree at the exact budget boundaries).
        budget_ms = _to_ms(self.max_retry_time)
        used_ms = 0.0
        in_progress_seen = False
        retries = 0  # counted against max_retries; the waits for a 409 request_in_progress are not
        for attempt in itertools.count():
            started = self._clock()
            failure: Optional[AtrapaError] = None
            retryable = False
            try:
                # Headers and the whole body within plan.timeout; never follows a redirect.
                response = send_sync(self._http, plan)
            except TRANSPORT_FAILURES as exc:
                # Built here, raised below outside the except block: the new error has no __cause__ and no
                # __context__, so the httpx exception (which holds the request and its headers) is not kept.
                failure, retryable = self._connection_error(exc, plan.timeout)
            if in_progress_seen:
                used_ms += _to_ms(max(0.0, self._clock() - started))
            remaining_ms = budget_ms - used_ms
            can_retry = retries < plan.max_retries and remaining_ms > 0
            if failure is not None:
                if not (retryable and can_retry and plan.repeatable):
                    raise failure
                delay_ms = min(self._backoff_ms(attempt), remaining_ms)
                retries += 1
            else:
                ok, value = self._result(plan, response)
                if ok:
                    return value
                if self._is_in_progress(response, value, plan):
                    in_progress_seen = True
                    delay_ms = self._in_progress_wait(attempt, response, value, plan, used_ms, remaining_ms)
                else:
                    next_delay = self._retry_delay(attempt, response, value, plan) if can_retry else None
                    if next_delay is None:
                        raise value
                    delay_ms = min(next_delay, remaining_ms)
                    retries += 1
            used_ms += delay_ms
            self._sleep(delay_ms / 1000)
        raise AssertionError("unreachable")  # pragma: no cover


class _SyncResource:
    def __init__(self, client: Atrapa) -> None:
        self._client = client

    def _pager(
        self,
        operation_id: str,
        path_params: Optional[Mapping[str, str]],
        params: Mapping[str, Any],
        opts: Dict[str, Any],
    ) -> Any:
        self._client._check_path_params(path_params)  # invalid ids fail at list(), before any request
        query = dict(params)
        cursor = query.pop("cursor", None)

        def fetch(next_cursor: Optional[str]) -> Any:
            return self._client._call(
                operation_id, path_params=path_params, query={**query, "cursor": next_cursor}, **opts
            )

        return SyncPager(fetch, cursor)


def _opts(timeout: Optional[float], max_retries: Optional[int], extra_headers: Optional[Headers]) -> Dict[str, Any]:
    return {"timeout": timeout, "max_retries": max_retries, "extra_headers": extra_headers}


class ConnectSessions(_SyncResource):
    def create(
        self,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ConnectSessionCreate],
    ) -> ConnectSession:
        """``POST /v1/connect/sessions``: upsert the end-user by ``external_user_id`` and get a connect URL."""
        return cast(
            ConnectSession,
            self._client._call(
                "createConnectSession",
                body=dict(params),
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class Platforms(_SyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> PlatformList:
        """``GET /v1/platforms`` (one page; the API takes no cursor)."""
        return cast(PlatformList, self._client._call("listPlatforms", **_opts(timeout, max_retries, extra_headers)))


class UserDestinations(_SyncResource):
    def list(
        self,
        user_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListUserDestinationsParams],
    ) -> SyncPager[Destination, DestinationList]:
        """``GET /v1/users/{user_id}/destinations``"""
        return cast(
            SyncPager[Destination, DestinationList],
            self._pager(
                "listUserDestinations", {"user_id": user_id}, params, _opts(timeout, max_retries, extra_headers)
            ),
        )

    def create(
        self,
        user_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[DestinationCreate],
    ) -> Destination:
        """``POST /v1/users/{user_id}/destinations``: add a webhook destination."""
        return cast(
            Destination,
            self._client._call(
                "createUserDestination",
                path_params={"user_id": user_id},
                body=dict(params),
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def delete(
        self,
        user_id: str,
        destination_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Destination:
        """``DELETE /v1/users/{user_id}/destinations/{destination_id}``.

        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            Destination,
            self._client._call(
                "deleteUserDestination",
                path_params={"user_id": user_id, "destination_id": destination_id},
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class Users(_SyncResource):
    def __init__(self, client: Atrapa) -> None:
        super().__init__(client)
        self.destinations = UserDestinations(client)

    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListUsersParams],
    ) -> SyncPager[User, UserList]:
        """``GET /v1/users``"""
        return cast(
            SyncPager[User, UserList],
            self._pager("listUsers", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    def get(
        self,
        user_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``GET /v1/users/{user_id}``"""
        return cast(
            User,
            self._client._call(
                "getUser", path_params={"user_id": user_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )

    def disable(
        self,
        user_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``POST /v1/users/{user_id}/disable``"""
        return cast(
            User,
            self._client._call(
                "disableUser",
                path_params={"user_id": user_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def enable(
        self,
        user_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``POST /v1/users/{user_id}/enable``"""
        return cast(
            User,
            self._client._call(
                "enableUser",
                path_params={"user_id": user_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def delete(
        self,
        user_id: str,
        *,
        purge: Optional[bool] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``DELETE /v1/users/{user_id}``: returns the user with status ``deleted``.

        The stored invoice files are not erased, but the end-user's invoices no longer appear in
        the lists or the API (404), so download what you need first.

        ``purge=True`` hard-deletes everything of the end-user; the API refuses it with 409
        ``purge_unavailable`` unless hard delete is enabled for the deployment.
        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            User,
            self._client._call(
                "deleteUser",
                path_params={"user_id": user_id},
                query={"purge": True} if purge is True else None,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class Connections(_SyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListConnectionsParams],
    ) -> SyncPager[Connection, ConnectionList]:
        """``GET /v1/connections``"""
        return cast(
            SyncPager[Connection, ConnectionList],
            self._pager("listConnections", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    def get(
        self,
        connection_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``GET /v1/connections/{connection_id}``"""
        return cast(
            Connection,
            self._client._call(
                "getConnection",
                path_params={"connection_id": connection_id},
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def sync(
        self,
        connection_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``POST /v1/connections/{connection_id}/sync`` (202: the sync runs in the background)."""
        return cast(
            Connection,
            self._client._call(
                "syncConnection",
                path_params={"connection_id": connection_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def disable(
        self,
        connection_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``POST /v1/connections/{connection_id}/disable``"""
        return cast(
            Connection,
            self._client._call(
                "disableConnection",
                path_params={"connection_id": connection_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def enable(
        self,
        connection_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``POST /v1/connections/{connection_id}/enable``"""
        return cast(
            Connection,
            self._client._call(
                "enableConnection",
                path_params={"connection_id": connection_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def delete(
        self,
        connection_id: str,
        *,
        purge: Optional[bool] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``DELETE /v1/connections/{connection_id}``: returns status ``deleted``; invoices are kept.

        ``purge=True`` hard-deletes the connection and its invoices; the API refuses it with 409
        ``purge_unavailable`` unless hard delete is enabled for the deployment.
        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            Connection,
            self._client._call(
                "deleteConnection",
                path_params={"connection_id": connection_id},
                query={"purge": True} if purge is True else None,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class Invoices(_SyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListInvoicesParams],
    ) -> SyncPager[Invoice, InvoiceList]:
        """``GET /v1/invoices``"""
        return cast(
            SyncPager[Invoice, InvoiceList],
            self._pager("listInvoices", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    def get(
        self,
        invoice_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Invoice:
        """``GET /v1/invoices/{invoice_id}`` with ``details`` and ``details_status``."""
        return cast(
            Invoice,
            self._client._call(
                "getInvoice", path_params={"invoice_id": invoice_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )

    def file(
        self,
        invoice_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> InvoiceFile:
        """``GET /v1/invoices/{invoice_id}/file``: a signed URL of the file (valid 1 hour) and its expiry.

        Asks for JSON (``Accept: application/json``) and never follows a redirect, so the API key never
        reaches the storage host. Should the API still answer 3xx, its ``Location`` is returned with
        ``expires_at=None``. Download the file with a separate plain HTTP GET without the API key.
        """
        return cast(
            InvoiceFile,
            self._client._call(
                "getInvoiceFile", path_params={"invoice_id": invoice_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )


class EventSubscriptions(_SyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListEventSubscriptionsParams],
    ) -> SyncPager[EventSubscription, EventSubscriptionList]:
        """``GET /v1/event-subscriptions``"""
        return cast(
            SyncPager[EventSubscription, EventSubscriptionList],
            self._pager("listEventSubscriptions", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    def create(
        self,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[EventSubscriptionCreate],
    ) -> EventSubscriptionCreateResult:
        """``POST /v1/event-subscriptions``: the response carries the signing ``secret`` once.

        A replay of the same ``Idempotency-Key`` (including the SDK's own retry after a lost response) returns
        the subscription WITHOUT ``secret``: check ``"secret" in result``; if it is missing, delete the
        subscription and create a new one.
        """
        return cast(
            EventSubscriptionCreateResult,
            self._client._call(
                "createEventSubscription",
                body=dict(params),
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def delete(
        self,
        subscription_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> EventSubscription:
        """``DELETE /v1/event-subscriptions/{subscription_id}``.

        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            EventSubscription,
            self._client._call(
                "deleteEventSubscription",
                path_params={"subscription_id": subscription_id},
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    def test(
        self,
        subscription_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Event:
        """``POST /v1/event-subscriptions/{subscription_id}/test``: queues an ``event.test``."""
        return cast(
            Event,
            self._client._call(
                "testEventSubscription",
                path_params={"subscription_id": subscription_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class Events(_SyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListEventsParams],
    ) -> SyncPager[Event, EventList]:
        """``GET /v1/events``"""
        return cast(
            SyncPager[Event, EventList],
            self._pager("listEvents", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    def get(
        self,
        event_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> EventWithDeliveries:
        """``GET /v1/events/{event_id}`` with its deliveries."""
        return cast(
            EventWithDeliveries,
            self._client._call(
                "getEvent", path_params={"event_id": event_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )

    def resend(
        self,
        event_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> EventWithDeliveries:
        """``POST /v1/events/{event_id}/resend``"""
        return cast(
            EventWithDeliveries,
            self._client._call(
                "resendEvent",
                path_params={"event_id": event_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class UsageResource(_SyncResource):
    def get(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[GetUsageParams],
    ) -> Usage:
        """``GET /v1/usage``: ``month`` is ``YYYY-MM`` (UTC), default the current month."""
        return cast(
            Usage, self._client._call("getUsage", query=dict(params), **_opts(timeout, max_retries, extra_headers))
        )


# ================================================================================================
# Async
# ================================================================================================


class AsyncAtrapa(BaseClient):
    """Async Atrapa API client (asyncio or trio, via httpx/anyio). Same methods as ``Atrapa``."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        *,
        base_url: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        max_retry_time: Optional[float] = None,
        auto_idempotency_key: bool = True,
        default_headers: Optional[Headers] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        dangerously_allow_browser: bool = False,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            max_retry_time=max_retry_time,
            auto_idempotency_key=auto_idempotency_key,
            default_headers=default_headers,
            dangerously_allow_browser=dangerously_allow_browser,
        )
        self._owns_http = http_client is None
        self._http = http_client if http_client is not None else httpx.AsyncClient(follow_redirects=False)
        self._sleep: Callable[[float], Awaitable[None]] = anyio.sleep
        self.connect_sessions = AsyncConnectSessions(self)
        self.platforms = AsyncPlatforms(self)
        self.users = AsyncUsers(self)
        self.connections = AsyncConnections(self)
        self.invoices = AsyncInvoices(self)
        self.event_subscriptions = AsyncEventSubscriptions(self)
        self.events = AsyncEvents(self)
        self.usage = AsyncUsageResource(self)

    async def close(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "AsyncAtrapa":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _call(self, operation_id: str, **kwargs: Any) -> Any:
        return await self._send(self._plan(operation_id, **kwargs))

    async def _send(self, plan: RequestPlan) -> Any:
        # The call's retry budget (max_retry_time) is used by every sleep between attempts and, once the API has
        # answered 409 request_in_progress, also by the time every later attempt takes: the wait for a
        # request in progress is bounded in wall-clock time, not only by the sum of its sleeps. Same rule as JS, in
        # milliseconds with the same operations (both SDKs agree at the exact budget boundaries).
        budget_ms = _to_ms(self.max_retry_time)
        used_ms = 0.0
        in_progress_seen = False
        retries = 0  # counted against max_retries; the waits for a 409 request_in_progress are not
        for attempt in itertools.count():
            started = self._clock()
            failure: Optional[AtrapaError] = None
            retryable = False
            try:
                # A total deadline for the attempt (headers and the whole body), like the JS SDK's timeoutMs.
                # follow_redirects=False on every send: a user-supplied AsyncClient(follow_redirects=True) must
                # not carry the API key to another host.
                with anyio.fail_after(plan.timeout):
                    response = await self._http.request(
                        plan.method,
                        plan.url,
                        headers=plan.headers,
                        content=plan.body,
                        timeout=plan.timeout,
                        follow_redirects=False,
                    )
            except TRANSPORT_FAILURES as exc:
                # Built here, raised below outside the except block: the new error has no __cause__ and no
                # __context__, so the httpx exception (which holds the request and its headers) is not kept.
                failure, retryable = self._connection_error(exc, plan.timeout)
            if in_progress_seen:
                used_ms += _to_ms(max(0.0, self._clock() - started))
            remaining_ms = budget_ms - used_ms
            can_retry = retries < plan.max_retries and remaining_ms > 0
            if failure is not None:
                if not (retryable and can_retry and plan.repeatable):
                    raise failure
                delay_ms = min(self._backoff_ms(attempt), remaining_ms)
                retries += 1
            else:
                ok, value = self._result(plan, response)
                if ok:
                    return value
                if self._is_in_progress(response, value, plan):
                    in_progress_seen = True
                    delay_ms = self._in_progress_wait(attempt, response, value, plan, used_ms, remaining_ms)
                else:
                    next_delay = self._retry_delay(attempt, response, value, plan) if can_retry else None
                    if next_delay is None:
                        raise value
                    delay_ms = min(next_delay, remaining_ms)
                    retries += 1
            used_ms += delay_ms
            await self._sleep(delay_ms / 1000)
        raise AssertionError("unreachable")  # pragma: no cover


class _AsyncResource:
    def __init__(self, client: AsyncAtrapa) -> None:
        self._client = client

    def _pager(
        self,
        operation_id: str,
        path_params: Optional[Mapping[str, str]],
        params: Mapping[str, Any],
        opts: Dict[str, Any],
    ) -> Any:
        self._client._check_path_params(path_params)  # invalid ids fail at list(), before any request
        query = dict(params)
        cursor = query.pop("cursor", None)

        async def fetch(next_cursor: Optional[str]) -> Any:
            return await self._client._call(
                operation_id, path_params=path_params, query={**query, "cursor": next_cursor}, **opts
            )

        return AsyncPager(fetch, cursor)


class AsyncConnectSessions(_AsyncResource):
    async def create(
        self,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ConnectSessionCreate],
    ) -> ConnectSession:
        """``POST /v1/connect/sessions``"""
        return cast(
            ConnectSession,
            await self._client._call(
                "createConnectSession",
                body=dict(params),
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class AsyncPlatforms(_AsyncResource):
    async def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> PlatformList:
        """``GET /v1/platforms``"""
        return cast(
            PlatformList, await self._client._call("listPlatforms", **_opts(timeout, max_retries, extra_headers))
        )


class AsyncUserDestinations(_AsyncResource):
    def list(
        self,
        user_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListUserDestinationsParams],
    ) -> AsyncPager[Destination, DestinationList]:
        """``GET /v1/users/{user_id}/destinations``"""
        return cast(
            AsyncPager[Destination, DestinationList],
            self._pager(
                "listUserDestinations", {"user_id": user_id}, params, _opts(timeout, max_retries, extra_headers)
            ),
        )

    async def create(
        self,
        user_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[DestinationCreate],
    ) -> Destination:
        """``POST /v1/users/{user_id}/destinations``"""
        return cast(
            Destination,
            await self._client._call(
                "createUserDestination",
                path_params={"user_id": user_id},
                body=dict(params),
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def delete(
        self,
        user_id: str,
        destination_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Destination:
        """``DELETE /v1/users/{user_id}/destinations/{destination_id}``.

        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            Destination,
            await self._client._call(
                "deleteUserDestination",
                path_params={"user_id": user_id, "destination_id": destination_id},
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class AsyncUsers(_AsyncResource):
    def __init__(self, client: AsyncAtrapa) -> None:
        super().__init__(client)
        self.destinations = AsyncUserDestinations(client)

    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListUsersParams],
    ) -> AsyncPager[User, UserList]:
        """``GET /v1/users``"""
        return cast(
            AsyncPager[User, UserList],
            self._pager("listUsers", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    async def get(
        self,
        user_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``GET /v1/users/{user_id}``"""
        return cast(
            User,
            await self._client._call(
                "getUser", path_params={"user_id": user_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )

    async def disable(
        self,
        user_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``POST /v1/users/{user_id}/disable``"""
        return cast(
            User,
            await self._client._call(
                "disableUser",
                path_params={"user_id": user_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def enable(
        self,
        user_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``POST /v1/users/{user_id}/enable``"""
        return cast(
            User,
            await self._client._call(
                "enableUser",
                path_params={"user_id": user_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def delete(
        self,
        user_id: str,
        *,
        purge: Optional[bool] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> User:
        """``DELETE /v1/users/{user_id}``: returns the user with status ``deleted``.

        The stored invoice files are not erased, but the end-user's invoices no longer appear in
        the lists or the API (404), so download what you need first.

        ``purge=True`` hard-deletes everything of the end-user; the API refuses it with 409
        ``purge_unavailable`` unless hard delete is enabled for the deployment.
        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            User,
            await self._client._call(
                "deleteUser",
                path_params={"user_id": user_id},
                query={"purge": True} if purge is True else None,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class AsyncConnections(_AsyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListConnectionsParams],
    ) -> AsyncPager[Connection, ConnectionList]:
        """``GET /v1/connections``"""
        return cast(
            AsyncPager[Connection, ConnectionList],
            self._pager("listConnections", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    async def get(
        self,
        connection_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``GET /v1/connections/{connection_id}``"""
        return cast(
            Connection,
            await self._client._call(
                "getConnection",
                path_params={"connection_id": connection_id},
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def sync(
        self,
        connection_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``POST /v1/connections/{connection_id}/sync``"""
        return cast(
            Connection,
            await self._client._call(
                "syncConnection",
                path_params={"connection_id": connection_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def disable(
        self,
        connection_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``POST /v1/connections/{connection_id}/disable``"""
        return cast(
            Connection,
            await self._client._call(
                "disableConnection",
                path_params={"connection_id": connection_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def enable(
        self,
        connection_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``POST /v1/connections/{connection_id}/enable``"""
        return cast(
            Connection,
            await self._client._call(
                "enableConnection",
                path_params={"connection_id": connection_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def delete(
        self,
        connection_id: str,
        *,
        purge: Optional[bool] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Connection:
        """``DELETE /v1/connections/{connection_id}``: returns status ``deleted``; invoices are kept.

        ``purge=True`` hard-deletes the connection and its invoices; the API refuses it with 409
        ``purge_unavailable`` unless hard delete is enabled for the deployment.
        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            Connection,
            await self._client._call(
                "deleteConnection",
                path_params={"connection_id": connection_id},
                query={"purge": True} if purge is True else None,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class AsyncInvoices(_AsyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListInvoicesParams],
    ) -> AsyncPager[Invoice, InvoiceList]:
        """``GET /v1/invoices``"""
        return cast(
            AsyncPager[Invoice, InvoiceList],
            self._pager("listInvoices", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    async def get(
        self,
        invoice_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Invoice:
        """``GET /v1/invoices/{invoice_id}``"""
        return cast(
            Invoice,
            await self._client._call(
                "getInvoice", path_params={"invoice_id": invoice_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )

    async def file(
        self,
        invoice_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> InvoiceFile:
        """``GET /v1/invoices/{invoice_id}/file``: a signed URL of the file (valid 1 hour) and its expiry.

        Asks for JSON (``Accept: application/json``) and never follows a redirect, so the API key never
        reaches the storage host. Should the API still answer 3xx, its ``Location`` is returned with
        ``expires_at=None``. Download the file with a separate plain HTTP GET without the API key.
        """
        return cast(
            InvoiceFile,
            await self._client._call(
                "getInvoiceFile", path_params={"invoice_id": invoice_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )


class AsyncEventSubscriptions(_AsyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListEventSubscriptionsParams],
    ) -> AsyncPager[EventSubscription, EventSubscriptionList]:
        """``GET /v1/event-subscriptions``"""
        return cast(
            AsyncPager[EventSubscription, EventSubscriptionList],
            self._pager("listEventSubscriptions", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    async def create(
        self,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[EventSubscriptionCreate],
    ) -> EventSubscriptionCreateResult:
        """``POST /v1/event-subscriptions``: the response carries the signing ``secret`` once.

        A replay of the same ``Idempotency-Key`` (including the SDK's own retry after a lost response) returns
        the subscription WITHOUT ``secret``: check ``"secret" in result``; if it is missing, delete the
        subscription and create a new one.
        """
        return cast(
            EventSubscriptionCreateResult,
            await self._client._call(
                "createEventSubscription",
                body=dict(params),
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def delete(
        self,
        subscription_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> EventSubscription:
        """``DELETE /v1/event-subscriptions/{subscription_id}``.

        Deleting twice raises ``NotFoundError`` (404 ``resource_missing``).
        """
        return cast(
            EventSubscription,
            await self._client._call(
                "deleteEventSubscription",
                path_params={"subscription_id": subscription_id},
                **_opts(timeout, max_retries, extra_headers),
            ),
        )

    async def test(
        self,
        subscription_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> Event:
        """``POST /v1/event-subscriptions/{subscription_id}/test``"""
        return cast(
            Event,
            await self._client._call(
                "testEventSubscription",
                path_params={"subscription_id": subscription_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class AsyncEvents(_AsyncResource):
    def list(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[ListEventsParams],
    ) -> AsyncPager[Event, EventList]:
        """``GET /v1/events``"""
        return cast(
            AsyncPager[Event, EventList],
            self._pager("listEvents", None, params, _opts(timeout, max_retries, extra_headers)),
        )

    async def get(
        self,
        event_id: str,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> EventWithDeliveries:
        """``GET /v1/events/{event_id}``"""
        return cast(
            EventWithDeliveries,
            await self._client._call(
                "getEvent", path_params={"event_id": event_id}, **_opts(timeout, max_retries, extra_headers)
            ),
        )

    async def resend(
        self,
        event_id: str,
        *,
        idempotency_key: Optional[str] = None,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
    ) -> EventWithDeliveries:
        """``POST /v1/events/{event_id}/resend``"""
        return cast(
            EventWithDeliveries,
            await self._client._call(
                "resendEvent",
                path_params={"event_id": event_id},
                idempotency_key=idempotency_key,
                **_opts(timeout, max_retries, extra_headers),
            ),
        )


class AsyncUsageResource(_AsyncResource):
    async def get(
        self,
        *,
        timeout: Optional[float] = None,
        max_retries: Optional[int] = None,
        extra_headers: Optional[Headers] = None,
        **params: Unpack[GetUsageParams],
    ) -> Usage:
        """``GET /v1/usage``"""
        return cast(
            Usage,
            await self._client._call("getUsage", query=dict(params), **_opts(timeout, max_retries, extra_headers)),
        )
