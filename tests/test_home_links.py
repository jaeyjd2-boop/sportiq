"""Server-rendered links in the home page's initial HTML."""
import os
import re
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_results_pages as rp  # noqa: E402
from app import sportiq_seo as seo  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)


class HomeLinksTests(unittest.TestCase):
    def test_home_html_has_crawlable_links(self):
        with patch.object(rp, "today_kst", return_value=date(2026, 11, 25)):
            t = CLIENT.get("/").text
        body = t[t.find("<body"):]
        hrefs = re.findall(r'<a\b[^>]*href="([^"]+)"', body)
        self.assertIn("/livescore", hrefs)
        self.assertIn("/standings", hrefs)
        for slug in seo.STANDINGS_LEAGUES:
            self.assertIn(f"/standings/{slug}", hrefs)
        # Past days link to zynktv (date pages are zynktv's; ours are noindex).
        self.assertIn("https://zynktv.com/schedule/2026-11-24", hrefs)
        self.assertIn("https://zynktv.com/schedule/2026-11-18", hrefs)
        self.assertNotIn("https://zynktv.com/schedule/2026-11-17", hrefs)
        self.assertFalse([h for h in hrefs if h.startswith("/livescore/")])
        self.assertGreaterEqual(len(hrefs), 20)
        self.assertEqual(t.count(f'id="{seo.HOME_LINKS_ID}"'), 1)

    def test_block_is_visible_and_inside_body(self):
        t = CLIENT.get("/").text
        i = t.find(f'id="{seo.HOME_LINKS_ID}"')
        self.assertGreater(i, t.find("<body"))
        self.assertLess(i, t.rfind("</body>"))
        block = t[t.rfind("<style>", 0, i):i]
        self.assertNotIn("display:none", block)
        self.assertNotIn("visibility:hidden", block)

    def test_yesterday_scores_in_first_html(self):
        day = date(2026, 11, 24)
        games = [{"id": str(i), "start": "2026-11-24T05:00:00+09:00",
                  "home": {"id": "h%d" % i, "name": "Arsenal"}, "away": {"id": "a%d" % i, "name": "Chelsea"},
                  "hs": 2, "as": 1, "detail": "FT"} for i in range(14)]
        rp._MEM[day.isoformat()] = (0.0, {"day": day.isoformat(), "finished": 14,
                                          "leagues": [{"key": "EPL", "games": games}]})
        try:
            html = rp.home_recent_results_html(today=date(2026, 11, 25))
            self.assertIn("<h2>어제(11월 24일) 경기 결과</h2>", html)
            self.assertIn("<li>프리미어리그 · 아스널 2:1 첼시</li>", html)
            self.assertEqual(html.count("<li>프리미어리그"), 12)
            self.assertIn('href="https://zynktv.com/schedule/2026-11-24">11월 24일 전체 결과 14경기 보기', html)
            with patch.object(rp, "today_kst", return_value=date(2026, 11, 25)):
                self.assertIn("어제(11월 24일) 경기 결과", CLIENT.get("/").text)
        finally:
            rp._MEM.pop(day.isoformat(), None)

    def test_uncached_league_is_warmed_in_background(self):
        from app import sportiq_team_pages as tp
        day = date(2026, 11, 20)
        g = {"id": "1", "start": "", "home": {"id": "359", "name": "Arsenal"},
             "away": {"id": "363", "name": "Chelsea"}, "hs": 1, "as": 0}
        rp._MEM[day.isoformat()] = (0.0, {"finished": 1, "leagues": [{"key": "EPL", "games": [g]}]})
        tp._CACHE.pop("teams:epl", None)
        try:
            with patch.object(rp, "_warm_team_leagues_bg") as warm:
                html = rp.home_recent_results_html(today=date(2026, 11, 21))
            warm.assert_called_once_with(["epl"])
            self.assertNotIn('href="/team/', html)
            tp._CACHE["teams:epl"] = (__import__("time").time(), [{"id": "359", "slug": "arsenal"}])
            with patch.object(rp, "_warm_team_leagues_bg") as warm:
                html = rp.home_recent_results_html(today=date(2026, 11, 21))
            warm.assert_not_called()
            self.assertIn('<a href="/team/epl/arsenal">아스널</a> 1:0 첼시', html)
        finally:
            rp._MEM.pop(day.isoformat(), None)
            tp._CACHE.pop("teams:epl", None)

    def test_no_stored_results_shows_nothing(self):
        with patch.object(rp, "_load", return_value=None):
            self.assertEqual(rp.home_recent_results_html(today=date(2031, 1, 2)), "")

    def test_inject_is_idempotent(self):
        html = "<html><body><p>x</p></body></html>"
        once = seo.inject_home_links(html)
        self.assertEqual(seo.inject_home_links(once), once)
        self.assertEqual(seo.inject_home_links("no body"), "no body")


if __name__ == "__main__":
    unittest.main()
