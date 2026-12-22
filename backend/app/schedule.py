"""Serialize schedule changes in PostgreSQL. All locks live until commit or rollback."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Hall, Movie, Screening


def conflict(row) -> HTTPException:
    moscow = timezone(timedelta(hours=3))
    start = row.start_at.astimezone(moscow)
    end = start + timedelta(minutes=row.duration_min)
    return HTTPException(
        409, f'Пересечение с показом «{row.title}» в зале «{row.name}» '
             f'с {start:%d.%m.%Y %H:%M} до {end:%d.%m.%Y %H:%M} (МСК).',
    )


async def check_screening(db: AsyncSession, movie_id: int, hall_id: int, start: datetime):
    # Always lock movie before hall. A shared lock keeps the duration stable.
    duration = await db.scalar(
        select(Movie.duration_min).where(Movie.id == movie_id).with_for_update(read=True)
    )
    if duration is None or not await db.get(Hall, hall_id, with_for_update=True):
        raise HTTPException(400, 'Фильм или зал не найден')

    try:
        finish = start.astimezone(timezone.utc) + timedelta(minutes=duration)
    except OverflowError as exc:
        raise HTTPException(422, 'Время сеанса выходит за допустимые границы даты') from exc

    # A separate statement after the hall lock sees the previous writer's commit.
    row = (await db.execute(text("""
        SELECT h.name, m.title, s.start_at, m.duration_min
        FROM screenings s
        JOIN movies m ON m.id = s.movie_id
        JOIN halls h ON h.id = s.hall_id
        WHERE s.hall_id = :hall
          AND s.start_at < :finish
          AND s.start_at + m.duration_min * interval '1 minute' > :start
        ORDER BY s.start_at LIMIT 1
    """), dict(hall=hall_id, start=start, finish=finish))).first()
    if row:
        raise conflict(row)


async def check_duration_change(db: AsyncSession, movie_id: int, minutes: int):
    # The caller holds the movie lock. Acquire affected halls in a fixed order.
    halls = select(Screening.hall_id).where(Screening.movie_id == movie_id)
    await db.execute(select(Hall.id).where(Hall.id.in_(halls)).order_by(Hall.id).with_for_update())

    # Extending a screening can only reach another screening starting at or after it.
    row = (await db.execute(text("""
        SELECT h.name, m.title, other.start_at, m.duration_min
        FROM screenings s
        JOIN screenings other ON other.hall_id = s.hall_id AND other.id <> s.id
        JOIN movies m ON m.id = other.movie_id
        JOIN halls h ON h.id = s.hall_id
        WHERE s.movie_id = :movie
          AND other.start_at >= s.start_at
          AND other.start_at < s.start_at + :extension
          AND other.start_at + m.duration_min * interval '1 minute' > now()
        ORDER BY other.start_at LIMIT 1
    """), dict(movie=movie_id, extension=timedelta(minutes=minutes)))).first()
    if row:
        raise conflict(row)
