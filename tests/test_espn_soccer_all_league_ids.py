"""ESPN's soccer/all scoreboard often leaves an event's league out of its leagues list. Women's
Champions League games then showed as '바이에른 뮌헨 vs FC 바르셀로나' under '글로벌 축구', and cup
games had no competition name (2026-12-17). The league id in the event uid now names them."""
import os
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_lounge_router as lr  # noqa: E402


def _payload(league_id: str, home: str, away: str) -> dict:
    return {
        "leagues": [{"id": "700", "slug": "eng.1", "name": "English Premier League", "abbreviation": "EPL"}],
        "events": [{
            "uid": f"s:600~l:{league_id}~e:401916972",
            "date": "2026-12-16T20:00Z",
            "season": {"slug": "2026-27"},
            "competitions": [{
                "date": "2026-12-16T20:00Z",
                "status": {"type": {"state": "post", "shortDetail": "FT"}},
                "competitors": [
                    {"homeAway": "home", "score": "1", "team": {"displayName": home, "shortDisplayName": home}},
                    {"homeAway": "away", "score": "2", "team": {"displayName": away, "shortDisplayName": away}},
                ],
            }],
        }],
    }


def _parse(league_id: str, home: str = "Bayern Munich", away: str = "Barcelona") -> dict:
    rows = lr._parse_espn_scoreboard_payload_v4616(
        _payload(league_id, home, away), "soccer", "해외축구", "SOCCER_ALL", "글로벌 축구", "12.17", False)
    assert rows, league_id
    return rows[0]


class SoccerAllLeagueIds(unittest.TestCase):
    def test_womens_champions_league_is_marked_women(self):
        row = _parse("19483")
        self.assertEqual(row["league_full"], "UEFA 여자 챔피언스리그")
        self.assertEqual(row["league"], "여자축구")

    def test_womens_league_cup(self):
        self.assertEqual(_parse("23390", "Newcastle", "Man Utd")["league_full"], "잉글랜드 여자 리그컵")

    def test_cups_get_their_name(self):
        self.assertEqual(_parse("3951", "Arosa", "Atlético Madrid")["league_full"], "스페인 국왕컵")
        self.assertEqual(_parse("3920", "Liverpool", "AFC Bournemouth")["league_full"], "잉글랜드 EFL컵")
        self.assertEqual(_parse("3956", "Napoli", "Fiorentina")["league_full"], "코파 이탈리아")

    def test_unknown_id_stays_generic(self):
        self.assertEqual(_parse("99999")["league_full"], "글로벌 축구")


if __name__ == "__main__":
    unittest.main()
