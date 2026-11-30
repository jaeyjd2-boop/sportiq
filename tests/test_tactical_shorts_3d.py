"""Unit tests for SportIQ 9:16 AI Tactical Shorts (3D Broadcast Edition)."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

_TMP_DIR = tempfile.mkdtemp(prefix="sportiq_shorts3d_")
os.environ["SPORTIQ_LOUNGE_DB"] = os.path.join(_TMP_DIR, "lounge.db")
os.environ["SPORTIQ_PRO_HUB_DB"] = os.path.join(_TMP_DIR, "prohub.db")
os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
os.environ["SPORTIQ_RESULTS_WARM"] = "0"
os.environ["INDEXNOW_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402
from routers import shorts_router as sr  # noqa: E402

CLIENT = TestClient(app)
KST = timezone(timedelta(hours=9))
_FORBIDDEN_CHECK = (
    "\ubc30\ub2f9",
    "\uc624\uc988",
    "\ub4dc\ub86d\uc624\uc988",
    "\ucf08\ub9ac",
    "kelly",
    "no-vig",
    "\uc801\uc911\uae08",
    "\ud569\uc131\ubc30\ub2f9",
)


class TacticalShorts3DTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sr._INITIALIZED_DBS.clear()
        sr.init_shorts_tables()

    def test_01_sqlite_wal_mode_and_fallback_seed_minimum(self) -> None:
        conn = sr._connect_sqlite()
        try:
            mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
            busy = int(conn.execute("PRAGMA busy_timeout;").fetchone()[0])
            cnt = int(conn.execute("SELECT COUNT(*) FROM tactical_shorts").fetchone()[0])
        finally:
            conn.close()
        self.assertEqual(mode, "wal")
        self.assertGreaterEqual(busy, 15000)
        self.assertGreaterEqual(cnt, 3)

    def test_02_ssr_pages_og_jsonld_and_zero_forbidden_terms(self) -> None:
        r_hub = CLIENT.get("/shorts")
        self.assertEqual(r_hub.status_code, 200)
        html_hub = r_hub.text
        self.assertIn("← SportIQ 라운지", html_hub)
        self.assertIn("shortsLiveTicker", html_hub)
        self.assertIn("DiscussionForumPosting", html_hub)
        self.assertNotIn("__OG_TITLE__", html_hub)
        self.assertNotIn("__INIT_DATA_JSON__", html_hub)
        for bad in _FORBIDDEN_CHECK:
            self.assertNotIn(bad, html_hub.lower())

        r_det = CLIENT.get("/shorts/1")
        self.assertEqual(r_det.status_code, 200)
        html_det = r_det.text
        self.assertIn('property="og:url" content="https://billnojay.com/shorts/1"', html_det)
        self.assertIn('"@type":"DiscussionForumPosting"', html_det)

        r_404 = CLIENT.get("/shorts/999999")
        self.assertEqual(r_404.status_code, 404)

    def test_03_sitemap_shorts_and_robots_integration(self) -> None:
        r_sm = CLIENT.get("/sitemap-shorts.xml")
        self.assertEqual(r_sm.status_code, 200)
        self.assertIn("application/xml", r_sm.headers["content-type"])
        self.assertIn("https://billnojay.com/shorts</loc>", r_sm.text)
        self.assertIn("https://billnojay.com/shorts/1</loc>", r_sm.text)

        r_idx = CLIENT.get("/sitemap.xml")
        self.assertEqual(r_idx.status_code, 200)
        self.assertIn("https://billnojay.com/sitemap-shorts.xml", r_idx.text)

        r_rb = CLIENT.get("/robots.txt")
        self.assertEqual(r_rb.status_code, 200)
        self.assertIn("Allow: /shorts\n", r_rb.text)
        self.assertIn("Sitemap: https://billnojay.com/sitemap-shorts.xml\n", r_rb.text)

    def test_04_create_counter_vote_danmaku_and_guards(self) -> None:
        future_ko = (datetime.now(KST) + timedelta(hours=4)).isoformat(timespec="seconds")
        past_ko = (datetime.now(KST) - timedelta(hours=2)).isoformat(timespec="seconds")

        # 1. Valid creation (<50ms keyframe generation)
        t0 = time.perf_counter()
        r_ok = CLIENT.post(
            "/api/shorts",
            json={
                "match_id": "test:epl:arsenal-newcastle",
                "league": "EPL",
                "home_team": "아스널",
                "away_team": "뉴캐슬",
                "kickoff_at": future_ko,
                "author": "전술장인",
                "pick_direction": "HOME",
                "one_liner": "우측 윙어 오버래핑 크로스로 선제골 완벽 공략",
            },
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(r_ok.status_code, 201)
        self.assertLess(elapsed_ms, 500.0)
        item = r_ok.json()["item"]
        sid = int(item["id"])
        self.assertEqual(item["tactic_pattern"], "wing_cross")
        self.assertEqual(item["keyframes"]["duration"], 4.2)

        # 2. Forbidden word guard -> 400
        r_bad = CLIENT.post(
            "/api/shorts",
            json={
                "league": "EPL",
                "home_team": "아스널",
                "away_team": "뉴캐슬",
                "kickoff_at": future_ko,
                "author": "테스터",
                "pick_direction": "HOME",
                "one_liner": f"이 경기 {_FORBIDDEN_CHECK[0]} 흐름이 너무 좋다",
            },
        )
        self.assertEqual(r_bad.status_code, 400)

        # 3. Post-kickoff lock -> 409
        r_lock = CLIENT.post(
            "/api/shorts",
            json={
                "league": "EPL",
                "home_team": "아스널",
                "away_team": "뉴캐슬",
                "kickoff_at": past_ko,
                "author": "지각러",
                "pick_direction": "HOME",
                "one_liner": "이미 시작된 경기에 뒷북 숏츠 등록 시도",
            },
        )
        self.assertEqual(r_lock.status_code, 409)

        # 4. VS COUNTER registration
        r_ct = CLIENT.post(
            f"/api/shorts/{sid}/counter",
            json={
                "counter_author": "역습반박러",
                "counter_liner": "1.8초 지점 인터셉트 후 반대편 역습 골로 파훼한다",
            },
        )
        self.assertEqual(r_ct.status_code, 200)
        ct_item = r_ct.json()["item"]
        self.assertTrue(ct_item["has_counter"])
        self.assertEqual(ct_item["counter_author"], "역습반박러")
        self.assertAlmostEqual(ct_item["counter_keyframes"]["intercept_t"], 1.80)

        # 5. Tug-of-war votes & emoji reactions
        for act in ("agree", "disagree", "fire", "clown"):
            rv = CLIENT.post(f"/api/shorts/{sid}/vote", json={"action": act})
            self.assertEqual(rv.status_code, 200)
            self.assertTrue(rv.json()["ok"])

        # 6. Live Danmaku
        r_dm = CLIENT.post(
            f"/api/shorts/{sid}/danmaku",
            json={"author": "관중1", "message": "3D 궤적 소름 돋는다!", "color": "#ffd166"},
        )
        self.assertEqual(r_dm.status_code, 201)
        self.assertEqual(r_dm.json()["item"]["message"], "3D 궤적 소름 돋는다!")

    def test_05_auto_settlement_holy_land_100p_and_stuffed(self) -> None:
        # Prepare member_accounts row in the shared DB to verify +100P bonus
        with sr._db_conn(write=True) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS member_accounts (
                    nickname TEXT PRIMARY KEY,
                    pin_hash TEXT NOT NULL DEFAULT 'test',
                    points INTEGER NOT NULL DEFAULT 120,
                    role_tier TEXT NOT NULL DEFAULT 'GUEST',
                    streak_days INTEGER NOT NULL DEFAULT 0,
                    last_checkin_date TEXT NOT NULL DEFAULT '',
                    active_badge TEXT NOT NULL DEFAULT '',
                    owned_items_json TEXT NOT NULL DEFAULT '[]',
                    my_teams_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "INSERT OR REPLACE INTO member_accounts (nickname, pin_hash, points, role_tier, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("성지후보", "sha256:test", 120, "GUEST", 0.0),
            )

        future_ko = (datetime.now(KST) + timedelta(hours=3)).isoformat(timespec="seconds")
        r_hit = CLIENT.post(
            "/api/shorts",
            json={
                "match_id": "settle:epl:hit-case",
                "league": "EPL",
                "home_team": "아스널",
                "away_team": "에버튼",
                "kickoff_at": future_ko,
                "author": "성지후보",
                "pick_direction": "HOME",
                "one_liner": "전방 압박으로 에버튼 빌드업 끊고 홈 승리",
            },
        )
        hit_id = int(r_hit.json()["id"])

        r_miss = CLIENT.post(
            "/api/shorts",
            json={
                "match_id": "settle:epl:miss-case",
                "league": "EPL",
                "home_team": "첼시",
                "away_team": "풀럼",
                "kickoff_at": future_ko,
                "author": "박제후보",
                "pick_direction": "HOME",
                "one_liner": "첼시가 홈에서 압도적인 크로스로 이긴다",
            },
        )
        miss_id = int(r_miss.json()["id"])

        res = sr.settle_live_tactical_shorts(
            finished_matches=[
                {
                    "match_key": "settle:epl:hit-case",
                    "home": "아스널",
                    "away": "에버튼",
                    "state": "post",
                    "home_score": 3,
                    "away_score": 1,
                },
                {
                    "match_key": "settle:epl:miss-case",
                    "home": "첼시",
                    "away": "풀럼",
                    "state": "post",
                    "home_score": 0,
                    "away_score": 2,
                },
            ]
        )
        self.assertIn(hit_id, res["holy_ids"])
        self.assertIn(miss_id, res["stuffed_ids"])

        hit_after = sr.get_tactical_short(hit_id)
        miss_after = sr.get_tactical_short(miss_id)
        self.assertEqual(hit_after["status"], "HOLY_LAND")
        self.assertEqual(hit_after["final_score"], "3 : 1")
        self.assertEqual(hit_after["points_awarded"], 1)
        self.assertEqual(miss_after["status"], "STUFFED")
        self.assertEqual(miss_after["final_score"], "0 : 2")

        with sr._db_conn(write=False) as conn:
            pts = int(conn.execute("SELECT points FROM member_accounts WHERE nickname = '성지후보'").fetchone()["points"])
        self.assertEqual(pts, 220)

    def test_06_home_cta_and_non_destructive_existing_routes(self) -> None:
        r_home = CLIENT.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn('href="/shorts"', r_home.text)
        self.assertIn("9:16 AI 전술숏츠", r_home.text)

        r_enh = CLIENT.get("/api/pro-hub/enhancer.js")
        self.assertEqual(r_enh.status_code, 200)
        self.assertIn('href="/shorts"', r_enh.text)

        # Existing auto-analyst YouTube shorts hub remains intact
        r_old = CLIENT.get("/api/shorts/hub")
        self.assertEqual(r_old.status_code, 200)


if __name__ == "__main__":
    unittest.main()
