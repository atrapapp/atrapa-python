"""Verify ``Atrapa-Signature`` on event deliveries (mirrors the Atrapa API's own verification).

Header: ``t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>``. Several ``v1`` values
may be present (secret rotation): the delivery is valid when any of them matches. Timestamps more
than ``tolerance`` seconds away from now (past or future) are rejected. Failure codes and parsing are
identical to the JS SDK (shared vectors in ``test-vectors/signature.json`` in the SDK repository).
"""

import hashlib
import hmac
import json
import math
import re
import time
from typing import Any, List, Optional, Sequence, Tuple, Union, cast

from ._errors import SignatureVerificationError, ValidationError
from ._text import js_trim, js_utf8
from .types import AtrapaEvent

SIGNATURE_HEADER = "Atrapa-Signature"
DEFAULT_TOLERANCE = 300

# ASCII digits only: ``\d`` would also accept e.g. Arabic-Indic or full-width digits. fullmatch, not ``$``
# (which also matches before a trailing newline).
_TIMESTAMP = re.compile(r"[0-9]{1,12}")
_SIGNATURE = re.compile(r"[0-9a-f]{64}")

Payload = Union[bytes, bytearray, memoryview, str]
HeaderValue = Union[str, Sequence[str], None]


def _parse(header: Union[str, Sequence[str]]) -> Tuple[Optional[int], List[str]]:
    text = header if isinstance(header, str) else ",".join(header)
    timestamp: Optional[int] = None
    signatures: List[str] = []
    for part in text.split(","):
        key, sep, value = part.partition("=")
        if not sep or not key:  # like the JS SDK: no "=" or nothing before it
            continue
        # JavaScript's trim(), exactly as the Atrapa API and the JS SDK.
        key, value = js_trim(key), js_trim(value)
        if key == "t" and _TIMESTAMP.fullmatch(value):
            timestamp = int(value)  # last valid one wins, as in the Atrapa API
        elif key == "v1" and _SIGNATURE.fullmatch(value):
            signatures.append(value)
    return timestamp, signatures


def _payload_bytes(payload: Payload) -> bytes:
    if isinstance(payload, str):
        # As the JS SDK and the Atrapa API hash a string: a lone surrogate counts as U+FFFD (never UnicodeEncodeError).
        return js_utf8(payload)
    if isinstance(payload, (bytes, bytearray, memoryview)):
        return bytes(payload)
    raise TypeError(
        "payload must be the raw request body (bytes or str), not parsed JSON: "
        "re-serialised JSON does not match the signature."
    )


def _finite_float(value: Any) -> Optional[float]:
    """``value`` as a finite float, or None: a bool, a non-number, NaN, infinity, or an int too large for a float
    (``10**400`` would raise OverflowError in ``math.isfinite``)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _check_tolerance(tolerance: Any) -> float:
    limit = _finite_float(tolerance)
    if limit is None or limit < 0:
        raise ValidationError(
            "Invalid tolerance: expected a finite number >= 0.", code="invalid_tolerance", param="tolerance"
        )
    return limit


def _check_now(now: Any) -> int:
    """The current unix second: ``now`` floored, or the clock (``now=None``, the default).

    NaN / infinity would disable the staleness check; an int beyond the float range is refused the same way.
    """
    if now is None:
        return math.floor(time.time())
    if _finite_float(now) is None:
        raise ValidationError("Invalid now: expected a finite number of unix seconds.", code="invalid_now", param="now")
    seconds: float = now
    return math.floor(seconds)


def _check(payload: Payload, header: HeaderValue, secret: str, tolerance: float, now: Optional[float]) -> Optional[str]:
    """None when valid, else the failure code."""
    body = _payload_bytes(payload)
    if not isinstance(secret, str) or not secret:
        raise TypeError("secret must be the event subscription's signing secret (atrsec_...).")
    limit = _check_tolerance(tolerance)
    current = _check_now(now)
    if header is None:
        return "no_header"
    text = header if isinstance(header, str) else ",".join(header)
    if not js_trim(text):
        return "no_header"
    timestamp, signatures = _parse(text)
    if timestamp is None or not signatures:
        return "malformed"
    if abs(current - timestamp) > limit:
        return "stale"
    expected = hmac.new(js_utf8(secret), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    matched = False
    for candidate in signatures:  # no early exit: compare every candidate
        matched = hmac.compare_digest(expected, candidate) or matched
    return None if matched else "mismatch"


def verify_event_signature(
    payload: Payload,
    header: HeaderValue,
    secret: str,
    tolerance: float = DEFAULT_TOLERANCE,
    *,
    now: Optional[float] = None,
) -> bool:
    """True when ``header`` is a valid, fresh signature of the raw ``payload`` with ``secret``.

    ``tolerance`` (seconds, default 300) must be a finite number >= 0, else ``ValidationError``
    (code ``invalid_tolerance``); ``now`` (unix seconds, tests) must be a finite number, else ``ValidationError``
    (code ``invalid_now``). ``0`` does not disable the check: it means "the same second only".
    """
    return _check(payload, header, secret, tolerance, now) is None


_MESSAGES = {
    "no_header": "Missing Atrapa-Signature header.",
    "malformed": "Malformed Atrapa-Signature header (expected t=<unix seconds>,v1=<hex>).",
    "stale": "Atrapa-Signature timestamp is outside the tolerance window (possible replay).",
    "mismatch": "No signature in Atrapa-Signature matches the payload and secret.",
}


def construct_event(
    payload: Payload,
    header: HeaderValue,
    secret: str,
    tolerance: float = DEFAULT_TOLERANCE,
    *,
    now: Optional[float] = None,
) -> AtrapaEvent:
    """Verify the signature, then parse the event (a union of the event types; narrow on ``event["type"]``).

    Raises ``SignatureVerificationError`` with ``code`` ``no_header`` | ``malformed`` | ``stale`` | ``mismatch``
    | ``invalid_payload`` (the body is not UTF-8 JSON of an object with ``object: "event"``, a string ``id``
    and a string ``type``). Events are delivered at least once: de-duplicate on ``event["id"]``.
    """
    failure = _check(payload, header, secret, tolerance, now)
    if failure is not None:
        raise SignatureVerificationError(_MESSAGES[failure], code=failure)
    try:
        # A str is parsed as it is (like JSON.parse in the JS SDK, lone surrogates included); bytes must be UTF-8.
        event: Any = json.loads(payload if isinstance(payload, str) else _payload_bytes(payload).decode("utf-8"))
    except ValueError:  # includes UnicodeDecodeError
        event = None
    if (
        not isinstance(event, dict)
        or event.get("object") != "event"
        or not isinstance(event.get("id"), str)
        or not isinstance(event.get("type"), str)
    ):
        raise SignatureVerificationError("The signed payload is not an Atrapa event.", code="invalid_payload")
    return cast(AtrapaEvent, event)
