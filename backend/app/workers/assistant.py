"""Separate queue keeps OpenAI/SMTP latency out of inbound processing."""

import asyncio
import contextlib

from arq.connections import RedisSettings

from app.core.config import config
from app.core.logging import configure_logging
from app.services.ai import index_example, process_draft, recovery
from app.services.catalog_quotes import LOOKUP_SECONDS
from app.services.notifications import notification_loop


async def startup(ctx):
    from app.services.catalog_health import monitor
    from app.services.catalog_jobs import catalog_loop
    from app.services.catalog_retry import retry_loop
    from app.services.order_warnings import warning_loop
    from app.services.translations import translation_loop

    configure_logging("assistant")
    ctx["order_warnings"] = asyncio.create_task(warning_loop())
    ctx["catalog_retry"] = asyncio.create_task(retry_loop())
    ctx["catalog_monitor"] = asyncio.create_task(monitor())
    ctx["short_catalog"] = asyncio.create_task(catalog_loop(bulk=False))
    ctx["bulk_catalog"] = asyncio.create_task(catalog_loop(bulk=True))
    ctx["translation_loop"] = asyncio.create_task(translation_loop())
    ctx["ai_recovery"] = asyncio.create_task(recovery(ctx))
    ctx["notification_loop"] = asyncio.create_task(notification_loop())


async def shutdown(ctx):
    for key in ("catalog_retry", "short_catalog", "bulk_catalog", "order_warnings", "catalog_monitor",
                "ai_recovery", "notification_loop", "translation_loop"):
        ctx[key].cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ctx[key]


class WorkerSettings:
    functions = [process_draft, index_example]
    redis_settings = RedisSettings.from_dsn(config().redis_url)
    queue_name = "arq:ai"
    on_startup = startup
    on_shutdown = shutdown
    max_jobs = 1
    job_timeout = LOOKUP_SECONDS + 90
    keep_result = 0
    health_check_interval = 10
    health_check_key = "crm:assistant:health"
    log_results = False
