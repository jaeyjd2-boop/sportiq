"""GET /v1/matches/{id}/soccer: ESPN football summary matched by kickoff and team names (2026-12-12)."""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import collector, soccer_detail
from tests.test_multisport import make_engine

FIX = Path(__file__).parent / "fixtures" / "espn"


def load(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


KICK = datetime(2026, 12, 6, 14, 0, tzinfo=timezone.utc)


class MatchingTests(unittest.TestCase):
    def test_finds_event_by_kickoff_and_both_names(self):
        events = load("soccer_scoreboard_eng1")["events"]
        self.assertEqual(soccer_detail.find_event(events, KICK, "Everton FC", "Fulham FC")["id"], "401879212")
        self.assertEqual(soccer_detail.find_event(events, KICK, "Newcastle United FC", "Sunderland AFC")["id"], "401878748")
        late = datetime(2026, 12, 6, 16, 30, tzinfo=timezone.utc)
        self.assertEqual(soccer_detail.find_event(events, late, "Tottenham Hotspur FC", "Arsenal FC")["id"], "401879209")

    def test_no_guessing(self):
        events = load("soccer_scoreboard_eng1")["events"]
        self.assertIsNone(soccer_detail.find_event(events, KICK, "Everton FC", "Arsenal FC"))        # one side differs
        self.assertIsNone(soccer_detail.find_event(events, datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc),
                                                   "Everton FC", "Fulham FC"))                      # wrong time
        self.assertFalse(soccer_detail.same_team("Manchester City FC", "Leicester City"))           # 'City' alone is not a match

    def test_short_and_common_names(self):
        self.assertTrue(soccer_detail.same_team("Olympique Lyonnais", "Lyon"))
        self.assertTrue(soccer_detail.same_team("Stade Brestois 29", "Brest"))
        self.assertTrue(soccer_detail.same_team("Stade Rennais FC 1901", "Stade Rennais"))
        self.assertTrue(soccer_detail.same_team("Athletic Club", "Athletic Club"))
        self.assertFalse(soccer_detail.same_team("Stade Rennais FC 1901", "Stade Brestois"))       # 'Stade' alone is not a match
        self.assertFalse(soccer_detail.same_team("Athletic Club", "Atlético Madrid"))


class SummaryTests(unittest.TestCase):
    def test_athlete_ids(self):
        data = json.loads((FIX / "soccer_summary_final.json").read_text(encoding="utf-8"))
        first = next(k for k in data["keyEvents"] if k.get("scoringPlay"))
        first["participants"][0]["athlete"]["id"] = "274197"
        ev = soccer_detail.slim_summary(data)["events"]
        barry = next(e for e in ev if e["player"] == "Thierno Barry")
        self.assertEqual((barry["player_id"], barry["assist_id"]), ("274197", None))
        self.assertTrue(all(e["player_id"] is None for e in ev if e is not barry))  # fixture has no other ids

    def test_lineup_only_players_who_played(self):
        data = json.loads((FIX / "soccer_summary_final.json").read_text(encoding="utf-8"))
        self.assertEqual(soccer_detail.slim_summary(data)["lineup"], [])  # fixture has no rosters
        data["rosters"] = [
            {"homeAway": "home", "roster": [
                {"starter": True, "subbedIn": False, "athlete": {"id": "274197"}},
                {"starter": False, "subbedIn": True, "athlete": {"id": "11"}},
                {"starter": False, "subbedIn": False, "athlete": {"id": "12"}},
            ]},
            {"homeAway": "away", "roster": [{"starter": True, "athlete": {"id": 21}}]},
        ]
        self.assertEqual(soccer_detail.slim_summary(data)["lineup"], [
            {"id": "274197", "side": "home", "starter": True},
            {"id": "11", "side": "home", "starter": False},
            {"id": "21", "side": "away", "starter": True},
        ])

    def test_venue(self):
        data = json.loads((FIX / "soccer_summary_final.json").read_text(encoding="utf-8"))
        self.assertIsNone(soccer_detail.slim_summary(data)["venue"])
        data["gameInfo"] = {"venue": {"fullName": "Hill Dickinson Stadium", "address": {"city": "Liverpool"}}}
        self.assertEqual(soccer_detail.slim_summary(data)["venue"], "Hill Dickinson Stadium")

    def test_stats_and_timeline(self):
        out = soccer_detail.slim_summary(load("soccer_summary_final"))
        self.assertEqual((out["home"]["name"], out["away"]["name"]), ("Everton", "Fulham"))
        stats = {s["key"]: s for s in out["team_stats"]}
        self.assertEqual((stats["possessionPct"]["home"], stats["possessionPct"]["away"]), ("48.8", "51.2"))
        self.assertEqual(stats["totalShots"]["label"], "슈팅")
        self.assertEqual(stats["passes"]["home"], "368/438")
        goals = [e for e in out["events"] if e["kind"] == "goal"]
        self.assertEqual([(g["minute"], g["side"], g["player"]) for g in goals],
                         [("19'", "home", "Thierno Barry"), ("22'", "away", "Hugo Larsson"),
                          ("68'", "home", "Kiernan Dewsbury-Hall"), ("82'", "away", "Kenny Tete")])
        self.assertEqual(goals[1]["assist"], "Rodrigo Muniz")
        self.assertEqual(sum(1 for e in out["events"] if e["kind"] == "yellow"), 3)
        self.assertFalse(any(e["kind"] not in ("goal", "own_goal", "penalty", "yellow", "red") for e in out["events"]))

    def test_no_betting(self):
        text = json.dumps(soccer_detail.slim_summary(load("soccer_summary_final")), ensure_ascii=False)
        for word in ("odds", "spread", "pickcenter", "-0.5", "overUnder"):
            self.assertNotIn(word, text)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.eng = make_engine()
        self.patches = [patch.object(collector, "engine", self.eng), patch.object(soccer_detail, "engine", self.eng)]
        for p in self.patches:
            p.start()
        soccer_detail._CACHE.clear()
        app = FastAPI()
        app.include_router(soccer_detail.router)
        self.cl = TestClient(app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def store(self, pid, league, home, away, sport="football", country="England"):
        collector.store_fixtures([{
            "fixture": {"id": pid, "date": "2026-12-06T14:00:00Z", "status": {"short": "FT", "long": "Final"},
                        "venue": {"name": None}, "referee": None},
            "league": {"id": f"fd:{league}:{country}", "name": league}, "country": {"name": country},
            "teams": {"home": {"id": f"fd:{home}", "name": home}, "away": {"id": f"fd:{away}", "name": away}},
            "goals": {"home": 2, "away": 2}}], sport_code=sport)
        with self.eng.connect() as c:
            from sqlalchemy import text
            return c.execute(text("SELECT id FROM matches WHERE provider_match_id=:p"), {"p": pid}).scalar()

    def fake_get(self, url, **params):
        if url.endswith("/scoreboard"):
            return load("soccer_scoreboard_eng1")
        self.assertEqual(params, {"event": "401879212"})
        return load("soccer_summary_final")

    def test_premier_league_match(self):
        mid = self.store("fd:165084", "Premier League", "Everton FC", "Fulham FC")
        with patch.object(soccer_detail, "_get", side_effect=self.fake_get):
            r = self.cl.get(f"/v1/matches/{mid}/soccer")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["home"]["name"], "Everton")

    def test_uncovered_or_unmatched_is_404(self):
        other = self.store("fd:9", "Some League", "A FC", "B FC")
        self.assertEqual(self.cl.get(f"/v1/matches/{other}/soccer").status_code, 404)
        armenia = self.store("as:9", "Premier League", "Everton FC", "Fulham FC", country="Armenia")
        self.assertEqual(self.cl.get(f"/v1/matches/{armenia}/soccer").status_code, 404)   # same name, other country
        nomatch = self.store("fd:10", "Premier League", "Chelsea FC", "Liverpool FC")
        with patch.object(soccer_detail, "_get", side_effect=self.fake_get):
            self.assertEqual(self.cl.get(f"/v1/matches/{nomatch}/soccer").status_code, 404)
        nba = self.store("espn:1", "NBA", "Boston Celtics", "Miami Heat", sport="basketball")
        self.assertEqual(self.cl.get(f"/v1/matches/{nba}/soccer").status_code, 404)


if __name__ == "__main__":
    unittest.main()
