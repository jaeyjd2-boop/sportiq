"""Picks pages read the daemon's match list; writing and deleting still collect the newest one."""
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_datacenter as dc  # noqa: E402
from app import sportiq_pick_ledger as pl  # noqa: E402
from app import sportiq_quick_picks as qp  # noqa: E402
from app import sportiq_sister_links as sl  # noqa: E402

KST = timezone(timedelta(hours=9))


def _row(state):
    return {"match_key": "K1", "league": "KBL", "home": "KB스타즈", "away": "하나은행", "state": state,
            "home_score": None, "away_score": None, "kickoff_at": ""}


class StoredCandidateTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def collect(sport="all", league="all", date_offset=0):
            self.calls.append(date_offset)
            return {"matches": [{"id": "K1", "home": "KB스타즈", "away": "하나은행", "state": "in"}]}

        self.db_key = os.environ.get("SPORTIQ_LOUNGE_DB", "/tmp/sportiq_lounge.db")
        self.pick = {"id": 1, "match_key": "K1", "match_label": "KB스타즈 vs 하나은행", "settlement_status": "pending",
                     "kickoff_at": (datetime.now(KST) + timedelta(hours=3)).isoformat()}
        for p in (patch.object(dc, "get_live_scores", new=collect),
                  patch.object(sl, "upcoming_match_cards", new=lambda *a, **k: []),
                  patch.object(pl, "_ledger_daemon_enabled", return_value=True),
                  patch.object(pl, "_DAEMON_STARTED", [True]),
                  patch.dict(pl._CAND_CACHE, {}, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def _store(self, age, state="pre"):
        pl._CAND_CACHE[(self.db_key, False)] = (time.monotonic() - age, [_row(state)])

    def test_pages_use_the_stored_list(self):
        self._store(90)
        pl.ledger_badges_html(self.pick)
        self.assertEqual(pl.is_pick_locked(self.pick, stored=True), (False, ""))
        self.assertIn("KB스타즈 vs 하나은행", qp._chip_stamp_lookup())
        self.assertEqual(self.calls, [])

    def test_edit_and_delete_check_the_newest_list(self):
        self._store(90)
        self.assertTrue(pl.is_pick_locked(self.pick)[0])
        self.assertEqual(self.calls, [0])

    def test_list_older_than_five_minutes_is_not_used(self):
        self._store(pl._CAND_STORED_MAX_AGE_SEC + 1)
        self.assertTrue(pl.is_pick_locked(self.pick, stored=True)[0])
        self.assertEqual(self.calls, [0])

    def test_without_the_daemon_pages_collect(self):
        self._store(90)
        with patch.object(pl, "_DAEMON_STARTED", [False]):
            self.assertTrue(pl.is_pick_locked(self.pick, stored=True)[0])
        self.assertEqual(self.calls, [0])


if __name__ == "__main__":
    unittest.main()
