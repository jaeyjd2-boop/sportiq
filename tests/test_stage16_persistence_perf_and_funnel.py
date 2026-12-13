"""Stage 16 regression tests:
1. /picks/leaderboard 301 redirect preserving query string (eliminates 422)
2. Past match backfill from /livescore/{day} into pro_hub_matches (notify_indexnow=False)
   and /livescore/{day} SQLite SWR cache reuse for recent (non-final) days + Cache-Control header
3. /api/picks/author/{slug}/ledger 200 response with stats + recent_picks,
   author OG FORM/BEST fields, and leaderboard OG/meta ?league= filtering
4. Empty-state #qpMatchConsensusBar with prefill CTA on scheduled /match/{slug},
   next-pre-match suggestions on closed /match/{slug}, SportsEvent homeTeam/awayTeam URLs,
   sitemap SWR headers, and zero forbidden terms
"""
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

_TMP_DIR = tempfile.mkdtemp(prefix="sq_stage16_mod_")
os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(_TMP_DIR, "lounge.db"))
os.environ.setdefault("SPORTIQ_PRO_HUB_DB", os.path.join(_TMP_DIR, "prohub.db"))
os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
os.environ["SPORTIQ_RESULTS_WARM"] = "0"
os.environ["INDEXNOW_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_pick_ledger as pl  # noqa: E402
from app import sportiq_pro_hub as ph  # noqa: E402
from app import sportiq_quick_picks as qp  # noqa: E402
from app import sportiq_results_pages as rp  # noqa: E402
from app import sportiq_team_pages as tp  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)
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


def _find_forbidden(text: str):
    low = (text or "").lower()
    return [t for t in _FORBIDDEN_TERMS if t in low]


class Stage16PersistencePerfAndFunnelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="sq_s16_case_")
        self._orig_lounge = os.environ.get("SPORTIQ_LOUNGE_DB")
        self._orig_hub = os.environ.get("SPORTIQ_PRO_HUB_DB")
        os.environ["SPORTIQ_LOUNGE_DB"] = os.path.join(self._tmp, "lounge.db")
        os.environ["SPORTIQ_PRO_HUB_DB"] = os.path.join(self._tmp, "prohub.db")
        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        qp._invalidate_sitemap_picks_cache()
        pl._SCHEMA_Migrated_DB_KEY = None
        with ph._SITEMAP_MATCHES_LOCK:
            ph._SITEMAP_MATCHES_CACHE.clear()
        rp._MEM.clear()
        pl.ensure_ledger_schema()

    def tearDown(self) -> None:
        if self._orig_lounge is None:
            os.environ.pop("SPORTIQ_LOUNGE_DB", None)
        else:
            os.environ["SPORTIQ_LOUNGE_DB"] = self._orig_lounge
        if self._orig_hub is None:
            os.environ.pop("SPORTIQ_PRO_HUB_DB", None)
        else:
            os.environ["SPORTIQ_PRO_HUB_DB"] = self._orig_hub
        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None

    def test_01_picks_leaderboard_301_redirect_preserves_query(self):
        r1 = CLIENT.get("/picks/leaderboard", follow_redirects=False)
        self.assertEqual(r1.status_code, 301)
        self.assertEqual(r1.headers["location"], "/leaderboard")

        r2 = CLIENT.get("/picks/leaderboard?league=EPL", follow_redirects=False)
        self.assertEqual(r2.status_code, 301)
        self.assertEqual(r2.headers["location"], "/leaderboard?league=EPL")

    def test_02_archive_backfill_and_sqlite_swr_cache_reuse(self):
        yesterday = date(2026, 11, 29)
        today_mock = date(2026, 11, 30)
        fake_res = {
            "day": "2026-11-29",
            "finished": 1,
            "leagues": [{
                "key": "EPL",
                "games": [{
                    "id": "epl-bf-999",
                    "start": "2026-11-29T21:00:00+09:00",
                    "home": {"id": "359", "name": "Arsenal"},
                    "away": {"id": "363", "name": "Chelsea"},
                    "hs": 2,
                    "as": 0,
                    "detail": "FT",
                }],
            }],
        }

        # Verify SQLite fresh cache reuse for non-final yesterday without calling _collect
        with patch.object(rp, "today_kst", return_value=today_mock), \
             patch.object(rp, "_load_with_ts", return_value=(fake_res, time.time() - 120.0)), \
             patch.object(rp, "_collect", side_effect=AssertionError("_collect should not run on fresh SQLite cache")):
            got = rp.day_results(yesterday)
        self.assertEqual(got["finished"], 1)

        # Verify archive page auto-backfills pro_hub_matches (notify_indexnow=False) and renders 매치 복기 link
        with patch.object(rp, "today_kst", return_value=today_mock), \
             patch.object(rp, "day_results", return_value=fake_res), \
             patch.object(tp, "league_teams", return_value=[]), \
             patch.object(ph, "_notify_new_match_urls_indexnow_async") as mock_ix:
            res = CLIENT.get("/livescore/2026-11-29")

        self.assertEqual(res.status_code, 200)
        mock_ix.assert_not_called()
        self.assertIn("stale-while-revalidate=3600", res.headers.get("cache-control", ""))
        self.assertIn("매치 복기 →", res.text)
        self.assertIn('href="/match/', res.text)
        persisted = ph.list_persisted_matches(limit=20)
        self.assertTrue(any(m["match_date"] == "2026-11-29" for m in persisted))
        self.assertEqual(_find_forbidden(res.text), [])

    def test_03_author_ledger_api_and_og_form_best_and_leaderboard_league_filter(self):
        past_iso = (datetime.now(KST) - timedelta(hours=4)).isoformat(timespec="seconds")
        for idx, (lg, st) in enumerate([("EPL", "hit"), ("EPL", "hit"), ("EPL", "hit"), ("NBA", "miss")], start=1):
            pid = qp.create_pick_record({
                "league": lg,
                "match_label": f"팀A{idx} vs 팀B{idx}",
                "pick_code": "HOME",
                "confidence": 4,
                "headline": f"[{lg}] 실측 픽 #{idx}",
                "line1_reason": "최근 5경기 홈 공격 지표와 슈팅 효율이 안정적으로 유지됩니다.",
                "line2_factor": "원정 이동 일정과 후반 체력 변수를 함께 체크해야 합니다.",
                "line3_pick": "홈 경기 운영 우위를 바탕으로 최종 선택을 유지합니다.",
                "author_name": "스테이지16리더",
                "author_slug": "스테이지16리더",
                "pin_hash": qp._hash_pin("1234"),
                "match_key": f"s16-mk-{idx}",
                "kickoff_at": past_iso,
            })
            with qp._db_tx() as ctx:
                qp._q_exec(
                    ctx,
                    "UPDATE quick_picks SET settlement_status = :st, final_score = '2:1', settled_at = :sa WHERE id = :id",
                    {"st": st, "sa": datetime.now(KST).isoformat(timespec="seconds"), "id": pid},
                )

        with patch.object(pl, "maybe_settle_pending_picks", return_value=None):
            r_led = CLIENT.get("/api/picks/author/스테이지16리더/ledger")
            r_au_svg = CLIENT.get("/og/author/스테이지16리더.svg")
            r_au_png = CLIENT.get("/og/author/스테이지16리더.png")
            r_lb_svg = CLIENT.get("/og/leaderboard.svg?league=EPL")
            r_lb_png = CLIENT.get("/og/leaderboard.png?league=EPL")
            r_lb_html = CLIENT.get("/leaderboard?league=EPL")

        self.assertEqual(r_led.status_code, 200)
        ld_json = r_led.json()
        self.assertTrue(ld_json["ok"])
        self.assertEqual(ld_json["settled_total"], 4)
        self.assertEqual(ld_json["best_league"]["league"], "EPL")
        self.assertEqual(len(ld_json["recent_picks"]), 4)
        self.assertEqual(ld_json["recent_picks"][0]["url"], f"/picks/{ld_json['recent_picks'][0]['id']}")

        self.assertEqual(r_au_svg.status_code, 200)
        self.assertIn("FORM:", r_au_svg.text)
        self.assertIn("BEST: EPL", r_au_svg.text)
        self.assertEqual(r_au_png.status_code, 200)
        self.assertTrue(r_au_png.content.startswith(b"\x89PNG"))

        self.assertEqual(r_lb_svg.status_code, 200)
        self.assertIn("프리미어리그(EPL)", r_lb_svg.text)
        self.assertEqual(r_lb_png.status_code, 200)
        self.assertTrue(r_lb_png.content.startswith(b"\x89PNG"))
        self.assertIn("/og/leaderboard.png?league=EPL", r_lb_html.text)
        self.assertEqual(_find_forbidden(r_au_svg.text), [])
        self.assertEqual(_find_forbidden(r_lb_svg.text), [])

    def test_04_empty_consensus_bar_closed_next_pre_funnel_team_urls_and_sitemap_swr(self):
        future_dt = datetime.now(KST) + timedelta(hours=5)
        pre_slug = ph.build_canonical_match_slug(future_dt.strftime("%Y-%m-%d"), "EPL", "아스널", "첼시", "s16-pre-1")
        post_slug = ph.build_canonical_match_slug(future_dt.strftime("%Y-%m-%d"), "EPL", "리버풀", "맨시티", "s16-post-1")
        ph.upsert_matches_to_hub([
            {
                "match_key": "s16-pre-1",
                "slug": pre_slug,
                "sport": "soccer",
                "league": "EPL",
                "home_team": "아스널",
                "away_team": "첼시",
                "state": "pre",
                "status_text": "예정",
                "venue": "에미레이츠 스타디움",
                "kickoff_kst": future_dt.strftime("%Y-%m-%d %H:%M"),
                "match_date": future_dt.strftime("%Y-%m-%d"),
            },
            {
                "match_key": "s16-post-1",
                "slug": post_slug,
                "sport": "soccer",
                "league": "EPL",
                "home_team": "리버풀",
                "away_team": "맨시티",
                "home_score": "2",
                "away_score": "1",
                "state": "post",
                "status_text": "종료",
                "kickoff_kst": future_dt.strftime("%Y-%m-%d %H:%M"),
                "match_date": future_dt.strftime("%Y-%m-%d"),
            },
        ], notify_indexnow=False)

        with patch.object(ph, "harvest_live_matches", return_value=ph.list_persisted_matches(limit=50)), \
             patch.object(ph, "_lookup_match_forecast", return_value=None), \
             patch.object(ph, "_resolve_team_slug_ko_en", side_effect=lambda name, lg: {"아스널": "arsenal", "첼시": "chelsea"}.get(name)):
            r_pre = CLIENT.get(f"/match/{pre_slug}")
            r_post = CLIENT.get(f"/match/{post_slug}")
            r_dir = CLIENT.get("/matches")

        # Scheduled match with 0 picks renders empty-state consensus bar + prefill button + SportsEvent team URLs
        self.assertEqual(r_pre.status_code, 200)
        self.assertIn('id="qpMatchConsensusBar"', r_pre.text)
        self.assertIn("✍️ 첫 3줄 픽 남기기", r_pre.text)
        self.assertIn('"url":"https://billnojay.com/team/epl/arsenal"', r_pre.text)
        self.assertIn('"url":"https://billnojay.com/team/epl/chelsea"', r_pre.text)
        # Google requires 'location' on an event (Search Console, 2026-12-13)
        self.assertIn('"location":{"@type":"Place","name":"에미레이츠 스타디움"', r_pre.text)
        self.assertIn('"performer":[', r_pre.text)
        self.assertIn('"description":', r_pre.text)
        # A game with no known venue carries no SportsEvent rather than one without a location
        self.assertNotIn('"@type":"SportsEvent"', r_post.text)

        # Closed match suggests next scheduled same-league match prefill button
        self.assertEqual(r_post.status_code, 200)
        self.assertIn('id="matchNextPrePicks"', r_post.text)
        self.assertIn("아스널 vs 첼시 픽 쓰기", r_post.text)

        # /matches directory includes prefill pick link for scheduled matches
        self.assertEqual(r_dir.status_code, 200)
        self.assertIn("✍️ 3줄 퀵 픽 쓰기", r_dir.text)

        # Sitemaps carry SWR Cache-Control headers
        r_sm_m = CLIENT.get("/sitemap-matches.xml")
        r_sm_p = CLIENT.get("/sitemap-picks.xml")
        self.assertEqual(r_sm_m.status_code, 200)
        self.assertEqual(r_sm_p.status_code, 200)
        self.assertIn("stale-while-revalidate=1800", r_sm_m.headers.get("cache-control", ""))
        self.assertIn("stale-while-revalidate=1800", r_sm_p.headers.get("cache-control", ""))

        # Zero forbidden terms across rendered responses
        for txt in (r_pre.text, r_post.text, r_dir.text):
            self.assertEqual(_find_forbidden(txt), [])


if __name__ == "__main__":
    unittest.main()
