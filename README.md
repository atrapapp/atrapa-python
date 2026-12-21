<p align="center">
  <a href="https://atrapapp.com">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://atrapapp.com/press/atrapa-logo-white.png">
      <img src="https://atrapapp.com/press/atrapa-logo.png" alt="Atrapa" width="220">
    </picture>
  </a>
</p>

# atrapa — Python SDK

Official client for the [Atrapa API](https://vualapp.com/atrapapp) (invoice collection by Vuala).
Sync and async clients, typed with `TypedDict`s generated from the public OpenAPI description.
Python 3.9+, depends only on `httpx`, `anyio` and `typing_extensions`.

> **Server-side only.** Your API key (`atr_live_…`) can read every end-user's invoices. Never ship it
> to a browser, a desktop app or a mobile app.

```sh
pip install atrapa      # or: uv add atrapa
```

## Quick start

```python
import os

import httpx
from atrapa import Atrapa

atrapa = Atrapa(api_key=os.environ["ATRAPA_API_KEY"])  # or Atrapa() to read ATRAPA_API_KEY

# 1. Send an end-user to the hosted connect page.
session = atrapa.connect_sessions.create(
    external_user_id="customer-42",  # your id; creates the end-user on first use
    return_url="https://app.example.com/atrapa/return",
    platforms=["gmail", "outlook", "imap"],
)
redirect(session["url"])

# 2. Read their invoices: iterating walks every page (newest first).
for invoice in atrapa.invoices.list(user_id="self", details_status="ready"):
    print(invoice["id"], invoice["details"] and invoice["details"]["total"])

# One page only:
page = atrapa.users.list(limit=50).page()
print(len(page["data"]), page["has_more"], page["next_cursor"])

# Signed download link ({"url", "expires_at"}; valid about 1 hour).
link = atrapa.invoices.file("inv_...")
# Download it with a plain request. Do NOT send your API key to the storage host.
pdf = httpx.get(link["url"]).content
```

`invoices.file()` asks for JSON (`Accept: application/json`) and never follows a redirect. If a proxy still
answers with a 3xx, the SDK returns its `Location` as `url` with `expires_at` set to `None`.

Async:

```python
from atrapa import AsyncAtrapa

async with AsyncAtrapa() as atrapa:
    user = await atrapa.users.get("usr_...")
    page = await atrapa.invoices.list(limit=10)  # await -> first page
    async for invoice in atrapa.invoices.list(limit=100):  # async for -> every item
        ...
```

Responses are plain `dict`s typed with `TypedDict`s (`atrapa.types.Invoice`, `User`, `Connection`, …), so
your editor and `mypy` know every field.

`Atrapa(...)` / `AsyncAtrapa(...)` options: `api_key` (default `ATRAPA_API_KEY`; printable ASCII without spaces
or line breaks, else `ValidationError` `invalid_api_key` when the client is built, never quoting the key), `base_url`
(`https://vualapp.com/atrapapp/api/v1`), `timeout` (60 s per attempt, see below), `max_retries` (2),
`max_retry_time` (60 s: the call's retry budget. It is used by every sleep between attempts and, once the API has
answered 409 `request_in_progress`, also by the time every later attempt takes; a started attempt can still take
up to `timeout`. `max_retries` does not count the `request_in_progress` waits; `max_retries=0` turns them off),
`auto_idempotency_key`
(`True`: a random `Idempotency-Key` on every POST), `default_headers`, `http_client` (your own
`httpx.Client` / `httpx.AsyncClient`), `dangerously_allow_browser` (Pyodide only).
Every method also accepts `timeout=`, `max_retries=`, `extra_headers=` and, on POST, `idempotency_key=`.

- `timeout` covers one attempt from sending the request to the last byte of the body, not just each network
  read (httpx's own timeout is per read, so a body that trickles in would never time out). `AsyncAtrapa`
  enforces it exactly. `Atrapa` (sync) checks the deadline between body chunks; before the first chunk only
  httpx's per-operation timeouts apply (connect, write, read, each bounded by `timeout`), so a sync call can
  run past it by those waits. A timeout is an `APITimeoutError`, retried like a network error.
- Redirects are never followed: every request is sent with `follow_redirects=False`, even through an
  `http_client` built with `follow_redirects=True`, so a 3xx is an `AtrapaError` with that `status` (except for
  `invoices.file()`, above) and your key is never sent to the `Location`.
- Query values: strings are sent as they are, booleans as `true` / `false`. The date-time filters
  (`created_after`, `created_before`) also accept a timezone-aware `datetime`, sent in UTC with milliseconds and
  `Z` (`2026-12-01T00:00:00.000Z`, what the JS SDK sends for a `Date`). A naive `datetime`, a `date` or a `time`
  has no time zone: `ValidationError` (`invalid_query`) before any request.

- `base_url` must be `https:` (`http:` only for `localhost`, `127.0.0.1` and `[::1]`), without user/password,
  query or fragment; trailing slashes are dropped. Anything else raises `ValidationError` (`invalid_base_url`).
- Headers: `Authorization`, `User-Agent`, `Accept`, `Content-Type` and the automatic `Idempotency-Key` are set by
  the SDK; `default_headers` and `extra_headers` cannot override them (names compare case-insensitively).
  `idempotency_key=` wins over an `Idempotency-Key` header; such a header in `extra_headers` (any case) is
  treated as `idempotency_key=`.
- Ids passed as path parameters are checked before any request: empty, `.`, `..`, ids containing `/`, `\`,
  `?`, `#`, whitespace or control characters, and ids longer than 256 characters raise `ValidationError`
  (`invalid_id`, `param` names the argument). Nothing is sent.

## Methods

One method per operation of the public API (a test enforces it against the API's OpenAPI description and the JS SDK):

| Method | HTTP |
|---|---|
| `connect_sessions.create(**params)` | `POST /v1/connect/sessions` |
| `platforms.list()` | `GET /v1/platforms` |
| `users.list(**params)` / `users.get(user_id)` / `users.delete(user_id, *, purge=None)` | `GET /v1/users`, `GET` / `DELETE /v1/users/{user_id}` |
| `users.disable(user_id)` / `users.enable(user_id)` | `POST /v1/users/{user_id}/disable` / `enable` |
| `users.destinations.list(user_id, **params)` / `.create(user_id, **params)` / `.delete(user_id, destination_id)` | `/v1/users/{user_id}/destinations[/{destination_id}]` |
| `connections.list(**params)` / `.get(id)` / `.delete(id, *, purge=None)` | `GET /v1/connections`, `GET` / `DELETE /v1/connections/{connection_id}` |
| `connections.sync(id)` / `.disable(id)` / `.enable(id)` | `POST /v1/connections/{connection_id}/sync` / `disable` / `enable` |
| `invoices.list(**params)` / `.get(id)` / `.file(id)` → `{"url", "expires_at"}` | `GET /v1/invoices[/{invoice_id}[/file]]` |
| `event_subscriptions.list()` / `.create(**params)` / `.delete(id)` / `.test(id)` | `/v1/event-subscriptions[/{subscription_id}[/test]]` |
| `events.list(**params)` / `.get(id)` / `.resend(id)` | `/v1/events[/{event_id}[/resend]]` |
| `usage.get(month=...)` | `GET /v1/usage` |

`delete(id, purge=True)` hard-deletes the object and everything on it (`purge=true` is sent only when `purge`
is `True`). It raises `ConflictError` with code `purge_unavailable` when hard delete is not enabled for the
deployment. Deleting an object that is already deleted raises `NotFoundError` (404 `resource_missing`).

`event_subscriptions.create()` returns the subscription **with** its `secret` the first time. A replay of the
same request (same `Idempotency-Key`, for example a retry) returns it **without** `secret`: the type is
`EventSubscriptionWithSecret | EventSubscription`, so check `"secret" in result` and store the secret on the
first response.

## Errors

Every error is an `AtrapaError` with `status`, `type`, `code`, `message`, `request_id` and `param`.
Branch on the class or on `code` (stable), never on `message`.

The class of an HTTP error: **503 is always `ServiceUnavailableError`, and every other 5xx is `APIError`,
whatever `error.type` says** (so the edge's 502 `upstream_unavailable` and 504 `upstream_timeout` are
`APIError`). Below 500 a known `error.type` decides (including `api_error` → `APIError` and
`service_unavailable` → `ServiceUnavailableError`), then the status, else the base `AtrapaError` (for example
a 3xx, or 418). The JS SDK applies the same rule (shared test vectors).

| Class | When |
|---|---|
| `InvalidRequestError` | `error.type` `invalid_request_error`, or 400 |
| `AuthenticationError` | `authentication_error`, or 401 |
| `PermissionDeniedError` | `permission_error`, or 403 |
| `NotFoundError` | `not_found_error`, or 404 — also for another account's objects |
| `ConflictError` | `conflict_error` (`sync_in_progress`, `user_disabled`, `limit_reached`, …), or 409 |
| `IdempotencyError` | `idempotency_error` (409/422), or 422; `request_in_progress` once the SDK has stopped waiting (see *Retries*) |
| `RateLimitError` | `rate_limit_error`, or 429 (`retry_after` seconds) |
| `ServiceUnavailableError` | every 503 (retried for GET/DELETE and for POSTs with an idempotency key) |
| `APIError` | every other 5xx: 500, 502, 504, … (see *Retries*: a plain 500 is not retried for a POST; 501 never) |
| `APIConnectionError` / `APITimeoutError` | no response, or the response could not be read (any `httpx` error) / timed out (headers or body) |
| `SignatureVerificationError` | `construct_event()` rejected the event (`code` says why) |
| `ValidationError` | an argument was refused before any request (`invalid_id`, `invalid_base_url`, `invalid_api_key`, `invalid_option`, `invalid_tolerance`, `invalid_now`, `invalid_query`); also a `ValueError` |

```python
from atrapa import ConflictError

try:
    atrapa.connections.sync(connection_id)
except ConflictError as err:
    if err.code != "sync_in_progress":
        raise
```

## Retries and idempotency

- Every POST carries an `Idempotency-Key` (a random UUID unless you pass `idempotency_key=`); the SDK's
  retries resend the same key.
- What the API does with the key: it **stores** (and replays for 24 h) every 2xx, every other 4xx, and a **500
  or 504 `upstream_timeout` produced after the request started running** (the 504: it ran past its time limit
  and was cut): the outcome is unknown (the write may have been saved), so the same key never runs the request
  again. It **releases** the key (a retry with it runs the request again) after 408, 425, 429, any answer with
  `Retry-After`, every other 5xx (501, 502, 503, and a 504 from before the request started running),
  the 409 codes `sync_in_progress`, `request_in_progress`, `billing_unavailable`, and any failure before the
  request reached its handler. While the first request with a key runs (up to 30 s), the same key answers 409
  `request_in_progress` with `Retry-After: 2`.
- A replayed answer carries the header `Idempotent-Replayed: true`, a replayed error too: read it with
  `err.headers is not None and err.headers.get("idempotent-replayed") == "true"` (the stored error's body and
  `request_id` are the original ones). **A replayed answer is never retried**, whatever its status: every retry
  with the same key would get the same stored answer, so the SDK raises it at once (for example a stored 504
  `upstream_timeout`: check with a GET whether the write happened).
- Retried (up to `max_retries`, backoff 0.5 s → 8 s with jitter, honouring `Retry-After` in seconds or as an
  HTTP date):
  - every method: 429;
  - GET, HEAD, PUT, DELETE: also network errors, timeouts, 408, 425 and every 5xx except 501;
  - a POST with an `Idempotency-Key`: also network errors and timeouts, 408, 425, 502, 503, 504, and any 409 or
    5xx (except 501) that carries `Retry-After`. 502 and 504 come from the vualapp.com edge (the API could not be
    reached or did not answer in time); the key's lock makes the retry safe: it gets the stored answer, or
    `request_in_progress` while the first attempt still runs. **A plain 500 is not retried for a POST**: it is
    final for that key (a retry would only replay it). Check the state with a GET before sending the request
    again with a new key;
  - a POST without a key (`auto_idempotency_key=False` and no `idempotency_key=`): only 429 (and 409
    `request_in_progress`, within `max_retries`); it may already have run.
  Other 4xx are never retried.
- **409 `request_in_progress`** (a POST with a key): the first request with that key is still running. The SDK
  keeps asking with the **same key**, waiting `Retry-After` (2 s) between attempts (backoff when there is none),
  and at least 1 s each time (also for `Retry-After: 0`, a past date or a fraction), for as long as the call's
  retry budget allows (`max_retry_time`, 60 s by default, shared with the call's other waits). From the first
  `request_in_progress` answer on, the budget also counts the time each later attempt takes, so the whole wait
  stays near `max_retry_time` even when the API answers slowly (a started attempt can still take up to
  `timeout`). These waits do not use up `max_retries`. With `max_retries=0` it does not wait at all. When less
  than 1 s of the budget is left it raises `IdempotencyError` with code `request_in_progress` (the message says
  how many seconds of the retry budget it used, sleeps plus the counted attempt time): the request may still
  complete, so
  check with a GET before calling again. A new call gets a new key (and could run the request a second time)
  unless you pass the same `idempotency_key=`:

  ```python
  import uuid
  from atrapa import IdempotencyError

  key = str(uuid.uuid4())  # keep it with your own record of the operation
  try:
      atrapa.connections.sync(connection_id, idempotency_key=key)
  except IdempotencyError as err:
      if err.code != "request_in_progress":
          raise
      # Later: the same key returns the first request's stored answer instead of running it again.
      atrapa.connections.sync(connection_id, idempotency_key=key)
  ```
- If the API is stopped mid-request (the edge answers 502/504), the SDK retries with the same key. If the API
  recorded a 504 for the key, the retry gets it replayed and the SDK raises that 504 (above). If no result could
  be recorded, the key stays locked for 120 s from the first request's start and the retries end with
  `IdempotencyError` `request_in_progress`. Either way the request may have run, so check with a GET before
  calling again. After the lock runs out, a retry with that key runs the request again, so a write saved just
  before the stop can happen twice.
- All waits of one call share a budget (`max_retry_time`, 60 s by default); a longer `Retry-After` is cut to
  what is left, and no attempt starts once it is spent. The per-attempt `timeout` applies to every attempt.
- A DELETE retried after a lost response can answer 404: that is the normal `NotFoundError`, the object was
  already deleted.
- Auto-pagination stops with `AtrapaError` code `pagination_loop` if the API repeats a cursor, or returns
  `has_more` with an empty page twice in a row.
- Errors never hold your API key: every `httpx` error (transport, decoding, invalid URL, stream, too many
  redirects, …) becomes an `APIConnectionError` whose message is scrubbed; the `httpx` error, its request and
  its response are neither the `__cause__` nor the `__context__` nor an attribute. Transport errors, timeouts
  and an undecodable body are retried under the rules above; the others are not.

## Events: verify the signature

Each delivery to your event subscription carries `Atrapa-Signature: t=<unix seconds>,v1=<hex>`
(HMAC-SHA256 of `"<t>.<raw body>"` with the subscription secret `atrsec_…`). **Verify the raw body bytes**,
before any JSON parsing.

Flask:

```python
from flask import Flask, request
from atrapa import SignatureVerificationError, construct_event

app = Flask(__name__)


@app.post("/atrapa/events")
def atrapa_events():
    try:
        event = construct_event(request.get_data(), request.headers.get("Atrapa-Signature"), ATRAPA_EVENT_SECRET)
    except SignatureVerificationError:
        return "", 400
    # At-least-once delivery: skip event["id"] values you have already processed.
    if event["type"] == "invoice.details_ready":
        save_invoice(event["data"]["invoice"])
    elif event["type"] == "connection.disconnected":
        notify_user(event["data"]["connection"])
    elif event["type"] == "connection.sync_completed" and event["data"].get("initial") is True:
        mark_ready(event["data"]["connection"])
    return "", 200
```

Connection events:

- `connection.sync_completed` is sent when a sync of the connection finished successfully
  (`event["data"].get("initial")` is `True` for the connection's first one; older events have no `initial`);
  detection runs about once a minute, and two syncs of the same connection that finish within about two minutes
  of each other are reported once. For the result of a manual sync without waiting, read `connections.get(id)`
  (`status`, `last_synced_at`).
- `connection.disconnected` arrives when an active connection's credentials or session stop working (it then
  shows `needs_reconnect`). It is **not** sent for your own disable (`connections.disable()`) or delete of a
  connection.

FastAPI: `payload = await request.body()` then the same `construct_event(payload, request.headers.get("atrapa-signature"), secret)`.

`verify_event_signature(payload, header, secret, tolerance=300)` returns a `bool` if you parse yourself.
`tolerance` must be a finite number >= 0 (else `ValidationError` `invalid_tolerance`); `0` accepts only a timestamp
equal to the current second. `now=` (tests) must be a finite number (else `ValidationError` `invalid_now`). `construct_event()` also requires a JSON object with `"object": "event"` and string `id` and
`type`.
Timestamps more than 5 minutes away from now are rejected; several `v1=` values (secret rotation) are accepted
when any matches.

## Versioning

`atrapa` follows [Semantic Versioning](https://semver.org/). While the version is 0.x, a minor release may
contain breaking changes; they are listed in `CHANGELOG.md`. The package version is independent of the API
version (`api_version` in every event).

## Development

The package is at the root of its repository. `openapi.json` (the public API description, OpenAPI 3.1) and
`test-vectors/` (request, client-behaviour and signature vectors) are shared with the
[Node.js SDK](https://github.com/atrapapp/atrapa-node), whose tests run the same vectors, so both SDKs behave
the same; they change together with the API, never by hand. No test touches the network (the suite uses
`httpx.MockTransport`).

```sh
# uv; Python 3.9 by default (.python-version); CI also runs 3.12 and 3.14
uv sync --locked && uv run pytest && uv run mypy && uv run ruff check . && uv run ruff format --check . && uv build
```

`src/atrapa/_models.py` is generated from `openapi.json` and checked by the tests
(`uv run python scripts/gen_models.py`). Releases are started by hand by the maintainers
(`.github/workflows/release.yml`, PyPI trusted publishing: no registry token is stored anywhere).

## Source and issues

Source, issue tracker and development instructions: <https://github.com/atrapapp/atrapa-python>. The Node.js
SDK is at <https://github.com/atrapapp/atrapa-node>.
To report a security vulnerability, follow `SECURITY.md` in this repository instead of opening a public issue.

## License

Apache-2.0. See `LICENSE` and `NOTICE`.
