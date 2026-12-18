"""Public types: the generated API models plus SDK-only shapes."""

from typing import Optional, Union

from typing_extensions import TypedDict

from ._models import *  # noqa: F403 - re-export every generated model
from ._models import Event, EventSubscription, EventSubscriptionWithSecret
from ._models import __all__ as _models_all


class InvoiceFile(TypedDict):
    """Result of ``invoices.file()``: a signed URL of the file (valid 1 hour) and when it expires.

    ``expires_at`` is None only when the API answered with a redirect instead of JSON (the SDK then returns
    its ``Location``). Download the file with a plain HTTP GET that does NOT carry your API key.
    """

    url: str
    expires_at: Optional[str]


EventSubscriptionCreateResult = Union[EventSubscriptionWithSecret, EventSubscription]
"""Result of ``event_subscriptions.create()``: with ``secret`` when the subscription was created, WITHOUT it
when the API replayed an earlier request with the same ``Idempotency-Key`` (the secret is shown once only).
Check ``"secret" in result``."""

AtrapaEvent = Event
"""What ``construct_event()`` returns: a union of the event types, narrow on ``event["type"]``."""

__all__ = [*_models_all, "AtrapaEvent", "EventSubscriptionCreateResult", "InvoiceFile"]
