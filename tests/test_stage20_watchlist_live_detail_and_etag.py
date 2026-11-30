"""Stage 20 (17th upgrade) tests:
1. Watched matches (.ph-watch-btn, sportiq_watched_matches_v1, #mhWatchedFilterBtn, #mhWatchedEmptyMsg) on /matches & /match/{slug}
2. /api/pro-hub/match-live/{slug} 200 JSON + 404 unknown slug, and /match/{slug} #mdLiveScore, #mdLiveStatus, 25s polling
3. /tools #toolsLiveMetricsBanner & ETag/304 across /tools*, /standings*, /picks/author/{slug}, /picks/{id}
4. /picks <-> /matches cross-search links (#qpToMatchesSearchLink, #mhToPicksSearchLink) + 0 forbidden terms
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


class Stage20WatchlistLiveDetailAndEtagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="sportiq_stage20_")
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
        author_name: str = "스테이지20유저",
        settlement_status: str = "hit",
    ) -> int:
        now_k = datetime.now(KST)
        c_iso = (now_k - timedelta(hours=5)).isoformat(timespec="seconds")
        ko_iso = (now_k - timedelta(hours=3)).isoformat(timespec="seconds")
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
                    :ko, :st, '2 : 1', :sa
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
                    "sa": now_k.isoformat(timespec="seconds"),
                },
            )
            row = self.qp._q_one(ctx, "SELECT MAX(id) AS mid FROM quick_picks")
            return int(row["mid"])

    def _seed_live_match(self) -> dict:
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        self.ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "s20:epl:liv-tot",
                    "sport": "soccer",
                    "league": "프리미어리그",
                    "home_team": "리버풀",
                    "away_team": "토트넘",
                    "home_score": "1",
                    "away_score": "0",
                    "state": "in",
                    "status_text": "전반 38분",
                    "kickoff_kst": f"{today_s} 22:00",
                    "match_date": today_s,
                }
            ],
            notify_indexnow=False,
        )
        return next(
            m for m in self.ph.list_persisted_matches(limit=120)
            if m["match_key"] == "s20:epl:liv-tot"
        )

    def test_watched_matches_and_cross_search_bridge(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_sister_links as sl

        m = self._seed_live_match()
        persisted = self.ph.list_persisted_matches(limit=120)

        with patch.object(self.ph, "harvest_live_matches", return_value=persisted), \
             patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(sl, "find_match", return_value=None):
            rm = self.client.get("/matches")
            rp = self.client.get("/picks")
            rd = self.client.get(m["canonical_path"])

        self.assertEqual(rm.status_code, 200)
        self._assert_clean_vocab(rm.text, "/matches")
        self.assertIn('id="mhWatchedFilterBtn"', rm.text)
        self.assertIn('id="mhWatchedEmptyMsg"', rm.text)
        self.assertIn("ph-watch-btn", rm.text)
        self.assertIn('data-watch-mkey="s20:epl:liv-tot"', rm.text)
        self.assertIn("sportiq_watched_matches_v1", rm.text)
        self.assertIn('id="mhToPicksSearchLink"', rm.text)
        self.assertIn("min-height:32px", rm.text)

        self.assertEqual(rp.status_code, 200)
        self._assert_clean_vocab(rp.text, "/picks")
        self.assertIn('id="qpToMatchesSearchLink"', rp.text)
        self.assertIn("min-height:32px", rp.text)

        self.assertEqual(rd.status_code, 200)
        self._assert_clean_vocab(rd.text, m["canonical_path"])
        self.assertIn("ph-watch-btn", rd.text)
        self.assertIn('id="mdLiveScore"', rd.text)
        self.assertIn('id="mdLiveStatus"', rd.text)
        self.assertIn("/api/pro-hub/match-live/", rd.text)

    def test_match_live_single_api_200_and_404(self) -> None:
        m = self._seed_live_match()
        with self.ph._MATCH_LIVE_LOCK:
            self.ph._MATCH_LIVE_CACHE.clear()

        r_ok = self.client.get(f"/api/pro-hub/match-live/{m['slug']}")
        self.assertEqual(r_ok.status_code, 200)
        self._assert_clean_vocab(r_ok.text, "/api/pro-hub/match-live")
        d = r_ok.json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["slug"], m["slug"])
        self.assertEqual(d["state"], "in")
        self.assertEqual(d["home_score"], "1")
        self.assertEqual(d["away_score"], "0")
        self.assertIn("votes", d)
        self.assertIn("home", d["votes"])

        r_404 = self.client.get("/api/pro-hub/match-live/non-existent-match-slug-999")
        self.assertEqual(r_404.status_code, 404)

    def test_tools_metrics_banner_and_expanded_etag_304(self) -> None:
        from app import sportiq_datacenter as dc
        from app import sportiq_sister_links as sl
        from app import sportiq_team_pages as tp

        pid = self._insert_pick(author_name="이태그테스터")
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        real_epl = {
            "league": "EPL",
            "sport": "soccer",
            "is_sample": False,
            "unavailable": False,
            "updated_at_kst": f"{today_s} 13:00 KST",
            "source": "ESPN",
            "standings": [
                {"rank": 1, "team": "아스널", "played": 10, "won": 8, "drawn": 1, "lost": 1, "gd": "+14", "points": 25},
            ],
        }

        with patch.object(self.pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(dc, "get_standings", return_value=real_epl), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}), \
             patch.object(sl, "find_match", return_value=None), \
             patch.object(tp, "team_slug_lookup", return_value={}):
            r_tools = self.client.get("/tools")
            self.assertEqual(r_tools.status_code, 200)
            self._assert_clean_vocab(r_tools.text, "/tools")
            self.assertIn('id="toolsLiveMetricsBanner"', r_tools.text)
            self.assertIn("실측 리더보드 바로가기", r_tools.text)

            for path in (
                "/tools",
                "/tools/win-expectancy",
                "/tools/simulator",
                "/tools/tactical-board",
                "/standings",
                "/standings/epl",
                "/picks/author/이태그테스터",
                f"/picks/{pid}",
            ):
                r1 = self.client.get(path)
                self.assertEqual(r1.status_code, 200, f"GET {path} failed")
                self._assert_clean_vocab(r1.text, path)
                etag = r1.headers.get("etag") or ""
                self.assertTrue(etag.startswith('W/"sq-'), f"Expected weak ETag on {path}, got {etag!r}")

                r2 = self.client.get(path, headers={"If-None-Match": etag})
                self.assertEqual(r2.status_code, 304, f"Expected 304 on {path} with If-None-Match={etag}")
                self.assertEqual(r2.headers.get("etag"), etag)
                self.assertEqual(r2.content, b"")


if __name__ == "__main__":
    unittest.main()
