"""Cups and the UEFA Europa/Conference League come from ESPN scoreboards (football-data.org's free
tier has none of them). On 2026-12-16 KST the Copa del Rey, League Cup and Coppa Italia games of
Barcelona, Sevilla, Man City and Bologna never reached ZYNK's schedule."""
import unittest

from app import multisport_backfill
from app.providers import espn


class EspnCupLeagues(unittest.TestCase):
    def test_cups_and_uefa_are_collected(self):
        slugs = {lg.slug for lg in espn.SOCCER_CUP_LEAGUES}
        for s in ("soccer/uefa.europa", "soccer/uefa.europa.conf", "soccer/esp.copa_del_rey",
                  "soccer/eng.league_cup", "soccer/eng.fa", "soccer/ita.coppa_italia",
                  "soccer/ger.dfb_pokal", "soccer/fra.coupe_de_france", "soccer/ksa.1"):
            self.assertIn(s, slugs)
        self.assertTrue(all(lg.sport == "football" and lg.mode == "dates" for lg in espn.SOCCER_CUP_LEAGUES))

    def test_no_overlap_and_no_team_backfill(self):
        keys = [lg.key for lg in espn.LEAGUES + espn.SOCCER_LEAGUES + espn.SOCCER_CUP_LEAGUES]
        self.assertEqual(len(keys), len(set(keys)))
        names = [lg.name for lg in espn.SOCCER_LEAGUES + espn.SOCCER_CUP_LEAGUES]
        self.assertEqual(len(names), len(set(names)))
        for lg in espn.SOCCER_CUP_LEAGUES:
            self.assertNotIn(lg.key, multisport_backfill.TEAM_SCHEDULE_LEAGUES)


if __name__ == "__main__":
    unittest.main()
