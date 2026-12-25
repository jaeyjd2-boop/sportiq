"""The home member bundle must not grow with traffic, and parent addresses must lead somewhere."""
import os
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_lounge_router as lr  # noqa: E402
from app import sportiq_member_upgrade as smu  # noqa: E402
from app import sportiq_seo as seo  # noqa: E402
from app import sportiq_team_pages as tp  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)
WRAP = "(function(v){window.__sqAdminSessionKeyFallbackV4612=v;try{"


class MemberBundleStableTests(unittest.TestCase):
    def test_rewrite_runs_once(self):
        lr._ensure_upgrade_js_dedup_patched()
        first = smu.UPGRADE_JS
        for _ in range(5):
            self.assertTrue(lr._ensure_upgrade_js_dedup_patched())
        self.assertEqual(len(first), len(smu.UPGRADE_JS))
        self.assertEqual(first, smu.UPGRADE_JS)

    def test_rewrite_is_still_applied(self):
        lr._ensure_upgrade_js_dedup_patched()
        self.assertIn(WRAP, smu.UPGRADE_JS)
        self.assertNotIn(WRAP + WRAP, smu.UPGRADE_JS)
        self.assertIn("__SPORTIQ_MEMBER_UX_V22__", smu.UPGRADE_JS)

    def test_home_views_do_not_change_the_bundle(self):
        before = CLIENT.get("/api/member/p0p1-upgrade-bundle").text
        for _ in range(3):
            self.assertEqual(CLIENT.get("/").status_code, 200)
        self.assertEqual(before, CLIENT.get("/api/member/p0p1-upgrade-bundle").text)


class TodayBoardTests(unittest.TestCase):
    def test_other_days_do_not_fill_the_selected_day(self):
        """The home also fetches yesterday's scores; they must not appear on the board for today."""
        js = CLIENT.get("/api/member/p0p1-upgrade-bundle").text
        self.assertIn('lgReq === "ALL" && offReq === (v30ScoreState.selectedDateOffset || 0)', js)
        self.assertNotIn("!v30ScoreState.customDateRendered || offReq ===", js)
        self.assertIn("if (reqOff !== null && reqOff !== (v30ScoreState.selectedDateOffset || 0)) {", js)
        self.assertNotIn("v30ScoreState.customDateRendered && reqOff", js)


class ParentAddressTests(unittest.TestCase):
    def _location(self, path):
        r = CLIENT.get(path, follow_redirects=False)
        return r.status_code, r.headers.get("location")

    def test_parents_redirect(self):
        self.assertEqual(self._location("/team"), (301, "/standings"))
        self.assertEqual(self._location("/match"), (301, "/matches"))
        self.assertEqual(self._location("/team/epl"), (301, "/standings/epl"))
        self.assertEqual(self._location("/team/NBA"), (301, "/standings/nba"))

    def test_every_team_league_has_a_standings_page(self):
        self.assertFalse(set(tp.TEAM_LEAGUES) - set(seo.STANDINGS_LEAGUES))

    def test_unknown_league_stays_404(self):
        r = CLIENT.get("/team/no-such-league", follow_redirects=False)
        self.assertEqual(r.status_code, 404)
        self.assertIn("noindex", r.headers.get("x-robots-tag", ""))


if __name__ == "__main__":
    unittest.main()
