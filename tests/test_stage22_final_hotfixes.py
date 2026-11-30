"""Stage 22 final hotfix tests:
1. Past/settled pick (/picks/{id}) permanent /match/{slug} restoration even with empty pro_hub_matches
   + direct /match/{slug} redeploy recovery returning HTTP 200
2. /api/pro-hub/bowling-pin recent_hits populated via list_recent_picks (up to 3 verified hit picks)
3. sportiq_results_pages._collect parallel timeout guard + 0 forbidden wagering/team terms
"""
from __future__ import annotations

import os
import re
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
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


class Stage22FinalHotfixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="sportiq_stage22_")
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
        from app import sportiq_results_pages as rp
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
        cls.rp = rp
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
        league: str = "SERIEA",
        match_label: str = "우디네세 vs 피오렌티나",
        headline: str = "우디네세 홈 압박 우위 2-1 승리 픽",
        author_name: str = "세리에실측러",
        settlement_status: str = "hit",
        final_score: str = "2 : 1",
    ) -> int:
        now_k = datetime.now(KST)
        c_iso = (now_k - timedelta(days=1, hours=2)).isoformat(timespec="seconds")
        ko_iso = (now_k - timedelta(days=1)).isoformat(timespec="seconds")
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
                    "l1": "최근 홈 5경기 실점 억제와 측면 전환 속도가 안정적으로 유지되고 있습니다.",
                    "l2": "주전 공격수 복귀와 홈 관중 응원 이점을 모두 확인했습니다.",
                    "l3": "후반 세트피스 득점으로 2-1 홈 승리를 예상합니다.",
                    "an": author_name,
                    "asg": author_name.lower(),
                    "ca": c_iso,
                    "ko": ko_iso,
                    "st": settlement_status,
                    "fs": final_score,
                    "sa": now_k.isoformat(timespec="seconds"),
                },
            )
            row = self.qp._q_one(ctx, "SELECT MAX(id) AS mid FROM quick_picks")
            return int(row["mid"])

    def test_past_pick_permanently_restores_match_hub_from_empty_db(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_sister_links as sl

        # Ensure pro_hub_matches is completely empty
        with self.ph._hub_conn(write=True) as conn:
            conn.execute("DELETE FROM pro_hub_matches")

        pid = self._insert_pick(
            league="SERIEA",
            match_label="우디네세 vs 피오렌티나",
            headline="우디네세 홈 수비 조직력 우위 2-1 홈승",
            author_name="우디네세팬",
            settlement_status="hit",
            final_score="2 : 1",
        )

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(sl, "find_match", return_value=None):
            r_det = self.client.get(f"/picks/{pid}")
            r_hub = self.client.get("/picks")
            r_au = self.client.get("/picks/author/우디네세팬")

        self.assertEqual(r_det.status_code, 200)
        self._assert_clean_vocab(r_det.text, f"/picks/{pid}")
        m_links = re.findall(r'href="(/match/[^"]+)"', r_det.text)
        self.assertTrue(m_links, "Expected canonical /match/... link on /picks/{id} even with empty pro_hub_matches")
        match_path = m_links[0]

        self.assertEqual(r_hub.status_code, 200)
        self.assertIn(f'href="{match_path}"', r_hub.text)
        self.assertEqual(r_au.status_code, 200)
        self.assertIn(f'href="{match_path}"', r_au.text)

        # Direct request to /match/{slug} returns 200 OK
        with patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(sl, "find_match", return_value=None):
            r_m1 = self.client.get(match_path)
        self.assertEqual(r_m1.status_code, 200)
        self._assert_clean_vocab(r_m1.text, match_path)
        self.assertIn("우디네세", r_m1.text)
        self.assertIn("피오렌티나", r_m1.text)

        # Simulate fresh redeploy (wipe pro_hub_matches again) -> resolve_match_by_slug restores from picks -> 200 OK
        with self.ph._hub_conn(write=True) as conn:
            conn.execute("DELETE FROM pro_hub_matches")
        with patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(sl, "find_match", return_value=None):
            r_m2 = self.client.get(match_path)
        self.assertEqual(r_m2.status_code, 200)
        self.assertIn("우디네세", r_m2.text)

    def test_bowling_pin_recent_hits_uses_list_recent_picks(self) -> None:
        from app import sportiq_datacenter as dc

        pid = self._insert_pick(
            league="EPL",
            match_label="아스널 vs 본머스",
            headline="아스널 홈 다득점 3-1 적중 픽",
            author_name="히트검증러",
            settlement_status="hit",
            final_score="3 : 1",
        )
        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}):
            r = self.client.get("/api/pro-hub/bowling-pin")
        self.assertEqual(r.status_code, 200)
        self._assert_clean_vocab(r.text, "/api/pro-hub/bowling-pin")
        data = r.json()
        self.assertTrue(data["ok"])
        hits = data.get("recent_hits") or []
        self.assertGreaterEqual(len(hits), 1)
        self.assertLessEqual(len(hits), 3)
        hit_hrefs = [h.get("href") for h in hits]
        self.assertIn(f"/picks/{pid}", hit_hrefs)
        matched = next(h for h in hits if h["id"] == pid)
        self.assertEqual(matched["match_label"], "아스널 vs 본머스")
        self.assertEqual(matched["author_name"], "히트검증러")
        self.assertEqual(matched["final_score"], "3 : 1")

    def test_results_collect_timeout_guard_and_team_guardrail(self) -> None:
        target_day = date(2026, 11, 29)

        def _fake_collect_league(args):
            key, _path, _day = args
            if key == "EPL":
                return (
                    "EPL",
                    1,
                    [
                        {
                            "id": "e1",
                            "start": "2026-11-29T20:00:00+09:00",
                            "home": {"id": "1", "name": "Arsenal"},
                            "away": {"id": "2", "name": "Chelsea"},
                            "hs": 2,
                            "as": 0,
                            "detail": "FT",
                        }
                    ],
                )
            time.sleep(0.35)
            return (key, 1, [])

        with patch.object(self.tp, "_espn_is_mocked", return_value=False), \
             patch.object(self.rp, "_collect_league_day", side_effect=_fake_collect_league):
            res = self.rp._collect(target_day, timeout_sec=0.15)
        self.assertIsNotNone(res)
        self.assertGreaterEqual(res["finished"], 1)
        self.assertTrue(any(lg["key"] == "EPL" for lg in res["leagues"]))

        # Verify prewarm stays disabled in test environment
        self.assertFalse(self.ph._should_run_prod_prewarm())

        # Team page guardrail check (0 forbidden terms)
        fake_team = {
            "id": "364", "slug": "liverpool", "name_en": "Liverpool",
            "rank": 1, "gp": 12, "w": 10, "d": 1, "l": 1, "pts": 31, "gd": 19, "pct": None, "group": "",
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
            rt = self.client.get("/team/epl/liverpool")
        self.assertEqual(rt.status_code, 200)
        self._assert_clean_vocab(rt.text, "/team/epl/liverpool")
        for bad in _TEAM_FORBIDDEN_TERMS:
            self.assertNotIn(bad.lower(), rt.text.lower(), f"Team forbidden term {bad!r} leaked")


if __name__ == "__main__":
    unittest.main()
