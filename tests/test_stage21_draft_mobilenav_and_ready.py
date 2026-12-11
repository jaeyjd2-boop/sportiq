"""Stage 21 (18th final polish) tests:
1. /picks draft autosave (sportiq_pick_draft_v1), #qpDraftRestoredHint, #qpClearDraftBtn (min-height: 32px)
2. Shared mobile 5-tab bottom nav (#sqSubMobileNav) with aria-current="page" on /matches, /picks, /leaderboard,
   /standings/epl, /team/epl/liverpool + 0 team-page forbidden terms & 0 wagering forbidden terms
3. /api/pro-hub/system-ready HTTP 200 readiness JSON (hub_matches_cached, settlement, verified_predictors_count)
4. /picks/{id} comment form font-size:16px, #qpCommentCharCount, sportiq_saved_author_v1, min-height:36px & aria-label
"""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

KST = timezone(timedelta(hours=9))

_FORBIDDEN_TERMS = (
    "\ubc30\ub2f9",
    "\uc624\uc988",
    "\ub4dc\ub86d\uc624\uc988",
    "\ucf08\ub9ac",
    "kelly",
    "no-vig",
    "\uc801\uc911\uae08",
    "\ud569\uc131\ubc30\ub2f9",
)

_TEAM_FORBIDDEN_TERMS = (
    "\uc608\uc0c1",
    "\ud504\ub9ac\ubdf0",
    "\ubc30\ub2f9",
    "\ubd84\uc11d",
    "zynktv",
)


class Stage21DraftMobilenavAndReadyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="sportiq_stage21_")
        cls._orig_env = {
            k: os.environ.get(k)
            for k in (
                "SPORTIQ_LOUNGE_DB",
                "SPORTIQ_PRO_HUB_DB",
                "SPORTIQ_FORCE_SQLITE_PICKS",
                "INDEXNOW_ENABLED",
                "SPORTIQ_RESULTS_WARM",
            )
        }
        os.environ["SPORTIQ_LOUNGE_DB"] = os.path.join(cls._tmp.name, "lounge.db")
        os.environ["SPORTIQ_PRO_HUB_DB"] = os.path.join(cls._tmp.name, "pro_hub.db")
        os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
        os.environ["INDEXNOW_ENABLED"] = "0"
        os.environ["SPORTIQ_RESULTS_WARM"] = "0"

        from app.main import app
        from app import sportiq_quick_picks as qp
        from app import sportiq_pick_ledger as pl
        from app import sportiq_pro_hub as ph
        from app import sportiq_team_pages as tp

        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None
        qp._ensure_tables()
        pl.ensure_ledger_schema()
        ph._init_tables()

        cls.client = TestClient(app)
        cls.qp = qp
        cls.pl = pl
        cls.ph = ph
        cls.tp = tp

    @classmethod
    def tearDownClass(cls) -> None:
        for key, orig in cls._orig_env.items():
            if orig is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = orig
        cls.qp._DB_READY = False
        cls.qp._SQ_WAL_READY = False
        cls.pl._SCHEMA_Migrated_DB_KEY = None
        cls._tmp.cleanup()

    def _assert_clean_vocab(self, text: str, label: str = "") -> None:
        low = (text or "").lower()
        for term in _FORBIDDEN_TERMS:
            self.assertNotIn(term.lower(), low, f"Forbidden term {term!r} found in {label}")

    def _insert_pick(
        self,
        *,
        league: str = "EPL",
        match_label: str = "아스널 vs 첼시",
        headline: str = "아스널 홈 압박 우세 2-1 승리 픽",
        author_name: str = "스테이지21유저",
        settlement_status: str = "hit",
        kickoff_offset_hours: int = -4,
    ) -> int:
        now_k = datetime.now(KST)
        c_iso = (now_k - timedelta(hours=8)).isoformat(timespec="seconds")
        ko_iso = (now_k + timedelta(hours=kickoff_offset_hours)).isoformat(timespec="seconds")
        with self.qp._db_tx() as ctx:
            self.qp._q_exec(
                ctx,
                """
                INSERT INTO quick_picks (
                    league, match_label, pick_code, confidence, headline,
                    line1_reason, line2_factor, line3_pick,
                    author_name, author_slug, pin_hash,
                    created_at, updated_at, status,
                    kickoff_at, settlement_status, final_score, settled_at
                ) VALUES (
                    :lg, :ml, 'HOME', 4, :hl,
                    :l1, :l2, :l3,
                    :an, :asg, 'hash',
                    :ca, :ca, 'active',
                    :ko, :st, :fs, :sa
                )
                """,
                {
                    "lg": league,
                    "ml": match_label,
                    "hl": headline,
                    "l1": "최근 5경기 홈 경기 공격 지표와 슈팅 효율이 상대보다 꾸준히 우세합니다.",
                    "l2": "주전 미드필더 출전 가능성과 주말 휴식일 여유를 모두 확인했습니다.",
                    "l3": "후반 주도권을 지키며 2-1 홈 승리로 마무리할 가능성이 높습니다.",
                    "an": author_name,
                    "asg": author_name.lower(),
                    "ca": c_iso,
                    "ko": ko_iso,
                    "st": settlement_status,
                    "fs": "2 : 1" if settlement_status != "pending" else None,
                    "sa": now_k.isoformat(timespec="seconds") if settlement_status != "pending" else None,
                },
            )
            row = self.qp._q_one(ctx, "SELECT MAX(id) AS mid FROM quick_picks")
            return int(row["mid"])

    def test_picks_draft_autosave_and_clear_button(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_sister_links as sl

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(sl, "upcoming_match_cards", return_value=[]):
            resp = self.client.get("/picks")
        self.assertEqual(resp.status_code, 200)
        html_txt = resp.text
        self._assert_clean_vocab(html_txt, "/picks")
        self.assertIn("sportiq_pick_draft_v1", html_txt)
        self.assertIn('id="qpDraftRestoredHint"', html_txt)
        self.assertIn('id="qpClearDraftBtn"', html_txt)
        self.assertIn("min-height:32px", html_txt)

    def test_sub_mobile_5tab_nav_and_team_page_guardrails(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_sister_links as sl

        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        real_epl = {
            "league": "EPL",
            "sport": "soccer",
            "is_sample": False,
            "unavailable": False,
            "updated_at_kst": f"{today_s} 13:00 KST",
            "source": "ESPN",
            "standings": [
                {"rank": 1, "team": "리버풀", "played": 12, "won": 10, "drawn": 1, "lost": 1, "gd": "+19", "points": 31},
            ],
        }
        fake_team = {
            "id": "364",
            "slug": "liverpool",
            "name_en": "Liverpool",
            "rank": 1,
            "gp": 12,
            "w": 10,
            "d": 1,
            "l": 1,
            "pts": 31,
            "gd": 19,
            "pct": None,
            "group": "",
        }
        fake_recent = [
            {"when": datetime.now(KST) - timedelta(days=3), "opp_en": "Chelsea", "home": True, "us": 2, "them": 1, "result": "W"},
            {"when": datetime.now(KST) - timedelta(days=10), "opp_en": "Arsenal", "home": False, "us": 2, "them": 2, "result": "D"},
            {"when": datetime.now(KST) - timedelta(days=17), "opp_en": "Everton", "home": True, "us": 3, "them": 0, "result": "W"},
        ]

        self.tp._PAGE_CACHE.clear()
        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(self.ph, "harvest_live_matches", return_value=[]), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(dc, "get_standings", return_value=real_epl), \
             patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(self.tp, "team_slug_lookup", return_value={}), \
             patch.object(self.tp, "find_team", return_value=fake_team), \
             patch.object(self.tp, "team_schedule", return_value={"done": fake_recent, "next": []}), \
             patch.object(self.tp, "league_teams", return_value=[fake_team]):
            routes = (
                ("/matches", 'href="/matches" aria-current="page"'),
                ("/picks", 'href="/picks" aria-current="page"'),
                ("/leaderboard", 'href="/leaderboard" aria-current="page"'),
                ("/standings/epl", 'id="sqSubMobileNav"'),  # none of the 5 tabs is lit off-tab (12-11)
                ("/team/epl/liverpool", 'id="sqSubMobileNav"'),
            )
            for path, expected_active in routes:
                r = self.client.get(path)
                self.assertEqual(r.status_code, 200, f"GET {path} failed")
                html_txt = r.text
                self._assert_clean_vocab(html_txt, path)
                self.assertIn('id="sqSubMobileNav"', html_txt, f"Missing #sqSubMobileNav on {path}")
                self.assertIn(expected_active, html_txt, f"Missing active tab {expected_active} on {path}")
                self.assertIn("min-height:44px", html_txt)
                if path.startswith(("/standings", "/team/")):
                    self.assertNotIn('href="/" aria-current="page"', html_txt.split('id="sqSubMobileNav"')[1])
                for tab_href in ('href="/"', 'href="/matches"', 'href="/picks"', 'href="/leaderboard"', 'href="/tools"'):
                    self.assertIn(tab_href, html_txt)
                if path.startswith("/team/"):
                    for bad in _TEAM_FORBIDDEN_TERMS:
                        self.assertNotIn(bad.lower(), html_txt.lower(), f"Team forbidden {bad!r} leaked on {path}")

    def test_system_ready_endpoint(self) -> None:
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "s21:epl:ars-liv",
                    "sport": "soccer",
                    "league": "프리미어리그",
                    "home_team": "아스널",
                    "away_team": "리버풀",
                    "state": "pre",
                    "status_text": "예정",
                    "kickoff_kst": f"{today_s} 22:00",
                    "match_date": today_s,
                }
            ],
            notify_indexnow=False,
        )
        for i in range(3):
            self._insert_pick(
                match_label=f"아스널 vs 팀{i}",
                headline=f"아스널 홈 승리 검증 {i+1}",
                author_name="레디공인예측가",
                settlement_status="hit",
            )
        self._insert_pick(
            match_label="풀럼 vs 에버튼",
            headline="풀럼 홈 승리 지연 대기 픽",
            author_name="지연확인유저",
            settlement_status="pending",
            kickoff_offset_hours=-8,
        )

        r = self.client.get("/api/pro-hub/system-ready")
        self.assertEqual(r.status_code, 200)
        self._assert_clean_vocab(r.text, "/api/pro-hub/system-ready")
        d = r.json()
        self.assertTrue(d["ok"])
        self.assertIn("checked_at", d)
        self.assertGreaterEqual(d["hub_matches_cached"], 1)
        self.assertGreaterEqual(d["verified_predictors_count"], 1)
        st = d["settlement"]
        for k in ("daemon_enabled", "daemon_running", "active_total", "settled_total", "pending_total", "stalled_locked_count"):
            self.assertIn(k, st)
        self.assertGreaterEqual(st["settled_total"], 3)
        self.assertGreaterEqual(st["stalled_locked_count"], 1)

    def test_pick_detail_comment_ux_and_button_a11y(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_sister_links as sl

        pid = self._insert_pick(
            match_label="토트넘 vs 뉴캐슬",
            headline="토트넘 홈 화력 우위 2-1 픽",
            author_name="댓글유저테스트",
            settlement_status="pending",
            kickoff_offset_hours=6,
        )
        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(sl, "find_match", return_value=None):
            r = self.client.get(f"/picks/{pid}")
        self.assertEqual(r.status_code, 200)
        html_txt = r.text
        self._assert_clean_vocab(html_txt, f"/picks/{pid}")
        self.assertIn('id="qpCommentCharCount"', html_txt)
        self.assertIn("font-size:16px", html_txt)
        self.assertIn("sportiq_saved_author_v1", html_txt)
        self.assertIn("min-height:36px", html_txt)
        self.assertIn('aria-label="이 3줄 퀵 픽 공감하기"', html_txt)
        self.assertIn('aria-label="킥오프 전 퀵 픽 수정 패널 열기"', html_txt)
        self.assertIn('aria-label="이 3줄 퀵 픽 삭제하기"', html_txt)


if __name__ == "__main__":
    unittest.main()
