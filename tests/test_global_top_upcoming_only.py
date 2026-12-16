"""'다가오는 빅매치 관심 순위' kept NBA/NHL games that had started at 09:00-13:00 KST at 20:30
the same day, because only the date was compared. Games more than 3 hours past kickoff are
dropped, and finished games are no longer used to fill an empty list."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_lounge_router as lr  # noqa: E402


def _add(key, when):
    with lr._db_session(write=True) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO global_match_rankings (match_key, sport, league, league_color, matchup, schedule_venue)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (key, "basketball", "NBA", "#c9082a", key + " 홈 vs 원정", when.strftime("%m.%d %H:%M") + " · 경기장"),
        )


class GlobalTopUpcomingOnly(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.main import app
        cls.client = TestClient(app)

    def keys(self):
        return {m["match_key"] for m in self.client.get("/api/rankings/global-matches").json()["matches"]}

    def test_finished_today_dropped_upcoming_kept(self):
        now = datetime.now(lr.KST)
        _add("gt_finished", now - timedelta(hours=5))
        _add("gt_live", now - timedelta(hours=1))
        _add("gt_later", now + timedelta(hours=6))
        keys = self.keys()
        self.assertNotIn("gt_finished", keys)
        self.assertIn("gt_live", keys)
        self.assertIn("gt_later", keys)

    def test_no_fallback_to_finished_games(self):
        src = (lr.__file__ and open(lr.__file__, encoding="utf-8").read())
        self.assertNotIn("rows = all_rows[:5]", src)

    def test_sidebar_has_empty_state(self):
        from pathlib import Path
        html = (Path(lr.__file__).parent / "sportiq_community.html").read_text(encoding="utf-8")
        self.assertIn("지금은 다가오는 경기가 없어요.", html)


if __name__ == "__main__":
    unittest.main()
