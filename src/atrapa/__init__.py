"""Official Python SDK for the Atrapa API (server-side only).

>>> from atrapa import Atrapa
>>> atrapa = Atrapa()  # reads ATRAPA_API_KEY
"""

from ._base import DEFAULT_BASE_URL, DEFAULT_MAX_RETRIES, DEFAULT_MAX_RETRY_TIME, DEFAULT_TIMEOUT
from ._client import AsyncAtrapa, Atrapa
from ._errors import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AtrapaError,
    AuthenticationError,
    ConflictError,
    IdempotencyError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServiceUnavailableError,
    SignatureVerificationError,
    ValidationError,
)
from ._operations import OPERATIONS, Operation
from ._pagination import AsyncPager, SyncPager
from ._version import __version__
from .webhooks import DEFAULT_TOLERANCE, SIGNATURE_HEADER, construct_event, verify_event_signature

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_MAX_RETRY_TIME",
    "DEFAULT_TIMEOUT",
    "DEFAULT_TOLERANCE",
    "OPERATIONS",
    "SIGNATURE_HEADER",
    "APIConnectionError",
    "APIError",
    "APITimeoutError",
    "AsyncAtrapa",
    "AsyncPager",
    "Atrapa",
    "AtrapaError",
    "AuthenticationError",
    "ConflictError",
    "IdempotencyError",
    "InvalidRequestError",
    "NotFoundError",
    "Operation",
    "PermissionDeniedError",
    "RateLimitError",
    "ServiceUnavailableError",
    "SignatureVerificationError",
    "SyncPager",
    "ValidationError",
    "__version__",
    "construct_event",
    "verify_event_signature",
]
