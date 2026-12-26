"""날짜별 결과와 홈의 어제 결과에 KBL·WKBL·V리그 경기가 나온다(ESPN에는 없는 리그)."""
import unittest
from datetime import date
from unittest.mock import patch

from app import sportiq_lounge_router as lr
from app import sportiq_results_pages as rp

DAY = date(2026, 12, 25)
SCHED = {
    "KBL": (0.0, [
        {"date": "2026-12-25", "home": "서울 SK", "away": "서울 삼성", "hs": 94, "as": 95},
        {"date": "2026-12-26", "home": "원주 DB", "away": "안양 정관장", "hs": None, "as": None},
    ]),
    "VLEAGUE_W": (0.0, [{"date": "2026-12-25", "home": "정관장", "away": "GS칼텍스", "hs": 0, "as": 3}]),
}
ESPN = {"day": "2026-12-25", "finished": 1, "leagues": [{"key": "NFL", "games": [
    {"id": "1", "home": {"id": "1", "name": "Philadelphia Eagles"}, "away": {"id": "2", "name": "Houston Texans"},
     "hs": 13, "as": 17, "detail": "Final"}]}]}


class DomesticResultsTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.dict(lr._KR_SCHED_CACHE_V4710, SCHED, clear=True),
                  patch.object(rp, "_load_archive_enrichment", return_value=([], [])),
                  patch("app.sportiq_team_pages.league_teams", return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def test_domestic_games_are_added_first(self):
        res = rp.with_domestic(DAY, ESPN)
        self.assertEqual([x["key"] for x in res["leagues"]], ["KBL", "VLEAGUE_W", "NFL"])
        self.assertEqual(res["finished"], 3)
        self.assertEqual(ESPN["finished"], 1)
        html, _ = rp.build_page(DAY, res)
        self.assertIn("서울 SK", html)
        self.assertIn("94 : 95", html)
        self.assertIn("V-리그 여자부 (1경기)", html)
        self.assertIn("끝난 경기 3개", html)

    def test_day_with_only_domestic_games(self):
        self.assertEqual(rp.with_domestic(DAY, None)["finished"], 2)

    def test_games_without_a_result_are_left_out(self):
        self.assertIsNone(rp.with_domestic(date(2026, 12, 26), None))

    def test_home_list_shows_domestic_games(self):
        with patch.object(rp, "_stored_results_no_fetch", return_value=None):
            html = rp.home_recent_results_html(today=date(2026, 12, 26))
        self.assertIn("KBL · 서울 SK 94:95 서울 삼성", html)


if __name__ == "__main__":
    unittest.main()
