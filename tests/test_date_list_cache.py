"""날짜별 경기 목록: 11일치를 모두 저장해 두고, 경기가 적은 날도 저장된 목록을 바로 보여 준다."""
import asyncio
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

from app import sportiq_lounge_router as lr


class DateListCacheTests(unittest.TestCase):
    def setUp(self):
        for cache in (lr._RT_V4616_CACHE, lr._RT_READY_JSON_BYTES_V4653):
            patcher = mock.patch.dict(cache, {}, clear=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _store(self, off, items, age=0.0, rich=False):
        day = datetime.now(lr.KST) + timedelta(days=off)
        ck = f"{off}:{day.strftime('%Y%m%d')}"
        with lr._RT_V4616_LOCK:
            lr._store_date_list(ck, time.monotonic() - age, items, rich, b'{"stored": true}')
        return ck

    def _get(self, off):
        """Returns (response body, refresh calls, build calls)."""
        with mock.patch.object(lr, "_schedule_swr_bg_refresh_v4648") as refresh, \
                mock.patch.object(lr, "_sync_collect_offset_v4648", return_value=[]) as build:
            res = asyncio.run(lr._async_api_member_scoreboard_v4652(off))
        return res, refresh.call_count, build.call_count

    def test_every_day_of_the_strip_stays_stored(self):
        keys = [self._store(off, [{"id": str(off)}]) for off in range(-5, 6)]
        for ck in keys:
            self.assertIn(ck, lr._RT_V4616_CACHE)
            self.assertIn(ck, lr._RT_READY_JSON_BYTES_V4653)

    def test_the_least_recently_built_list_goes_first(self):
        with lr._RT_V4616_LOCK:
            for i in range(lr._DATE_LIST_CACHE_MAX):
                lr._store_date_list(f"k{i}", 0.0, [], False, b"")
            lr._store_date_list("k0", 1.0, [], False, b"")
            lr._store_date_list("new", 1.0, [], False, b"")
        self.assertIn("k0", lr._RT_V4616_CACHE)
        self.assertNotIn("k1", lr._RT_V4616_CACHE)
        self.assertNotIn("k1", lr._RT_READY_JSON_BYTES_V4653)

    def test_short_day_is_shown_at_once_and_refreshed_behind(self):
        self._store(-1, [{"id": "1"}], age=60)
        res, refreshed, built = self._get(-1)
        self.assertEqual(res.body, b'{"stored": true}')
        self.assertEqual((refreshed, built), (1, 0))

    def test_empty_day_and_short_today_are_built_again(self):
        self._store(-1, [], age=60)
        self._store(0, [{"id": "1"}], age=60)
        self.assertEqual(self._get(-1)[2], 1)
        self.assertEqual(self._get(0)[2], 1)

    def test_very_old_short_day_is_built_again(self):
        self._store(-1, [{"id": "1"}], age=1900)
        self.assertEqual(self._get(-1)[2], 1)

    def _warm(self, **kw):
        with mock.patch.object(lr, "_sync_collect_offset_v4648", **kw) as build:
            built = lr.warm_date_lists(pause=0)
        return built, [c.args[1] for c in build.call_args_list]

    def test_warming_builds_every_missing_day_nearest_first(self):
        built, days = self._warm(return_value=[])
        self.assertEqual(built, 11)
        self.assertEqual(sorted(days), list(range(-5, 6)))
        self.assertEqual(days[:3], [0, -1, 1])

    def test_warming_skips_recent_lists_and_rebuilds_old_ones(self):
        for off in range(-5, 6):
            self._store(off, [{"id": str(off)}], age=60)
        self._store(-1, [{"id": "1"}], age=1300)
        self._store(4, [{"id": "4"}], age=1300)
        self._store(-4, [{"id": "-4"}], age=1900)
        self.assertEqual(self._warm(return_value=[])[1], [-1, -4])

    def test_one_failing_day_does_not_stop_the_others(self):
        self.assertEqual(self._warm(side_effect=RuntimeError("down"))[0], 11)


if __name__ == "__main__":
    unittest.main()
