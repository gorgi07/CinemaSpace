import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app import journal, notifications


@pytest.mark.asyncio
async def test_failed_smtp_records_failure_without_mail_content(monkeypatch):
    redis = AsyncMock()
    store = Mock()
    store.create.return_value = ({"id": "test-note"}, True)
    store.modify.return_value = {"id": "test-note", "status": "failed"}
    monkeypatch.setattr(notifications, "send_mail", AsyncMock(side_effect=OSError()))
    user = SimpleNamespace(id=42, email="client@example.org")
    note = await notifications.dispatch(None, redis, user, "general", "secret", "private", store=store)
    assert note["status"] == "failed"
    stream, data = redis.xadd.await_args.args
    assert stream == journal.STREAM
    assert data["result"] == "failure"
    assert data["operation"] == "notification.send"
    assert data["user_id"] == "42" and data["resource_id"] == "test-note"
    assert set(data) == {"operation", "user_id", "resource_id", "result", "occurred_at", "id"}


@pytest.mark.asyncio
async def test_replay_preserves_identity_and_acknowledges_after_success(monkeypatch):
    redis = AsyncMock()
    await journal.publish(redis, "booking.confirm", 42, 123)
    stream, data = redis.xadd.await_args.args
    batch = [(stream, [("1-0", data)])]
    redis.xread.side_effect = [batch, batch, asyncio.CancelledError()]
    store = Mock()
    store.record.side_effect = [TimeoutError(), None]
    monkeypatch.setattr(journal.asyncio, "sleep", AsyncMock())
    with pytest.raises(asyncio.CancelledError):
        await journal.deliver(redis, store)
    assert store.record.call_count == 2
    assert store.record.call_args_list[0] == store.record.call_args_list[1]
    redis.xdel.assert_awaited_once_with(stream, "1-0")
