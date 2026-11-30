"""Stage 15 regression tests:
1. /og/match/{slug}.png & .svg, /match/{slug} og:image, #voteDistBar, and #matchKickoffCountdown
2. /api/picks/leaderboard?league=..., /leaderboard #lbLeagueTabs (32px+, noindex on query),
   and get_author_verified_stats (recent_form, win_streak, by_league, best_league) on /picks/author/{slug}
3. /picks/{id} & /match/{slug} #qpMatchConsensusBar and pre-kickoff #qpReplyPickCta prefill link
4. /livescore/{YYYY-MM-DD} match hub & settled-pick links, BreadcrumbList JSON-LD, and noindex preservation
5. Zero forbidden wagering vocabulary across all new/modified routes
"""
import os
import re
import tempfile
import unittest
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "stage15_test.db"))
os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
os.environ["SPORTIQ_RESULTS_WARM"] = "0"
os.environ["INDEXNOW_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_pick_ledger as pl  # noqa: E402
from app import sportiq_pro_hub as ph  # noqa: E402
from app import sportiq_quick_picks as qp  # noqa: E402
from app import sportiq_results_pages as rp  # noqa: E402
from app import sportiq_seo as seo  # noqa: E402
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


class Stage15OgConsensusAndLeaderboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.mkdtemp(prefix="sq_stage15_")
        self._db_path = os.path.join(self._tmp_dir, "stage15.db")
        self._orig_db = os.environ.get("SPORTIQ_LOUNGE_DB")
        os.environ["SPORTIQ_LOUNGE_DB"] = self._db_path
        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None
        ph._TABLES_READY_DB = None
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

    def _seed_pick(
        self,
        *,
        league: str,
        match_label: str,
        pick_code: str,
        author_name: str,
        match_key: str,
        kickoff_at: str,
        settlement_status: str = "pending",
        settled_at: str = "",
    ) -> int:
        pid = qp.create_pick_record({
            "league": league,
            "match_label": match_label,
            "pick_code": pick_code,
            "confidence": 4,
            "headline": f"[{league}] {match_label} {pick_code} 관전 픽",
            "line1_reason": "최근 5경기 홈 공격 지표와 슈팅 전환율이 꾸준하게 유지되고 있습니다.",
            "line2_factor": "원정 이동 일정과 후반 수비 집중력 저하 변수를 함께 점검해야 합니다.",
            "line3_pick": "홈 경기 운영 강점을 바탕으로 최종 방향을 선택합니다.",
            "author_name": author_name,
            "author_slug": qp._author_slug(author_name),
            "pin_hash": qp._hash_pin("1234"),
            "match_key": match_key,
            "kickoff_at": kickoff_at,
        })
        if settlement_status != "pending":
            with qp._db_tx() as ctx:
                qp._q_exec(
                    ctx,
                    "UPDATE quick_picks SET settlement_status = :st, final_score = '2:1', settled_at = :sa WHERE id = :id",
                    {"st": settlement_status, "sa": settled_at or datetime.now(KST).isoformat(timespec="seconds"), "id": pid},
                )
        return pid

    def test_01_match_hub_dynamic_og_vote_bar_and_kickoff_countdown(self):
        future_dt = datetime.now(KST) + timedelta(hours=5)
        slug = ph.build_canonical_match_slug(future_dt.strftime("%Y-%m-%d"), "EPL", "아스널", "첼시", "m-s15-og-1")
        ph.upsert_matches_to_hub([{
            "match_key": "m-s15-og-1",
            "slug": slug,
            "sport": "soccer",
            "league": "EPL",
            "home_team": "아스널",
            "away_team": "첼시",
            "state": "pre",
            "status_text": "예정",
            "kickoff_kst": future_dt.strftime("%Y-%m-%d %H:%M"),
            "match_date": future_dt.strftime("%Y-%m-%d"),
        }])

        # 404 on unknown slug
        self.assertEqual(CLIENT.get("/og/match/non-existent-slug-xyz.png").status_code, 404)
        self.assertEqual(CLIENT.get("/og/match/non-existent-slug-xyz.svg").status_code, 404)

        # PNG & SVG OG cards (zero external network, honest 0-vote text)
        fake_fc = {
            "available": True,
            "model_version": "poisson-form-v0.2",
            "probabilities": {"home": 0.58, "draw": 0.24, "away": 0.18},
            "expected_goals": {"home": 1.92, "away": 0.95},
            "samples": {"home": 10, "away": 10},
        }
        with patch.object(ph, "_lookup_match_forecast", return_value=fake_fc):
            r_png = CLIENT.get(f"/og/match/{slug}.png")
            r_svg = CLIENT.get(f"/og/match/{slug}.svg")

        self.assertEqual(r_png.status_code, 200)
        self.assertEqual(r_png.headers["content-type"], "image/png")
        self.assertTrue(r_png.content.startswith(b"\x89PNG"))
        self.assertIn("max-age=180", r_png.headers.get("cache-control", ""))

        self.assertEqual(r_svg.status_code, 200)
        self.assertIn("image/svg+xml", r_svg.headers["content-type"])
        self.assertIn("아스널", r_svg.text)
        self.assertIn("첼시", r_svg.text)
        self.assertIn("실측 팬 투표 참여 대기", r_svg.text)
        self.assertIn("poisson-form-v0.2", r_svg.text)
        self.assertEqual(_find_forbidden(r_svg.text), [])

        # /match/{slug} renders og:image, #voteDistBar (0 votes honest prompt), and #matchKickoffCountdown
        with patch.object(ph, "harvest_live_matches", return_value=[]), \
             patch.object(ph, "_lookup_match_forecast", return_value=fake_fc):
            r_page = CLIENT.get(f"/match/{slug}")

        self.assertEqual(r_page.status_code, 200)
        html_out = r_page.text
        q_slug = urllib.parse.quote(slug, safe="")
        self.assertIn(f"/og/match/{q_slug}.png", html_out)
        self.assertIn('id="voteDistBar"', html_out)
        self.assertIn("첫 번째 실측 투표에 참여해 보세요", html_out)
        self.assertIn('id="matchKickoffCountdown"', html_out)
        self.assertIn("data-kickoff-iso=", html_out)
        self.assertIn("🔒 킥오프 잠금 완료", html_out)
        self.assertEqual(_find_forbidden(html_out), [])

    def test_02_league_leaderboard_filter_and_author_profile_stats(self):
        past_iso = (datetime.now(KST) - timedelta(hours=4)).isoformat(timespec="seconds")
        # Author A: 2 KLEAGUE hits, 1 EPL miss -> best_league=KLEAGUE (100.0%)
        self._seed_pick(league="KLEAGUE", match_label="FC 서울 vs 울산 HD", pick_code="HOME", author_name="전술마스터", match_key="kl-1", kickoff_at=past_iso, settlement_status="miss")
        self._seed_pick(league="EPL", match_label="아스널 vs 첼시", pick_code="HOME", author_name="전술마스터", match_key="epl-1", kickoff_at=past_iso, settlement_status="hit")
        self._seed_pick(league="EPL", match_label="리버풀 vs 맨시티", pick_code="HOME", author_name="전술마스터", match_key="epl-2", kickoff_at=past_iso, settlement_status="hit")
        self._seed_pick(league="EPL", match_label="토트넘 vs 뉴캐슬", pick_code="HOME", author_name="전술마스터", match_key="epl-3", kickoff_at=past_iso, settlement_status="hit")
        # Author B: NBA only
        self._seed_pick(league="NBA", match_label="보스턴 셀틱스 vs LA 레이커스", pick_code="HOME", author_name="농구전술가", match_key="nba-1", kickoff_at=past_iso, settlement_status="hit")

        with patch.object(pl, "maybe_settle_pending_picks", return_value=None):
            res_epl = CLIENT.get("/api/picks/leaderboard?league=epl")
            res_nba = CLIENT.get("/api/picks/leaderboard?league=NBA")
            lb_all = CLIENT.get("/leaderboard")
            lb_epl = CLIENT.get("/leaderboard?league=EPL")
            prof = CLIENT.get("/picks/author/전술마스터")

        self.assertEqual(res_epl.status_code, 200)
        d_epl = res_epl.json()
        self.assertEqual(d_epl["league"], "EPL")
        self.assertEqual(len(d_epl["qualified"]), 1)
        self.assertEqual(d_epl["qualified"][0]["author_name"], "전술마스터")
        self.assertEqual(d_epl["qualified"][0]["settled_total"], 3)
        self.assertEqual(d_epl["qualified"][0]["hit_rate_pct"], 100.0)
        self.assertEqual(d_epl["emerging"], [])

        d_nba = res_nba.json()
        self.assertEqual(d_nba["league"], "NBA")
        self.assertEqual(d_nba["qualified"], [])
        self.assertEqual([x["author_name"] for x in d_nba["emerging"]], ["농구전술가"])

        # /leaderboard tabs & noindex on query
        self.assertEqual(lb_all.status_code, 200)
        self.assertIn('id="lbLeagueTabs"', lb_all.text)
        compact_lb = re.sub(r"\s+", "", lb_all.text)
        self.assertRegex(compact_lb, r"#lbLeagueTabsa\.lb-tab\{[^}]*min-height:32px")
        self.assertIn('href="/leaderboard?league=EPL"', lb_all.text)
        self.assertEqual(lb_epl.status_code, 200)
        self.assertEqual(lb_epl.headers.get("x-robots-tag"), seo.NOINDEX)
        self.assertIn('<link rel="canonical" href="https://billnojay.com/leaderboard" />', lb_epl.text)

        # Author stats: recent_form, win_streak, by_league, best_league
        stats = pl.get_author_verified_stats("전술마스터")
        self.assertEqual(stats["recent_form"], ["W", "W", "W", "L"])
        self.assertEqual(stats["win_streak"], 3)
        self.assertIsNotNone(stats["best_league"])
        self.assertEqual(stats["best_league"]["league"], "EPL")
        self.assertEqual(stats["best_league"]["hit_rate_pct"], 100.0)
        self.assertEqual({x["league"] for x in stats["by_league"]}, {"EPL", "KLEAGUE"})

        self.assertEqual(prof.status_code, 200)
        self.assertIn("최근 5경기 폼", prof.text)
        self.assertIn("3연속 적중", prof.text)
        self.assertIn("주력 리그", prof.text)
        self.assertIn("EPL 3전 3적중 (100.0%)", prof.text)
        self.assertEqual(_find_forbidden(lb_all.text), [])
        self.assertEqual(_find_forbidden(prof.text), [])

    def test_03_consensus_bar_and_reply_pick_cta_on_pick_and_match_hub(self):
        future_dt = datetime.now(KST) + timedelta(hours=6)
        future_iso = future_dt.isoformat(timespec="seconds")
        past_iso = (datetime.now(KST) - timedelta(hours=3)).isoformat(timespec="seconds")

        p1 = self._seed_pick(league="EPL", match_label="아스널 vs 첼시", pick_code="HOME", author_name="예측가원", match_key="cons-ars-che", kickoff_at=future_iso)
        self._seed_pick(league="EPL", match_label="아스널 vs 첼시", pick_code="DRAW", author_name="예측가투", match_key="cons-ars-che", kickoff_at=future_iso)
        p_locked = self._seed_pick(league="NBA", match_label="보스턴 셀틱스 vs LA 레이커스", pick_code="AWAY", author_name="예측가쓰리", match_key="cons-nba-locked", kickoff_at=past_iso)

        slug = ph.build_canonical_match_slug(future_dt.strftime("%Y-%m-%d"), "EPL", "아스널", "첼시", "cons-ars-che")
        ph.upsert_matches_to_hub([{
            "match_key": "cons-ars-che",
            "slug": slug,
            "sport": "soccer",
            "league": "EPL",
            "home_team": "아스널",
            "away_team": "첼시",
            "state": "pre",
            "status_text": "예정",
            "kickoff_kst": future_dt.strftime("%Y-%m-%d %H:%M"),
            "match_date": future_dt.strftime("%Y-%m-%d"),
        }])

        with patch.object(pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(ph, "harvest_live_matches", return_value=[]), \
             patch.object(ph, "_lookup_match_forecast", return_value=None):
            r_pick = CLIENT.get(f"/picks/{p1}")
            r_locked = CLIENT.get(f"/picks/{p_locked}")
            r_match = CLIENT.get(f"/match/{slug}")

        self.assertEqual(r_pick.status_code, 200)
        self.assertIn('id="qpMatchConsensusBar"', r_pick.text)
        self.assertIn("총 2건 (참여 예측가 2명)", r_pick.text)
        self.assertIn("홈승 1건 (50.0%)", r_pick.text)
        self.assertIn("무승부 1건 (50.0%)", r_pick.text)
        self.assertIn('id="qpReplyPickCta"', r_pick.text)
        self.assertIn("✍️ 이 경기에 내 3줄 픽 남기기", r_pick.text)
        self.assertIn("league=EPL", r_pick.text)
        self.assertIn("mkey=cons-ars-che", r_pick.text)

        # Locked pick omits pre-kickoff reply CTA
        self.assertNotIn('id="qpReplyPickCta"', r_locked.text)

        # Match hub also shows #qpMatchConsensusBar
        self.assertIn('id="qpMatchConsensusBar"', r_match.text)
        self.assertIn("총 2건 (참여 예측가 2명)", r_match.text)
        self.assertEqual(_find_forbidden(r_pick.text), [])

    def test_04_results_archive_links_match_hub_settled_picks_and_breadcrumb_ld(self):
        target_day = date(2026, 11, 22)
        today_mock = date(2026, 11, 25)
        slug = ph.build_canonical_match_slug("2026-11-22", "EPL", "아스널", "첼시", "arch-epl-1")
        ph.upsert_matches_to_hub([{
            "match_key": "arch-epl-1",
            "slug": slug,
            "sport": "soccer",
            "league": "EPL",
            "home_team": "아스널",
            "away_team": "첼시",
            "home_score": "2",
            "away_score": "1",
            "state": "post",
            "status_text": "종료",
            "kickoff_kst": "2026-11-22 21:00",
            "match_date": "2026-11-22",
        }])
        pid = self._seed_pick(
            league="EPL",
            match_label="아스널 vs 첼시",
            pick_code="HOME",
            author_name="아카이브유저",
            match_key="arch-epl-1",
            kickoff_at="2026-11-22T21:00:00+09:00",
            settlement_status="hit",
            settled_at="2026-11-22T23:10:00+09:00",
        )

        fake_day_res = {
            "day": "2026-11-22",
            "finished": 1,
            "leagues": [{
                "key": "EPL",
                "games": [{
                    "id": "a1",
                    "start": "2026-11-22T21:00:00+09:00",
                    "home": {"id": "359", "name": "Arsenal"},
                    "away": {"id": "363", "name": "Chelsea"},
                    "hs": 2,
                    "as": 1,
                    "detail": "FT",
                }],
            }],
        }

        with patch.object(rp, "today_kst", return_value=today_mock), \
             patch.object(rp, "day_results", return_value=fake_day_res), \
             patch.object(tp, "league_teams", return_value=[]):
            res = CLIENT.get(f"/livescore/{target_day.isoformat()}")

        self.assertEqual(res.status_code, 200)
        body = res.text
        q_slug = urllib.parse.quote(slug, safe="-._~")
        self.assertIn(f'href="/match/{q_slug}"', body)
        self.assertIn("매치 복기 →", body)
        self.assertIn(f'href="/picks/{pid}"', body)
        self.assertIn("🎯 실측 픽 1건", body)
        self.assertIn("min-height:32px", body)
        self.assertIn('"@type":"BreadcrumbList"', body)
        # Preserve noindex, follow policy and forbidden words rule
        self.assertIn('<meta name="robots" content="noindex, follow" />', body)
        self.assertEqual(res.headers.get("x-robots-tag"), seo.NOINDEX)
        for word in ("예정", "프리뷰", "예상"):
            self.assertNotIn(word, body)
        self.assertEqual(_find_forbidden(body), [])


if __name__ == "__main__":
    unittest.main()
