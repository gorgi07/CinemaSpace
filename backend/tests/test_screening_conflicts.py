"""Exercise schedule mutations against PostgreSQL with SCHEDULE_LIVE=1."""
import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.config import settings
from app.main import MovieBody, SessionBody, admin_screening, admin_update_movie
from app.models import Base, Hall, Movie, Screening


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.getenv("SCHEDULE_LIVE") != "1", reason="requires PostgreSQL"),
]

START = (datetime.now(UTC) + timedelta(days=14)).replace(
    hour=19, minute=0, second=0, microsecond=0,
)


@pytest_asyncio.fixture
async def schedule_db():
    schema = f"test_schedule_{uuid4().hex}"
    engine = create_async_engine(
        settings.database_url, connect_args={"server_settings": {"search_path": schema}},
    )
    created = False
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
        created = True
        async with engine.begin() as conn:
            assert await conn.scalar(select(func.current_schema())) == schema
            await conn.run_sync(Base.metadata.create_all)

        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            db.add_all([
                Hall(id=1, name="First hall", rows=5, seats_per_row=8),
                Hall(id=2, name="Second hall", rows=5, seats_per_row=8),
                Movie(id=1, title="Two hours", duration_min=120, genre="Drama", description=""),
                Movie(id=2, title="One hour", duration_min=60, genre="Drama", description=""),
                Movie(id=3, title="Three hours", duration_min=180, genre="Drama", description=""),
            ])
            await db.commit()
        yield sessions
    finally:
        try:
            if created:
                async with engine.begin() as conn:
                    await conn.execute(DropSchema(schema, cascade=True))
        finally:
            await engine.dispose()


async def add_screening(sessions, movie_id, start=START, hall_id=1):
    async with sessions() as db:
        return await admin_screening(
            SessionBody(movie_id=movie_id, hall_id=hall_id, start_at=start, price_cents=65000),
            db=db,
        )


async def change_duration(sessions, movie_id, minutes):
    async with sessions() as db:
        return await admin_update_movie(
            movie_id, MovieBody(title="Updated", duration_min=minutes), db=db,
        )


async def screening_count(sessions):
    async with sessions() as db:
        return await db.scalar(select(func.count()).select_from(Screening))


@pytest.mark.parametrize(
    ("movie_id", "offset"),
    [(1, -60), (1, 60), (2, 30), (3, -30), (2, 0)],
    ids=["overlap-left", "overlap-right", "contained", "contains", "same-start"],
)
async def test_rejects_overlaps(schedule_db, movie_id, offset):
    await add_screening(schedule_db, 1)

    with pytest.raises(HTTPException) as conflict:
        await add_screening(schedule_db, movie_id, START + timedelta(minutes=offset))

    assert conflict.value.status_code == 409
    assert await screening_count(schedule_db) == 1


async def test_accepts_adjacent_screenings_and_parallel_halls(schedule_db):
    await add_screening(schedule_db, 1)

    previous = await add_screening(schedule_db, 2, START - timedelta(hours=1))
    following = await add_screening(schedule_db, 2, START + timedelta(hours=2))
    parallel = await add_screening(schedule_db, 1, START, hall_id=2)

    assert len({previous["id"], following["id"], parallel["id"]}) == 3
    assert await screening_count(schedule_db) == 4


async def test_rejects_overlap_across_midnight(schedule_db):
    night = START.replace(hour=23, minute=30)
    await add_screening(schedule_db, 1, night)

    with pytest.raises(HTTPException) as conflict:
        await add_screening(schedule_db, 2, night + timedelta(minutes=31))

    assert conflict.value.status_code == 409
    await add_screening(schedule_db, 2, night + timedelta(hours=2))
    assert await screening_count(schedule_db) == 2


async def test_only_one_concurrent_insert_succeeds(schedule_db):
    first_ready, second_ready = asyncio.Event(), asyncio.Event()

    async def insert(offset, ready, other):
        async with schedule_db() as db:
            await db.execute(select(1))
            ready.set()
            await other.wait()
            return await admin_screening(
                SessionBody(movie_id=1, hall_id=1, start_at=START + timedelta(minutes=offset),
                            price_cents=65000),
                db=db,
            )

    results = await asyncio.wait_for(asyncio.gather(
        insert(0, first_ready, second_ready),
        insert(30, second_ready, first_ready),
        return_exceptions=True,
    ), timeout=10)

    assert sum(isinstance(result, dict) for result in results) == 1, results
    failures = [result for result in results if isinstance(result, BaseException)]
    assert len(failures) == 1 and isinstance(failures[0], HTTPException), results
    assert failures[0].status_code == 409
    assert await screening_count(schedule_db) == 1


async def test_rejects_duration_increase_that_creates_overlap(schedule_db):
    await add_screening(schedule_db, 2)
    await add_screening(schedule_db, 1, START + timedelta(hours=1))

    with pytest.raises(HTTPException) as conflict:
        await change_duration(schedule_db, 2, 61)

    assert conflict.value.status_code == 409
    async with schedule_db() as db:
        movie = await db.get(Movie, 2)
        assert (movie.duration_min, movie.title) == (60, "One hour")


async def test_allows_duration_changes_without_overlap(schedule_db):
    await add_screening(schedule_db, 2)
    await add_screening(schedule_db, 1, START + timedelta(minutes=90))
    expanded = await change_duration(schedule_db, 2, 90)
    assert expanded["duration_min"] == 90

    shortened = await change_duration(schedule_db, 2, 30)
    assert shortened["duration_min"] == 30
    await add_screening(schedule_db, 2, START + timedelta(minutes=30))
    assert await screening_count(schedule_db) == 3
