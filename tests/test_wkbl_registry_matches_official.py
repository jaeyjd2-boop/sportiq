"""The season calendar written into the code (_OFFICIAL_KOVO_WKBL_SEASON_2627_V4622) feeds the
scoreboard when no live source answers. On 2026-12-16 it still showed a WKBL game
(KB스타즈 vs 신한은행, 12-17 19:00) that the league never scheduled: the real game is 12-27 16:00.
Two February games also had home and away swapped. Values below were read from
wkbl.or.kr /game/sch/schedule1.asp?season_gu=047 (2026-12-16).
"""
import os
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_lounge_router as lr  # noqa: E402


def wkbl(day):
    return [(r[1], r[2], r[3]) for r in lr._OFFICIAL_KOVO_WKBL_SEASON_2627_V4622.get(day, []) if r[0] == "WKBL"]


class WkblRegistryMatchesOfficial(unittest.TestCase):
    def test_no_phantom_game_on_dec_17(self):
        self.assertEqual(wkbl("2026-12-17"), [])
        self.assertEqual(wkbl("2026-12-27"), [("16:00", "KB스타즈", "신한은행")])

    def test_home_side_and_times(self):
        self.assertEqual(wkbl("2027-02-03"), [("19:00", "BNK썸", "신한은행")])
        self.assertEqual(wkbl("2027-02-24"), [("19:00", "BNK썸", "삼성생명")])
        self.assertEqual(wkbl("2026-12-19"), [("14:00", "우리은행", "BNK썸"), ("16:00", "신한은행", "KB스타즈")])
        self.assertEqual(wkbl("2026-12-25"), [("16:00", "삼성생명", "신한은행")])

    def test_each_team_plays_35_games(self):
        games = {}
        for rows in lr._OFFICIAL_KOVO_WKBL_SEASON_2627_V4622.values():
            for r in rows:
                if r[0] == "WKBL":
                    for t in (r[2], r[3]):
                        games[t] = games.get(t, 0) + 1
        self.assertEqual(sorted(games.values()), [35] * 6)


if __name__ == "__main__":
    unittest.main()
