"""One SDK method per public operation, in both clients, matching openapi.json and the JS SDK."""

import inspect
import re
from typing import Any, Dict, List, Set, get_type_hints

import pytest

import atrapa._models as models
from atrapa import OPERATIONS, AsyncAtrapa, Atrapa, AtrapaError

from .helpers import REQUEST_VECTORS, ROOT, SHARED_ROOT, SPEC, TEST_API_KEY, gen_models, resolve

# The Node.js SDK's operation table, when its source is present (otherwise the shared request vectors carry both
# method names: test_method_names_match_the_shared_vectors).
JS_OPERATIONS = SHARED_ROOT / "js" / "src" / "operations.ts"


def _public_methods(client: Any) -> Set[str]:
    """Dotted names of every public method reachable from the client's resource attributes."""
    found: Set[str] = set()

    def walk(obj: Any, prefix: str) -> None:
        for name, value in vars(obj).items():
            if name.startswith("_"):
                continue
            if type(value).__module__.startswith("atrapa"):
                walk(value, f"{prefix}{name}.")
        for name, _member in inspect.getmembers(type(obj), inspect.isfunction):
            if not name.startswith("_") and prefix:
                found.add(prefix + name)

    walk(client, "")
    return found


def test_operations_match_openapi() -> None:
    spec_ops = {op_id: (method, path) for op_id, method, path, _, _ in gen_models.public_operations(SPEC)}
    assert {k: (v.method, v.path) for k, v in OPERATIONS.items()} == spec_ops


@pytest.mark.parametrize("client_cls", [Atrapa, AsyncAtrapa])
def test_client_methods_are_exactly_the_operations(client_cls: Any) -> None:
    client = client_cls(api_key=TEST_API_KEY)
    assert _public_methods(client) == {op.sdk for op in OPERATIONS.values()}


def test_async_methods_are_coroutines_or_pagers() -> None:
    client = AsyncAtrapa(api_key=TEST_API_KEY)
    for op in OPERATIONS.values():
        resource, _, name = op.sdk.rpartition(".")
        method = resolve(client, op.sdk)
        if name == "list" and resource != "platforms":
            assert not inspect.iscoroutinefunction(method), op.sdk
        else:
            assert inspect.iscoroutinefunction(method), op.sdk


def _camel_to_snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


@pytest.mark.skipif(not JS_OPERATIONS.is_file(), reason="the Node.js SDK source is not present")
def test_method_names_match_the_js_sdk() -> None:
    source = JS_OPERATIONS.read_text(encoding="utf-8")
    js: Dict[str, str] = dict(
        re.findall(r"(\w+):\s*\{\s*method:\s*'[A-Z]+',\s*path:\s*'[^']+',\s*sdk:\s*'([\w.]+)',?\s*\}", source)
    )
    assert len(js) == len(OPERATIONS), "could not parse js/src/operations.ts"
    for op_id, op in OPERATIONS.items():
        assert op.sdk == ".".join(_camel_to_snake(p) for p in js[op_id].split(".")), op_id


def test_method_names_match_the_shared_vectors() -> None:
    vectors = {v["operation_id"]: v["sdk"] for v in REQUEST_VECTORS["operations"]}
    for op_id, op in OPERATIONS.items():
        assert vectors[op_id]["python"] == op.sdk


def _object_schemas() -> List[str]:
    schemas = SPEC["components"]["schemas"]
    return [n for n in gen_models.public_schema_names(SPEC) if "properties" in schemas[n]]


@pytest.mark.parametrize("name", _object_schemas())
def test_typed_dict_keys_match_schema(name: str) -> None:
    schema = SPEC["components"]["schemas"][name]
    model = getattr(models, name)
    assert set(model.__required_keys__) == set(schema.get("required", [])), name
    assert set(model.__required_keys__) | set(model.__optional_keys__) == set(schema["properties"]), name
    get_type_hints(model)  # every annotation resolves


def test_query_param_models_match_openapi() -> None:
    for op_id, _method, _path, op, item in gen_models.public_operations(SPEC):
        params = []
        for p in [*item.get("parameters", []), *op.get("parameters", [])]:
            if "$ref" in p:
                p = SPEC["components"]["parameters"][p["$ref"].split("/")[-1]]
            params.append(p)
        query = {p["name"] for p in params if p["in"] == "query"}
        model = getattr(models, op_id[0].upper() + op_id[1:] + "Params", None)
        if not query:
            assert model is None, op_id
            continue
        assert model is not None, op_id
        assert set(model.__optional_keys__) | set(model.__required_keys__) == query, op_id


def test_only_v1_routes_are_part_of_the_sdk() -> None:
    """openapi.json is the public surface: no path outside /v1 and no operation tagged for other clients; no
    generated model, operation or call uses one. (The JS suite also checks the API's full description, where
    it is available.)"""
    assert [path for path in SPEC["paths"] if not path.startswith("/v1/")] == []
    tagged = [
        op["operationId"]
        for item in SPEC["paths"].values()
        for method, op in item.items()
        if method in gen_models.HTTP_METHODS and "dashboard" in op.get("tags", [])
    ]
    assert tagged == []
    assert all(op.path.startswith("/v1/") for op in OPERATIONS.values())
    assert not any(op_id.startswith("app") and op_id[3:4].isupper() for op_id in OPERATIONS)
    assert all(path.startswith("/v1/") for _, _, path, _, _ in gen_models.public_operations(SPEC))
    generated = (ROOT / "src" / "atrapa" / "_models.py").read_text(encoding="utf-8")
    assert "/app/" not in generated
    for vector in REQUEST_VECTORS["operations"]:
        assert vector["path"].startswith("/v1/")


def test_no_client_method_sends_a_request_outside_v1() -> None:
    import httpx

    urls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json={"object": "list", "data": [], "has_more": False, "next_cursor": None})

    client = Atrapa(
        api_key=TEST_API_KEY,
        base_url="https://vualapp.test/atrapapp/api/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    for vector in REQUEST_VECTORS["operations"]:
        call = vector["call"]
        positional = [call["path_params"][n] for n in re.findall(r"\{(\w+)\}", vector["path"])]
        try:
            result = resolve(client, vector["sdk"]["python"])(
                *positional, **{**(call["query"] or {}), **(call["body"] or {})}
            )
            if hasattr(result, "page"):
                result.page()
        except AtrapaError:
            pass  # the canned list body does not fit every operation; only the URL matters here
    assert len(urls) == len(REQUEST_VECTORS["operations"])
    assert all(u.startswith("https://vualapp.test/atrapapp/api/v1/") and "/app/" not in u for u in urls)


def test_every_third_party_import_is_a_declared_dependency() -> None:
    """anyio is imported by the async client, so it must be declared (not only pulled in by httpx)."""
    import ast
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:  # pragma: no cover - 3.9/3.10
        tomllib = None
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if tomllib is not None:
        deps = tomllib.loads(pyproject)["project"]["dependencies"]
    else:  # pragma: no cover
        block = pyproject.split("dependencies = [", 1)[1].split("]", 1)[0]
        deps = re.findall(r'"([^"]+)"', block)
    declared = {re.split(r"[<>=!~\[ ;]", d, maxsplit=1)[0].lower().replace("-", "_") for d in deps}
    imported: Set[str] = set()
    for file in (ROOT / "src" / "atrapa").glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported.add(node.module.split(".")[0])
    third_party = (
        {m for m in imported if m not in sys.stdlib_module_names and m != "atrapa"}
        if hasattr(sys, "stdlib_module_names")
        else {"anyio", "httpx", "typing_extensions"}
    )
    assert "anyio" in third_party
    assert third_party <= declared, third_party - declared
