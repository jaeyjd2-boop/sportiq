"""GET /v1/leaders/{code}: NBA/NHL/NFL stat leaders from ESPN (2026-12-13)."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import us_leaders

FIX = Path(__file__).parent / "fixtures" / "espn" / "nba_leaders.json"


def data():
    return json.loads(FIX.read_text(encoding="utf-8"))


class SlimTests(unittest.TestCase):
    def test_nba_categories(self):
        out = us_leaders.slim("nba", data())
        self.assertEqual([c["label"] for c in out["categories"]], ["득점", "리바운드", "어시스트"])
        top = out["categories"][0]["rows"][0]
        self.assertEqual((top["rank"], top["player"], top["team"], top["value"]), (1, "Luka Doncic", "Los Angeles Lakers", "35.9"))
        self.assertTrue(all(len(c["rows"]) <= 10 for c in out["categories"]))
        self.assertEqual(out["season"], "2026-27")
        self.assertNotIn("odds", json.dumps(out))

    def test_ties_share_rank(self):
        d = data()
        d["leaders"]["categories"][0]["leaders"][1]["displayValue"] = "35.9"
        rows = us_leaders.slim("nba", d)["categories"][0]["rows"]
        self.assertEqual([r["rank"] for r in rows[:3]], [1, 1, 3])

    def test_no_players_raises(self):
        with self.assertRaises(ValueError):
            us_leaders.slim("nhl", data())


class EndpointTests(unittest.TestCase):
    def setUp(self):
        us_leaders._CACHE.clear()
        app = FastAPI()
        app.include_router(us_leaders.router)
        self.client = TestClient(app)

    def test_endpoint_and_html(self):
        with patch.object(us_leaders, "_fetch", return_value=data()) as f:
            r = self.client.get("/v1/leaders/nba")
            html = us_leaders.leaders_html("nba", lambda en: {"Los Angeles Lakers": "LA 레이커스"}.get(en, en))
        self.assertEqual(r.status_code, 200)
        f.assert_called_once_with("basketball/nba")
        self.assertIn("<td>Luka Doncic</td><td>LA 레이커스</td>", html)
        self.assertIn("경기당 득점", html)

    def test_unknown_and_failure(self):
        self.assertEqual(self.client.get("/v1/leaders/mlb").status_code, 404)
        with patch.object(us_leaders, "_fetch", side_effect=ValueError("HTTP 403")):
            self.assertEqual(self.client.get("/v1/leaders/nfl").status_code, 502)
            self.assertEqual(us_leaders.leaders_html("nfl", str), "")
