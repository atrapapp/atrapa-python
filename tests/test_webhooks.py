"""Event signature verification against test-vectors/signature.json (produced by the API's own signing code)."""

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, List, Optional

import pytest

from atrapa import (
    DEFAULT_TOLERANCE,
    SIGNATURE_HEADER,
    SignatureVerificationError,
    ValidationError,
    construct_event,
    verify_event_signature,
)
from atrapa.types import AtrapaEvent

from .helpers import REQUEST_VECTORS, SIGNATURE_VECTORS, SPEC, assert_valid

CASES: List[Dict[str, Any]] = SIGNATURE_VECTORS["cases"]
SECRET = "atrsec_unit_test_secret_not_real"


def sign(payload: str, t: int, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), f"{t}.{payload}".encode(), hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


def test_vectors_were_generated_by_the_api() -> None:
    assert "the Atrapa API's own signing code" in SIGNATURE_VECTORS["description"]
    assert SIGNATURE_VECTORS["generator"] == (
        "generate-signature-vectors.ts (runs next to the API source; not part of the SDK repository)"
    )
    assert len(CASES) >= 20
    assert any(c["expected"] for c in CASES)
    assert any(not c["expected"] for c in CASES)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
@pytest.mark.parametrize("form", ["str", "bytes", "bytearray", "memoryview"])
def test_shared_vectors(case: Dict[str, Any], form: str) -> None:
    raw: bytes = case["payload"].encode("utf-8")
    payload: Any = {
        "str": case["payload"],
        "bytes": raw,
        "bytearray": bytearray(raw),
        "memoryview": memoryview(raw),
    }[form]
    result = verify_event_signature(payload, case["header"], case["secret"], case["tolerance"], now=case["now"])
    assert result is case["expected"]


def _outcome(
    payload: Any, header: Any, secret: str, tolerance: Any = DEFAULT_TOLERANCE, now: Any = None
) -> Optional[str]:
    """None when construct_event returns the event, else the SignatureVerificationError code."""
    try:
        construct_event(payload, header, secret, tolerance, now=now)
    except SignatureVerificationError as exc:
        return exc.code
    return None


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_shared_vectors_failure_codes(case: Dict[str, Any]) -> None:
    """Same failure code as the JS SDK for every case."""
    raw = base64.b64decode(case["payload_base64"])
    assert _outcome(raw, case["header"], case["secret"], case["tolerance"], case["now"]) == case["failure"]


STRING_CASES: List[Dict[str, Any]] = SIGNATURE_VECTORS["string_payload_cases"]


def _from_pieces(pieces: List[Any]) -> str:
    return "".join(chr(p) if isinstance(p, int) else p for p in pieces)


@pytest.mark.parametrize("case", STRING_CASES, ids=[c["name"] for c in STRING_CASES])
def test_string_payloads_with_surrogates(case: Dict[str, Any]) -> None:
    """Lone surrogates get the normal answer (True / mismatch) as in JS, never UnicodeEncodeError."""
    secret = _from_pieces(case["secret_pieces"])
    payload = _from_pieces(case["payload_pieces"])
    args = (case["header"], secret, case["tolerance"])
    assert verify_event_signature(payload, *args, now=case["now"]) is case["expected"]
    raw = base64.b64decode(case["payload_base64"])
    assert verify_event_signature(raw, *args, now=case["now"]) is case["expected"]
    assert _outcome(payload, *args, now=case["now"]) == case["failure"]


CONSTRUCT_CASES: List[Dict[str, Any]] = SIGNATURE_VECTORS["construct_cases"]


@pytest.mark.parametrize("case", CONSTRUCT_CASES, ids=[c["name"] for c in CONSTRUCT_CASES])
def test_construct_event_structural_checks(case: Dict[str, Any]) -> None:
    raw = base64.b64decode(case["payload_base64"])
    assert verify_event_signature(raw, case["header"], case["secret"], now=case["now"])
    assert _outcome(raw, case["header"], case["secret"], now=case["now"]) == case["failure"]


TOLERANCE_CASES: List[Dict[str, Any]] = SIGNATURE_VECTORS["tolerance_cases"]


@pytest.mark.parametrize("case", TOLERANCE_CASES, ids=[str(c["tolerance"]) for c in TOLERANCE_CASES])
def test_tolerance_must_be_finite_and_non_negative(case: Dict[str, Any]) -> None:
    valid = next(c for c in CASES if c["name"] == "valid")
    tolerance = float(case["tolerance"]) if isinstance(case["tolerance"], str) else case["tolerance"]
    if case["valid"]:
        assert verify_event_signature(valid["payload"], valid["header"], valid["secret"], tolerance, now=valid["now"])
        return
    for fn in (verify_event_signature, construct_event):
        with pytest.raises(ValidationError) as info:
            fn(valid["payload"], valid["header"], valid["secret"], tolerance, now=valid["now"])
        assert info.value.code == "invalid_tolerance"


NOW_CASES: List[Dict[str, Any]] = SIGNATURE_VECTORS["now_cases"]


@pytest.mark.parametrize("case", NOW_CASES, ids=[str(c["now"]) for c in NOW_CASES])
def test_now_must_be_finite(case: Dict[str, Any]) -> None:
    """NaN / infinity would disable the staleness check; same error and code as the JS SDK."""
    valid = next(c for c in CASES if c["name"] == "valid")
    now = float(case["now"]) if isinstance(case["now"], str) else case["now"]
    if case["valid"]:
        assert verify_event_signature(valid["payload"], valid["header"], valid["secret"], now=now)
        return
    stale_header = sign(valid["payload"], 1_000_000_000, valid["secret"])
    for fn, header in (
        (verify_event_signature, valid["header"]),
        (construct_event, valid["header"]),
        (verify_event_signature, stale_header),
    ):
        with pytest.raises(ValidationError) as info:
            fn(valid["payload"], header, valid["secret"], now=now)
        assert info.value.code == "invalid_now"
        assert info.value.param == "now"


def test_now_rejects_non_numbers() -> None:
    valid = next(c for c in CASES if c["name"] == "valid")
    for bad in ("1765792800", True):
        with pytest.raises(ValidationError):
            verify_event_signature(valid["payload"], valid["header"], valid["secret"], now=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("huge", [10**400, -(10**400)], ids=["plus_10_pow_400", "minus_10_pow_400"])
def test_now_and_tolerance_beyond_the_float_range_are_validation_errors(huge: int) -> None:
    """An int too large for a float used to raise OverflowError from math.isfinite."""
    valid = next(c for c in CASES if c["name"] == "valid")
    for fn in (verify_event_signature, construct_event):
        with pytest.raises(ValidationError) as info:
            fn(valid["payload"], valid["header"], valid["secret"], now=huge)
        assert info.value.code == "invalid_now"
        with pytest.raises(ValidationError) as info:
            fn(valid["payload"], valid["header"], valid["secret"], huge, now=valid["now"])
        assert info.value.code == "invalid_tolerance"
    # A large int that still fits a float is a valid number (stale here, not an error).
    assert not verify_event_signature(valid["payload"], valid["header"], valid["secret"], now=10**300)


def test_tolerance_rejects_non_numbers() -> None:
    valid = next(c for c in CASES if c["name"] == "valid")
    for bad in ("5", True, None):
        with pytest.raises(ValidationError):
            verify_event_signature(valid["payload"], valid["header"], valid["secret"], bad, now=valid["now"])  # type: ignore[arg-type]


def test_header_constant_and_default_tolerance() -> None:
    assert SIGNATURE_HEADER == "Atrapa-Signature"
    assert DEFAULT_TOLERANCE == 300
    payload = '{"object":"event"}'
    now = int(time.time())
    assert verify_event_signature(payload, sign(payload, now - 299), SECRET)
    assert not verify_event_signature(payload, sign(payload, now - 400), SECRET)


def _code(payload: Any, header: Optional[Any], now: int = 1_000) -> str:
    with pytest.raises(SignatureVerificationError) as info:
        construct_event(payload, header, SECRET, now=now)
    assert info.value.code is not None
    return info.value.code


def test_construct_event_failure_codes() -> None:
    event = json.dumps({"id": "evt_1", "object": "event", "type": "event.test", "data": {}})
    assert _code(event, None) == "no_header"
    assert _code(event, "  ") == "no_header"
    assert _code(event, "t=abc,v1=zz") == "malformed"
    assert _code(event, sign(event, 1)) == "stale"
    assert _code(event, sign(event, 1_000, secret="other")) == "mismatch"
    not_event = json.dumps({"object": "invoice"})
    assert _code(not_event, sign(not_event, 1_000)) == "invalid_payload"
    not_json = "not json"
    assert _code(not_json, sign(not_json, 1_000)) == "invalid_payload"
    no_type = json.dumps({"object": "event"})
    assert _code(no_type, sign(no_type, 1_000)) == "invalid_payload"


def test_header_given_as_list_of_values() -> None:
    payload = '{"a":1}'
    good = sign(payload, 1_000)
    t_part, v_part = good.split(",")
    assert verify_event_signature(payload, [t_part, v_part], SECRET, now=1_000)
    assert verify_event_signature(payload, ["v1=" + "0" * 64, good], SECRET, now=1_000)


def test_rejects_parsed_json_and_empty_secret() -> None:
    with pytest.raises(TypeError, match="raw request body"):
        verify_event_signature({"object": "event"}, "t=1,v1=" + "0" * 64, SECRET)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="secret"):
        verify_event_signature("{}", "t=1,v1=" + "0" * 64, "")


def test_unicode_body_bytes_and_str_agree() -> None:
    payload = json.dumps(
        {"id": "evt_1", "object": "event", "type": "event.test", "data": {"message": "Factura nº 7 — 121 €"}},
        ensure_ascii=False,
    )
    header = sign(payload, 1_000)
    assert construct_event(payload.encode("utf-8"), header, SECRET, now=1_000)["type"] == "event.test"
    assert construct_event(payload, header, SECRET, now=1_000)["type"] == "event.test"


def _examples() -> Dict[str, Dict[str, Any]]:
    ops = {o["operation_id"]: o for o in REQUEST_VECTORS["operations"]}
    conn = ops["getConnection"]["response"]["body"]
    inv = ops["getInvoice"]["response"]["body"]

    def env(type_: str, data: Any, user_id: Optional[str] = conn["user_id"]) -> Dict[str, Any]:
        return {
            "id": "evt_0123456789abcdef0123456789abcdef",
            "object": "event",
            "type": type_,
            "api_version": "2026-12-15",
            "created_at": "2026-12-15T10:00:00Z",
            "user_id": user_id,
            "data": data,
        }

    return {
        "connection.connected": env("connection.connected", {"connection": conn}),
        "connection.disconnected": env(
            "connection.disconnected", {"connection": {**conn, "status": "needs_reconnect"}}
        ),
        "connection.sync_completed": env("connection.sync_completed", {"connection": conn, "initial": True}),
        "invoice.extracted": env(
            "invoice.extracted", {"invoice": {**inv, "details_status": "pending", "details": None}}
        ),
        "invoice.details_ready": env("invoice.details_ready", {"invoice": inv}),
        "usage.limit_reached": env(
            "usage.limit_reached",
            {"month": "2026-12", "invoices": 100, "free_allowance": 100, "sync_blocked": True},
            None,
        ),
        "event.test": env("event.test", {"message": "This is a test event from Atrapa."}, None),
    }


def test_examples_cover_every_webhook_and_event_type() -> None:
    assert sorted(_examples()) == sorted(SPEC["webhooks"])
    assert sorted(_examples()) == sorted(SPEC["components"]["schemas"]["EventType"]["enum"])


@pytest.mark.parametrize("event_type", sorted(_examples()))
def test_example_events_validate_and_round_trip(event_type: str) -> None:
    example = _examples()[event_type]
    ref = SPEC["webhooks"][event_type]["post"]["requestBody"]["content"]["application/json"]["schema"]["$ref"]
    assert_valid(ref, example)
    payload = json.dumps(example)
    event: AtrapaEvent = construct_event(payload, sign(payload, 1_000), SECRET, now=1_000)
    assert event == example
    if event["type"] == "connection.disconnected":
        assert event["data"]["connection"]["status"] == "needs_reconnect"  # narrowed: Event_ConnectionDisconnected
    elif event["type"] == "connection.sync_completed":
        assert event["data"].get("initial") is True  # narrowed: Event_ConnectionSyncCompleted
    elif event["type"] == "invoice.details_ready":
        assert event["data"]["invoice"]["id"].startswith("inv_")  # narrowed: Event_InvoiceDetailsReady
    elif event["type"] == "usage.limit_reached":
        assert event["data"]["free_allowance"] == 100
    elif event["type"] == "event.test":
        assert event["data"]["message"]
