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


def summary(name):
    return json.loads((FIX / f"nfl_summary_{name}.json").read_text(encoding="utf-8"))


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

    def store(self, pid, sport):
        collector.store_fixtures([{
            "fixture": {"id": pid, "date": "2026-12-07T21:25:00Z", "status": {"short": "FT", "long": "Final"},
                        "venue": {"name": None}, "referee": None},
            "league": {"id": "espn:NFL", "name": "NFL"}, "country": {"name": "USA"},
            "teams": {"home": {"id": "espn:sea", "name": "Seattle Seahawks"}, "away": {"id": "espn:dal", "name": "Dallas Cowboys"}},
            "goals": {"home": 36, "away": 10}}], sport_code=sport)
        with self.eng.connect() as c:
            from sqlalchemy import text
            return c.execute(text("SELECT id FROM matches WHERE provider_match_id=:p"), {"p": pid}).scalar()

    def test_nfl_game_is_cached(self):
        mid = self.store("espn:401873108", "american_football")
        calls = []
        with patch.object(nfl_detail, "_fetch", side_effect=lambda e: calls.append(e) or summary("final")):
            a = self.cl.get(f"/v1/matches/{mid}/nfl")
            b = self.cl.get(f"/v1/matches/{mid}/nfl")
        self.assertEqual(a.status_code, 200)
        self.assertEqual(a.json()["home"]["abbr"], "SEA")
        self.assertEqual(b.json(), a.json())
        self.assertEqual(calls, ["401873108"])                 # second answer from the cache

    def test_other_sports_and_failures(self):
        mid = self.store("espn:999", "football")
        self.assertEqual(self.cl.get(f"/v1/matches/{mid}/nfl").status_code, 404)
        nfl = self.store("espn:401873200", "american_football")
        with patch.object(nfl_detail, "_fetch", side_effect=ValueError("HTTP 403")):
            self.assertEqual(self.cl.get(f"/v1/matches/{nfl}/nfl").status_code, 502)


if __name__ == "__main__":
    unittest.main()
