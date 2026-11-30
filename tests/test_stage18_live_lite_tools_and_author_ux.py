"""Stage 18 (15th upgrade) tests:
1. /api/pro-hub/matches-live-lite 200 JSON schema + 15s cache & /matches data-mkey polling script
2. /team/epl/liverpool SportsTeam memberOf.url schema + settled pick badges + 0 team-page forbidden terms
3. /tools/simulator & /tools/tactical-board query prefill, live match chips, and share URL buttons
4. /picks/author/{slug} #auLeagueFilterBar & /picks/{id} #qpAuthorMorePicks + 0 forbidden terms
"""
from __future__ import annotations

import json
import os
import re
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


class Stage18LiveLiteToolsAndAuthorUxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="sportiq_stage18_")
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
        match_label: str = "리버풀 vs 아스널",
        pick_code: str = "HOME",
        headline: str = "리버풀 홈 전방 압박 우위 2-1 승리 픽",
        author_name: str = "스테이지18유저",
        settlement_status: str = "pending",
        match_key: str | None = None,
    ) -> int:
        now_k = datetime.now(KST)
        c_iso = now_k.isoformat(timespec="seconds")
        ko_iso = (now_k + timedelta(hours=4)).isoformat(timespec="seconds")
        with self.qp._db_tx() as ctx:
            self.qp._q_exec(
                ctx,
                """
                INSERT INTO quick_picks (
                    league, match_label, pick_code, confidence, headline,
                    line1_reason, line2_factor, line3_pick,
                    author_name, author_slug, pin_hash,
                    created_at, updated_at, status,
                    match_key, kickoff_at, settlement_status
                ) VALUES (
                    :lg, :ml, :pc, 4, :hl,
                    :l1, :l2, :l3,
                    :an, :asg, 'hash',
                    :ca, :ca, 'active',
                    :mk, :ko, :st
                )
                """,
                {
                    "lg": league,
                    "ml": match_label,
                    "pc": pick_code,
                    "hl": headline,
                    "l1": "최근 5경기 홈 공격 지표와 슈팅 효율이 상대보다 꾸준히 높습니다.",
                    "l2": "주전 수비진 복귀와 휴식일 여유를 모두 확인한 상태입니다.",
                    "l3": "후반 주도권을 지키며 2-1 홈 승리로 마무리할 가능성이 높습니다.",
                    "an": author_name,
                    "asg": author_name.lower(),
                    "ca": c_iso,
                    "mk": match_key,
                    "ko": ko_iso,
                    "st": settlement_status,
                },
            )
            row = self.qp._q_one(ctx, "SELECT MAX(id) AS mid FROM quick_picks")
            return int(row["mid"])

    def test_matches_live_lite_api_cache_and_dom_polling(self) -> None:
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "s18:epl:liv-ars",
                    "sport": "soccer",
                    "league": "프리미어리그",
                    "home_team": "리버풀",
                    "away_team": "아스널",
                    "home_score": "2",
                    "away_score": "1",
                    "state": "in",
                    "status_text": "후반 68분",
                    "kickoff_kst": f"{today_s} 22:00",
                    "match_date": today_s,
                }
            ],
            notify_indexnow=False,
        )
        self._insert_pick(
            league="EPL",
            match_label="리버풀 vs 아스널",
            headline="리버풀 홈 화력 우세 2-1 홈승",
            author_name="라이브유저",
            match_key="s18:epl:liv-ars",
        )

        with self.ph._LIVE_LITE_LOCK:
            self.ph._LIVE_LITE_CACHE.clear()

        call_count = [0]
        orig_list = self.ph.list_persisted_matches

        def _counting_list(*args, **kwargs):
            call_count[0] += 1
            return orig_list(*args, **kwargs)

        with patch.object(self.ph, "list_persisted_matches", side_effect=_counting_list):
            r1 = self.client.get("/api/pro-hub/matches-live-lite")
            r2 = self.client.get("/api/pro-hub/matches-live-lite")

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self._assert_clean_vocab(r1.text, "/api/pro-hub/matches-live-lite")
        d1 = r1.json()
        d2 = r2.json()
        self.assertTrue(d1["ok"])
        self.assertIn("updated_at", d1)
        self.assertEqual(d1["updated_at"], d2["updated_at"])
        self.assertEqual(call_count[0], 1)

        hit_item = next((it for it in d1["items"] if it["match_key"] == "s18:epl:liv-ars"), None)
        self.assertIsNotNone(hit_item)
        self.assertEqual(hit_item["state"], "in")
        self.assertEqual(hit_item["home_score"], "2")
        self.assertEqual(hit_item["away_score"], "1")
        self.assertGreaterEqual(hit_item["picks_count"], 1)
        for req_k in ("match_key", "slug", "state", "status_text", "home_score", "away_score", "votes_total", "picks_count"):
            self.assertIn(req_k, hit_item)

        with patch.object(self.ph, "harvest_live_matches", return_value=orig_list(limit=120)):
            rm = self.client.get("/matches")
        self.assertEqual(rm.status_code, 200)
        self._assert_clean_vocab(rm.text, "/matches")
        self.assertIn('data-mkey="s18:epl:liv-ars"', rm.text)
        self.assertIn("/api/pro-hub/matches-live-lite", rm.text)
        self.assertIn("visibilityState", rm.text)

    def test_team_page_schema_memberof_url_and_settled_pick_badges(self) -> None:
        self._insert_pick(
            league="EPL",
            match_label="리버풀 vs 첼시",
            headline="리버풀 홈 압박 승리 예상 프리뷰 분석",
            author_name="리버풀팬분석가",
            settlement_status="hit",
        )
        self._insert_pick(
            league="EPL",
            match_label="리버풀 vs 맨시티",
            headline="리버풀 원정 무승부 픽",
            author_name="안필드관전러",
            settlement_status="miss",
        )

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
        with patch.object(self.tp, "find_team", return_value=fake_team), \
             patch.object(self.tp, "team_schedule", return_value={"done": fake_recent, "next": []}), \
             patch.object(self.tp, "league_teams", return_value=[fake_team]):
            resp = self.client.get("/team/epl/liverpool")
        self.assertEqual(resp.status_code, 200)
        html_txt = resp.text
        self._assert_clean_vocab(html_txt, "/team/epl/liverpool")
        for bad in _TEAM_FORBIDDEN_TERMS:
            self.assertNotIn(bad.lower(), html_txt.lower(), f"Team forbidden term {bad!r} leaked on /team/epl/liverpool")

        ld_matches = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html_txt, flags=re.S)
        sports_team_ld = None
        for blk in ld_matches:
            obj = json.loads(blk)
            if obj.get("@type") == "SportsTeam":
                sports_team_ld = obj
                break
        self.assertIsNotNone(sports_team_ld)
        self.assertEqual(sports_team_ld["url"], "https://billnojay.com/team/epl/liverpool")
        self.assertEqual(sports_team_ld["memberOf"]["@type"], "SportsOrganization")
        self.assertEqual(sports_team_ld["memberOf"]["url"], "https://billnojay.com/standings/epl")
        self.assertIn("[적중]", html_txt)
        self.assertIn("[미적중]", html_txt)
        self.assertIn("min-height:32px", html_txt)

    def test_simulator_and_tactical_board_prefill_chips_and_share_buttons(self) -> None:
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "s18:epl:ars-che",
                    "sport": "soccer",
                    "league": "프리미어리그",
                    "home_team": "아스널",
                    "away_team": "첼시",
                    "state": "pre",
                    "status_text": "예정",
                    "kickoff_kst": f"{today_s} 23:30",
                    "match_date": today_s,
                }
            ],
            notify_indexnow=False,
        )

        with patch.object(self.ph, "_lookup_match_forecast", return_value={"available": True, "expected_goals": {"home": 1.65, "away": 1.12}}):
            r_sim = self.client.get("/tools/simulator?hlam=1.6&alam=1.1&home=아스널&away=첼시")
        self.assertEqual(r_sim.status_code, 200)
        self._assert_clean_vocab(r_sim.text, "/tools/simulator")
        self.assertIn('id="simLiveMatchChips"', r_sim.text)
        self.assertIn('id="simShareUrlBtn"', r_sim.text)
        self.assertIn("시뮬레이션 조건 링크 복사", r_sim.text)
        self.assertIn("아스널 vs 첼시", r_sim.text)
        self.assertIn("1.60 : 1.10", r_sim.text)

        r_tb = self.client.get("/tools/tactical-board?home=아스널&away=첼시&formation=4231")
        self.assertEqual(r_tb.status_code, 200)
        self._assert_clean_vocab(r_tb.text, "/tools/tactical-board")
        self.assertIn('id="tbLiveMatchChips"', r_tb.text)
        self.assertIn('id="tbShareUrlBtn"', r_tb.text)
        self.assertIn("전술 보드 링크 복사", r_tb.text)
        self.assertIn("아스널 vs 첼시", r_tb.text)
        self.assertIn('value="아스널"', r_tb.text)
        self.assertIn('value="첼시"', r_tb.text)
        self.assertIn("curForm='4231'", r_tb.text)

    def test_author_profile_league_filter_and_pick_detail_more_picks(self) -> None:
        p1 = self._insert_pick(
            league="EPL",
            match_label="아스널 vs 첼시",
            headline="아스널 홈 승리 첫 번째 픽",
            author_name="멀티리그예측가",
            settlement_status="hit",
        )
        p2 = self._insert_pick(
            league="NBA",
            match_label="보스턴 vs 레이커스",
            headline="보스턴 홈 외곽 우세 두 번째 픽",
            author_name="멀티리그예측가",
            settlement_status="pending",
        )
        p3 = self._insert_pick(
            league="KLEAGUE",
            match_label="울산 vs 전북",
            headline="울산 홈 수비 안정 세 번째 픽",
            author_name="멀티리그예측가",
            settlement_status="miss",
        )

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None):
            r_au = self.client.get("/picks/author/멀티리그예측가")
            r_det = self.client.get(f"/picks/{p1}")

        self.assertEqual(r_au.status_code, 200)
        self._assert_clean_vocab(r_au.text, "/picks/author")
        self.assertIn('id="auLeagueFilterBar"', r_au.text)
        self.assertIn('data-au-league="ALL"', r_au.text)
        self.assertIn('data-au-league="EPL"', r_au.text)
        self.assertIn('data-au-league="NBA"', r_au.text)
        self.assertIn('data-league="EPL"', r_au.text)
        self.assertIn('data-league="NBA"', r_au.text)

        self.assertEqual(r_det.status_code, 200)
        self._assert_clean_vocab(r_det.text, f"/picks/{p1}")
        self.assertIn('id="qpAuthorMorePicks"', r_det.text)
        self.assertIn(f'href="/picks/{p2}"', r_det.text)
        self.assertIn(f'href="/picks/{p3}"', r_det.text)
        self.assertIn("전체 프로필 보기", r_det.text)


if __name__ == "__main__":
    unittest.main()
