"""ScyllaDB projections for the business event journal."""

import base64
import binascii
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from cassandra import ConsistencyLevel
from cassandra.cluster import Cluster, ExecutionProfile, EXEC_PROFILE_DEFAULT, Session
from cassandra.policies import DCAwareRoundRobinPolicy, FallthroughRetryPolicy, TokenAwarePolicy
from cassandra.query import BatchStatement, PreparedStatement


Dimension = Literal["result", "operation", "user_id"]
TABLES = {
    "result": "events_by_result",
    "operation": "events_by_operation",
    "user_id": "events_by_user_id",
}
_COLUMNS = "operation, result, user_id, bucket, occurred_at, id, resource_id"
_MIN_ID = UUID(int=0)
_DAY = timedelta(days=1)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An explicit time zone is required")
    return value.astimezone(UTC)


def _millisecond_ceiling(value: datetime) -> datetime:
    return value + timedelta(microseconds=(-value.microsecond) % 1000)


@dataclass(frozen=True)
class BusinessEvent:
    operation: str
    result: str
    user_id: str
    resource_id: str = ""
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True)
class EventPage:
    items: list[BusinessEvent]
    next_cursor: str | None


def _encode_cursor(scope: list[str], event: BusinessEvent) -> str:
    data = json.dumps([scope, event.occurred_at.isoformat(), str(event.id)])
    return base64.urlsafe_b64encode(data.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str, scope: list[str]) -> tuple[datetime, UUID]:
    try:
        if len(cursor) > 4096:
            raise ValueError("Cursor is too long")
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        actual_scope, timestamp, event_id = json.loads(raw)
        if actual_scope != scope:
            raise ValueError("Cursor belongs to a different query")
        return _utc(datetime.fromisoformat(timestamp)), UUID(event_id)
    except (ValueError, TypeError, AttributeError, OverflowError, binascii.Error) as exc:
        raise ValueError("Invalid cursor for this query") from exc


class ScyllaEventStore:
    def __init__(
        self, contact_points: Sequence[str], *, port: int = 9042, keyspace: str = "cinema_events"
    ) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", keyspace):
            raise ValueError("Invalid ScyllaDB keyspace name")
        self._contact_points = list(contact_points)
        self._port = port
        self._keyspace = keyspace
        self._lock = Lock()
        self._cluster: Cluster | None = None
        self._session: Session | None = None
        self._inserts: list[PreparedStatement] = []
        self._selects: dict[tuple[str, str, bool], PreparedStatement] = {}

    def connect(self) -> Session:
        with self._lock:
            if self._session is not None:
                # The driver reconnects to lost nodes once a session exists.
                return self._session

            cluster = Cluster(
                contact_points=self._contact_points,
                port=self._port,
                protocol_version=4,
                execution_profiles={
                    EXEC_PROFILE_DEFAULT: ExecutionProfile(
                        load_balancing_policy=TokenAwarePolicy(DCAwareRoundRobinPolicy(local_dc="datacenter1")),
                        retry_policy=FallthroughRetryPolicy(),
                        request_timeout=5,
                    )
                },
            )
            try:
                session = cluster.connect()
                session.execute(
                    f"CREATE KEYSPACE IF NOT EXISTS {self._keyspace} WITH replication = "
                    "{'class': 'NetworkTopologyStrategy', 'datacenter1': 3}"
                )
                session.set_keyspace(self._keyspace)
                inserts = []
                selects = {}
                for dimension, table in TABLES.items():
                    session.execute(
                        f"""CREATE TABLE IF NOT EXISTS {table} (
                            operation text, result text, user_id text, bucket date,
                            occurred_at timestamp, id uuid, resource_id text,
                            PRIMARY KEY (({dimension}, bucket), occurred_at, id)
                        ) WITH CLUSTERING ORDER BY (occurred_at DESC, id DESC)"""
                    )
                    inserts.append(session.prepare(f"INSERT INTO {table} ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)"))
                    for order in ("asc", "desc"):
                        for resume in (False, True):
                            lower = ">" if resume and order == "asc" else ">="
                            selects[dimension, order, resume] = session.prepare(
                                f"""SELECT {_COLUMNS} FROM {table}
                                    WHERE {dimension} = ? AND bucket = ?
                                      AND (occurred_at, id) {lower} (?, ?)
                                      AND (occurred_at, id) < (?, ?)
                                    ORDER BY occurred_at {order}, id {order} LIMIT ?"""
                            )
            except Exception:
                cluster.shutdown()
                raise
            self._cluster = cluster
            self._session = session
            self._inserts = inserts
            self._selects = selects
            return session

    def close(self) -> None:
        with self._lock:
            if self._cluster is not None:
                self._cluster.shutdown()
                self._cluster = None
                self._session = None

    def record(self, event: BusinessEvent, *, consistency: int = ConsistencyLevel.ONE) -> None:
        occurred_at = _utc(event.occurred_at)
        occurred_at = occurred_at.replace(microsecond=occurred_at.microsecond // 1000 * 1000)
        values = (
            event.operation, event.result, str(event.user_id), occurred_at.date(),
            occurred_at, event.id, str(event.resource_id),
        )
        session = self.connect()
        batch = BatchStatement(consistency_level=consistency)
        for insert in self._inserts:
            batch.add(insert, values)
        session.execute(batch)

    def query(
        self, dimension: Dimension, value: str, start: datetime, end: datetime, *,
        limit: int = 50, order: Literal["asc", "desc"] = "desc", cursor: str | None = None,
        consistency: int = ConsistencyLevel.QUORUM,
    ) -> EventPage:
        if dimension not in TABLES or order not in ("asc", "desc") or not 1 <= limit <= 500:
            raise ValueError("Invalid dimension, sort direction or page size")
        value = str(value)
        start, end = _utc(start), _utc(end)
        if end <= start or end - start > 31 * _DAY:
            raise ValueError("The period must be positive and at most 31 days")
        scope = [dimension, value, start.isoformat(), end.isoformat(), order]
        position = _decode_cursor(cursor, scope) if cursor is not None else None
        if position is not None and not start <= position[0] < end:
            raise ValueError("Cursor position is outside the period")
        try:
            start, end = _millisecond_ceiling(start), _millisecond_ceiling(end)
        except OverflowError as exc:
            raise ValueError("The period exceeds the supported date range") from exc
        if start >= end:
            return EventPage([], None)

        oldest = start.date()
        newest = (end - timedelta(milliseconds=1)).date()
        step = 1 if order == "asc" else -1
        first = position[0].date() if position is not None else (oldest if step == 1 else newest)
        last = newest if step == 1 else oldest
        session = self.connect()
        items = []
        for offset in range(0, (last - first).days + step, step):
            bucket = first + timedelta(days=offset)
            lower, upper = (start, _MIN_ID), (end, _MIN_ID)
            resume = position is not None and bucket == position[0].date()
            if resume:
                if step == 1:
                    lower = position
                else:
                    upper = position
            statement = self._selects[dimension, order, resume].bind(
                (value, bucket, *lower, *upper, limit + 1 - len(items))
            )
            statement.consistency_level = consistency
            for row in session.execute(statement):
                items.append(BusinessEvent(
                    operation=row.operation, result=row.result, user_id=row.user_id,
                    resource_id=row.resource_id, occurred_at=row.occurred_at.replace(tzinfo=UTC), id=row.id,
                ))
            if len(items) > limit:
                return EventPage(items[:limit], _encode_cursor(scope, items[limit - 1]))
        return EventPage(items, None)
