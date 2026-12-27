"""Short-lived supplier observations for AI drafts only."""

import asyncio
import logging
import time
from datetime import datetime, timezone

from pydantic import AwareDatetime, BaseModel, Field, StrictBool, ValidationError
from redis import RedisError

from app.core.settings import redis_client

CACHE_SECONDS = 30 * 60
PAUSE_SECONDS = 5 * 60
_PREFIX = "crm:ai:mobis:v1:"
_PAUSE = _PREFIX + "paused"
_local_pause_until = 0.0


class Observation(BaseModel):
    # Store only source values. Current markups, formula and site prices are applied
    # on every draft. No customer data, dealer addresses or generated text.
    part_number: str
    checked_at: AwareDatetime
    price_HYUNDAI: str | None
    price_KIA: str | None
    english_name: str = Field(max_length=1024)
    available: StrictBool


class DraftCache:
    def __init__(self):
        self.paused = time.monotonic() < _local_pause_until
        self.offline = False

    async def read(self, number: str) -> Observation | None:
        if self.offline:
            return None
        try:
            raw, paused = await asyncio.to_thread(redis_client.mget, [_PREFIX + "part:" + number, _PAUSE])
            self.paused = bool(paused) or time.monotonic() < _local_pause_until
        except (RedisError, OSError):
            self.offline = True
            logging.getLogger("crm").warning("catalog.cache_unavailable")
            return None
        if not raw:
            return None
        try:
            item = Observation.model_validate_json(raw)
        except ValidationError:
            return None
        age = (datetime.now(timezone.utc) - item.checked_at).total_seconds()
        if item.part_number == number and 0 <= age < CACHE_SECONDS:
            return item
        return None

    async def save(self, data: dict):
        if self.offline:
            return
        try:
            item = Observation.model_validate(data)
            await asyncio.to_thread(
                redis_client.set, _PREFIX + "part:" + item.part_number,
                item.model_dump_json(), ex=CACHE_SECONDS,
            )
        except ValidationError:
            return
        except (RedisError, OSError):
            self.offline = True
            logging.getLogger("crm").warning("catalog.cache_unavailable")

    async def pause(self):
        # The caller also breaks out of the current list even if Redis is down.
        global _local_pause_until
        self.paused = True
        try:
            await asyncio.to_thread(redis_client.set, _PAUSE, "1", ex=PAUSE_SECONDS)
        except (RedisError, OSError):
            _local_pause_until = time.monotonic() + PAUSE_SECONDS
            logging.getLogger("crm").warning("catalog.pause_not_persisted")
