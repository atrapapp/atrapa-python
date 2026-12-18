"""Static types of the public surface. mypy (strict, ``files`` includes ``tests/``) checks this module, so a
regression in the generated types fails ``uv run mypy``: nothing here goes through ``Any`` or ``cast``."""

import asyncio
import datetime
from typing import get_args

from typing_extensions import get_type_hints

from atrapa.types import ListInvoicesParams

from .helpers import Recorder, empty_list, json_response

AFTER = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)


def test_date_time_filters_accept_an_aware_datetime_in_the_types() -> None:
    # With `created_after: str` mypy refuses these calls ("incompatible type datetime; expected str").
    rec = Recorder(json_response(empty_list()))
    rec.sync_client().invoices.list(created_after=AFTER, created_before="2026-12-31T00:00:00Z").page()
    assert dict(rec.last.url.params) == {
        "created_after": "2026-12-01T00:00:00.000Z",
        "created_before": "2026-12-31T00:00:00Z",
    }
    params: ListInvoicesParams = {"created_after": AFTER, "created_before": AFTER, "limit": 5}
    rec.sync_client().invoices.list(**params).page()
    assert rec.last.url.params["created_before"] == "2026-12-01T00:00:00.000Z"

    async def run_async() -> None:
        arec = Recorder(json_response(empty_list()))
        await arec.async_client().invoices.list(created_before=AFTER)
        assert arec.last.url.params["created_before"] == "2026-12-01T00:00:00.000Z"

    asyncio.run(run_async())


def test_generated_date_time_params_are_str_or_datetime() -> None:
    hints = get_type_hints(ListInvoicesParams)
    for name in ("created_after", "created_before"):
        assert set(get_args(hints[name])) == {str, datetime.datetime}, name
