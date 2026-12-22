# Changelog — atrapa (PyPI)

All notable changes to this package. Versions follow [Semantic Versioning](https://semver.org); while the
version is 0.x, a minor release may contain breaking changes.

## 0.1.1

Documentation text only; no change in behaviour.

- Deleting an end-user: corrected the description and code comments. The end-user's invoices no longer appear in
  the lists or the API afterwards (the stored invoice files are not erased), so download what you need first.
  0.1.0 said that the invoices are kept. Deleting a connection still keeps its invoices.

## 0.1.0 — initial release

First public release of the official Python SDK for the Atrapa API (API version `2026-12-15`).

- `Atrapa` (sync) and `AsyncAtrapa` (async) clients with one method per public `/v1` operation: connect sessions,
  platforms, users and their destinations, connections, invoices (including the signed file link), event
  subscriptions, events and usage.
- Responses typed with `TypedDict`s generated from the API's OpenAPI description (`atrapa.types`); ships
  `py.typed`; Python 3.9 or later; depends only on `httpx`, `anyio` and `typing_extensions`.
- Cursor pagination: iterate a list (`for` / `async for`) to walk every page, or take one page.
- An automatic `Idempotency-Key` on every `POST`, retries with exponential backoff and jitter that honour
  `Retry-After`, a per-call retry budget (`max_retry_time`), and waiting on 409 `request_in_progress` with the
  same key.
- Per-attempt timeouts, and a custom `httpx.Client` / `httpx.AsyncClient` through `http_client`.
- Typed exceptions (`AuthenticationError`, `NotFoundError`, `ConflictError`, `IdempotencyError`,
  `RateLimitError`, `ServiceUnavailableError`, `APIError`, `APIConnectionError`, `APITimeoutError`,
  `ValidationError`, …) with `status`, `type`, `code` and `request_id`; the API key is never kept in an
  exception or shown in a `repr`.
- Arguments (path ids, base URL, API key, date-time filters) are checked before any request; redirects are
  never followed.
- Webhook helpers: `verify_event_signature()` and `construct_event()` (typed events, secret rotation, timestamp
  tolerance).
- `connection.sync_completed` events: `data["initial"]` (`True` only for a connection's first finished sync);
  the event is now sent for every successfully finished sync, not only the first (two syncs of a connection that
  finish within about two minutes of each other are reported once). New model `EventConnectionSyncCompletedData`. The README
  describes when `connection.sync_completed` and `connection.disconnected` are sent.
- An answer replayed from the idempotency store (`Idempotent-Replayed: true`), such as a stored 504
  `upstream_timeout`, is never retried: every retry with the same key would get the same answer, so it is raised
  at once (`err.headers` carries the flag).
- Connect sessions accept `platforms: []` together with `destinations`: a destination-only link that adds the
  destination and returns with `status=connected` once it is connected.
