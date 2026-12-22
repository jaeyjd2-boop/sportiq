"""Sitemap trim (2026-12-07): no match pages, team pages only for the main leagues."""
import unittest
from unittest.mock import patch


from app import sportiq_seo as seo
from app import sportiq_team_pages as tp


class SitemapTrimTests(unittest.TestCase):
    def test_index_and_robots_leave_out_matches(self):
        self.assertNotIn("matches", seo.SITEMAP_KINDS)
        robots = seo.seo_robots_txt().body.decode()
        self.assertNotIn("Sitemap: https://billnojay.com/sitemap-matches.xml", robots)

    def test_matches_sitemap_is_empty(self):
        from app.sportiq_pro_hub import sitemap_matches_xml
        body = sitemap_matches_xml().body.decode()
        self.assertIn("<urlset", body)
        self.assertNotIn("<url>", body)

    def test_team_sitemap_keeps_main_leagues_only(self):
        fake = [("/team/epl/arsenal", "epl"), ("/team/nhl/bruins", "nhl"), ("/team/mlb/yankees", "mlb"), ("/team/nfl/new-york-giants", "nfl"), ("/team/jleague/kashima", "jleague")]
        with patch.object(tp, "sitemap_team_urls", return_value=fake):
            paths = [p for p, *_ in seo._sitemap_entries("teams")]
        self.assertEqual(paths, ["/team/epl/arsenal", "/team/mlb/yankees", "/team/nfl/new-york-giants"])


if __name__ == "__main__":
    unittest.main()
