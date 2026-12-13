"""
Rate limits kept in the database, so every server worker shares one count
and a restart doesn't reset it.

A fixed one-minute window per key: the first request in a minute inserts a
row with count 1, every later one adds 1 in the same statement
(INSERT ... ON CONFLICT DO UPDATE ... RETURNING count), so two workers can
never both read "19" and both let a 20th request through.
"""

import random
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app import config
from app.db import RateLimitHit, get_engine, utc_now


def hit(key: str, limit: int | None = None) -> bool:
    """Count one request for key. True if key is now over its per-minute limit."""
    limit = config.RATE_LIMIT_PER_MINUTE if limit is None else limit
    engine = get_engine()
    window = utc_now().replace(second=0, microsecond=0)
    insert = pg_insert if engine.dialect.name == "postgresql" else sqlite_insert
    statement = (insert(RateLimitHit).values(key=key, window_start=window, count=1)
                 .on_conflict_do_update(index_elements=["key", "window_start"],
                                        set_={"count": RateLimitHit.count + 1})
                 .returning(RateLimitHit.count))
    with engine.begin() as conn:
        count = conn.execute(statement).scalar_one()
        if random.random() < 0.02:  # now and then, drop windows older than an hour
            conn.execute(delete(RateLimitHit).where(RateLimitHit.window_start < window - timedelta(hours=1)))
    return count > limit


def limited(ip: str, workspace_id: str | None = None) -> bool:
    """One request from this visitor: over the limit for their IP or their workspace?"""
    over_ip = hit(f"ip:{ip}")
    over_ws = hit(f"ws:{workspace_id}") if workspace_id else False
    return over_ip or over_ws
