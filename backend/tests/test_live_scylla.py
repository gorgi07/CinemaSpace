"""Run with SCYLLA_LIVE=1 in the API container."""
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cassandra import ConsistencyLevel

from app.events import BusinessEvent, ScyllaEventStore


@pytest.mark.skipif(os.getenv("SCYLLA_LIVE") != "1", reason="requires three live replicas")
def test_midnight_and_identical_milliseconds():
    store = ScyllaEventStore(os.environ["SCYLLA_CONTACT_POINTS"].split(","),
                             keyspace="cinema_lab_experiment")
    midnight = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    ms = timedelta(milliseconds=1)
    result = uuid4().hex
    events = [BusinessEvent("test", result, "test", occurred_at=midnight + i * ms)
              for i in (-2, -1, 0, 0, 0, 1)]
    try:
        for event in events:
            store.record(event, consistency=ConsistencyLevel.ALL)
        for order in ("asc", "desc"):
            seen = []
            cursor = None
            for _ in range(5):
                page = store.query("result", result, midnight - ms, midnight + ms,
                                   order=order, limit=1, cursor=cursor)
                seen.extend(page.items)
                cursor = page.next_cursor
                if not cursor:
                    break
            assert cursor is None
            assert seen == sorted(events[1:-1], key=lambda x: (x.occurred_at, x.id),
                                  reverse=order == "desc")
    finally:
        store.close()
