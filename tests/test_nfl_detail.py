"""GET /v1/matches/{id}/nfl: ESPN NFL game summary slimmed for ZYNK match pages (2026-12-12)."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import collector, nfl_detail
from tests.test_multisport import make_engine

FIX = Path(__file__).parent / "fixtures" / "espn"


def summary(name, league="nfl"):
    return json.loads((FIX / f"{league}_summary_{name}.json").read_text(encoding="utf-8"))


class SlimSummaryTests(unittest.TestCase):
    def test_finished_game(self):
        out = nfl_detail.slim_summary(summary("final"))
        self.assertEqual(out["state"], "post")
        self.assertEqual((out["home"]["abbr"], out["away"]["abbr"]), ("SEA", "DAL"))
        self.assertEqual(out["home"]["quarters"], ["14", "16", "0", "6"])
        self.assertEqual(out["stats_scope"], "game")
        stats = {s["key"]: s for s in out["team_stats"]}
        self.assertEqual(stats["totalYards"]["label"], "총 전진 야드")
        self.assertIn("possessionTime", stats)
        self.assertNotIn("totalPointsPerGame", stats)
        lead = [l for l in out["leaders"] if l["side"] == "home" and l["category"] == "러시"][0]
        self.assertEqual(lead["player"], "Zach Charbonnet")
        self.assertEqual(out["week"], 13)
        self.assertEqual(out["season_type"], "정규 시즌")
        nfc_west = [d for d in out["divisions"] if d["division"] == "NFC 서부"][0]
        self.assertEqual(nfc_west["teams"][0]["team"], "San Francisco 49ers")   # full name from the team link

    def test_before_kickoff_season_averages(self):
        out = nfl_detail.slim_summary(summary("pre"))
        self.assertEqual(out["state"], "pre")
        self.assertEqual(out["stats_scope"], "season")
        self.assertEqual(out["team_stats"][0]["label"], "경기당 득점")
        self.assertEqual(out["leaders_scope"], "season")
        self.assertEqual(out["home"]["quarters"], [])

    def test_no_betting_data_passes_through(self):
        for name in ("final", "pre"):
            text = json.dumps(nfl_detail.slim_summary(summary(name)), ensure_ascii=False)
            for word in ("odds", "spread", "pickcenter", "predictor", "-3.5", "gameProjection"):
                self.assertNotIn(word, text)

    def test_odd_shape_is_an_error(self):
        with self.assertRaises(ValueError):
            nfl_detail.slim_summary({"header": {"competitions": [{"competitors": []}]}})


class NbaSummaryTests(unittest.TestCase):
    def test_finished_nba_game(self):
        out = nfl_detail.slim_summary(summary("final", "nba"), "NBA")
        self.assertEqual(out["league"], "NBA")
        self.assertEqual((out["home"]["abbr"], out["away"]["abbr"]), ("CHA", "NY"))
        self.assertEqual(out["home"]["quarters"], ["34", "28", "24", "17"])
        stats = {s["key"]: s for s in out["team_stats"]}
        self.assertEqual(stats["fieldGoalsMade-fieldGoalsAttempted"]["away"], "40-82")
        self.assertEqual(stats["totalRebounds"]["label"], "리바운드")
        lead = [l for l in out["leaders"] if l["side"] == "away" and l["category"] == "득점"][0]
        self.assertEqual((lead["player"], lead["line"]), ("Karl-Anthony Towns", "33"))
        self.assertEqual(out["divisions"], [])                 # NBA pages already show conference standings
        self.assertIsNone(out["week"])

    def test_nba_before_tipoff(self):
        out = nfl_detail.slim_summary(summary("pre", "nba"), "NBA")
        self.assertEqual(out["stats_scope"], "season")
        labels = [s["label"] for s in out["team_stats"]]
        self.assertEqual(labels[:2], ["경기당 득점", "경기당 실점"])
        self.assertIn("최근 10경기(승-패)", labels)
        self.assertTrue(any(l["category"] == "경기당 득점" for l in out["leaders"]))

    def test_no_nba_betting_data(self):
        for name in ("final", "pre"):
            text = json.dumps(nfl_detail.slim_summary(summary(name, "nba"), "NBA"), ensure_ascii=False)
            for word in ("odds", "spread", "pickcenter", "predictor", "-3.5", "221.5", "gameProjection"):
                self.assertNotIn(word, text)


class NhlSummaryTests(unittest.TestCase):
    def test_finished_nhl_game(self):
        out = nfl_detail.slim_summary(summary("final", "nhl"), "NHL")
        self.assertEqual(out["league"], "NHL")
        self.assertEqual((out["home"]["abbr"], out["away"]["abbr"]), ("BUF", "EDM"))
        self.assertEqual(out["away"]["quarters"], ["1", "1", "1"])           # periods
        stats = {s["key"]: s for s in out["team_stats"]}
        self.assertEqual((stats["shotsTotal"]["home"], stats["shotsTotal"]["away"]), ("26", "29"))
        self.assertEqual(stats["faceoffPercent"]["label"], "페이스오프 승률(%)")
        lead = [l for l in out["leaders"] if l["side"] == "away" and l["category"] == "포인트"][0]
        self.assertEqual((lead["player"], lead["line"]), ("Connor McDavid", "3"))
        self.assertEqual(out["divisions"], [])

    def test_nhl_before_faceoff_and_no_betting(self):
        out = nfl_detail.slim_summary(summary("pre", "nhl"), "NHL")
        self.assertEqual(out["stats_scope"], "season")
        self.assertEqual([s["label"] for s in out["team_stats"]][:2], ["경기당 득점", "경기당 실점"])
        for name in ("final", "pre"):
            text = json.dumps(nfl_detail.slim_summary(summary(name, "nhl"), "NHL"), ensure_ascii=False)
            for word in ("odds", "spread", "pickcenter", "predictor", "-1.5", "6.5", "gameProjection"):
                self.assertNotIn(word, text)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.eng = make_engine()
        self.patches = [patch.object(collector, "engine", self.eng), patch.object(nfl_detail, "engine", self.eng)]
        for p in self.patches:
            p.start()
        nfl_detail._CACHE.clear()
        app = FastAPI()
        app.include_router(nfl_detail.router)
        self.cl = TestClient(app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def store(self, pid, sport, league="NFL"):
        collector.store_fixtures([{
            "fixture": {"id": pid, "date": "2026-12-07T21:25:00Z", "status": {"short": "FT", "long": "Final"},
                        "venue": {"name": None}, "referee": None},
            "league": {"id": f"espn:{league}", "name": league}, "country": {"name": "USA"},
            "teams": {"home": {"id": "espn:sea", "name": "Seattle Seahawks"}, "away": {"id": "espn:dal", "name": "Dallas Cowboys"}},
            "goals": {"home": 36, "away": 10}}], sport_code=sport)
        with self.eng.connect() as c:
            from sqlalchemy import text
            return c.execute(text("SELECT id FROM matches WHERE provider_match_id=:p"), {"p": pid}).scalar()

    def test_nfl_game_is_cached(self):
        mid = self.store("espn:401873108", "american_football")
        calls = []
        with patch.object(nfl_detail, "_fetch", side_effect=lambda e, *a: calls.append(e) or summary("final")):
            a = self.cl.get(f"/v1/matches/{mid}/nfl")
            b = self.cl.get(f"/v1/matches/{mid}/nfl")
        self.assertEqual(a.status_code, 200)
        self.assertEqual(a.json()["home"]["abbr"], "SEA")
        self.assertEqual(b.json(), a.json())
        self.assertEqual(calls, ["401873108"])                 # second answer from the cache

    def test_nba_route(self):
        mid = self.store("espn:401937107", "basketball", "NBA")
        urls = []
        with patch.object(nfl_detail, "_fetch", side_effect=lambda e, url: urls.append(url) or summary("final", "nba")):
            r = self.cl.get(f"/v1/matches/{mid}/nba")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["league"], "NBA")
        self.assertIn("basketball/nba", urls[0])
        self.assertEqual(self.cl.get(f"/v1/matches/{mid}/nfl").status_code, 404)
        other = self.store("espn:401937999", "basketball", "EuroLeague")
        self.assertEqual(self.cl.get(f"/v1/matches/{other}/nba").status_code, 404)

    def test_nhl_route(self):
        mid = self.store("espn:401892894", "hockey", "NHL")
        urls = []
        with patch.object(nfl_detail, "_fetch", side_effect=lambda e, url: urls.append(url) or summary("final", "nhl")):
            r = self.cl.get(f"/v1/matches/{mid}/nhl")
        self.assertEqual(r.status_code, 200)
        self.assertIn("hockey/nhl", urls[0])
        self.assertEqual(self.cl.get(f"/v1/matches/{mid}/nba").status_code, 404)

    def test_other_sports_and_failures(self):
        mid = self.store("espn:999", "football")
        self.assertEqual(self.cl.get(f"/v1/matches/{mid}/nfl").status_code, 404)
        nfl = self.store("espn:401873200", "american_football")
        with patch.object(nfl_detail, "_fetch", side_effect=ValueError("HTTP 403")):
            self.assertEqual(self.cl.get(f"/v1/matches/{nfl}/nfl").status_code, 502)


if __name__ == "__main__":
    unittest.main()
