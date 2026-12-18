"""Committed generated files are up to date (run `uv run python scripts/gen_models.py`), and the shared vectors
in test-vectors/ are generator output with exactly one copy."""

import base64
import hashlib
import hmac
import json
from pathlib import Path
from typing import List

from .helpers import ROOT, SHARED_ROOT, SIGNATURE_VECTORS, VECTORS_DIR, gen_models

_SHARED = ("signature.json", "client.json", "requests.json")
_SKIP_DIRS = {"node_modules", "dist", "coverage", ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}


def test_models_are_up_to_date() -> None:
    committed = (ROOT / "src" / "atrapa" / "_models.py").read_text(encoding="utf-8")
    assert committed == gen_models.render(), "src/atrapa/_models.py is stale: run `uv run python scripts/gen_models.py`"


def _copies(root: Path) -> List[Path]:
    out: List[Path] = []
    for path in root.iterdir():
        if path.is_dir():
            if path.name not in _SKIP_DIRS and not path.name.startswith(".venv"):
                out.extend(_copies(path))
        elif path.name in _SHARED:
            out.append(path)
    return out


def test_shared_vectors_have_a_single_copy() -> None:
    # One copy of the shared vectors (test-vectors/ under SHARED_ROOT, see gen_models.SHARED_ROOT); a second copy
    # would let the suites drift. The Node.js package is checked too when its source is present.
    assert SHARED_ROOT / "test-vectors" == VECTORS_DIR
    for name in _SHARED:
        assert (VECTORS_DIR / name).is_file(), name
    copies = [path for path in _copies(ROOT) if path.parent != VECTORS_DIR]
    assert copies == [], "the Python SDK must read test-vectors/, not a private copy"
    js = SHARED_ROOT / "js"
    if SHARED_ROOT != ROOT and js.is_dir():
        assert _copies(js) == [], "the Node.js SDK must read test-vectors/, not a private copy"
        js_layout = (js / "scripts" / "layout.mjs").read_text(encoding="utf-8")
        assert "'test-vectors'" in js_layout


def test_signature_json_is_generator_output() -> None:
    # Where the API's source is available, the JS suite regenerates the file with the API's own signing code and
    # compares the text; here the file must at
    # least be exactly what the generator writes (JSON.stringify(_, null, 2) + "\n"), so a hand edit that
    # re-serialises differently fails in both suites.
    text = (VECTORS_DIR / "signature.json").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert text == json.dumps(SIGNATURE_VECTORS, indent=2, ensure_ascii=False) + "\n"
    assert SIGNATURE_VECTORS["generator"] == (
        "generate-signature-vectors.ts (runs next to the API source; not part of the SDK repository)"
    )


def _signed(secret: str, header: str, body: bytes) -> bool:
    """True when one of the header's t values signs the body with one of its v1 values (which t a verifier
    picks when there are several is pinned by the cases themselves, through both SDKs' webhook tests)."""
    parts = [p.strip() for p in header.split(",")]
    times = [p[2:] for p in parts if p.startswith("t=")]
    v1 = [p[3:] for p in parts if p.startswith("v1=")]
    key = secret.encode("utf-8")
    return any(hmac.new(key, t.encode("ascii") + b"." + body, hashlib.sha256).hexdigest() in v1 for t in times)


def test_signature_vectors_are_consistent_hmacs() -> None:
    # Recomputed here with hashlib, independent of both SDKs and of the API: every case the vectors call
    # valid (and every construct case, whose header is always correctly signed) carries a matching v1.
    checked = 0
    for case in SIGNATURE_VECTORS["cases"] + SIGNATURE_VECTORS["construct_cases"]:
        body = base64.b64decode(case["payload_base64"])
        if "payload" in case:
            assert body == case["payload"].encode("utf-8"), case["name"]
        if case in SIGNATURE_VECTORS["cases"] and case["failure"] is not None:
            continue
        assert _signed(case["secret"], case["header"], body), case["name"]
        checked += 1
    assert checked >= 20
