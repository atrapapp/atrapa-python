"""One entry per public operation of the API description (openapi.json in the SDK repository).

``tests/test_parity.py`` asserts this table, the client's methods, openapi.json, the JS SDK's method
list and ``test-vectors/requests.json`` all agree (one method per operation, nothing extra).
"""

from typing import Dict, NamedTuple


class Operation(NamedTuple):
    method: str
    path: str
    """Path as written in openapi.json (relative to the server URL, starts with /v1)."""
    sdk: str
    """Dotted method name on the client, e.g. ``users.destinations.list``."""


OPERATIONS: Dict[str, Operation] = {
    "createConnectSession": Operation("POST", "/v1/connect/sessions", "connect_sessions.create"),
    "listPlatforms": Operation("GET", "/v1/platforms", "platforms.list"),
    "listUsers": Operation("GET", "/v1/users", "users.list"),
    "getUser": Operation("GET", "/v1/users/{user_id}", "users.get"),
    "deleteUser": Operation("DELETE", "/v1/users/{user_id}", "users.delete"),
    "disableUser": Operation("POST", "/v1/users/{user_id}/disable", "users.disable"),
    "enableUser": Operation("POST", "/v1/users/{user_id}/enable", "users.enable"),
    "listUserDestinations": Operation("GET", "/v1/users/{user_id}/destinations", "users.destinations.list"),
    "createUserDestination": Operation("POST", "/v1/users/{user_id}/destinations", "users.destinations.create"),
    "deleteUserDestination": Operation(
        "DELETE", "/v1/users/{user_id}/destinations/{destination_id}", "users.destinations.delete"
    ),
    "listConnections": Operation("GET", "/v1/connections", "connections.list"),
    "getConnection": Operation("GET", "/v1/connections/{connection_id}", "connections.get"),
    "deleteConnection": Operation("DELETE", "/v1/connections/{connection_id}", "connections.delete"),
    "syncConnection": Operation("POST", "/v1/connections/{connection_id}/sync", "connections.sync"),
    "disableConnection": Operation("POST", "/v1/connections/{connection_id}/disable", "connections.disable"),
    "enableConnection": Operation("POST", "/v1/connections/{connection_id}/enable", "connections.enable"),
    "listInvoices": Operation("GET", "/v1/invoices", "invoices.list"),
    "getInvoice": Operation("GET", "/v1/invoices/{invoice_id}", "invoices.get"),
    "getInvoiceFile": Operation("GET", "/v1/invoices/{invoice_id}/file", "invoices.file"),
    "listEventSubscriptions": Operation("GET", "/v1/event-subscriptions", "event_subscriptions.list"),
    "createEventSubscription": Operation("POST", "/v1/event-subscriptions", "event_subscriptions.create"),
    "deleteEventSubscription": Operation(
        "DELETE", "/v1/event-subscriptions/{subscription_id}", "event_subscriptions.delete"
    ),
    "testEventSubscription": Operation(
        "POST", "/v1/event-subscriptions/{subscription_id}/test", "event_subscriptions.test"
    ),
    "listEvents": Operation("GET", "/v1/events", "events.list"),
    "getEvent": Operation("GET", "/v1/events/{event_id}", "events.get"),
    "resendEvent": Operation("POST", "/v1/events/{event_id}/resend", "events.resend"),
    "getUsage": Operation("GET", "/v1/usage", "usage.get"),
}
