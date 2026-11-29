"""Tests for SportIQ Top 1% Upgrade Stages 1 to 3 (app/sportiq_pro_hub.py)."""
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_auto_analyst as aa  # noqa: E402
from app import sportiq_datacenter as dc  # noqa: E402
from app import sportiq_pro_hub as hub  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)
ROOT = os.path.join(os.path.dirname(__file__), "..", "app")


class ProHubStages1To3Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp_db.close()
        os.environ["SPORTIQ_PRO_HUB_DB"] = self.tmp_db.name
        hub._init_tables()

    def tearDown(self) -> None:
        os.environ.pop("SPORTIQ_PRO_HUB_DB", None)
        if os.path.exists(self.tmp_db.name):
            os.unlink(self.tmp_db.name)

    def test_stage1_fake_pro_analysts_removed_and_honest_metrics_zero(self) -> None:
        html_src = open(os.path.join(ROOT, "sportiq_community.html"), encoding="utf-8").read()
        self.assertNotIn("74.2%", html_src)
        self.assertNotIn("71.8%", html_src)
        self.assertIn("var PRO_ANALYSTS = [];", html_src)

        r = CLIENT.get("/api/pro-hub/real-metrics")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["match_votes_count"], 0)

    def test_stage1_auto_analyst_uses_sport_specific_vocabulary(self) -> None:
        nba_post = aa._build_match_analysis(
            {
                "match_key": "nba-1",
                "sport": "농구",
                "league": "NBA",
                "matchup": "레이커스 vs 워리어스",
                "schedule_venue": "11.29 12:00",
                "votes": 0,
                "buzz_score": 88,
            },
            rank_num=2,
            today_kst="2026-11-29",
        )
        self.assertNotIn("역습 효율", nba_post["content"])
        self.assertIn("트랜지션 페이스와 외곽 3점슛 효율", nba_post["content"])

    def test_stage2_standalone_ssr_tools_pages_and_no_odds(self) -> None:
        for path, marker in [
            ("/tools", "승부예측 · 포메이션 도구 모음"),
            ("/tools/win-expectancy", "피타고리안 기대승률(WE) 계산기"),
            ("/tools/simulator", "5-시그널 승부예측 확률 시뮬레이터"),
            ("/tools/tactical-board", "인터랙티브 포메이션 보드"),
        ]:
            r = CLIENT.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertIn(marker, r.text)
            self.assertIn('<a href="/privacy">개인정보처리방침</a>', r.text)
            for forbidden in ("배당", "노비그", "파레이", "적중금", "켈리"):
                self.assertNotIn(forbidden, r.text)

        # /tools/calculator alias works with noindex
        r_alias = CLIENT.get("/tools/calculator")
        self.assertEqual(r_alias.status_code, 200)
        self.assertEqual(r_alias.headers.get("x-robots-tag"), "noindex, follow")

    def test_stage3_canonical_match_hub_bowling_pin_and_voting(self) -> None:
        fake_live = {
            "server_now_kst": "2026.11.29 (일) 12:30 KST",
            "matches": [
                {"id": "kl1-1", "sport": "soccer", "league": "K리그1", "state": "in", "home": "FC서울", "away": "울산 HD", "home_score": 1, "away_score": 0, "match_dt_kst": "14:00", "status_badge": "진행 중", "is_sample": False},
                {"id": "epl-1", "sport": "soccer", "league": "EPL", "state": "pre", "home": "첼시", "away": "아스널", "home_score": 0, "away_score": 0, "match_dt_kst": "01:30", "status_badge": "예정", "is_sample": False},
                {"id": "nba-1", "sport": "basketball", "league": "NBA", "state": "pre", "home": "레이커스", "away": "셀틱스", "home_score": 0, "away_score": 0, "match_dt_kst": "12:30", "status_badge": "예정", "is_sample": False},
                {"id": "nhl-1", "sport": "hockey", "league": "NHL", "state": "pre", "home": "레인저스", "away": "토론토", "home_score": 0, "away_score": 0, "match_dt_kst": "09:00", "status_badge": "예정", "is_sample": False},
            ],
        }
        with patch.object(dc, "get_live_scores", return_value=fake_live):
            bp = CLIENT.get("/api/pro-hub/bowling-pin").json()
            self.assertEqual(bp["count"], 3)
            self.assertEqual({x["league"] for x in bp["items"]}, {"K리그1", "EPL", "NBA"})

            r_dir = CLIENT.get("/matches")
            self.assertEqual(r_dir.status_code, 200)
            self.assertIn("오늘의 핵심 빅매치 3선 매치룸", r_dir.text)

            nba_item = [x for x in bp["items"] if x["league"] == "NBA"][0]
            r_detail = CLIENT.get(nba_item["canonical_path"])
            self.assertEqual(r_detail.status_code, 200)
            self.assertIn('"@type":"SportsEvent"', r_detail.text)
            self.assertIn("트랜지션 페이스와 외곽 3점슛 효율", r_detail.text)
            self.assertNotIn('data-vote="draw"', r_detail.text)

            r_vote = CLIENT.post("/api/pro-hub/match-vote", json={"match_key": "nba-1", "choice": "home"})
            self.assertEqual(r_vote.status_code, 200)
            self.assertEqual(r_vote.json()["votes"]["home"], 1)

            r_sm = CLIENT.get("/sitemap-matches.xml")
            self.assertEqual(r_sm.status_code, 200)
            self.assertIn(nba_item["canonical_path"], r_sm.text)


if __name__ == "__main__":
    unittest.main()
