"""GET /v1/soccer/leaders/{code}: top scorers and assist leaders from ESPN (2026-12-13)."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import soccer_leaders

FIX = Path(__file__).parent / "fixtures" / "espn" / "soccer_statistics_eng1.json"


def data():
    return json.loads(FIX.read_text(encoding="utf-8"))


class SlimTests(unittest.TestCase):
    def test_goals_and_assists(self):
        out = soccer_leaders.slim(data())
        g = out["goals"]
        self.assertEqual(g[0]["player"], "Erling Haaland")
        self.assertEqual((g[0]["rank"], g[0]["value"], g[0]["team"]), (1, 12, "Manchester City"))
        self.assertTrue(all(r["rank"] <= soccer_leaders.TOP for r in g + out["assists"]))
        self.assertEqual(out["assists"][0]["player"], "Declan Rice")
        self.assertEqual(out["assists"][0]["appearances"], 13)
        self.assertNotIn("odds", json.dumps(out))

    def test_ties_share_a_rank(self):
        g = soccer_leaders.slim(data())["goals"]
        sevens = [r for r in g if r["value"] == 7]
        self.assertGreater(len(sevens), 1)
        self.assertEqual({r["rank"] for r in sevens}, {2})

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            soccer_leaders.slim({"stats": []})


class EndpointTests(unittest.TestCase):
    def setUp(self):
        soccer_leaders._CACHE.clear()
        app = FastAPI()
        app.include_router(soccer_leaders.router)
        self.client = TestClient(app)

    def test_covered_league(self):
        with patch.object(soccer_leaders, "_fetch", return_value=data()) as f:
            r = self.client.get("/v1/soccer/leaders/epl")
            self.client.get("/v1/soccer/leaders/epl")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["league"], "epl")
        f.assert_called_once_with("eng.1")

    def test_unknown_league_404_and_failure_502(self):
        self.assertEqual(self.client.get("/v1/soccer/leaders/kleague").status_code, 404)
        with patch.object(soccer_leaders, "_fetch", side_effect=ValueError("HTTP 500")):
            self.assertEqual(self.client.get("/v1/soccer/leaders/laliga").status_code, 502)


if __name__ == "__main__":
    unittest.main()
