import asyncio
from collections import Counter
from dataclasses import replace
import tempfile
import time
from pathlib import Path
import unittest

from mobis_api.client import MobisClient, MobisClientError, MobisUnavailableError
from mobis_api.config import Settings, load_settings

EMPTY = '<div class="nodata">no results</div>'


def settings(**changes):
    return replace(Settings(
        host="127.0.0.1", port=8000, auth_username="test", auth_password="test",
        mobis_base_url="https://www.mobis-as.com", timeout_seconds=1,
        request_attempts=2, max_store_pages=100,
        proxies=tuple(f"http://proxy-{i}:8080" for i in range(10)),
        proxy_min_interval_seconds=0, proxy_cooldown_seconds=0,
        request_deadline_seconds=2,
    ), **changes)


def html(page, brand, last=10):
    return (
        '<ul class="table-d"><li role="row">'
        '<span class="t-td">Dealer</span><span class="t-td">Brand</span>'
        f'<span class="t-td">{brand}-{page}</span><span class="t-td">Seoul</span>'
        '<span class="t-td">02-123-4567</span></li></ul>'
        f'<ul class="indicator"><li><a onclick="fnSInventoryPageLoad({last})">{last}</a></li></ul>'
    )


class RecordingClient(MobisClient):
    def __init__(self, config=None, last=10):
        super().__init__(config or settings())
        self.last = last
        self.seen = []
        self.active = set()
        self.by_brand = Counter()
        self.peak = 0
        self.peak_by_brand = Counter()
        self.finished = []

    async def response(self, page, brand, proxy):
        await asyncio.sleep(0.003 * (4 - page % 3))
        return html(page, brand, self.last)

    async def _get_once(self, path, params, referer_path, proxy):
        page, brand = params['pageIndex'], params['hkgb']
        assert proxy not in self.active, 'same proxy used concurrently'
        self.active.add(proxy)
        self.by_brand[brand] += 1
        self.peak = max(self.peak, len(self.active))
        self.peak_by_brand[brand] = max(self.peak_by_brand[brand], self.by_brand[brand])
        self.seen.append((page, brand, proxy))
        try:
            result = await self.response(page, brand, proxy)
            self.finished.append((page, brand))
            return result
        finally:
            self.by_brand[brand] -= 1
            self.active.remove(proxy)


class StorePagesTests(unittest.IsolatedAsyncioTestCase):
    def assert_released(self, client):
        self.assertFalse(client.active)
        self.assertFalse(any(s.busy for s in client.pool.states))

    async def test_all_pages_in_order_on_successive_free_proxies(self):
        c = RecordingClient()
        result = await c.get_brand_stores('877112K000', 'KIA')
        self.assertEqual([s.name for s in result], [f'K-{p}' for p in range(1, 11)])
        self.assertEqual([p for p, _, _ in c.seen], list(range(1, 11)))
        self.assertEqual([proxy for _, _, proxy in c.seen], list(c.settings.proxies))
        self.assertEqual(c.peak, 1)
        self.assertEqual([p for p, _ in c.finished], list(range(1, 11)))
        self.assert_released(c)

    async def test_both_brands_share_primary_and_serialize_continuations(self):
        c = RecordingClient()
        result = await c.get_stores('877112K000')
        for brand, code in [('HYUNDAI', 'H'), ('KIA', 'K')]:
            self.assertEqual([s.name for s in result[brand]], [f'{code}-{p}' for p in range(1, 11)])
            self.assertEqual(c.peak_by_brand[code], 1)
        self.assertEqual([p for page, _, p in c.seen if page == 1], [c.settings.proxies[0]] * 2)
        self.assertEqual([p for page, _, p in c.seen if page > 1],
                         list(c.settings.proxies[1:] + c.settings.proxies[:9]))
        self.assertEqual(c.peak, 1)
        self.assert_released(c)

    async def test_shared_pool_bounds_multiple_simultaneous_api_calls(self):
        c = RecordingClient(settings(proxies=tuple(f'http://p{i}:80' for i in range(4))), last=5)
        results = await asyncio.gather(*(c.get_stores(f'877112K00{i}') for i in range(3)))
        self.assertEqual(c.peak, 3)
        self.assertEqual(Counter(proxy for page, _, proxy in c.seen if page == 1),
                         {proxy: 2 for proxy in c.settings.proxies[:3]})
        self.assertEqual(len(c.seen), 30)
        self.assertEqual({proxy for _, _, proxy in c.seen}, set(c.settings.proxies))
        self.assertTrue(all(len(r[b]) == 5 for r in results for b in r))
        self.assert_released(c)

    async def test_failed_page_retries_on_the_original_proxy(self):
        class Retry(RecordingClient):
            failed = False
            async def response(self, page, brand, proxy):
                if page == 3 and not self.failed:
                    self.failed = True
                    return '<input id="sessionExpired" value="Y">'
                return await super().response(page, brand, proxy)
        c = Retry(last=5)
        self.assertEqual(len(await c.get_brand_stores('877112K000', 'KIA')), 5)
        proxies = [proxy for page, _, proxy in c.seen if page == 3]
        self.assertEqual(len(proxies), 2)
        self.assertEqual(proxies[0], proxies[1])
        self.assertEqual(proxies[0], c.settings.proxies[2])
        self.assert_released(c)

    async def test_page_failure_stops_requests_and_never_returns_partial_list(self):
        class Failure(RecordingClient):
            async def response(self, page, brand, proxy):
                if page == 1:
                    return html(page, brand, self.last)
                raise MobisClientError('unavailable')
        c = Failure(settings(request_attempts=1))
        with self.assertRaises(MobisUnavailableError):
            await asyncio.wait_for(c.get_brand_stores('877112K000', 'KIA'), 1)
        self.assertEqual([p for p, _, _ in c.seen], [1, 2])
        self.assert_released(c)

    async def test_empty_page_stops_without_speculative_requests(self):
        class Empty(RecordingClient):
            async def response(self, page, brand, proxy):
                if page == 2:
                    await asyncio.sleep(0.02)
                    return EMPTY
                if page == 3:
                    raise MobisClientError('error beyond no-data boundary')
                return await super().response(page, brand, proxy)
        c = Empty(settings(request_attempts=1))
        result = await c.get_brand_stores('877112K000', 'KIA')
        self.assertEqual([s.name for s in result], ['K-1'])
        self.assertEqual([p for p, _, _ in c.seen], [1, 2])
        self.assert_released(c)

    async def test_first_page_empty_does_not_request_other_pages(self):
        class Empty(RecordingClient):
            async def response(self, page, brand, proxy):
                return EMPTY
        c = Empty()
        self.assertEqual(await c.get_brand_stores('877112K000', 'KIA'), [])
        self.assertEqual(len(c.seen), 1)

    async def test_single_page_does_not_spawn_more_requests(self):
        c = RecordingClient(last=1)
        self.assertEqual(len(await c.get_brand_stores('877112K000', 'KIA')), 1)
        self.assertEqual(len(c.seen), 1)

    async def test_configured_page_cap_is_respected(self):
        c = RecordingClient(settings(max_store_pages=4))
        self.assertEqual(len(await c.get_brand_stores('877112K000', 'KIA')), 4)
        self.assertEqual(sorted(p for p, _, _ in c.seen), [1, 2, 3, 4])

    async def test_legacy_config_cannot_reenable_parallel_pages(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'config.ini'
            path.write_text('[mobis]\nstore_page_concurrency=3\n')
            config = replace(load_settings(path), proxies=settings().proxies, proxy_min_interval_seconds=0)
        c = RecordingClient(config, last=5)
        self.assertEqual(len(await c.get_brand_stores('877112K000', 'KIA')), 5)
        self.assertEqual(c.peak, 1)
        self.assertEqual([p for _, _, p in c.seen], list(c.settings.proxies[:5]))

    async def test_pause_between_responses_and_starts_across_slots(self):
        times = []
        class Timed(RecordingClient):
            async def response(self, page, brand, proxy):
                start = time.monotonic()
                result = await super().response(page, brand, proxy)
                times.append((start, time.monotonic()))
                return result
        c = Timed(settings(proxy_min_interval_seconds=0.05), last=3)
        await c.get_stores('877112K000')
        self.assertEqual(len(times), 6)
        self.assertEqual(c.peak, 1)
        self.assertTrue(all(b[0] - a[1] >= 0.049 for a, b in zip(times, times[1:])))
        self.assertEqual(len({proxy for _, _, proxy in c.seen}), 5)
        self.assert_released(c)

    async def test_skips_busy_disabled_denied_and_cooling_slots_without_changing_primary(self):
        c = RecordingClient(last=2)
        states = c.pool.states
        states[1].busy = True
        states[2].disabled = "manual"
        states[3].denied_until = time.monotonic() + 60
        states[4].available_at = time.monotonic() + 60
        try:
            await c.get_stores("877112K000", "KIA")
            self.assertEqual([p for _, _, p in c.seen], [states[0].proxy, states[5].proxy])
            self.assertTrue(states[1].busy)
            async with c.pool.bind("87711-2k000") as route:
                self.assertIs(route.state, states[0])
        finally:
            states[1].busy = False
        self.assert_released(c)

    async def test_waits_for_available_slot_and_respects_single_proxy(self):
        starts = []

        class Cooling(RecordingClient):
            async def response(self, page, brand, proxy):
                if page == 1:
                    self.pool.states[0].available_at = time.monotonic() + 0.06
                else:
                    starts.append(time.monotonic() - self.pool.states[0].available_at)
                return html(page, brand, self.last)

        c = Cooling(settings(proxies=settings().proxies[:1]), last=2)
        await c.get_stores("877112K000", "KIA")
        self.assertEqual([p for _, _, p in c.seen], [c.settings.proxies[0]] * 2)
        self.assertGreaterEqual(starts[0], 0)
        self.assert_released(c)

    async def test_waiting_page_wakes_if_queued_primary_is_cancelled(self):
        c = RecordingClient(settings(proxies=settings().proxies[:1]), last=2)
        pool = c.pool
        async with pool.bind('A') as a, pool.bind('B') as b:
            a.state.available_at = time.monotonic() + 0.1
            queued = asyncio.create_task(pool.acquire(a))
            await asyncio.sleep(0)
            self.assertTrue(a.state.queue.locked())
            page = asyncio.create_task(pool.page_target(b))
            await asyncio.sleep(0)
            queued.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await queued
            target = await asyncio.wait_for(page, 1)
            self.assertIs(target.state, a.state)
        self.assert_released(c)

    async def test_caller_cancellation_releases_all_proxies(self):
        started = asyncio.Event()
        class Blocked(RecordingClient):
            async def response(self, page, brand, proxy):
                if page == 1:
                    return html(page, brand, self.last)
                started.set()
                await asyncio.Event().wait()
        c = Blocked()
        task = asyncio.create_task(c.get_brand_stores('877112K000', 'KIA'))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assert_released(c)

    async def test_deadline_cancels_pending_pages_and_releases_proxies(self):
        class Slow(RecordingClient):
            async def response(self, page, brand, proxy):
                if page == 1:
                    return html(page, brand, self.last)
                await asyncio.Event().wait()
        c = Slow(settings(request_deadline_seconds=0.03))
        with self.assertRaises(MobisUnavailableError):
            await c.get_brand_stores('877112K000', 'KIA')
        self.assert_released(c)

if __name__ == '__main__':
    unittest.main(verbosity=2)
