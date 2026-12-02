import asyncio
from datetime import timedelta

from sqlalchemy import Engine, extract, func, select
from sqlalchemy.dialects.postgresql import insert

from .intake_tables import provider_rate_limits


class ProviderBusy(Exception):
    pass


class GeminiRateLimiter:
    def __init__(self, engine: Engine, interval: timedelta, max_wait_seconds: float = 15):
        self.engine = engine
        self.interval = interval
        self.max_wait_seconds = max_wait_seconds

    async def acquire(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.max_wait_seconds
        while True:
            wait = await asyncio.to_thread(self.reserve_or_wait)
            if wait is None:
                return
            if loop.time() + wait >= deadline:
                raise ProviderBusy
            await asyncio.sleep(wait)

    def reserve_or_wait(self) -> float | None:
        clock = func.clock_timestamp()
        field = provider_rate_limits.c.next_start_at
        provider = provider_rate_limits.c.provider
        statement = insert(provider_rate_limits).values(provider="gemini", next_start_at=clock + self.interval)
        with self.engine.begin() as connection:
            granted = connection.execute(statement.on_conflict_do_update(
                index_elements=[provider], set_={field: clock + self.interval}, where=field <= clock,
            ).returning(provider)).scalar_one_or_none()
            if granted is not None:
                return None
            seconds = connection.scalar(select(extract("epoch", field - clock)).where(provider == "gemini"))
            return max(0.05, float(seconds))
