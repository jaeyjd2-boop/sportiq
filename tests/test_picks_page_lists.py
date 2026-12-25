"""/picks reads its match lists from a store that a background loop fills, so visitors do not wait."""
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_quick_picks as qp  # noqa: E402


class PageListTests(unittest.TestCase):
    def setUp(self):
        qp._PAGE_LIST_CACHE.clear()
        qp._PAGE_LIST_INFLIGHT.clear()
        self.addCleanup(qp._PAGE_LIST_CACHE.clear)

    def _age(self, key, seconds):
        ts, value = qp._PAGE_LIST_CACHE[key]
        qp._PAGE_LIST_CACHE[key] = (ts - seconds, value)

    def test_without_the_daemon_every_call_builds(self):
        calls = []
        with patch.object(qp, "_page_list_enabled", return_value=False):
            for _ in range(2):
                qp._page_list("k", lambda: calls.append(1) or [1])
        self.assertEqual(len(calls), 2)
        self.assertEqual(qp._PAGE_LIST_CACHE, {})

    def test_warmed_lists_are_served_without_building(self):
        with patch.object(qp, "_build_today_match_chips", return_value=[("KBL", "A vs B")]), \
             patch.object(qp, "_build_match_cards", return_value=[]):
            qp.warm_page_lists()
        with patch.object(qp, "_page_list_enabled", return_value=True), \
             patch.object(qp, "_build_today_match_chips", side_effect=AssertionError("visitor waited")), \
             patch.object(qp, "_build_match_cards", side_effect=AssertionError("visitor waited")):
            self.assertEqual(qp._today_match_chips(), [("KBL", "A vs B")])
            self.assertEqual(qp._match_cards_html(hub_pool=[]), "")

    def test_older_list_is_served_and_refreshed_behind(self):
        done = threading.Event()

        def build():
            done.set()
            return ["new"]

        with patch.object(qp, "_page_list_enabled", return_value=True):
            qp._refresh_page_list("k", lambda: ["old"])
            self._age("k", qp._PAGE_LIST_FRESH_SEC + 1)
            self.assertEqual(qp._page_list("k", build), ["old"])
            self.assertTrue(done.wait(5))
            for _ in range(100):
                if qp._PAGE_LIST_CACHE["k"][1] == ["new"] and "k" not in qp._PAGE_LIST_INFLIGHT:
                    break
                time.sleep(0.02)
            self.assertEqual(qp._page_list("k", build), ["new"])

    def test_list_older_than_five_minutes_is_not_served(self):
        with patch.object(qp, "_page_list_enabled", return_value=True):
            qp._refresh_page_list("k", lambda: ["old"])
            self._age("k", qp._PAGE_LIST_STALE_SEC + 1)
            self.assertEqual(qp._page_list("k", lambda: ["new"]), ["new"])

    def test_one_failed_list_does_not_stop_the_other(self):
        with patch.object(qp, "_build_today_match_chips", side_effect=RuntimeError("x")), \
             patch.object(qp, "_build_match_cards", return_value=[{"home": "A"}]):
            qp.warm_page_lists()
        self.assertEqual(qp._PAGE_LIST_CACHE["cards:"][1], [{"home": "A"}])
        self.assertNotIn("chips", qp._PAGE_LIST_CACHE)


if __name__ == "__main__":
    unittest.main()
