"""Stage 14 regression tests:
1. /picks #qpMatchCards scheduled (pre) match fallback + /match/{slug} & honest pick/vote badges
2. robots.txt Allow /api/pro-hub/enhancer.js, /sitemap.xml includes /sitemap-matches.xml,
   and upsert_matches_to_hub IndexNow async push on newly inserted slugs
3. Followed-author new-pick alert badge (data-created-at + sportiq_followed_last_seen_v1)
   and /picks top-nav 32px+ touch targets
4. /team/{league}/{slug} preserves internal /match/ & /picks/ links via per-item scrubbing
5. Unified single floating dock toggle (32px+), duplicate copies removed, zero forbidden terms
"""
import os
import pathlib
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "stage14_test.db"))
os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
os.environ["SPORTIQ_RESULTS_WARM"] = "0"
os.environ["INDEXNOW_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_datacenter as dc  # noqa: E402
from app import sportiq_indexnow as ix  # noqa: E402
from app import sportiq_member_upgrade as mu  # noqa: E402
from app import sportiq_pick_ledger as pl  # noqa: E402
from app import sportiq_pro_hub as ph  # noqa: E402
from app import sportiq_quick_picks as qp  # noqa: E402
from app import sportiq_seo as seo  # noqa: E402
from app import sportiq_sister_links as sl  # noqa: E402
from app import sportiq_team_pages as tp  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)
KST = timezone(timedelta(hours=9))
APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "app"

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


def _find_forbidden(text: str):
    low = (text or "").lower()
    return [t for t in _FORBIDDEN_TERMS if t in low]


class Stage14GrowthAndSeoTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.mkdtemp(prefix="sq_stage14_")
        self._db_path = os.path.join(self._tmp_dir, "stage14.db")
        self._orig_db = os.environ.get("SPORTIQ_LOUNGE_DB")
        os.environ["SPORTIQ_LOUNGE_DB"] = self._db_path
        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None
        ph._TABLES_READY_DB = None
        sl._CACHE.clear()
        pl.ensure_ledger_schema()

    def tearDown(self) -> None:
        if self._orig_db is None:
            os.environ.pop("SPORTIQ_LOUNGE_DB", None)
        else:
            os.environ["SPORTIQ_LOUNGE_DB"] = self._orig_db
        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None
        ph._TABLES_READY_DB = None

    def test_01_picks_match_cards_pre_fallback_dedup_and_honest_badges(self):
        future_iso = (datetime.now(KST) + timedelta(hours=4)).isoformat(timespec="seconds")
        # Create 1 active pick for Arsenal vs Chelsea so the card displays "등록 픽 1건"
        qp.create_pick_record({
            "league": "EPL",
            "match_label": "아스널 vs 첼시",
            "pick_code": "HOME",
            "confidence": 5,
            "headline": "아스널 홈 전방 압박 우위",
            "line1_reason": "최근 홈 5경기 슈팅 및 점유율 지표가 꾸준히 상승하고 있습니다.",
            "line2_factor": "원정 수비 라인의 측면 커버 속도가 핵심 변수로 작용합니다.",
            "line3_pick": "아스널 2-1 홈승 방향을 유지합니다.",
            "author_name": "런던전술가",
            "author_slug": "런던전술가",
            "pin_hash": qp._hash_pin("1234"),
            "match_key": "hub-epl-ars-che",
            "kickoff_at": future_iso,
        })

        hub_matches = [
            {
                "match_key": "hub-epl-ars-che",
                "sport": "soccer",
                "league": "EPL",
                "home_team": "아스널",
                "away_team": "첼시",
                "state": "pre",
                "kickoff_kst": future_iso,
                "canonical_path": "/match/2026-11-30-epl-arsenal-vs-chelsea--11111111",
                "total_votes": 7,
            },
            {
                "match_key": "hub-epl-finished",
                "sport": "soccer",
                "league": "EPL",
                "home_team": "토트넘",
                "away_team": "리버풀",
                "state": "post",
                "kickoff_kst": future_iso,
                "canonical_path": "/match/2026-11-30-epl-tottenham-vs-liverpool--22222222",
                "total_votes": 3,
            },
        ]
        live_scores_resp = {
            "matches": [
                # Duplicate of hub_matches[0] -> must be deduplicated
                {
                    "id": "live-dup-ars-che",
                    "sport": "soccer",
                    "league_code": "EPL",
                    "home": "아스널",
                    "away": "첼시",
                    "state": "pre",
                    "match_dt_full_kst": future_iso,
                },
                # Distinct NBA scheduled match -> included
                {
                    "id": "live-nba-bos-lal",
                    "sport": "basketball",
                    "league_code": "NBA",
                    "home": "보스턴 셀틱스",
                    "away": "LA 레이커스",
                    "state": "pre",
                    "match_dt_full_kst": future_iso,
                },
            ]
        }

        with patch.object(pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(ph, "harvest_live_matches", return_value=hub_matches), \
             patch.object(dc, "get_live_scores", return_value=live_scores_resp), \
             patch.object(qp, "_persisted_hub_matches_safe", return_value=hub_matches), \
             patch.object(qp, "_today_match_chips", return_value=qp.FALLBACK_MATCH_CHIPS), \
             patch.object(qp, "_chip_stamp_lookup", return_value={}):
            res = CLIENT.get("/picks")

        self.assertEqual(res.status_code, 200)
        html_out = res.text
        self.assertIn('id="qpMatchCards"', html_out)
        # Arsenal vs Chelsea appears once (deduplicated) with hub link, pick count, and vote count
        self.assertEqual(html_out.count('data-write-match="아스널 vs 첼시"'), 1)
        self.assertIn('/match/2026-11-30-epl-arsenal-vs-chelsea--11111111', html_out)
        self.assertIn("등록 픽 1건", html_out)
        self.assertIn("팬 투표 7표", html_out)
        # Distinct scheduled NBA match from get_live_scores is included; finished match excluded
        self.assertIn('data-write-match="보스턴 셀틱스 vs LA 레이커스"', html_out)
        self.assertNotIn('data-write-match="토트넘 vs 리버풀"', html_out)
        # Prefill write button maintains 32px+ touch height
        self.assertIn("qp-mc-write-btn", html_out)
        self.assertIn("min-height:32px", html_out)

    def test_02_robots_sitemap_matches_and_indexnow_on_new_hub_match(self):
        robots = CLIENT.get("/robots.txt").text
        self.assertIn("Allow: /api/pro-hub/enhancer.js\n", robots)
        self.assertLess(robots.index("Allow: /api/pro-hub/enhancer.js"), robots.index("Disallow: /api/"))

        sm_idx = CLIENT.get("/sitemap.xml").text
        self.assertIn("https://billnojay.com/sitemap-matches.xml", sm_idx)
        self.assertEqual(seo.SITEMAP_KINDS, ("pages", "teams", "picks", "matches", "shorts"))

        # First insert triggers async IndexNow push; repeat upsert of same match_key does not re-ping
        sample_match = {
            "match_key": "ix-test-2026-11-30-1",
            "sport": "soccer",
            "league": "EPL",
            "home_team": "아스널",
            "away_team": "첼시",
            "state": "pre",
            "kickoff_kst": "2026-11-30 22:00",
            "match_date": "2026-11-30",
        }
        submitted = []

        def fake_thread(target, args=(), daemon=True, name=""):
            class _ImmediateThread:
                def start(self_inner):
                    target(*args)
            return _ImmediateThread()

        with patch.object(ix, "enabled", return_value=True), \
             patch.object(ix, "submit", side_effect=lambda urls: submitted.extend(urls) or [200]), \
             patch.object(ph.threading, "Thread", side_effect=fake_thread):
            ph.upsert_matches_to_hub([sample_match])
            self.assertEqual(len(submitted), 1)
            self.assertTrue(submitted[0].startswith("https://billnojay.com/match/"))
            # Second upsert of identical match_key must NOT ping again
            ph.upsert_matches_to_hub([sample_match])
            self.assertEqual(len(submitted), 1)

    def test_03_followed_author_new_pick_alert_and_nav_touch_height(self):
        future_iso = (datetime.now(KST) + timedelta(hours=3)).isoformat(timespec="seconds")
        qp.create_pick_record({
            "league": "NBA",
            "match_label": "보스턴 셀틱스 vs LA 레이커스",
            "pick_code": "HOME",
            "confidence": 4,
            "headline": "보스턴 홈 외곽 집중력 우세",
            "line1_reason": "최근 홈 6경기 3점 성공률과 리바운드 지표가 안정적입니다.",
            "line2_factor": "원정 백투백 피로도와 세컨드 유닛 수비 효율이 관건입니다.",
            "line3_pick": "보스턴 홈승 방향을 선택합니다.",
            "author_name": "코트리더",
            "author_slug": "코트리더",
            "pin_hash": qp._hash_pin("5678"),
            "match_key": "nba-alert-1",
            "kickoff_at": future_iso,
        })

        with patch.object(pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(sl, "supplement_upcoming_match_cards", return_value=[]), \
             patch.object(qp, "_today_match_chips", return_value=qp.FALLBACK_MATCH_CHIPS), \
             patch.object(qp, "_chip_stamp_lookup", return_value={}):
            res = CLIENT.get("/picks")

        self.assertEqual(res.status_code, 200)
        body = res.text
        self.assertRegex(body, r'class="card qp-pick-card"[^>]*data-created-at="[^"]+"')
        self.assertIn('id="qpFollowNewBadge"', body)
        self.assertIn("★ 관심 예측가 새 픽", body)
        self.assertIn("sportiq_followed_authors_v1", body)
        self.assertIn("sportiq_followed_last_seen_v1", body)

        compact = re.sub(r"\s+", "", body)
        self.assertRegex(compact, r"\.nav-links\s*a\{[^}]*min-height:32px")
        self.assertRegex(compact, r"\.nav-links\s*a\{[^}]*display:inline-flex")
        self.assertRegex(compact, r"\.nav-links\s*a\{[^}]*align-items:center")

    def test_04_team_page_preserves_internal_links_with_per_item_scrubbing(self):
        fake_hub = [{
            "match_key": "tm-ars-1",
            "home_team": "아스널",
            "away_team": "첼시",
            "home_score": "",
            "away_score": "",
            "kickoff_kst": "11.30 22:00",
            "canonical_path": "/match/2026-11-30-epl-arsenal-vs-chelsea--aaaaaaaa",
        }]
        fake_picks = [{
            "id": 99,
            "match_label": "아스널 vs 첼시",
            "headline": "아스널 홈 승리 예상 및 전술 분석 프리뷰",
            "author_name": "전술분석가",
        }]
        with patch.object(ph, "list_persisted_matches", return_value=fake_hub), \
             patch.object(qp, "list_recent_picks", return_value=fake_picks):
            block = tp._team_live_hub_and_picks_html("EPL", "아스널", "Arsenal")

        # Internal links are preserved instead of dropping the whole section
        self.assertIn('href="/match/2026-11-30-epl-arsenal-vs-chelsea--aaaaaaaa"', block)
        self.assertIn('href="/picks/99"', block)
        # Restricted team-page terms are cleanly scrubbed on individual items
        for word in ("예상", "프리뷰", "분석", "zynktv"):
            self.assertNotIn(word, block.lower())
        self.assertEqual(_find_forbidden(block), [])

    def test_05_unified_dock_toggle_no_duplicates_and_clean_vocab(self):
        # Duplicate copy files removed
        self.assertFalse((APP_DIR / "sportiq_lounge_router (1).py").exists())
        self.assertFalse((APP_DIR / "sportiq_member_upgrade (1).py").exists())

        # Single unified dock toggle controller (32px+) and legacy V382 retired when #sqDualFloatingDock is active
        bundle = CLIENT.get("/api/member/p0p1-upgrade-bundle").text
        self.assertIn("#sqDockMinToggleBtn", bundle)
        self.assertIn("min-height: 32px;", bundle)
        self.assertIn('#sqFloatingDockMinBtnV382', bundle)

        lr_src = (APP_DIR / "sportiq_lounge_router.py").read_text(encoding="utf-8")
        self.assertIn('var unifiedDock = document.getElementById("sqDualFloatingDock");', lr_src)

        # Vocabulary guardrail: zero forbidden terms across modified user-facing surfaces
        self.assertEqual(_find_forbidden(mu.IQ_DUAL_DOCK_AND_MOBILE_V15_JS), [])
        self.assertEqual(_find_forbidden(seo.home_links_html()), [])
        self.assertEqual(_find_forbidden(qp._settlement_summary_bar_html()), [])
        self.assertEqual(_find_forbidden(CLIENT.get("/robots.txt").text), [])


if __name__ == "__main__":
    unittest.main()
