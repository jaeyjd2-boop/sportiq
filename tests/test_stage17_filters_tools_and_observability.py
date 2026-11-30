"""Stage 17 (14th upgrade) tests:
1. Local archive settlement fallback & stalled locked pick observability (/api/picks/settlement-status)
2. /picks instant status filter bar (#qpStatusFilterBar), 16px search input (#qpSearchInput), card data attrs
3. /tools/win-expectancy live scheduled soccer match chips (#weLiveMatchChips) & share button (#weShareUrlBtn)
4. /standings/{league} today's match widget (#stTodayMatchesBox), /rss.xml [실측 적중] title prefix, 0 forbidden terms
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


class Stage17FiltersToolsObservabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="sportiq_stage17_")
        cls._orig_lounge = os.environ.get("SPORTIQ_LOUNGE_DB")
        cls._orig_hub = os.environ.get("SPORTIQ_PRO_HUB_DB")
        cls._orig_sqlite = os.environ.get("SPORTIQ_FORCE_SQLITE_PICKS")
        cls._orig_ix = os.environ.get("INDEXNOW_ENABLED")
        cls._orig_warm = os.environ.get("SPORTIQ_RESULTS_WARM")

        os.environ["SPORTIQ_LOUNGE_DB"] = os.path.join(cls._tmp.name, "lounge.db")
        os.environ["SPORTIQ_PRO_HUB_DB"] = os.path.join(cls._tmp.name, "pro_hub.db")
        os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
        os.environ["INDEXNOW_ENABLED"] = "0"
        os.environ["SPORTIQ_RESULTS_WARM"] = "0"

        from app.main import app
        from app import sportiq_quick_picks as qp
        from app import sportiq_pick_ledger as pl
        from app import sportiq_pro_hub as ph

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

    @classmethod
    def tearDownClass(cls) -> None:
        for key, orig in (
            ("SPORTIQ_LOUNGE_DB", cls._orig_lounge),
            ("SPORTIQ_PRO_HUB_DB", cls._orig_hub),
            ("SPORTIQ_FORCE_SQLITE_PICKS", cls._orig_sqlite),
            ("INDEXNOW_ENABLED", cls._orig_ix),
            ("SPORTIQ_RESULTS_WARM", cls._orig_warm),
        ):
            if orig is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = orig
        cls.qp._DB_READY = False
        cls.qp._SQ_WAL_READY = False
        cls.pl._SCHEMA_Migrated_DB_KEY = None
        cls._tmp.cleanup()

    def _assert_clean_vocab(self, text: str, label: str = "") -> None:
        low = text.lower()
        for term in _FORBIDDEN_TERMS:
            self.assertNotIn(term.lower(), low, f"Forbidden term {term!r} found in {label}")

    def _insert_pick(
        self,
        *,
        league: str = "EPL",
        match_label: str = "아스널 vs 첼시",
        pick_code: str = "HOME",
        headline: str = "아스널 홈 전방 압박 우위 2-1 홈승 예상",
        author_name: str = "스테이지17유저",
        kickoff_at: str | None = None,
        created_at: str | None = None,
        settlement_status: str = "pending",
        match_key: str | None = None,
    ) -> int:
        now_k = datetime.now(KST)
        c_iso = created_at or now_k.isoformat(timespec="seconds")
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
                    "l1": "최근 5경기 홈 평균 슈팅과 기대득점 흐름이 원정팀 대비 뚜렷하게 우세합니다.",
                    "l2": "주전 미드필더 출전 가능성과 주말 휴식일 여유를 모두 확인했습니다.",
                    "l3": "전반 선제 득점 후 안정적인 2-1 홈 승리 흐름을 기대합니다.",
                    "an": author_name,
                    "asg": author_name.lower(),
                    "ca": c_iso,
                    "mk": match_key,
                    "ko": kickoff_at,
                    "st": settlement_status,
                },
            )
            row = self.qp._q_one(ctx, "SELECT MAX(id) AS mid FROM quick_picks")
            return int(row["mid"])

    def test_settlement_status_stalled_fields_and_local_archive_fallback(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_results_pages as rp

        now_k = datetime.now(KST)
        stalled_ko = (now_k - timedelta(hours=8)).isoformat(timespec="seconds")
        stalled_created = (now_k - timedelta(hours=10)).isoformat(timespec="seconds")
        recent_ko = (now_k - timedelta(hours=1)).isoformat(timespec="seconds")
        recent_created = (now_k - timedelta(hours=3)).isoformat(timespec="seconds")
        future_ko = (now_k + timedelta(hours=5)).isoformat(timespec="seconds")

        stalled_id = self._insert_pick(
            league="EPL",
            match_label="뉴캐슬 vs 브라이튼",
            headline="뉴캐슬 홈 압박 우세 2-0 승리 예상",
            kickoff_at=stalled_ko,
            created_at=stalled_created,
            settlement_status="pending",
            match_key="st17:stalled:new-bha",
        )
        recent_id = self._insert_pick(
            league="EPL",
            match_label="풀럼 vs 웨스트햄",
            headline="풀럼 홈 주도권 우세 1-0 승리 예상",
            kickoff_at=recent_ko,
            created_at=recent_created,
            settlement_status="pending",
            match_key="st17:recent:ful-whu",
        )
        open_id = self._insert_pick(
            league="NBA",
            match_label="보스턴 셀틱스 vs 덴버 너게츠",
            headline="보스턴 외곽 슈팅 흐름 우세 홈승 예상",
            kickoff_at=future_ko,
            created_at=now_k.isoformat(timespec="seconds"),
            settlement_status="pending",
            match_key="st17:open:bos-den",
        )

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None):
            resp = self.client.get("/api/picks/settlement-status")
        self.assertEqual(resp.status_code, 200)
        self._assert_clean_vocab(resp.text, "/api/picks/settlement-status")
        data = resp.json()
        self.assertIn("stalled_locked_count", data)
        self.assertIn("stalled_samples", data)
        self.assertIsInstance(data["stalled_locked_count"], int)
        self.assertIsInstance(data["stalled_samples"], list)
        self.assertGreaterEqual(data["stalled_locked_count"], 1)
        self.assertLessEqual(len(data["stalled_samples"]), 5)

        sample_ids = [s["id"] for s in data["stalled_samples"]]
        self.assertIn(stalled_id, sample_ids)
        self.assertNotIn(recent_id, sample_ids)
        self.assertNotIn(open_id, sample_ids)
        sample_hit = next(s for s in data["stalled_samples"] if s["id"] == stalled_id)
        for req_key in ("id", "league", "match_label", "kickoff_at"):
            self.assertIn(req_key, sample_hit)
        self.assertEqual(sample_hit["league"], "EPL")
        self.assertEqual(sample_hit["match_label"], "뉴캐슬 vs 브라이튼")

        # Local archive fallback via sportiq_results_pages._load settles pending pick with 0 external calls
        arc_ko = (now_k - timedelta(hours=7)).isoformat(timespec="seconds")
        arc_created = (now_k - timedelta(hours=9)).isoformat(timespec="seconds")
        arc_pick_id = self._insert_pick(
            league="EPL",
            match_label="에버튼 vs 번리",
            pick_code="HOME",
            headline="에버튼 홈 수비 조직력 우위 2-0 홈승",
            kickoff_at=arc_ko,
            created_at=arc_created,
            settlement_status="pending",
            match_key="st17:arc:eve-bur",
        )
        fake_archive = {
            "finished": 1,
            "leagues": [
                {
                    "key": "EPL",
                    "games": [
                        {
                            "id": "arc999",
                            "start": arc_ko,
                            "home": {"id": "1", "name": "에버튼"},
                            "away": {"id": "2", "name": "번리"},
                            "hs": 2,
                            "as": 0,
                            "detail": "FT",
                        }
                    ],
                }
            ],
        }
        with patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(rp, "_load", side_effect=lambda d: fake_archive if d == now_k.date() else None):
            cands = self.pl._collect_candidate_matches(include_yesterday=True)
            self.assertTrue(any(c.get("match_key") == "archive:epl:arc999" for c in cands))
            res_settle = self.pl.settle_pending_picks(force=True)
        self.assertIn(arc_pick_id, res_settle.get("settled_ids", []))
        with self.qp._db_tx() as ctx:
            settled_row = self.qp._q_one(
                ctx,
                "SELECT settlement_status, final_score FROM quick_picks WHERE id = :id",
                {"id": arc_pick_id},
            )
        self.assertEqual(settled_row["settlement_status"], "hit")
        self.assertEqual(settled_row["final_score"], "2 : 0")

    def test_picks_status_filter_bar_16px_search_and_card_attributes(self) -> None:
        now_k = datetime.now(KST)
        self._insert_pick(
            league="EPL",
            match_label="리버풀 vs 토트넘",
            headline="리버풀 홈 다득점 흐름 우세 3-1 승리",
            author_name="필터테스터A",
            kickoff_at=(now_k + timedelta(hours=6)).isoformat(timespec="seconds"),
            settlement_status="pending",
        )
        self._insert_pick(
            league="EPL",
            match_label="아스널 vs 첼시",
            headline="아스널 홈 압박 우위 2-1 적중 완료 픽",
            author_name="필터테스터B",
            kickoff_at=(now_k - timedelta(hours=5)).isoformat(timespec="seconds"),
            created_at=(now_k - timedelta(hours=7)).isoformat(timespec="seconds"),
            settlement_status="hit",
        )

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None):
            resp = self.client.get("/picks")
        self.assertEqual(resp.status_code, 200)
        html_txt = resp.text
        self._assert_clean_vocab(html_txt, "/picks")

        self.assertIn('id="qpStatusFilterBar"', html_txt)
        self.assertIn('data-status-filter="all"', html_txt)
        self.assertIn('data-status-filter="open"', html_txt)
        self.assertIn('data-status-filter="hit"', html_txt)
        self.assertIn("⏳ 킥오프 전", html_txt)
        self.assertIn("✅ 적중 완료", html_txt)
        self.assertIn('id="qpSearchInput"', html_txt)
        self.assertIn("font-size:16px", html_txt)
        self.assertIn('id="qpFilterEmptyMsg"', html_txt)
        self.assertIn('data-settlement-status="pending"', html_txt)
        self.assertIn('data-settlement-status="hit"', html_txt)
        self.assertIn('data-locked="0"', html_txt)
        self.assertIn('data-locked="1"', html_txt)

    def test_win_expectancy_live_soccer_chips_and_share_button(self) -> None:
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "st17:epl:ars-mci",
                    "sport": "soccer",
                    "league": "프리미어리그",
                    "home_team": "아스널",
                    "away_team": "맨체스터 시티",
                    "state": "pre",
                    "status_text": "예정",
                    "kickoff_kst": f"{today_s} 22:30",
                    "match_date": today_s,
                }
            ],
            notify_indexnow=False,
        )
        fake_fc = {
            "available": True,
            "expected_goals": {"home": 1.72, "away": 1.18},
            "probabilities": {"home": 0.49, "draw": 0.26, "away": 0.25},
        }
        with patch.object(self.ph, "_lookup_match_forecast", return_value=fake_fc):
            resp = self.client.get("/tools/win-expectancy")
        self.assertEqual(resp.status_code, 200)
        html_txt = resp.text
        self._assert_clean_vocab(html_txt, "/tools/win-expectancy")

        self.assertIn('id="weShareUrlBtn"', html_txt)
        self.assertIn("현재 계산 결과 링크 복사", html_txt)
        self.assertIn('id="weLiveMatchChips"', html_txt)
        self.assertIn("아스널 vs 맨체스터 시티", html_txt)
        self.assertIn("hlam=1.72", html_txt)
        self.assertIn("alam=1.18", html_txt)
        self.assertIn('id="weSelectedHubLink"', html_txt)
        self.assertIn('id="weSelectedPickLink"', html_txt)

        # Fallback expected goals (1.45 / 1.25) when forecast is unavailable
        with patch.object(self.ph, "_lookup_match_forecast", return_value=None):
            resp_fb = self.client.get("/tools/win-expectancy")
        self.assertEqual(resp_fb.status_code, 200)
        self.assertIn("hlam=1.45", resp_fb.text)
        self.assertIn("alam=1.25", resp_fb.text)

    def test_standings_today_matches_widget_and_rss_hit_badge(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_team_pages as tp

        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "st17:epl:tot-avl",
                    "sport": "soccer",
                    "league": "프리미어리그",
                    "home_team": "토트넘",
                    "away_team": "애스턴 빌라",
                    "state": "pre",
                    "status_text": "예정",
                    "kickoff_kst": f"{today_s} 23:00",
                    "match_date": today_s,
                }
            ],
            notify_indexnow=False,
        )

        real_epl = {
            "league": "EPL",
            "sport": "soccer",
            "is_sample": False,
            "unavailable": False,
            "updated_at_kst": f"{today_s} 12:00 KST",
            "source": "ESPN",
            "standings": [
                {"rank": 1, "team": "아스널", "played": 10, "won": 8, "drawn": 1, "lost": 1, "gd": "+14", "points": 25},
                {"rank": 2, "team": "리버풀", "played": 10, "won": 7, "drawn": 2, "lost": 1, "gd": "+11", "points": 23},
            ],
        }
        with patch.object(dc, "get_standings", return_value=real_epl), \
             patch.object(tp, "team_slug_lookup", return_value={}):
            r_st = self.client.get("/standings/epl")
        self.assertEqual(r_st.status_code, 200)
        st_html = r_st.text
        self._assert_clean_vocab(st_html, "/standings/epl")
        self.assertIn('id="stTodayMatchesBox"', st_html)
        self.assertIn("토트넘 vs 애스턴 빌라", st_html)
        self.assertIn("/match/", st_html)
        self.assertIn("✍️ 3줄 픽 쓰기", st_html)
        self.assertIn("min-height:32px", st_html)

        # RSS verified-hit prefix test
        now_k = datetime.now(KST)
        hit_id = self._insert_pick(
            league="EPL",
            match_label="맨시티 vs 울버햄튼",
            headline="맨시티 홈 볼점유율 압도 3-0 홈승 픽",
            author_name="알에스에스유저",
            kickoff_at=(now_k - timedelta(hours=4)).isoformat(timespec="seconds"),
            created_at=(now_k - timedelta(hours=6)).isoformat(timespec="seconds"),
            settlement_status="hit",
        )
        pending_id = self._insert_pick(
            league="EPL",
            match_label="브렌트포드 vs 크리스탈 팰리스",
            headline="브렌트포드 세트피스 강점 홈승 기대",
            author_name="알에스에스유저2",
            kickoff_at=(now_k + timedelta(hours=4)).isoformat(timespec="seconds"),
            settlement_status="pending",
        )
        with patch.object(dc, "get_standings", return_value=real_epl):
            r_rss = self.client.get("/rss.xml")
        self.assertEqual(r_rss.status_code, 200)
        rss_xml = r_rss.text
        self._assert_clean_vocab(rss_xml, "/rss.xml")
        self.assertNotIn("분석", rss_xml)
        self.assertIn(f"<link>https://billnojay.com/picks/{hit_id}</link>", rss_xml)
        self.assertIn("<title>[실측 적중] 맨시티 홈 볼점유율 압도 3-0 홈승 픽</title>", rss_xml)
        self.assertIn(f"<link>https://billnojay.com/picks/{pending_id}</link>", rss_xml)
        self.assertIn("<title>브렌트포드 세트피스 강점 홈승 기대</title>", rss_xml)


if __name__ == "__main__":
    unittest.main()
