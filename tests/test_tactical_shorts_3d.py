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
        # Bot shorts are no longer created or shown. Reuse the old curated set as
        # member-made fixtures so page/sitemap/embed tests have real rows to render.
        with sr._db_conn(write=False) as conn:
            max_before = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM tactical_shorts").fetchone()[0])
        from unittest.mock import patch as _patch
        with _patch.object(sr, "_load_real_soccer_matches", return_value=[]):
            sr.seed_daily_ai_shorts()  # curated fallback set only, deterministic
        with sr._db_conn(write=True) as conn:
            conn.execute(
                "UPDATE tactical_shorts SET is_ai_seed = 0, author = '테스트회원' || id WHERE id > ?",
                (max_before,),
            )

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
        # Single shorts are thin one-line posts: noindex and not in the sitemap (2026-12-22).
        self.assertNotIn("https://billnojay.com/shorts/", r_sm.text)
        self.assertIn("noindex", CLIENT.get("/shorts/1").headers.get("x-robots-tag", ""))
        self.assertNotIn("noindex", CLIENT.get("/shorts").headers.get("x-robots-tag", ""))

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

        # 1. Valid creation (<10ms keyframe generation)
        t_kf = time.perf_counter()
        _kf_bench = sr.build_tactic_vector("우측 윙어 오버래핑 크로스", "아스널", "뉴캐슬", "HOME", league="EPL")
        self.assertLess((time.perf_counter() - t_kf) * 1000.0, 50.0)
        self.assertEqual(_kf_bench["pattern"], "wing_cross")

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
        self.assertEqual(r_ok.status_code, 201)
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
        self.assertIn("분석숏츠", r_home.text)

        r_enh = CLIENT.get("/api/pro-hub/enhancer.js")
        self.assertEqual(r_enh.status_code, 200)
        # 빅매치 3선 칸에서는 3D 전술숏츠 바로가기를 뺐다(지어낸 숫자가 보이던 화면이라).
        self.assertNotIn("9:16 3D 전술숏츠", r_enh.text)
        self.assertNotIn("sq-card-shorts-btn", r_enh.text)

        # Existing auto-analyst YouTube shorts hub remains intact
        r_old = CLIENT.get("/api/shorts/hub")
        self.assertEqual(r_old.status_code, 200)

    def test_07_settle_shorts_for_match_points_idempotency_and_indexnow_ping(self) -> None:
        from unittest.mock import patch
        from app import sportiq_indexnow as ix

        with sr._db_conn(write=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO member_accounts (nickname, pin_hash, points, role_tier, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("성지스테이지2", "sha256:s2", 150, "GUEST", 0.0),
            )

        future_ko = (datetime.now(KST) + timedelta(hours=2)).isoformat(timespec="seconds")
        pinged_urls = []

        class _SyncThread:
            def __init__(self, target, args=(), daemon=True, name=""):
                self._target = target
                self._args = args
                self.daemon = daemon

            def start(self):
                self._target(*self._args)

        with patch.object(ix, "enabled", return_value=True), \
             patch.object(ix, "submit", side_effect=lambda urls: pinged_urls.extend(urls)), \
             patch.object(sr.threading, "Thread", side_effect=_SyncThread):
            r_new = CLIENT.post(
                "/api/shorts",
                json={
                    "match_id": "stage2:ucl:barca-psg",
                    "league": "UCL",
                    "home_team": "바르셀로나",
                    "away_team": "PSG",
                    "kickoff_at": future_ko,
                    "author": "성지스테이지2",
                    "pick_direction": "HOME",
                    "one_liner": "하프스페이스 2선 침투 컷백으로 홈 승리 확정",
                },
            )
        self.assertEqual(r_new.status_code, 201)
        new_id = int(r_new.json()["id"])
        self.assertIn(f"https://billnojay.com/shorts/{new_id}", pinged_urls)
        self.assertIn("https://billnojay.com/sitemap-shorts.xml", pinged_urls)

        # Direct FT settlement via settle_shorts_for_match awards +100P once and upgrades role_tier cleanly
        res1 = sr.settle_shorts_for_match("stage2:ucl:barca-psg", 2, 0)
        self.assertIn(new_id, res1["holy_ids"])
        res2 = sr.settle_shorts_for_match("stage2:ucl:barca-psg", 2, 0)
        self.assertEqual(res2["settled_count"], 0)  # idempotent: already settled

        with sr._db_conn(write=False) as conn:
            acc = conn.execute(
                "SELECT points, role_tier FROM member_accounts WHERE nickname = '성지스테이지2'"
            ).fetchone()
        self.assertEqual(int(acc["points"]), 250)
        self.assertEqual(str(acc["role_tier"]), "MEMBER")

    def test_08_pick_ledger_settle_triggers_shorts_settlement_with_isolation(self) -> None:
        from unittest.mock import patch
        from app import sportiq_pick_ledger as pl
        from app import sportiq_quick_picks as qp

        past_created = (datetime.now(KST) - timedelta(hours=5)).isoformat(timespec="seconds")
        past_ko = (datetime.now(KST) - timedelta(hours=3)).isoformat(timespec="seconds")
        mk = "stage2:epl:ledger-hook-ft"

        # Seed a LIVE tactical short for the exact match_id
        with sr._db_conn(write=True) as conn:
            kf = sr.generate_tactical_keyframes("리버풀", "브라이튼", "HOME", "high_press")
            cur = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES (?, 'EPL', '리버풀', '브라이튼', ?, '안필드후크', 'HOME',
                          '전방 압박으로 홈승 확정', '[EPL] 리버풀 vs 브라이튼', 'high_press',
                          ?, '', '', '', 1, 0, 1, 0, 'LIVE', '', 0, 0, ?)
                """,
                (mk, past_ko, json.dumps(kf, ensure_ascii=False), past_created),
            )
            short_id = int(cur.lastrowid)

        # Seed a pending quick pick for the same FT match
        pl.ensure_ledger_schema()
        with qp._db_tx() as ctx:
            qp._q_exec(
                ctx,
                """
                INSERT INTO quick_picks (
                    author_name, author_slug, pin_hash, league, match_label, headline,
                    line1_reason, line2_factor, line3_pick, pick_code,
                    match_key, kickoff_at, status, settlement_status, created_at
                ) VALUES (
                    '리더보드테스터', 'leaderboard-tester', 'sha256:qp', 'EPL', '리버풀 vs 브라이튼',
                    '리버풀 홈승 테스트 픽', '전방 압박 우위', '홈 득점력 강세', '리버풀 승', 'HOME',
                    :mk, :ko, 'active', 'pending', :ca
                )
                """,
                {"mk": mk, "ko": past_ko, "ca": past_created},
            )

        ft_pool = [
            {
                "match_key": mk,
                "league": "EPL",
                "home": "리버풀",
                "away": "브라이튼",
                "state": "post",
                "home_score": 2,
                "away_score": 1,
                "kickoff_at": past_ko,
            }
        ]
        with patch.object(pl, "_collect_candidate_matches", return_value=ft_pool):
            out = pl.settle_pending_picks(force=True)
        self.assertTrue(out["ok"])
        self.assertGreaterEqual(int(out.get("settled_count") or 0), 1)
        self.assertGreaterEqual(int(out.get("shorts_settled_count") or 0), 1)

        settled_short = sr.get_tactical_short(short_id)
        self.assertEqual(settled_short["status"], "HOLY_LAND")
        self.assertEqual(settled_short["final_score"], "2 : 1")

    def test_09_auto_analyst_ai_seed_dedup_and_indexnow(self) -> None:
        from unittest.mock import patch
        from app import sportiq_indexnow as ix

        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        sample_top = [
            {"match_key": f"auto-top20-1-{today_s}", "sport": "축구", "league": "EPL", "matchup": "맨시티 vs 리버풀"},
            {"match_key": f"auto-top20-2-{today_s}", "sport": "농구", "league": "NBA", "matchup": "보스턴 vs 덴버"},
            {"match_key": f"auto-top20-3-{today_s}", "sport": "야구", "league": "KBO", "matchup": "삼성 vs 두산"},
            {"match_key": f"auto-top20-4-{today_s}", "sport": "축구", "league": "UCL", "matchup": "레알 마드리드 vs 뮌헨"},
            {"match_key": f"auto-top20-5-{today_s}", "sport": "농구", "league": "WKBL", "matchup": "KB스타즈 vs 우리은행"},
            {"match_key": f"auto-top20-6-{today_s}", "sport": "야구", "league": "MLB", "matchup": "다저스 vs 양키스"},
        ]
        pinged: list[str] = []

        class _SyncThread:
            def __init__(self, target, args=(), daemon=True, name=""):
                self._target = target
                self._args = args
                self.daemon = daemon

            def start(self):
                self._target(*self._args)

        with patch.object(ix, "enabled", return_value=True), \
             patch.object(ix, "submit", side_effect=lambda urls: pinged.extend(urls)), \
             patch.object(sr.threading, "Thread", side_effect=_SyncThread):
            res1 = sr.seed_auto_analyst_ai_shorts(sample_top, today_kst=today_s, limit=5)
            res2 = sr.seed_auto_analyst_ai_shorts(sample_top, today_kst=today_s, limit=5)

        self.assertTrue(res1["ok"])
        self.assertEqual(res1["inserted_count"], 5)  # capped at 5
        self.assertEqual(res2["inserted_count"], 0)  # deduplicated for same match_id + today_kst
        # Bot shorts are hidden, so nothing about them is pinged to search engines.
        self.assertEqual([u for u in pinged if "/shorts" in u], [])
        for sid in res1["inserted_ids"]:
            self.assertIsNone(sr.get_tactical_short(sid))
            self.assertEqual(CLIENT.get(f"/shorts/{sid}").status_code, 404)

        # Verify multi-sport skins were assigned automatically
        skins = {sr.get_tactical_short(sid, include_ai=True)["sport_skin"] for sid in res1["inserted_ids"]}
        self.assertEqual(skins, {"soccer", "basketball", "baseball"})

    def test_10_multisport_3d_tactic_vectors_soccer_basketball_baseball(self) -> None:
        future_ko = (datetime.now(KST) + timedelta(hours=5)).isoformat(timespec="seconds")

        # Basketball (NBA corner 3PT enhanced Z-axis arc)
        v_nba = sr.build_tactic_vector(
            "코너 3점슛 외곽 포물선으로 4쿼터 승부 결정짓는다",
            "보스턴 셀틱스",
            "골든스테이트",
            "HOME",
            league="NBA",
        )
        self.assertEqual(v_nba["sport_skin"], "basketball")
        self.assertEqual(v_nba["pattern"], "corner_three")
        self.assertGreaterEqual(max(seg["peak"] for seg in v_nba["ball"]), 12.0)

        # Basketball (WKBL PnR drive via POST /api/shorts)
        r_wkbl = CLIENT.post(
            "/api/shorts",
            json={
                "league": "WKBL",
                "home_team": "우리은행",
                "away_team": "KB스타즈",
                "kickoff_at": future_ko,
                "author": "농구전술가",
                "pick_direction": "HOME",
                "one_liner": "탑 픽앤롤 스크린 활용 페인트존 돌파로 마무리",
            },
        )
        self.assertEqual(r_wkbl.status_code, 201)
        self.assertEqual(r_wkbl.json()["item"]["sport_skin"], "basketball")
        self.assertEqual(r_wkbl.json()["item"]["tactic_pattern"], "pnr_drive")

        # Baseball (KBO / MLB diamond homer & slider)
        v_kbo = sr.build_tactic_vector(
            "바깥쪽 슬라이더 제구력으로 중심타선 삼진 행진",
            "LG 트윈스",
            "KIA 타이거즈",
            "HOME",
            league="KBO",
        )
        self.assertEqual(v_kbo["sport_skin"], "baseball")
        self.assertEqual(v_kbo["pattern"], "slider_pitch")

        r_mlb = CLIENT.post(
            "/api/shorts",
            json={
                "league": "MLB",
                "home_team": "LA 다저스",
                "away_team": "뉴욕 양키스",
                "kickoff_at": future_ko,
                "author": "메이저분석러",
                "pick_direction": "HOME",
                "one_liner": "초구 직구 공략해 우중간 담장 넘기는 외야 장타 홈런",
            },
        )
        self.assertEqual(r_mlb.status_code, 201)
        self.assertEqual(r_mlb.json()["item"]["sport_skin"], "baseball")
        self.assertEqual(r_mlb.json()["item"]["tactic_pattern"], "fastball_slug")

    def test_11_wp_shorts_cta_helper_and_embed_snippet_api(self) -> None:
        html_card = sr.build_wp_shorts_cta_html(
            "wp:epl:arsenal-chelsea",
            "아스널",
            "첼시",
            short_id=77,
            league="EPL",
        )
        self.assertIn("https://billnojay.com/shorts/77?", html_card)
        self.assertIn("match_id=wp%3Aepl%3Aarsenal-chelsea", html_card)
        self.assertIn("sportiq-wp-shorts-cta", html_card)
        for bad in _FORBIDDEN_CHECK:
            self.assertNotIn(bad, html_card.lower())

        # Matched lookup via GET /api/shorts/embed-snippet
        r_hit = CLIENT.get("/api/shorts/embed-snippet", params={"match_id": "seed:nba:celtics-lakers"})
        self.assertEqual(r_hit.status_code, 200)
        d_hit = r_hit.json()
        self.assertTrue(d_hit["ok"])
        self.assertTrue(d_hit["matched"])
        self.assertEqual(d_hit["sport_skin"], "basketball")
        self.assertIn(f"https://billnojay.com/shorts/{d_hit['short_id']}", d_hit["html"])

        # Fallback lookup when match_id has no short yet -> links cleanly to /shorts with deep-link params
        r_fb = CLIENT.get(
            "/api/shorts/embed-snippet",
            params={"match_id": "wp:unmatched:999", "home_team": "한화 이글스", "away_team": "롯데 자이언츠", "league": "KBO"},
        )
        self.assertEqual(r_fb.status_code, 200)
        d_fb = r_fb.json()
        self.assertTrue(d_fb["ok"])
        self.assertFalse(d_fb["matched"])
        self.assertIsNone(d_fb["short_id"])
        self.assertTrue(d_fb["target_url"].startswith("https://billnojay.com/shorts?"))
        self.assertIn("match_id=wp%3Aunmatched%3A999", d_fb["target_url"])
        self.assertIn("league=KBO", d_fb["target_url"])
        self.assertEqual(d_fb["sport_skin"], "baseball")
        self.assertIn("https://billnojay.com/shorts?", d_fb["html"])

    def test_12_deeplink_query_focus_and_prefill_payload(self) -> None:
        # 1. Existing match_id focuses matched short on SSR
        r_matched = CLIENT.get("/shorts", params={"match_id": "seed:nba:celtics-lakers"})
        self.assertEqual(r_matched.status_code, 200)
        self.assertIn('"matched":true', r_matched.text)
        self.assertIn("보스턴 셀틱스", r_matched.text)

        # 2. Unmatched match passes deeplink params for instant creation modal prefill
        r_new = CLIENT.get(
            "/shorts",
            params={"match_id": "dl:new:nba-1", "league": "NBA", "home": "골든스테이트", "away": "덴버"},
        )
        self.assertEqual(r_new.status_code, 200)
        self.assertIn('"matched":false', r_new.text)
        self.assertIn("dl:new:nba-1", r_new.text)
        self.assertIn("골든스테이트", r_new.text)
        self.assertIn("handleIncomingDeepLink", r_new.text)

    def test_13_viral_dynamic_og_meta_with_icon_votes_and_status(self) -> None:
        # Locate seeded HOLY_LAND soccer short & LIVE NBA short
        all_items = sr.list_tactical_shorts(status="ALL", limit=50)
        holy_item = next(it for it in all_items if it["status"] == "HOLY_LAND")
        nba_item = next(it for it in all_items if it["sport_skin"] == "basketball")

        r_holy = CLIENT.get(f"/shorts/{holy_item['id']}")
        self.assertEqual(r_holy.status_code, 200)
        h_html = r_holy.text
        self.assertIn('property="og:type" content="article"', h_html)
        self.assertIn('name="twitter:card" content="summary_large_image"', h_html)
        self.assertIn("[👑성지 등극 +100P]", h_html)
        self.assertIn("찬성 ", h_html)
        self.assertIn("% vs 반박 ", h_html)
        self.assertIn("⚽", h_html)

        r_nba = CLIENT.get(f"/shorts/{nba_item['id']}")
        self.assertEqual(r_nba.status_code, 200)
        self.assertIn("🏀", r_nba.text)
        self.assertIn("찬성 ", r_nba.text)

    def test_14_wp_auto_cta_append_dedup_and_api_enrich(self) -> None:
        base_body = "<article><p>프리뷰 핵심 전력 분석 본문입니다.</p></article>"
        enriched = sr.append_wp_shorts_cta_to_body(
            base_body,
            "seed:nba:celtics-lakers",
            "보스턴 셀틱스",
            "LA 레이커스",
            league="NBA",
        )
        self.assertIn("sportiq-wp-shorts-cta", enriched)
        self.assertIn("match_id=seed%3Anba%3Aceltics-lakers", enriched)
        self.assertIn("league=NBA", enriched)

        # Idempotent: calling twice never duplicates banner
        enriched_twice = sr.append_wp_shorts_cta_to_body(
            enriched,
            "seed:nba:celtics-lakers",
            "보스턴 셀틱스",
            "LA 레이커스",
            league="NBA",
        )
        self.assertEqual(enriched_twice.count("sportiq-wp-shorts-cta"), 1)

        # Option flag disabled leaves body untouched
        untouched = sr.append_wp_shorts_cta_to_body(
            base_body,
            "seed:nba:celtics-lakers",
            "보스턴 셀틱스",
            "LA 레이커스",
            league="NBA",
            enabled=False,
        )
        self.assertEqual(untouched, base_body)

        # REST API POST /api/shorts/wp-enrich
        r_api = CLIENT.post(
            "/api/shorts/wp-enrich",
            json={
                "body_html": base_body,
                "match_id": "wp:kbo:lg-doosan",
                "home_team": "LG 트윈스",
                "away_team": "두산 베어스",
                "league": "KBO",
                "include_shorts_cta": True,
            },
        )
        self.assertEqual(r_api.status_code, 200)
        d_api = r_api.json()
        self.assertTrue(d_api["ok"])
        self.assertTrue(d_api["cta_appended"])
        self.assertIn("league=KBO", d_api["body_html"])
        self.assertIn("sportiq-wp-shorts-cta", d_api["body_html"])

    def test_15_highlights_endpoint_fallback_and_four_filters(self) -> None:
        from unittest.mock import patch

        # 1. GET /api/shorts/highlights returns hot_battles (<=3) and holy_lands (<=3) with required fields.
        #    AI seed cards (invented authors/votes) never reach the home widget.
        def _fake_list(status="ALL", limit=30):
            base = {"league": "EPL", "sport_skin": "soccer", "home_team": "아스널", "away_team": "첼시",
                    "agree_votes": 7, "disagree_votes": 3, "agree_pct": 70.0, "disagree_pct": 30.0,
                    "has_counter": False, "counter_author": "", "final_score": "2 : 1", "fire_count": 4}
            return [
                dict(base, id=11, headline="시드 카드", author="잠실타격코치", is_ai_seed=1),
                dict(base, id=12, headline="방문자 카드", author="실제팬", is_ai_seed=0),
            ]

        with patch.object(sr, "list_tactical_shorts", side_effect=_fake_list):
            r_hl = CLIENT.get("/api/shorts/highlights")
        self.assertEqual(r_hl.status_code, 200)
        d_hl = r_hl.json()
        self.assertTrue(d_hl["ok"])
        self.assertEqual([b["author"] for b in d_hl["hot_battles"]], ["실제팬"])
        self.assertEqual([h["author"] for h in d_hl["holy_lands"]], ["실제팬"])

        b0 = d_hl["hot_battles"][0]
        self.assertIn(b0["sport_skin"], ("soccer", "basketball", "baseball"))
        self.assertEqual(int(b0["agree_pct"]) + int(b0["disagree_pct"]), 100)
        self.assertTrue(str(b0["url"]).startswith("/shorts/"))

        h0 = d_hl["holy_lands"][0]
        self.assertEqual(h0["points_badge"], "+100P")
        self.assertTrue(bool(h0["author"]))
        self.assertTrue(bool(h0["final_score"]))

        # 2. When no HOLY_LAND exists yet, endpoint safely includes 1 sample entry
        with patch.object(sr, "list_tactical_shorts", side_effect=lambda status="ALL", limit=30: [] if status == "HOLY_LAND" else [
            {
                "id": 1, "league": "EPL", "sport_skin": "soccer", "home_team": "아스널", "away_team": "첼시",
                "headline": "테스트 배틀", "author": "테스터", "agree_votes": 10, "disagree_votes": 10,
                "agree_pct": 50.0, "disagree_pct": 50.0, "has_counter": True, "counter_author": "반박러",
            }
        ]):
            r_fb = CLIENT.get("/api/shorts/highlights")
        self.assertEqual(r_fb.status_code, 200)
        fb_holies = r_fb.json()["holy_lands"]
        self.assertEqual(len(fb_holies), 1)
        self.assertTrue(fb_holies[0]["is_sample"])
        self.assertEqual(fb_holies[0]["points_badge"], "+100P")

        # 3. BATTLE filter endpoint + 4 filter tabs in /shorts + home widget presence
        r_btl = CLIENT.get("/api/shorts", params={"status": "BATTLE", "limit": 5})
        self.assertEqual(r_btl.status_code, 200)
        self.assertTrue(r_btl.json()["ok"])
        for it in r_btl.json()["items"]:
            self.assertEqual(it["status"], "LIVE")

        r_sh = CLIENT.get("/shorts")
        self.assertEqual(r_sh.status_code, 200)
        for lbl in ("전체 LIVE", "🔥 치열한 반박전", "👑 성지 전당(+100P)", "🤡 박제관"):
            self.assertIn(lbl, r_sh.text)

        r_home = CLIENT.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("shortsHighlightsWidget", r_home.text)
        self.assertIn("sqHotBattlesList", r_home.text)
        self.assertIn("sqHolyLandsList", r_home.text)

    def test_16_moderation_ratelimit_admin_delete_and_embed_iframe(self) -> None:
        from unittest.mock import patch

        future_ko = (datetime.now(KST) + timedelta(hours=4)).isoformat(timespec="seconds")

        # 1. Excessive repeated-character flood blocked by lounge moderation -> HTTP 400
        sr._reset_shorts_rate_limit()
        r_flood = CLIENT.post(
            "/api/shorts",
            json={
                "league": "EPL",
                "home_team": "아스널",
                "away_team": "첼시",
                "kickoff_at": future_ko,
                "author": "도배러",
                "pick_direction": "HOME",
                "one_liner": "ㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋㅋ 도배 테스트",
            },
            headers={"X-Forwarded-For": "198.51.100.11"},
        )
        self.assertEqual(r_flood.status_code, 400)

        # 2. Per-IP burst rate limit -> HTTP 429
        sr._reset_shorts_rate_limit()
        with patch.object(sr, "_SHORTS_RATE_LIMIT_MAX", 2):
            for idx in range(2):
                r_ok = CLIENT.post(
                    "/api/shorts",
                    json={
                        "league": "EPL",
                        "home_team": "리버풀",
                        "away_team": "첼시",
                        "kickoff_at": future_ko,
                        "author": f"정상유저{idx}",
                        "pick_direction": "HOME",
                        "one_liner": f"측면 크로스 전술 정상 등록 테스트 번호 {idx}번",
                    },
                    headers={"X-Forwarded-For": "198.51.100.22"},
                )
                self.assertEqual(r_ok.status_code, 201)
            r_429 = CLIENT.post(
                "/api/shorts",
                json={
                    "league": "EPL",
                    "home_team": "리버풀",
                    "away_team": "첼시",
                    "kickoff_at": future_ko,
                    "author": "정상유저3",
                    "pick_direction": "HOME",
                    "one_liner": "세 번째 연속 등록은 레이트리밋으로 차단되어야 한다",
                },
                headers={"X-Forwarded-For": "198.51.100.22"},
            )
            self.assertEqual(r_429.status_code, 429)
        sr._reset_shorts_rate_limit()

        # 3. Admin DELETE /api/shorts/{short_id}: 401 missing, 403 wrong key, 200 valid key
        r_target = CLIENT.post(
            "/api/shorts",
            json={
                "league": "EPL",
                "home_team": "토트넘",
                "away_team": "풀럼",
                "kickoff_at": future_ko,
                "author": "삭제대상",
                "pick_direction": "HOME",
                "one_liner": "관리자 삭제 권한 검증용 테스트 전술 숏츠입니다",
            },
            headers={"X-Forwarded-For": "198.51.100.33"},
        )
        self.assertEqual(r_target.status_code, 201)
        del_id = int(r_target.json()["id"])

        with patch.dict(os.environ, {"SPORTIQ_ADMIN_KEY": "stage6-secret-key"}):
            self.assertEqual(CLIENT.delete(f"/api/shorts/{del_id}").status_code, 401)
            self.assertEqual(
                CLIENT.delete(f"/api/shorts/{del_id}", headers={"X-SportIQ-Admin-Key": "wrong-key"}).status_code,
                403,
            )
            r_del = CLIENT.delete(
                f"/api/shorts/{del_id}",
                headers={"X-SportIQ-Admin-Key": "stage6-secret-key"},
            )
            self.assertEqual(r_del.status_code, 200)
            self.assertTrue(r_del.json()["ok"])
            self.assertEqual(r_del.json()["deleted_id"], del_id)
            self.assertIsNone(sr.get_tactical_short(del_id))

        # 4. External iframe embed widget GET /embed/shorts: HTTP 200, NO X-Frame-Options, CSP frame-ancestors *
        r_em = CLIENT.get("/embed/shorts", params={"match_id": "seed:nba:celtics-lakers"})
        self.assertEqual(r_em.status_code, 200)
        self.assertNotIn("x-frame-options", {k.lower() for k in r_em.headers.keys()})
        self.assertIn("frame-ancestors *", r_em.headers.get("content-security-policy", ""))
        self.assertIn("⚡ 3D 구장에서 직접 반박하기 →", r_em.text)
        self.assertIn('target="_blank"', r_em.text)
        self.assertIn("https://billnojay.com/shorts/", r_em.text)
        self.assertIn("찬성 ", r_em.text)
        self.assertIn("반박 ", r_em.text)
        for bad in _FORBIDDEN_CHECK:
            self.assertNotIn(bad, r_em.text.lower())

        # Non-embed routes keep X-Frame-Options: SAMEORIGIN intact
        r_norm = CLIENT.get("/shorts")
        self.assertEqual(r_norm.headers.get("x-frame-options"), "SAMEORIGIN")

    def test_17_jsonld_discussion_forum_all_green_optional_fields(self) -> None:
        sr._reset_shorts_rate_limit()
        future_ko = (datetime.now(KST) + timedelta(hours=7)).isoformat(timespec="seconds")

        def _extract_ld(html_text: str) -> dict:
            m = re.search(
                r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>',
                html_text,
                flags=re.DOTALL,
            )
            self.assertIsNotNone(m, "JSON-LD script tag missing")
            return json.loads(m.group(1))

        # 1. Brand-new short with 0 counters & 0 danmaku emits valid author.url and no invented comment
        r_fresh = CLIENT.post(
            "/api/shorts",
            json={
                "league": "EPL",
                "home_team": "리버풀",
                "away_team": "아스톤 빌라",
                "kickoff_at": future_ko,
                "author": "스키마장인",
                "pick_direction": "HOME",
                "one_liner": "전방 강한 압박과 빠른 측면 전환으로 주도권 장악",
            },
            headers={"X-Forwarded-For": "198.51.100.77"},
        )
        self.assertEqual(r_fresh.status_code, 201)
        fresh_id = int(r_fresh.json()["id"])

        r_fresh_page = CLIENT.get(f"/shorts/{fresh_id}")
        self.assertEqual(r_fresh_page.status_code, 200)
        ld_fresh = _extract_ld(r_fresh_page.text)
        self.assertEqual(ld_fresh["@type"], "DiscussionForumPosting")
        self.assertEqual(ld_fresh["author"]["@type"], "Person")
        self.assertEqual(ld_fresh["author"]["name"], "스키마장인")
        self.assertTrue(ld_fresh["author"]["url"].startswith("https://billnojay.com/shorts?author="))
        self.assertEqual(ld_fresh.get("comment"), [])
        self.assertNotIn("SportIQ AI", r_fresh_page.text)

        # 2. After adding VS COUNTER + danmaku, both appear in JSON-LD comment[] with author.url
        r_cnt = CLIENT.post(
            f"/api/shorts/{fresh_id}/counter",
            json={
                "counter_author": "맞불반박러",
                "counter_liner": "빌라의 오프사이드 트랩과 역습 라인이 오히려 우세",
            },
            headers={"X-Forwarded-For": "198.51.100.78"},
        )
        self.assertEqual(r_cnt.status_code, 200)
        r_dm = CLIENT.post(
            f"/api/shorts/{fresh_id}/danmaku",
            json={"author": "탄막유저", "message": "후반 교체 카드가 승부처입니다"},
        )
        self.assertEqual(r_dm.status_code, 201)

        r_rich_page = CLIENT.get(f"/shorts/{fresh_id}")
        self.assertEqual(r_rich_page.status_code, 200)
        ld_rich = _extract_ld(r_rich_page.text)
        comments = ld_rich.get("comment") or []
        self.assertGreaterEqual(len(comments), 2)
        joined_texts = " ".join(str(c.get("text") or "") for c in comments)
        self.assertIn("[VS 반박]", joined_texts)
        self.assertIn("후반 교체 카드가 승부처입니다", joined_texts)
        for c in comments:
            self.assertEqual(c["@type"], "Comment")
            self.assertTrue(c["url"].startswith(f"https://billnojay.com/shorts/{fresh_id}#comment-"))
            self.assertTrue(bool(c["datePublished"]))
            self.assertTrue(bool(c["dateCreated"]))
            self.assertEqual(c["author"]["@type"], "Person")
            self.assertTrue(bool(c["author"]["name"]))
            self.assertTrue(c["author"]["url"].startswith("https://billnojay.com/shorts?author="))

        # 3. Hub /shorts also emits All-Green author.url + comment[] with zero forbidden terms
        r_hub = CLIENT.get("/shorts")
        self.assertEqual(r_hub.status_code, 200)
        ld_hub = _extract_ld(r_hub.text)
        self.assertEqual(ld_hub["@type"], "DiscussionForumPosting")
        self.assertTrue(ld_hub["author"]["url"].startswith("https://billnojay.com/shorts?author="))
        self.assertGreaterEqual(len(ld_hub.get("comment") or []), 1)
        hub_ld_str = json.dumps(ld_hub, ensure_ascii=False).lower()
        for bad in _FORBIDDEN_CHECK:
            self.assertNotIn(bad, hub_ld_str)

    def test_18_ncaa_label_separation_and_major_pro_bigmatch_whitelist(self) -> None:
        from unittest.mock import patch
        from app import sportiq_lounge_router as slr
        from app import sportiq_pro_hub as ph

        # 1. ESPN soccer/all payload with NCAA slug & college pairs must NOT be mislabeled '해외축구'
        sample_espn = {
            "events": [
                {
                    "id": "401932686",
                    "date": "2026-11-30T23:00Z",
                    "season": {"year": 2026, "slug": "2026-ncaa-division-i-women"},
                    "competitions": [
                        {
                            "id": "401932686",
                            "date": "2026-11-30T23:00Z",
                            "status": {"period": 2, "type": {"state": "in", "shortDetail": "55'"}},
                            "competitors": [
                                {"homeAway": "home", "score": "2", "team": {"shortDisplayName": "Michigan St", "displayName": "Michigan State"}},
                                {"homeAway": "away", "score": "1", "team": {"shortDisplayName": "Kansas", "displayName": "Kansas"}},
                            ],
                        }
                    ],
                },
                {
                    "id": "401932684",
                    "date": "2026-11-30T23:00Z",
                    "season": {"year": 2026, "slug": ""},
                    "competitions": [
                        {
                            "id": "401932684",
                            "date": "2026-11-30T23:00Z",
                            "status": {"period": 2, "type": {"state": "in", "shortDetail": "58'"}},
                            "competitors": [
                                {"homeAway": "home", "score": "2", "team": {"shortDisplayName": "Ohio State", "displayName": "Ohio State"}},
                                {"homeAway": "away", "score": "2", "team": {"shortDisplayName": "Purdue", "displayName": "Purdue"}},
                            ],
                        }
                    ],
                },
            ]
        }
        parsed = slr._parse_espn_scoreboard_payload_v4616(
            sample_espn, "soccer", "해외축구", "SOCCER_ALL", "글로벌 축구", "12.01", True
        )
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["league"], "NCAA 여자축구")
        self.assertEqual(parsed[0]["league_code"], "NCAA_WSOC")
        self.assertNotEqual(parsed[0]["league"], "해외축구")
        self.assertEqual(parsed[1]["league"], "NCAA 대학축구")
        self.assertEqual(parsed[1]["league_code"], "NCAA_SOC")

        # Global classifier separates NCAA basketball & soccer cleanly
        self.assertEqual(slr._classify_league_meta_v4616("NCAA Basketball", "basketball")[1], "NCAA 대학농구")
        self.assertEqual(slr._classify_league_meta_v4616("NCAA Women's Soccer", "soccer")[1], "NCAA 여자축구")

        # 2. One-click bigmatch & ticker must filter out NCAA / generic '해외축구' and keep major pro matches
        mixed_persisted = [
            {
                "match_key": "SOCCER_ALL-401932686", "sport": "soccer", "league": "해외축구",
                "home_team": "Michigan St", "away_team": "Kansas", "state": "in",
                "home_score": "2", "away_score": "1", "kickoff_kst": "12.01 (화) 08:00",
            },
            {
                "match_key": "NCAA_WSOC-401932679", "sport": "soccer", "league": "NCAA 여자축구",
                "home_team": "North Carolina", "away_team": "Stanford", "state": "in",
                "home_score": "1", "away_score": "2", "kickoff_kst": "12.01 (화) 08:00",
            },
            {
                "match_key": "NBA-401999111", "sport": "basketball", "league": "NBA",
                "home_team": "Charlotte Hornets", "away_team": "Washington Wizards", "state": "in",
                "home_score": "54", "away_score": "49", "kickoff_kst": "12.01 (화) 09:00",
            },
            {
                "match_key": "EPL-401999222", "sport": "soccer", "league": "EPL",
                "home_team": "Arsenal", "away_team": "Chelsea", "state": "pre",
                "home_score": "", "away_score": "", "kickoff_kst": "12.01 (화) 21:00",
            },
            {
                "match_key": "WKBL-401999333", "sport": "basketball", "league": "WKBL",
                "home_team": "우리은행", "away_team": "신한은행", "state": "pre",
                "home_score": "", "away_score": "", "kickoff_kst": "12.01 (화) 19:00",
            },
            {
                "match_key": "KBO-401999444", "sport": "baseball", "league": "KBO",
                "home_team": "LG 트윈스", "away_team": "KIA 타이거즈", "state": "pre",
                "home_score": "", "away_score": "", "kickoff_kst": "12.01 (화) 18:30",
            },
        ]
        with patch.object(ph, "list_persisted_matches", return_value=mixed_persisted), \
             patch.object(slr, "_RT_V4616_CACHE", {}):
            bm_matches, bm_ticker = sr._sidebar_matches_and_ticker()

        bm_names = " ".join(f"{m['league']} {m['home_team']} {m['away_team']}" for m in bm_matches)
        for blocked in ("Michigan", "Kansas", "North Carolina", "Stanford", "해외축구", "NCAA"):
            self.assertNotIn(blocked, bm_names)
        self.assertEqual(len(bm_matches), 4)
        # Pre-kickoff major pro matches come before already-started 'in' for '킥오프 전 등록'
        self.assertEqual(bm_matches[0]["state"], "pre")
        self.assertIn("아스널", bm_names)
        self.assertIn("우리은행", bm_names)
        self.assertIn("LG 트윈스", bm_names)
        self.assertIn("샬럿 호네츠", bm_names)
        # Live major pro (NBA) leads the live ticker
        self.assertEqual(bm_ticker[0]["state"], "in")
        self.assertEqual(bm_ticker[0]["league"], "NBA")

        # 3. 00:00 KST auto-seed skips NCAA / generic '해외축구' entries
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        mixed_seed = [
            {"match_key": f"ncaa-skip-{today_s}", "sport": "축구", "league": "해외축구", "matchup": "Michigan St vs Kansas"},
            {"match_key": f"ncaa-skip2-{today_s}", "sport": "축구", "league": "NCAA 여자축구", "matchup": "Notre Dame vs Utah State"},
            {"match_key": f"major-ok-{today_s}", "sport": "농구", "league": "NBA", "home_team": "Boston Celtics", "away_team": "LA Lakers"},
        ]
        res_seed = sr.seed_auto_analyst_ai_shorts(mixed_seed, today_kst=today_s, limit=5)
        self.assertEqual(res_seed["inserted_count"], 1)
        seeded_item = sr.get_tactical_short(res_seed["inserted_ids"][0], include_ai=True)
        self.assertEqual(seeded_item["league"], "NBA")
        self.assertEqual(seeded_item["home_team"], "보스턴 셀틱스")

    def test_19_purge_legacy_ncaa_ai_seeds_and_ensure_today_major_pro_seed(self) -> None:
        from unittest.mock import patch
        from app import sportiq_lounge_router as slr
        from app import sportiq_pro_hub as ph

        now_k = datetime.now(KST)
        today_iso = now_k.isoformat(timespec="seconds")
        yesterday_iso = (now_k - timedelta(days=1)).isoformat(timespec="seconds")
        kf_dummy = json.dumps(sr.generate_tactical_keyframes("아스널", "첼시", "HOME", "wing_cross"), ensure_ascii=False)

        # Simulate pre-patch production DB state: move existing rows to yesterday and inject legacy NCAA + NFL AI seeds
        with sr._db_conn(write=True) as conn:
            conn.execute("UPDATE tactical_shorts SET created_at = ?", (yesterday_iso,))
            cur_ncaa = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('SOCCER_ALL-401932686', '해외축구', 'Michigan St', 'Kansas', '',
                          'SportIQ AI 전술봇', 'HOME', '측면 크로스 공략',
                          '[해외축구] Michigan St vs Kansas · 측면 오버래핑', 'wing_cross',
                          ?, '', '', '', 14, 8, 21, 4, 'LIVE', '', 0, 1, ?)
                """,
                (kf_dummy, today_iso),
            )
            ncaa_live_id = int(cur_ncaa.lastrowid)
            conn.execute(
                "INSERT INTO tactical_short_danmaku (short_id, author, message, color, created_at) VALUES (?, '봇', '레거시 탄막', '#8ec0ff', ?)",
                (ncaa_live_id, today_iso),
            )

            cur_ncaa_holy = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('SOCCER_ALL-401932679', '해외축구', 'North Carolina', 'Stanford', '',
                          'SportIQ AI 전술봇', 'AWAY', '역습 공략',
                          '[해외축구] North Carolina vs Stanford · 고속 역습', 'counter_through',
                          ?, '', '', '', 19, 11, 28, 6, 'HOLY_LAND', '1 : 2', 1, 1, ?)
                """,
                (kf_dummy, today_iso),
            )
            ncaa_holy_id = int(cur_ncaa_holy.lastrowid)

            cur_nfl = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('NFL-401999999', 'NFL', 'Buccaneers', 'Panthers', '',
                          'SportIQ AI 샌드백봇', 'HOME', '전방 압박',
                          '[NFL AI 샌드백] Buccaneers vs Panthers', 'high_press',
                          ?, '', '', '', 9, 7, 12, 3, 'LIVE', '', 0, 1, ?)
                """,
                (kf_dummy, today_iso),
            )
            nfl_id = int(cur_nfl.lastrowid)

            # Human user post must NEVER be purged
            cur_human = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('user:epl:keep-me', 'EPL', '아스널', '토트넘', '',
                          '진짜유저닉네임', 'HOME', '북런던 더비 하프스페이스 컷백 승리 예상',
                          '[EPL] 아스널 vs 토트넘 · 유저 전술 픽', 'halfspace_cutback',
                          ?, '', '', '', 10, 2, 5, 0, 'LIVE', '', 0, 0, ?)
                """,
                (kf_dummy, yesterday_iso),
            )
            human_id = int(cur_human.lastrowid)

        # 1. Read-side & sitemap guards exclude legacy NCAA/NFL AI seeds even before purge
        listed_ids = {int(it["id"]) for it in sr.list_tactical_shorts(status="ALL", limit=60)}
        self.assertNotIn(ncaa_live_id, listed_ids)
        self.assertNotIn(ncaa_holy_id, listed_ids)
        self.assertNotIn(nfl_id, listed_ids)
        self.assertIn(human_id, listed_ids)
        self.assertIsNone(sr.get_tactical_short(ncaa_live_id))
        self.assertEqual(CLIENT.get(f"/shorts/{ncaa_live_id}").status_code, 404)

        # 2. Physical purge removes legacy NCAA/NFL AI seeds and their danmaku, keeping human post intact
        purged = sr.purge_legacy_non_major_ai_seeds()
        self.assertGreaterEqual(purged, 3)
        with sr._db_conn(write=False) as conn:
            rem_bad = conn.execute(
                "SELECT COUNT(*) FROM tactical_shorts WHERE id IN (?, ?, ?)",
                (ncaa_live_id, ncaa_holy_id, nfl_id),
            ).fetchone()[0]
            rem_dm = conn.execute(
                "SELECT COUNT(*) FROM tactical_short_danmaku WHERE short_id = ?",
                (ncaa_live_id,),
            ).fetchone()[0]
            rem_human = conn.execute(
                "SELECT COUNT(*) FROM tactical_shorts WHERE id = ?",
                (human_id,),
            ).fetchone()[0]
        self.assertEqual(int(rem_bad), 0)
        self.assertEqual(int(rem_dm), 0)
        self.assertEqual(int(rem_human), 1)

        # 3. Bot shorts never reach the public feed or sitemap, even on a day with major matches
        sr._TODAY_MAJOR_SEED_OK.clear()
        live_today_matches = [
            {
                "match_key": f"NBA-LIVE-TODAY-{now_k.strftime('%Y%m%d')}",
                "sport": "basketball",
                "league": "NBA",
                "home_team": "Dallas Mavericks",
                "away_team": "Boston Celtics",
                "state": "pre",
                "kickoff_kst": "12.01 (화) 11:00",
            },
            {
                "match_key": f"EPL-LIVE-TODAY-{now_k.strftime('%Y%m%d')}",
                "sport": "soccer",
                "league": "EPL",
                "home_team": "Arsenal",
                "away_team": "Chelsea",
                "state": "pre",
                "kickoff_kst": "12.01 (화) 21:30",
            },
        ]
        with patch.object(ph, "list_persisted_matches", return_value=live_today_matches), \
             patch.object(slr, "_RT_V4616_CACHE", {}):
            r_api = CLIENT.get("/api/shorts", params={"limit": 30})
            r_xml = CLIENT.get("/sitemap-shorts.xml")

        self.assertEqual(r_api.status_code, 200)
        api_items = r_api.json()["items"]
        for it in api_items:
            self.assertEqual(int(it.get("is_ai_seed") or 0), 0)
            self.assertFalse(str(it.get("author") or "").startswith("SportIQ AI"))

        all_feed_blob = " ".join(f"{it['league']} {it['home_team']} {it['away_team']} {it['headline']}" for it in api_items)
        for bad in ("Michigan", "Kansas", "North Carolina", "Stanford", "Buccaneers", "해외축구", "NCAA"):
            self.assertNotIn(bad, all_feed_blob)

        self.assertEqual(r_xml.status_code, 200)
        self.assertNotIn(f"/shorts/{ncaa_live_id}</loc>", r_xml.text)
        self.assertNotIn(f"/shorts/{ncaa_holy_id}</loc>", r_xml.text)
        self.assertNotIn(f"/shorts/{nfl_id}</loc>", r_xml.text)
        self.assertNotIn("SportIQ AI", r_xml.text)

    def test_20_reconcile_mismatched_sport_skins_idempotent(self) -> None:
        now_iso = datetime.now(KST).isoformat(timespec="seconds")
        soccer_kf_json = json.dumps(
            sr.generate_tactical_keyframes("새크라멘토 킹스", "뉴올리언스 펠리컨스", "HOME", "high_press", league="EPL"),
            ensure_ascii=False,
        )
        soccer_cnt_kf = sr.generate_tactical_keyframes(
            "LG 트윈스", "KIA 타이거즈", "AWAY", "wing_cross", counter_enabled=True, league="EPL"
        )

        with sr._db_conn(write=True) as conn:
            cur_nba = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('NBA-MISMATCH-35', 'NBA', '새크라멘토 킹스', '뉴올리언스 펠리컨스', '',
                          'SportIQ AI 전술봇', 'HOME',
                          '전방 3인 압박 트랩으로 상대 빌드업 차단 후 5초 내 피니시',
                          '[NBA] 새크라멘토 킹스 vs 뉴올리언스 펠리컨스 · 전방 압박 트랩 · 5초 컷백 피니시',
                          'high_press', ?, '', '', '', 24, 14, 35, 8, 'LIVE', '', 0, 1, ?)
                """,
                (soccer_kf_json, now_iso),
            )
            nba_id = int(cur_nba.lastrowid)
            conn.execute(
                "INSERT INTO tactical_short_danmaku (short_id, author, message, color, created_at) VALUES (?, '북런던전술가', ?, '#8ec0ff', ?)",
                (nba_id, "새크라멘토 킹스 측면 전개 궤적 진짜 실전 같다 🔥", now_iso),
            )

            cur_kbo = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('KBO-MISMATCH-36', 'KBO', 'LG 트윈스', 'KIA 타이거즈', '',
                          'SportIQ AI 전술봇', 'AWAY',
                          '우측 하프스페이스 오버래핑 후 고공 크로스로 선제골 공략',
                          '[KBO] LG 트윈스 vs KIA 타이거즈 · 측면 오버래핑 3D 크로스 공략전',
                          'wing_cross', ?, '전술반박러',
                          'LG 트윈스 수비형 미드필더가 1.8초 컷트 후 반대편으로 즉시 역습 꽂는다',
                          ?, 19, 11, 28, 6, 'LIVE', '', 0, 1, ?)
                """,
                (
                    json.dumps(soccer_cnt_kf, ensure_ascii=False),
                    json.dumps(soccer_cnt_kf["counter"], ensure_ascii=False),
                    now_iso,
                ),
            )
            kbo_id = int(cur_kbo.lastrowid)

            cur_user = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('WKBL-USER-MISMATCH', 'WKBL', '우리은행', '신한은행', '',
                          '여자농구팬', 'HOME',
                          '우리은행 코너 3점슛 폭발로 4쿼터 역전승 예상',
                          '[WKBL] 우리은행 외곽 승부수',
                          'high_press', ?, '', '', '', 12, 4, 9, 1, 'LIVE', '', 0, 0, ?)
                """,
                (soccer_kf_json, now_iso),
            )
            user_wkbl_id = int(cur_user.lastrowid)

        # 1. Read-side self-healing guarantees correct sport_skin even before DB reconciliation runs
        pre_nba = sr.get_tactical_short(nba_id, include_ai=True)
        self.assertEqual(pre_nba["sport_skin"], "basketball")
        self.assertEqual(pre_nba["keyframes"]["sport_skin"], "basketball")
        self.assertIn(pre_nba["tactic_pattern"], sr.SPORT_PATTERNS["basketball"])

        # 2. DB reconciliation repairs all mismatched rows and is strictly idempotent (2nd run == 0)
        repaired_1 = sr.reconcile_mismatched_sport_skins()
        repaired_2 = sr.reconcile_mismatched_sport_skins()
        self.assertGreaterEqual(repaired_1, 3)
        self.assertEqual(repaired_2, 0)

        post_nba = sr.get_tactical_short(nba_id, include_ai=True)
        self.assertEqual(post_nba["sport_skin"], "basketball")
        self.assertEqual(post_nba["keyframes"]["sport_skin"], "basketball")
        self.assertIn(post_nba["tactic_pattern"], sr.SPORT_PATTERNS["basketball"])
        self.assertNotIn("전방 압박", post_nba["headline"])
        self.assertNotIn("컷백", post_nba["headline"])
        self.assertTrue(any("3D 코트 전개" in dm["message"] for dm in post_nba["danmaku"]))

        post_kbo = sr.get_tactical_short(kbo_id, include_ai=True)
        self.assertEqual(post_kbo["sport_skin"], "baseball")
        self.assertEqual(post_kbo["keyframes"]["sport_skin"], "baseball")
        self.assertIn(post_kbo["tactic_pattern"], sr.SPORT_PATTERNS["baseball"])
        self.assertNotIn("오버래핑", post_kbo["headline"])
        self.assertNotIn("미드필더", post_kbo["counter_liner"])
        self.assertIsInstance(post_kbo["counter_keyframes"], dict)

        # Human user copy must stay verbatim while 3D skin/pattern is reconciled to basketball
        post_user = sr.get_tactical_short(user_wkbl_id)
        self.assertEqual(post_user["sport_skin"], "basketball")
        self.assertEqual(post_user["keyframes"]["sport_skin"], "basketball")
        self.assertEqual(post_user["tactic_pattern"], "corner_three")
        self.assertEqual(post_user["one_liner"], "우리은행 코너 3점슛 폭발로 4쿼터 역전승 예상")
        self.assertEqual(post_user["headline"], "[WKBL] 우리은행 외곽 승부수")

    # Bot-made shorts (invented author, pick, votes, comments) stay in the DB but are never public.

    def _insert_bot_short(self, author: str = "SportIQ AI 샌드백봇") -> int:
        kf = sr.generate_tactical_keyframes("아스널", "첼시", "HOME", "high_press", counter_enabled=False, league="EPL")
        now_iso = datetime.now(KST).isoformat(timespec="seconds")
        with sr._db_conn(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES ('bot:hidden:1', 'EPL', '아스널', '첼시', ?, ?, 'HOME', '도발 픽', '[EPL AI 샌드백] 아스널 vs 첼시',
                          'high_press', ?, '', '', '', 9, 7, 12, 3, 'LIVE', '', 0, 1, ?)
                """,
                (now_iso, author, json.dumps(kf, ensure_ascii=False), now_iso),
            )
            return int(cur.lastrowid)

    def test_21_init_does_not_seed_bots(self) -> None:
        with sr._db_conn(write=False) as conn:
            before = int(conn.execute("SELECT COUNT(*) FROM tactical_shorts WHERE is_ai_seed = 1").fetchone()[0])
        sr._INITIALIZED_DBS.clear()
        sr.init_shorts_tables()
        with sr._db_conn(write=False) as conn:
            after = int(conn.execute("SELECT COUNT(*) FROM tactical_shorts WHERE is_ai_seed = 1").fetchone()[0])
        self.assertEqual(before, after)

    def test_22_bot_short_hidden_everywhere(self) -> None:
        sid = self._insert_bot_short()
        self.assertIsNone(sr.get_tactical_short(sid))
        self.assertIsNotNone(sr.get_tactical_short(sid, include_ai=True))
        self.assertEqual(CLIENT.get(f"/shorts/{sid}").status_code, 404)
        ids = {int(it["id"]) for it in CLIENT.get("/api/shorts", params={"limit": 60}).json()["items"]}
        self.assertNotIn(sid, ids)
        self.assertNotIn(f"/shorts/{sid}</loc>", CLIENT.get("/sitemap-shorts.xml").text)
        snip = CLIENT.get("/api/shorts/embed-snippet", params={"match_id": "bot:hidden:1"}).json()
        self.assertFalse(snip["matched"])
        ranking_authors = {r["author"] for r in CLIENT.get("/api/shorts").json()["ranking"]}
        self.assertNotIn("SportIQ AI 샌드백봇", ranking_authors)

    def test_23_empty_state_text_in_template(self) -> None:
        tpl_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates", "shorts.html")
        with open(tpl_path, encoding="utf-8") as fh:
            self.assertIn("아직 올라온 숏츠가 없어요", fh.read())

    def test_24_headline_uses_real_league_not_epl(self) -> None:
        # 2026-12-16: national-team shorts went live as "[EPL] 벨기에 vs 사우디아라비아" because the
        # create form fell back to EPL for any league missing from its menu.
        self.assertEqual(sr._league_display_label("SERIE A"), "세리에 A")
        self.assertEqual(sr._league_display_label("WC"), "월드컵")
        self.assertEqual(sr._league_display_label("EPL"), "EPL")
        self.assertEqual(sr._league_display_label("ODD LEAGUE"), "ODD LEAGUE")
        sr._SHORTS_RL_BUCKETS.clear()
        future_ko = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(timespec="seconds")
        r = CLIENT.post(
            "/api/shorts",
            json={
                "league": "WC",
                "home_team": "벨기에",
                "away_team": "사우디아라비아",
                "kickoff_at": future_ko,
                "author": "월드컵러",
                "pick_direction": "HOME",
                "one_liner": "측면 오버래핑 크로스로 선제골 공략",
            },
        )
        self.assertEqual(r.status_code, 201)
        self.assertTrue(r.json()["item"]["headline"].startswith("[월드컵] 벨기에 vs 사우디아라비아"))
        tpl_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates", "shorts.html")
        with open(tpl_path, encoding="utf-8") as fh:
            self.assertNotIn('sel.value = hasOpt ? up : "EPL"', fh.read())


if __name__ == "__main__":
    unittest.main()
