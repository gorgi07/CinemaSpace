from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from cassandra import ConsistencyLevel

from app import events
from app.events import BusinessEvent, ScyllaEventStore


MIDNIGHT = datetime(2026, 12, 17, tzinfo=UTC)
EARLIEST = MIDNIGHT - timedelta(seconds=1)
END = MIDNIGHT + timedelta(seconds=1)


class EventSession:
    def __init__(self) -> None:
        self.rows = []
        self.calls = []

    def execute(self, statement):
        self.calls.append(statement)
        value, bucket, low_at, low_id, high_at, high_id, limit = statement.params
        assert statement.consistency_level == ConsistencyLevel.QUORUM
        order, exclusive_lower = statement.order, statement.exclusive_lower
        selected = []
        for row in self.rows:
            if row.result != value or row.occurred_at.date() != bucket:
                continue
            key = row.occurred_at, row.id
            if (low_at, low_id) <= key < (high_at, high_id):
                if exclusive_lower and key == (low_at, low_id):
                    continue
                selected.append(row)
        selected.sort(key=lambda row: (row.occurred_at, row.id), reverse=order == "desc")
        return selected[:limit]


def _prepared(order, exclusive_lower=False):
    return SimpleNamespace(
        bind=lambda args: SimpleNamespace(params=args, order=order, exclusive_lower=exclusive_lower)
    )


@pytest.fixture
def store(monkeypatch):
    store = ScyllaEventStore(["scylla-1", "scylla-2", "scylla-3"])
    session = EventSession()
    monkeypatch.setattr(store, "connect", lambda: session)
    for order in ["asc", "desc"]:
        for resume in [False, True]:
            store._selects["result", order, resume] = _prepared(order, resume and order == "asc")
    return store, session


@pytest.mark.parametrize("order", ["asc", "desc"])
def test_pagination_across_utc_buckets_and_equal_timestamps(store, order):
    repository, session = store
    expected = [
        BusinessEvent("notification.send", "sent", "1", occurred_at=EARLIEST),
        BusinessEvent("notification.send", "sent", "2", occurred_at=MIDNIGHT, id=UUID(int=1)),
        BusinessEvent("notification.send", "sent", "3", occurred_at=MIDNIGHT, id=UUID(int=2)),
    ]
    session.rows.extend([
        BusinessEvent("notification.send", "sent", "4", occurred_at=EARLIEST - timedelta(milliseconds=1)),
        BusinessEvent("notification.send", "sent", "5", occurred_at=END),
        BusinessEvent("notification.send", "failed", "1", occurred_at=MIDNIGHT),
        *expected,
    ])
    if order == "desc":
        expected.reverse()
    cursor = None
    for index, event in enumerate(expected):
        page = repository.query("result", "sent", EARLIEST, END, limit=1, order=order, cursor=cursor)
        assert page.items == [event]
        assert bool(page.next_cursor) == (index < len(expected) - 1)
        cursor = page.next_cursor


def test_cursor_is_bound_to_query_and_malformed_cursor_is_rejected(store):
    repository, session = store
    session.rows.extend([
        BusinessEvent("notification.send", "sent", "1", occurred_at=MIDNIGHT),
        BusinessEvent("notification.send", "sent", "2", occurred_at=MIDNIGHT),
    ])
    cursor = repository.query("result", "sent", EARLIEST, END, limit=1).next_cursor
    assert cursor
    with pytest.raises(ValueError, match="Invalid cursor"):
        repository.query("result", "failed", EARLIEST, END, cursor=cursor)
    with pytest.raises(ValueError, match="Invalid cursor"):
        repository.query("result", "sent", EARLIEST, END, cursor="!")


def test_sub_millisecond_bounds(store):
    repository, session = store
    event = BusinessEvent("notification.send", "sent", "1", occurred_at=MIDNIGHT)
    session.rows.append(event)
    microsecond = timedelta(microseconds=1)
    assert repository.query("result", "sent", MIDNIGHT - microsecond, MIDNIGHT + microsecond).items == [event]
    assert repository.query("result", "sent", MIDNIGHT + microsecond, MIDNIGHT + 2 * microsecond).items == []
    with pytest.raises(ValueError, match="time zone"):
        repository.query("result", "sent", MIDNIGHT.replace(tzinfo=None), END)


def test_record_uses_one_logged_batch_for_same_event_on_three_projections(monkeypatch):
    class Batch:
        def __init__(self, *, consistency_level):
            self.consistency_level = consistency_level
            self.rows = []

        def add(self, insert, values):
            self.rows.append((insert, values))

    monkeypatch.setattr(events, "BatchStatement", Batch)
    repository = ScyllaEventStore(["scylla-1"])
    execute_calls = []
    monkeypatch.setattr(repository, "connect", lambda: SimpleNamespace(execute=execute_calls.append))
    repository._inserts = list(events.TABLES.values())
    timestamp = datetime(2026, 12, 17, 1, 0, 0, 1234, tzinfo=timezone(timedelta(hours=3)))
    event = BusinessEvent("notification.send", "sent", "1", "5", timestamp, uuid4())
    repository.record(event)
    batch, = execute_calls
    assert batch.consistency_level == ConsistencyLevel.ONE
    normalized = datetime(2026, 12, 16, 22, 0, 0, 1000, tzinfo=UTC)
    expected = ("notification.send", "sent", "1", normalized.date(), normalized, event.id, "5")
    assert batch.rows == [(table, expected) for table in events.TABLES.values()]
