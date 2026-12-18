"""Generate ``src/atrapa/_models.py`` (TypedDicts) from ``openapi.json``.

Public surface only: every ``/v1`` path, the webhooks and the components they reference (routes outside
``/v1`` are not part of the SDKs; ``openapi.json`` already leaves them out).
``tests/test_generated.py`` regenerates in memory and fails when the committed file is stale.

    uv run python scripts/gen_models.py
"""

from __future__ import annotations

import json
import keyword
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
# Where the shared inputs live (openapi.json and test-vectors/, which the Node.js SDK's tests run too): the
# package root when it holds test-vectors/ (this repository), otherwise the parent folder of the package root.
SHARED_ROOT = ROOT if (ROOT / "test-vectors").is_dir() else ROOT.parent
OPENAPI_PATH = SHARED_ROOT / "openapi.json"
MODELS_PATH = ROOT / "src" / "atrapa" / "_models.py"
HTTP_METHODS = ("get", "post", "put", "patch", "delete")

Schema = Dict[str, Any]
# Internal schema key: a ready-made Python type for one generated field (never present in openapi.json).
_PY_TYPE = "x-py-type"


def load_spec(path: Path = OPENAPI_PATH) -> Dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        spec: Dict[str, Any] = json.load(fh)
    return spec


def public_operations(spec: Dict[str, Any]) -> List[Tuple[str, str, str, Dict[str, Any], Dict[str, Any]]]:
    """``(operationId, METHOD, path, operation, path item)`` for every public /v1 operation."""
    out = []
    for path, item in spec.get("paths", {}).items():
        if not path.startswith("/v1/"):
            continue
        for method in HTTP_METHODS:
            op = item.get(method)
            if op is None or "dashboard" in op.get("tags", []):
                continue
            out.append((op["operationId"], method.upper(), path, op, item))
    return out


def _refs(node: Any, spec: Dict[str, Any], seen: Set[str]) -> None:
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, list):
            stack.extend(cur)
        elif isinstance(cur, dict):
            for key, value in cur.items():
                if key == "$ref" and isinstance(value, str) and value.startswith("#/components/"):
                    if value not in seen:
                        seen.add(value)
                        _, _, section, name = value.split("/")
                        stack.append(spec["components"][section][name])
                else:
                    stack.append(value)


def public_schema_names(spec: Dict[str, Any]) -> List[str]:
    seen: Set[str] = set()
    paths = {p: v for p, v in spec.get("paths", {}).items() if p.startswith("/v1/")}
    _refs({"paths": paths, "webhooks": spec.get("webhooks", {})}, spec, seen)
    return sorted(r.split("/")[-1] for r in seen if r.startswith("#/components/schemas/"))


def pascal(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in re.split(r"[^A-Za-z0-9]+", name) if part)


def _literal(values: List[Any]) -> str:
    return "Literal[" + ", ".join(repr(v).replace("'", '"') for v in values) + "]"


class Generator:
    def __init__(self, spec: Dict[str, Any]) -> None:
        self.spec = spec
        self.schemas: Dict[str, Schema] = spec["components"]["schemas"]
        self.blocks: Dict[str, str] = {}
        self.deps: Dict[str, Set[str]] = {}
        self.uses_datetime = False

    def py_type(self, schema: Schema, owner: str, field: str, deps: Set[str]) -> str:
        if _PY_TYPE in schema:
            return str(schema[_PY_TYPE])
        if "$ref" in schema:
            name = str(schema["$ref"]).split("/")[-1]
            deps.add(name)
            return name
        if "oneOf" in schema or "anyOf" in schema:
            # oneOf and anyOf both become a Union (a TypedDict cannot express "exactly one"; the server sends
            # one shape per `type` either way).
            options = schema["oneOf"] if "oneOf" in schema else schema["anyOf"]
            non_null = [o for o in options if o.get("type") != "null"]
            if len(non_null) == 1 and len(options) == 2:
                return f"Optional[{self.py_type(non_null[0], owner, field, deps)}]"
            # A union (e.g. Event, discriminated on `type`): Union[...] of the variants.
            variants = [self.py_type(o, owner, field, deps) for o in non_null]
            union = f"Union[{', '.join(variants)}]"
            return f"Optional[{union}]" if len(non_null) != len(options) else union
        types = schema.get("type")
        nullable = False
        if isinstance(types, list):
            nullable = "null" in types
            rest = [t for t in types if t != "null"]
            if len(rest) != 1:
                raise ValueError(f"{owner}.{field}: unsupported type list {types}")
            types = rest[0]
        inner = self._non_null(schema, types, owner, field, deps)
        return f"Optional[{inner}]" if nullable else inner

    def _non_null(self, schema: Schema, typ: Any, owner: str, field: str, deps: Set[str]) -> str:
        if "const" in schema:
            return _literal([schema["const"]])
        if "enum" in schema:
            values = [v for v in schema["enum"] if v is not None]
            return _literal(values)
        if typ == "string":
            return "str"
        if typ == "integer":
            return "int"
        if typ == "number":
            return "float"
        if typ == "boolean":
            return "bool"
        if typ == "array":
            return f"List[{self.py_type(schema.get('items', {}), owner, field, deps)}]"
        if typ == "object":
            if "properties" in schema:
                nested = owner + pascal(field)
                self.emit_object(nested, schema)
                deps.add(nested)
                return nested
            return "Dict[str, Any]"
        raise ValueError(f"{owner}.{field}: unsupported schema {schema}")

    def emit_object(self, name: str, schema: Schema) -> None:
        if name in self.blocks:
            return
        self.blocks[name] = ""  # reserve (recursion guard)
        deps: Set[str] = set()
        required = set(schema.get("required", []))
        fields: List[Tuple[str, str]] = []
        for prop, prop_schema in schema.get("properties", {}).items():
            typ = self.py_type(prop_schema, name, prop, deps)
            fields.append((prop, typ if prop in required else f"NotRequired[{typ}]"))
        doc = schema.get("description")
        functional = any(not p.isidentifier() or keyword.iskeyword(p) for p, _ in fields)
        if functional:
            body = ", ".join(f'"{p}": {t}' for p, t in fields)
            block = f'{name} = TypedDict("{name}", {{{body}}})\n'
            if doc:
                block = f"# {_one_line(doc)}\n" + block
        else:
            lines = [f"class {name}(TypedDict):"]
            if doc:
                lines.append(f'    """{_docstring(doc)}"""')
                lines.append("")
            lines.extend(f"    {p}: {t}" for p, t in fields)
            if not fields:
                lines.append("    pass")
            block = "\n".join(lines) + "\n"
        self.blocks[name] = block
        self.deps[name] = deps - {name}

    def emit_named_type(self, name: str, schema: Schema) -> None:
        deps: Set[str] = set()
        typ = self.py_type(schema, name, "", deps)
        doc = schema.get("description")
        block = f"{name} = {typ}\n"
        if doc:
            block = f"# {_one_line(doc)}\n" + block
        self.blocks[name] = block
        self.deps[name] = deps

    def emit_schema(self, name: str) -> None:
        schema = self.schemas[name]
        if schema.get("type") == "object" and "properties" in schema:
            self.emit_object(name, schema)
        else:
            self.emit_named_type(name, schema)

    def emit_params(self, op_id: str, op: Dict[str, Any], item: Dict[str, Any]) -> None:
        params = [self._resolve_param(p) for p in [*item.get("parameters", []), *op.get("parameters", [])]]
        query = [p for p in params if p["in"] == "query"]
        if not query:
            return
        properties = {p["name"]: self._query_schema(p.get("schema", {})) for p in query}
        required = [p["name"] for p in query if p.get("required")]
        self.emit_object(pascal(op_id) + "Params", {"type": "object", "properties": properties, "required": required})

    def _query_schema(self, schema: Schema) -> Schema:
        """A ``type: string, format: date-time`` query value is ``Union[str, datetime]``: the SDK also takes a
        timezone-aware ``datetime`` there (``_base.query_value`` sends it in UTC with milliseconds and ``Z``)."""
        if (
            schema.get("type") == "string"
            and schema.get("format") == "date-time"
            and not {"enum", "const"} & set(schema)
        ):
            self.uses_datetime = True
            return {_PY_TYPE: "Union[str, datetime]"}
        return schema

    def _resolve_param(self, param: Dict[str, Any]) -> Dict[str, Any]:
        if "$ref" in param:
            resolved: Dict[str, Any] = self.spec["components"]["parameters"][param["$ref"].split("/")[-1]]
            return resolved
        return param

    def render(self) -> str:
        for name in public_schema_names(self.spec):
            self.emit_schema(name)
        for op_id, _method, _path, op, item in public_operations(self.spec):
            self.emit_params(op_id, op, item)
        ordered: List[str] = []
        done: Set[str] = set()

        def visit(n: str) -> None:
            if n in done:
                return
            done.add(n)
            for d in sorted(self.deps.get(n, ())):
                visit(d)
            ordered.append(n)

        for n in sorted(self.blocks):
            visit(n)
        all_names = "__all__ = [\n" + "".join(f'    "{n}",\n' for n in sorted(ordered)) + "]\n"
        body = "\n\n".join(self.blocks[n].rstrip("\n") + "\n" for n in ordered)
        # Import only the typing names the models use (an unused import would fail the linter).
        candidates = ("Any", "Dict", "List", "Literal", "Optional", "Union")
        typing_names = [t for t in candidates if re.search(r"(?:\[|, |: )Any\b" if t == "Any" else rf"\b{t}\[", body)]
        header = (
            "# AUTO-GENERATED by scripts/gen_models.py from openapi.json - do not edit.\n"
            "# Public surface only: /v1 paths, webhooks and the components they reference.\n"
            "# Responses are plain dicts typed with these TypedDicts.\n\n"
            + ("from datetime import datetime\n" if self.uses_datetime else "")
            + f"from typing import {', '.join(typing_names)}\n\n"
            "from typing_extensions import NotRequired, TypedDict\n\n"
        )
        return header + all_names + "\n\n" + body


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _docstring(text: str) -> str:
    return _one_line(text).replace("\\", "\\\\").replace('"""', '\\"\\"\\"')


def render(spec: Dict[str, Any] | None = None) -> str:
    return Generator(spec if spec is not None else load_spec()).render()


def main() -> int:
    text = render()
    with MODELS_PATH.open("w", encoding="utf-8", newline="\n") as fh:  # Path.write_text has no newline= on 3.9
        fh.write(text)
    sys.stdout.write(f"wrote {MODELS_PATH} ({len(text)} bytes)\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
