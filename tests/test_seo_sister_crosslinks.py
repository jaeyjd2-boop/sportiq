"""/standings and /standings/<league> link back to 경기판 (where to watch) and ZYNK (records)."""
import unittest

from app import sportiq_seo as s


class SisterCrosslinkTests(unittest.TestCase):
    def test_standings_index_links_both_sisters(self):
        h = s.build_standings_index_html()
        self.assertIn('href="https://gyeonggipan.com/this-week/"', h)
        self.assertIn('href="https://zynktv.com/"', h)

    def test_league_note_uses_watch_page_and_zynk_league(self):
        h = s._stream_note("laliga", "라리가")
        self.assertIn('href="https://gyeonggipan.com/watch/laliga/"', h)
        self.assertIn('href="https://zynktv.com/league/laliga"', h)

    def test_league_without_zynk_page_has_no_zynk_link(self):
        h = s._stream_note("kleague", "K리그1")
        self.assertIn('href="https://gyeonggipan.com/watch/kleague/"', h)
        self.assertNotIn("zynktv", h)

    def test_shared_footer_has_no_zynk_link(self):
        h = s._page("/x", "t", "d", "h", "<p>b</p>")
        self.assertNotIn("zynktv", h)


if __name__ == "__main__":
    unittest.main()
