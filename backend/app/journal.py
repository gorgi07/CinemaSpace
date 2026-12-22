"""Queue business outcomes separately from SMTP and booking side effects."""
import asyncio
import logging
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from typing import Literal

from app.events import BusinessEvent, Dimension, EventPage, ScyllaEventStore
from app.security import admin_user

log = logging.getLogger(__name__)
STREAM = "journal:pending"
router = APIRouter()


async def publish(redis, operation, user_id, resource_id, result="success"):
    event = BusinessEvent(operation, result, str(user_id), str(resource_id))
    try:
        await redis.xadd(STREAM, {
            "id": str(event.id), "occurred_at": event.occurred_at.isoformat(),
            "operation": operation, "result": result,
            "user_id": event.user_id, "resource_id": event.resource_id,
        })
    except Exception:
        log.exception("Could not enqueue event %s for %s", event.id, operation)


async def deliver(redis, store: ScyllaEventStore):
    # Replaying the same UUID and timestamp updates the same three rows.
    while True:
        try:
            rows = await redis.xread({STREAM: "0-0"}, count=50, block=1000)
            for _, entries in rows:
                for key, fields in entries:
                    try:
                        event = BusinessEvent(
                            operation=fields["operation"], result=fields["result"],
                            user_id=fields["user_id"], resource_id=fields["resource_id"],
                            id=UUID(fields["id"]), occurred_at=datetime.fromisoformat(fields["occurred_at"]),
                        )
                        if event.occurred_at.tzinfo is None:
                            raise ValueError("Missing timezone")
                    except (KeyError, ValueError):
                        log.exception("Moving malformed event %s to journal:invalid", key)
                        async with redis.pipeline(transaction=True) as pipe:
                            pipe.xadd("journal:invalid", fields)
                            pipe.xdel(STREAM, key)
                            await pipe.execute()
                        continue
                    await asyncio.to_thread(store.record, event)
                    await redis.xdel(STREAM, key)
        except Exception:
            log.exception("Event delivery failed, retrying in 3 seconds")
            await asyncio.sleep(3)


@router.get("/admin/events", dependencies=[Depends(admin_user)])
async def events(
    request: Request, dimension: Dimension, value: str, start: datetime, end: datetime,
    order: Literal["asc", "desc"] = "desc", limit: int = Query(50, ge=1, le=100),
    cursor: str | None = Query(None, max_length=4096),
) -> EventPage:
    if not value.strip() or len(value) > 100:
        raise HTTPException(422, "Укажите значение фильтра длиной до 100 символов")
    try:
        return await asyncio.to_thread(
            request.app.state.events.query, dimension, value, start, end,
            order=order, limit=limit, cursor=cursor,
        )
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        log.exception("ScyllaDB query failed")
        raise HTTPException(503, "Журнал событий временно недоступен") from exc
