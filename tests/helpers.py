"""Shared test helpers: mock transports (no network), vectors, openapi validation."""

import json
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, Iterator, List, Optional, Union

import httpx
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import gen_models as gen_models  # noqa: E402 - explicit re-export for the tests
from atrapa import AsyncAtrapa, Atrapa  # noqa: E402

# openapi.json and test-vectors/ (shared with the Node.js SDK): see gen_models.SHARED_ROOT.
SHARED_ROOT: Path = gen_models.SHARED_ROOT
VECTORS_DIR = SHARED_ROOT / "test-vectors"

TEST_BASE_URL = "https://vualapp.test/atrapapp/api/v1"
TEST_API_KEY = "atr_live_TESTKEY0" + "b" * 32  # test value, not a real key

SPEC: Dict[str, Any] = gen_models.load_spec()
REQUEST_VECTORS: Dict[str, Any] = json.loads((VECTORS_DIR / "requests.json").read_text(encoding="utf-8"))
SIGNATURE_VECTORS: Dict[str, Any] = json.loads((VECTORS_DIR / "signature.json").read_text(encoding="utf-8"))
CLIENT_VECTORS: Dict[str, Any] = json.loads((VECTORS_DIR / "client.json").read_text(encoding="utf-8"))

_REGISTRY: Registry = Registry().with_resource(
    "urn:openapi", Resource.from_contents({"components": SPEC["components"]}, default_specification=DRAFT202012)
)


def validator_for(ref_or_schema: Union[str, Dict[str, Any]]) -> Draft202012Validator:
    """A validator for ``#/components/...`` refs or inline schemas that may contain such refs."""
    schema: Dict[str, Any]
    if isinstance(ref_or_schema, str):
        schema = {"$ref": "urn:openapi" + ref_or_schema}
    else:
        schema = json.loads(json.dumps(ref_or_schema).replace('"#/components/', '"urn:openapi#/components/'))
    return Draft202012Validator(schema, registry=_REGISTRY, format_checker=Draft202012Validator.FORMAT_CHECKER)


def assert_valid(ref_or_schema: Union[str, Dict[str, Any]], instance: Any) -> None:
    errors = sorted(validator_for(ref_or_schema).iter_errors(instance), key=lambda e: list(e.path))
    assert not errors, "\n".join(f"{list(e.path)}: {e.message}" for e in errors)


Handler = Callable[[httpx.Request], httpx.Response]
Reply = Union[httpx.Response, Exception, Handler]


class Recorder:
    """httpx transport that records requests and replays canned responses (the last one repeats)."""

    def __init__(self, *replies: Reply) -> None:
        self.replies: List[Reply] = list(replies) or [json_response({})]
        self.requests: List[httpx.Request] = []
        self.clock = 0.0  # the clients' clock: attempts take no time unless a test advances it

    def _next(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.replies) - 1)
        reply = self.replies[index]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return reply(request)

    def sync_client(self, *, follow_redirects: bool = False, **kwargs: Any) -> Atrapa:
        """``follow_redirects=True`` hands the SDK an httpx client that would follow redirects by default."""
        options: Dict[str, Any] = {"api_key": TEST_API_KEY, "base_url": TEST_BASE_URL, **kwargs}
        http = httpx.Client(transport=httpx.MockTransport(self._next), follow_redirects=follow_redirects)
        client = Atrapa(http_client=http, **options)
        client._random = lambda: 0.0
        client._clock = lambda: self.clock
        self.sleeps: List[float] = []
        client._sleep = self.sleeps.append
        return client

    def async_client(self, *, follow_redirects: bool = False, **kwargs: Any) -> AsyncAtrapa:
        options: Dict[str, Any] = {"api_key": TEST_API_KEY, "base_url": TEST_BASE_URL, **kwargs}
        http = httpx.AsyncClient(transport=httpx.MockTransport(self._next), follow_redirects=follow_redirects)
        client = AsyncAtrapa(http_client=http, **options)
        client._random = lambda: 0.0
        client._clock = lambda: self.clock
        self.sleeps = []

        async def fake_sleep(seconds: float) -> None:
            self.sleeps.append(seconds)

        client._sleep = fake_sleep
        return client

    @property
    def last(self) -> httpx.Request:
        return self.requests[-1]


def json_response(
    body: Any, status: int = 200, headers: Optional[Dict[str, str]] = None, request_id: str = "req_test0000001"
) -> httpx.Response:
    return httpx.Response(
        status,
        content=json.dumps(body).encode(),
        headers={"content-type": "application/json", "x-request-id": request_id, **(headers or {})},
    )


def api_error(
    status: int,
    type_: str,
    code: str,
    message: str = "Something went wrong.",
    headers: Optional[Dict[str, str]] = None,
    param: Optional[str] = None,
) -> httpx.Response:
    error: Dict[str, Any] = {"type": type_, "code": code, "message": message, "request_id": "req_err000000001"}
    if param is not None:
        error["param"] = param
    return json_response({"error": error}, status=status, headers=headers, request_id="req_err000000001")


class BodyTimesOut(httpx.SyncByteStream, httpx.AsyncByteStream):
    """A response body whose first bytes arrive, then the read times out (sync and async)."""

    def __init__(self, request: httpx.Request) -> None:
        self._request = request

    def __iter__(self) -> Iterator[bytes]:
        yield b'{"object":"list","data":['
        raise httpx.ReadTimeout("timed out reading the body", request=self._request)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'{"object":"list","data":['
        raise httpx.ReadTimeout("timed out reading the body", request=self._request)


def body_times_out(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "application/json"}, stream=BodyTimesOut(request))


def empty_list(has_more: bool = False, next_cursor: Optional[str] = None, data: Optional[List[Any]] = None) -> Any:
    return {"object": "list", "data": data or [], "has_more": has_more, "next_cursor": next_cursor}


def resolve(client: Any, dotted: str) -> Any:
    target = client
    for part in dotted.split("."):
        target = getattr(target, part)
    return target
