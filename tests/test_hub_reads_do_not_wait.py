"""Reading the match hub must not set up tables, re-check every row, or collect scores each time."""
import os
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_datacenter as dc  # noqa: E402
from app import sportiq_pick_ledger as pl  # noqa: E402
from app import sportiq_pro_hub as ph  # noqa: E402

ROW = {"match_key": "K1", "sport": "basketball", "league": "KBL", "home_team": "서울 SK",
       "away_team": "서울 삼성", "state": "pre", "match_date": "2026-12-25"}


class HubReadTests(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "hub.db")
        env = patch.dict(os.environ, {"SPORTIQ_PRO_HUB_DB": self.path})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(ph._LAST_HARVEST_BY_DB.pop, self.path, None)

    def test_tables_are_set_up_once(self):
        ph.upsert_matches_to_hub([ROW], notify_indexnow=False)
        with patch.object(ph, "_create_tables", side_effect=AssertionError("set up again")), \
             patch.object(ph, "reconcile_mismatched_pro_hub_teams", side_effect=AssertionError("checked again")):
            self.assertEqual([m["match_key"] for m in ph.list_persisted_matches()], ["K1"])
            self.assertEqual(ph.resolve_persisted_match_by_slug("K1")["home_team"], "서울 SK")

    def test_another_database_gets_its_own_tables(self):
        ph.upsert_matches_to_hub([ROW], notify_indexnow=False)
        with patch.dict(os.environ, {"SPORTIQ_PRO_HUB_DB": os.path.join(tempfile.mkdtemp(), "other.db")}):
            self.assertEqual(ph.list_persisted_matches(), [])

    def _harvest(self, age, daemon):
        ph.upsert_matches_to_hub([ROW], notify_indexnow=False)
        ph._LAST_HARVEST_BY_DB[self.path] = time.monotonic() - age
        calls = []

        def collect(sport="all", league="all", date_offset=0):
            calls.append(date_offset)
            return {"matches": []}

        with patch.object(dc, "get_live_scores", new=collect), \
             patch.object(pl, "_ledger_daemon_enabled", return_value=daemon), \
             patch.object(pl, "_DAEMON_STARTED", [daemon]):
            rows = ph.harvest_live_matches()
        self.assertEqual([m["match_key"] for m in rows], ["K1"])
        return len(calls)

    def test_pages_read_stored_rows_while_the_daemon_collects(self):
        # monotonic() can be small on a fresh CI machine, and a stored time of 0 or less means "never".
        with patch.object(ph.time, "monotonic", return_value=10_000.0):
            self.assertEqual(self._harvest(120, daemon=True), 0)
            self.assertEqual(self._harvest(120, daemon=False), 1)
            self.assertEqual(self._harvest(ph._HARVEST_DAEMON_STALE_SEC + 1, daemon=True), 1)

    def test_daemon_collects_and_repairs_names(self):
        with patch.object(ph, "harvest_live_matches") as harvest, \
             patch.object(ph, "reconcile_mismatched_pro_hub_teams") as repair:
            ph.warm_hub_matches()
        harvest.assert_called_once_with(force=True)
        repair.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
