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
    def test_non_dock_modules_preserve_official_watch_guides(self):
        for name in ("sportiq_seo.py", "sportiq_lounge_router.py", "main.py", "sportiq_member_upgrade.py"):
            text = (APP / name).read_text(encoding="utf-8")
            self.assertNotIn("jjangdoltv.com", text, name)
        # Header watch button and SEO footer watch guides remain pointing at 경기판.
        mu_text = (APP / "sportiq_member_upgrade.py").read_text(encoding="utf-8")
        self.assertIn('a.id = "sqHeaderWatchBtn";', mu_text)
        self.assertIn('https://gyeonggipan.com/watch/?utm_source=billnojay&utm_medium=header', mu_text)
        seo_text = (APP / "sportiq_seo.py").read_text(encoding="utf-8")
        self.assertIn("리그별 중계 안내", seo_text)

    def test_no_jjangdoltv_dock_button(self):
        # Unofficial stream sites are never linked; the dock keeps only AI 아이큐.
        js = (APP / "sportiq_member_upgrade.py").read_text(encoding="utf-8")
        self.assertNotIn("jjangdoltv", js)
        self.assertNotIn("짱돌티비", js)
        self.assertNotIn('id="sqDockIqTvBtn"', js)
        self.assertIn("sqDockAiIqBtn", js)


if __name__ == "__main__":
    unittest.main()
