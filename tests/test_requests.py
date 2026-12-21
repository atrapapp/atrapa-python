"""Every operation, from test-vectors/requests.json (shared with the JS suite).

For each vector: the SDK call produces exactly the expected HTTP request, that request is valid
against openapi.json, the canned response is valid against its schema, and the SDK returns it.
"""

import asyncio
import json
import re
from typing import Any, Dict, List
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from atrapa import OPERATIONS, _models

from .helpers import REQUEST_VECTORS, SPEC, TEST_API_KEY, TEST_BASE_URL, Recorder, assert_valid, resolve

VECTORS: List[Dict[str, Any]] = REQUEST_VECTORS["operations"]
SERVER_PATH = urlsplit(TEST_BASE_URL).path[: -len("/v1")]


def _response(vector: Dict[str, Any]) -> httpx.Response:
    resp = vector["response"]
    body = resp["body"]
    content = b"" if body is None else json.dumps(body).encode()
    return httpx.Response(resp["status"], content=content, headers=resp["headers"])


def _args(vector: Dict[str, Any]) -> Any:
    call = vector["call"]
    positional = [call["path_params"][name] for name in re.findall(r"\{(\w+)\}", vector["path"])]
    kwargs: Dict[str, Any] = {**(call["query"] or {}), **(call["body"] or {})}
    if call["idempotency_key"] is not None:
        kwargs["idempotency_key"] = call["idempotency_key"]
    return positional, kwargs


def _operation(vector: Dict[str, Any]) -> Dict[str, Any]:
    op: Dict[str, Any] = SPEC["paths"][vector["path"]][vector["method"].lower()]
    return op


def _check_request(vector: Dict[str, Any], request: httpx.Request) -> None:
    expected = vector["expected_request"]
    assert request.method == expected["method"]
    assert request.url.path == SERVER_PATH + expected["path"]
    query = dict(parse_qsl(request.url.query.decode()))
    assert query == expected["query"]
    assert request.headers["authorization"] == f"Bearer {TEST_API_KEY}"
    assert request.headers["accept"] == "application/json"
    assert request.headers["user-agent"].startswith("atrapa-python/")
    for name, value in expected["headers"].items():
        assert request.headers[name] == value
    if vector["method"] != "POST":
        assert "idempotency-key" not in request.headers
    if expected["body"] is None:
        assert request.content == b""
        assert "content-type" not in request.headers
    else:
        assert request.headers["content-type"] == "application/json"
        assert json.loads(request.content) == expected["body"]
    _validate_against_openapi(vector, request)


def _validate_against_openapi(vector: Dict[str, Any], request: httpx.Request) -> None:
    """The request on the wire is valid for the operation in openapi.json."""
    op = _operation(vector)
    item = SPEC["paths"][vector["path"]]
    params = []
    for param in [*item.get("parameters", []), *op.get("parameters", [])]:
        if "$ref" in param:
            param = SPEC["components"]["parameters"][param["$ref"].split("/")[-1]]
        params.append(param)
    query = dict(parse_qsl(request.url.query.decode()))
    declared_query = {p["name"] for p in params if p["in"] == "query"}
    assert set(query) <= declared_query, f"undeclared query params {set(query) - declared_query}"
    template = re.escape(SERVER_PATH + vector["path"])
    template = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>[^/]+)", template)
    match = re.fullmatch(template, request.url.path)
    assert match is not None
    for param in params:
        value: Any
        if param["in"] == "path":
            value = match.group(param["name"])
        elif param["in"] == "query":
            if param["name"] not in query:
                assert not param.get("required"), f"missing required {param['name']}"
                continue
            value = query[param["name"]]
            if param.get("schema", {}).get("type") == "integer":
                value = int(value)
            elif param.get("schema", {}).get("type") == "boolean" and value in ("true", "false"):
                value = value == "true"
        elif param["in"] == "header" and param["name"].lower() in request.headers:
            value = request.headers[param["name"].lower()]
        else:
            assert not param.get("required"), f"missing required {param['in']} {param['name']}"
            continue
        assert_valid(param["schema"], value)
    if "requestBody" in op:
        schema = op["requestBody"]["content"]["application/json"]["schema"]
        body = json.loads(request.content) if request.content else None
        if op["requestBody"].get("required"):
            assert body is not None
        if body is not None:
            assert_valid(schema, body)
    else:
        assert request.content == b""


@pytest.mark.parametrize("vector", VECTORS, ids=[v["operation_id"] for v in VECTORS])
def test_sync_vector(vector: Dict[str, Any]) -> None:
    recorder = Recorder(_response(vector))
    client = recorder.sync_client()
    positional, kwargs = _args(vector)
    result = resolve(client, vector["sdk"]["python"])(*positional, **kwargs)
    if hasattr(result, "page"):
        result = result.page()
    assert len(recorder.requests) == 1
    _check_request(vector, recorder.last)
    assert result == vector["expected_result"]
    if vector["response"]["schema"]:
        assert_valid(vector["response"]["schema"], vector["response"]["body"])


@pytest.mark.parametrize("vector", VECTORS, ids=[v["operation_id"] for v in VECTORS])
def test_async_vector(vector: Dict[str, Any]) -> None:
    async def run() -> Any:
        recorder = Recorder(_response(vector))
        client = recorder.async_client()
        positional, kwargs = _args(vector)
        method = resolve(client, vector["sdk"]["python"])
        result = method(*positional, **kwargs)
        result = await result  # coroutine, or AsyncPager (awaitable: first page)
        assert len(recorder.requests) == 1
        _check_request(vector, recorder.last)
        await client._http.aclose()
        return result

    assert asyncio.run(run()) == vector["expected_result"]


def test_vectors_cover_every_operation_once() -> None:
    assert sorted(v["operation_id"] for v in VECTORS) == sorted(OPERATIONS)


def test_vector_response_schemas_exist_as_models() -> None:
    for vector in VECTORS:
        schema = vector["response"]["schema"]
        refs = [schema] if isinstance(schema, str) else [o["$ref"] for o in schema["oneOf"]]
        for ref in refs:
            assert ref.split("/")[-1] in _models.__all__


def test_openapi_validation_catches_drift() -> None:
    """The validator used above really rejects bad data (guards against a vacuous check)."""
    with pytest.raises(AssertionError):
        assert_valid("#/components/schemas/User", {"id": "usr_x", "object": "user"})
    with pytest.raises(AssertionError):
        assert_valid("#/components/schemas/PlatformId", "microsoft_advertising")
    with pytest.raises(AssertionError):
        assert_valid("#/components/schemas/PlatformId", "meta_ads")  # not offered
