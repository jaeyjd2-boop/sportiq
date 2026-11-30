"""Stage 19 (16th upgrade) tests:
1. Weak ETag (W/"sq-...") and HTTP 304 conditional responses on /picks, /leaderboard, /matches
2. Viral share bar (.sq-viral-share-bar, data-share-native, data-share-summary, min-height:32px) on /picks/{id} & /match/{slug}
3. /api/pro-hub/bowling-pin top_predictor & recent_hits + enhancer.js #sqVerifiedHitTicker
4. /manifest.webmanifest 4 shortcuts + /livescore/2026-11-28 #resDateNavBar + 0 forbidden terms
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


class Stage19EtagShareTickerAndNavTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="sportiq_stage19_")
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
        match_label: str = "아스널 vs 리버풀",
        pick_code: str = "HOME",
        headline: str = "아스널 홈 전방 압박 우위 2-1 승리 픽",
        author_name: str = "스테이지19챔피언",
        settlement_status: str = "hit",
        final_score: str = "2 : 1",
    ) -> int:
        now_k = datetime.now(KST)
        c_iso = (now_k - timedelta(hours=6)).isoformat(timespec="seconds")
        ko_iso = (now_k - timedelta(hours=4)).isoformat(timespec="seconds")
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
                    :lg, :ml, :pc, 4, :hl,
                    :l1, :l2, :l3,
                    :an, :asg, 'hash',
                    :ca, :ca, 'active',
                    :ko, :st, :fs, :sa
                )
                """,
                {
                    "lg": league,
                    "ml": match_label,
                    "pc": pick_code,
                    "hl": headline,
                    "l1": "최근 5경기 홈 경기 공격 지표와 슈팅 효율이 상대보다 확연히 앞섭니다.",
                    "l2": "주전 라인업 가동률과 휴식일 여유를 모두 확인했습니다.",
                    "l3": "후반 주도권을 지키며 2-1 홈 승리로 마무리할 가능성이 높습니다.",
                    "an": author_name,
                    "asg": author_name.lower(),
                    "ca": c_iso,
                    "ko": ko_iso,
                    "st": settlement_status,
                    "fs": final_score if settlement_status != "pending" else None,
                    "sa": now_k.isoformat(timespec="seconds") if settlement_status != "pending" else None,
                },
            )
            row = self.qp._q_one(ctx, "SELECT MAX(id) AS mid FROM quick_picks")
            return int(row["mid"])

    def test_core_hubs_weak_etag_and_conditional_304(self) -> None:
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "s19:epl:ars-liv",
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
        persisted = self.ph.list_persisted_matches(limit=120)
        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(self.ph, "harvest_live_matches", return_value=persisted):
            for path in ("/picks", "/leaderboard", "/matches"):
                r1 = self.client.get(path)
                self.assertEqual(r1.status_code, 200, f"GET {path} failed")
                self._assert_clean_vocab(r1.text, path)
                etag = r1.headers.get("etag") or ""
                self.assertTrue(etag.startswith('W/"sq-'), f"Expected weak ETag on {path}, got {etag!r}")

                r2 = self.client.get(path, headers={"If-None-Match": etag})
                self.assertEqual(r2.status_code, 304, f"Expected 304 on {path} with If-None-Match={etag}")
                self.assertEqual(r2.headers.get("etag"), etag)
                self.assertEqual(r2.content, b"")

    def test_viral_share_bar_on_pick_detail_and_match_hub(self) -> None:
        pid = self._insert_pick(
            league="EPL",
            match_label="아스널 vs 리버풀",
            headline="아스널 홈 강세 2-1 승리 실측 픽",
            author_name="공유바테스터",
            settlement_status="hit",
            final_score="2 : 1",
        )
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "s19:epl:tot-mci",
                    "sport": "soccer",
                    "league": "프리미어리그",
                    "home_team": "토트넘",
                    "away_team": "맨체스터 시티",
                    "state": "pre",
                    "status_text": "예정",
                    "kickoff_kst": f"{today_s} 23:00",
                    "match_date": today_s,
                }
            ],
            notify_indexnow=False,
        )
        m_row = next(
            m for m in self.ph.list_persisted_matches(limit=120)
            if m["match_key"] == "s19:epl:tot-mci"
        )

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None):
            r_pk = self.client.get(f"/picks/{pid}")
            r_mh = self.client.get(m_row["canonical_path"])

        for label, resp in ((f"/picks/{pid}", r_pk), (m_row["canonical_path"], r_mh)):
            self.assertEqual(resp.status_code, 200, f"GET {label} failed")
            html_txt = resp.text
            self._assert_clean_vocab(html_txt, label)
            self.assertIn('class="sq-viral-share-bar"', html_txt)
            self.assertIn('data-share-native="1"', html_txt)
            self.assertIn('data-share-summary="1"', html_txt)
            self.assertIn("min-height:32px", html_txt)
            self.assertIn("📤 공유하기", html_txt)
            self.assertIn("📋 요약+링크 복사", html_txt)

    def test_bowling_pin_verified_ticker_and_enhancer_js(self) -> None:
        for i in range(3):
            self._insert_pick(
                league="EPL",
                match_label=f"맨시티 vs 팀{i}",
                headline=f"맨시티 홈 우세 실측 적중 {i+1}",
                author_name="공인일위예측가",
                settlement_status="hit",
                final_score="3 : 1",
            )

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None):
            r_bp = self.client.get("/api/pro-hub/bowling-pin")
        self.assertEqual(r_bp.status_code, 200)
        self._assert_clean_vocab(r_bp.text, "/api/pro-hub/bowling-pin")
        bp = r_bp.json()
        self.assertTrue(bp["ok"])
        self.assertIn("top_predictor", bp)
        self.assertIn("recent_hits", bp)
        self.assertIsNotNone(bp["top_predictor"])
        self.assertEqual(bp["top_predictor"]["author_name"], "공인일위예측가")
        self.assertGreaterEqual(bp["top_predictor"]["settled_total"], 3)
        self.assertIsInstance(bp["recent_hits"], list)
        self.assertGreaterEqual(len(bp["recent_hits"]), 1)
        self.assertLessEqual(len(bp["recent_hits"]), 3)
        self.assertTrue(bp["recent_hits"][0]["href"].startswith("/picks/"))

        r_js = self.client.get("/api/pro-hub/enhancer.js")
        self.assertEqual(r_js.status_code, 200)
        self._assert_clean_vocab(r_js.text, "/api/pro-hub/enhancer.js")
        self.assertIn("sqVerifiedHitTicker", r_js.text)
        self.assertIn("top_predictor", r_js.text)
        self.assertIn("recent_hits", r_js.text)

    def test_pwa_manifest_shortcuts_and_results_date_nav_bar(self) -> None:
        r_m = self.client.get("/manifest.webmanifest")
        self.assertEqual(r_m.status_code, 200)
        self._assert_clean_vocab(r_m.text, "/manifest.webmanifest")
        man = r_m.json()
        for keep_key in ("name", "short_name", "start_url", "display", "theme_color", "background_color"):
            self.assertIn(keep_key, man)
        shortcuts = man.get("shortcuts") or []
        sc_urls = {s.get("url") for s in shortcuts if isinstance(s, dict)}
        for expected_url in ("/matches", "/picks", "/leaderboard", "/tools/win-expectancy"):
            self.assertIn(expected_url, sc_urls)

        fake_day_res = {
            "day": "2026-11-28",
            "finished": 1,
            "leagues": [
                {
                    "key": "EPL",
                    "games": [
                        {
                            "id": "g1",
                            "start": "2026-11-28T20:00:00+09:00",
                            "home": {"id": "1", "name": "Arsenal"},
                            "away": {"id": "2", "name": "Chelsea"},
                            "hs": 2,
                            "as": 1,
                            "detail": "FT",
                        }
                    ],
                }
            ],
        }
        with patch.object(self.rp, "day_results", return_value=fake_day_res):
            r_res = self.client.get("/livescore/2026-11-28")
        self.assertEqual(r_res.status_code, 200)
        res_html = r_res.text
        self._assert_clean_vocab(res_html, "/livescore/2026-11-28")
        self.assertIn('id="resDateNavBar"', res_html)
        self.assertIn('href="/livescore/2026-11-27"', res_html)
        self.assertIn('href="/livescore/2026-11-29"', res_html)
        self.assertIn('href="/livescore"', res_html)
        self.assertIn("min-height:32px", res_html)
        self.assertIn("noindex, follow", res_html)


if __name__ == "__main__":
    unittest.main()
