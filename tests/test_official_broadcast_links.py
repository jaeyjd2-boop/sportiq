"""Where-to-watch links point at official broadcasters (경기판 /watch/), never at unofficial streams."""
import os
import pathlib
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_seo  # noqa: E402

APP = pathlib.Path(__file__).resolve().parent.parent / "app"


class StreamNoteTests(unittest.TestCase):
    def test_league_with_a_watch_guide(self):
        html = sportiq_seo._stream_note("epl", "프리미어리그")
        self.assertIn('href="https://gyeonggipan.com/watch/premier-league/"', html)
        self.assertIn("공식 중계처", html)
        self.assertNotIn("sponsored", html)

    def test_other_leagues_use_the_index(self):
        html = sportiq_seo._stream_note("mlb", "MLB")
        self.assertIn('href="https://gyeonggipan.com/watch/"', html)


class NoUnofficialStreamLinksTests(unittest.TestCase):
    def test_no_jjangdoltv_links_left(self):
        for name in ("sportiq_seo.py", "sportiq_member_upgrade.py", "sportiq_lounge_router.py", "main.py"):
            text = (APP / name).read_text(encoding="utf-8")
            self.assertNotIn("jjangdoltv.com", text, name)

    def test_tv_dock_opens_the_watch_guide(self):
        js = (APP / "sportiq_member_upgrade.py").read_text(encoding="utf-8")
        self.assertIn('var WATCH_URL = "https://gyeonggipan.com/watch/";', js)
        self.assertIn("id='sqGoWatchGuideLink'", js)
        self.assertIn("<span>중계 안내</span>", js)


if __name__ == "__main__":
    unittest.main()
