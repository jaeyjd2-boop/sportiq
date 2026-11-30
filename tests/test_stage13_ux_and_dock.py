"""Stage 13 regression tests: 짱돌티비 floating dock, /picks settlement summary bar,
/picks/{id} cold-boot forecast fallback, mobile #sqTopQuickPickBtn touch target,
and clean sports-analytics vocabulary guardrails."""
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "stage13_test.db"))
os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
os.environ["SPORTIQ_RESULTS_WARM"] = "0"
os.environ["INDEXNOW_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_member_upgrade as mu  # noqa: E402
from app import sportiq_pick_ledger as pl  # noqa: E402
from app import sportiq_pro_hub as ph  # noqa: E402
from app import sportiq_quick_picks as qp  # noqa: E402
from app import sportiq_seo as seo  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)
KST = timezone(timedelta(hours=9))

# Forbidden wagering/gambling terms (assembled programmatically to keep test source clean).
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
    return [term for term in _FORBIDDEN_TERMS if term in low]


class Stage13UxAndDockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.mkdtemp(prefix="sq_stage13_")
        self._db_path = os.path.join(self._tmp_dir, "stage13.db")
        self._orig_db = os.environ.get("SPORTIQ_LOUNGE_DB")
        os.environ["SPORTIQ_LOUNGE_DB"] = self._db_path
        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None
        pl.ensure_ledger_schema()

    def tearDown(self) -> None:
        if self._orig_db is None:
            os.environ.pop("SPORTIQ_LOUNGE_DB", None)
        else:
            os.environ["SPORTIQ_LOUNGE_DB"] = self._orig_db
        qp._DB_READY = False
        qp._SQ_WAL_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None

    def test_01_floating_dock_jjangdoltv_link_and_bundle(self):
        home_res = CLIENT.get("/")
        self.assertEqual(home_res.status_code, 200)
        self.assertIn("/api/member/p0p1-upgrade-bundle", home_res.text)
        # Header watch guide and SEO footer remain preserved.
        self.assertIn(seo.HOME_LINKS_ID, home_res.text)
        self.assertIn("리그별 중계 안내", home_res.text)

        bundle_res = CLIENT.get("/api/member/p0p1-upgrade-bundle")
        self.assertEqual(bundle_res.status_code, 200)
        bundle_js = bundle_res.text

        # #sqDockIqTvBtn must be an <a> link directly targeting https://jjangdoltv.com/
        m = re.search(r'<a\b[^>]*id="sqDockIqTvBtn"[^>]*>.*?</a>', bundle_js, re.S)
        self.assertIsNotNone(m, "Expected <a id=\"sqDockIqTvBtn\"> in upgrade bundle")
        anchor_html = m.group(0)
        self.assertIn('href="https://jjangdoltv.com/"', anchor_html)
        self.assertIn('target="_blank"', anchor_html)
        self.assertIn('rel="noopener noreferrer"', anchor_html)
        self.assertIn("📺 짱돌티비", anchor_html)
        self.assertIn("짱돌티비", anchor_html)
        # No legacy modal or click preventDefault on #sqDockIqTvBtn
        self.assertNotIn("sqIqTvModal", bundle_js)
        self.assertNotIn("openIqTvModal", bundle_js)
        self.assertNotRegex(
            bundle_js,
            r'getElementById\(["\']sqDockIqTvBtn["\']\)\.addEventListener\(["\']click["\']',
        )
        # Header watch button preserved untouched
        self.assertIn('a.id = "sqHeaderWatchBtn";', bundle_js)
        self.assertIn("https://gyeonggipan.com/watch/?utm_source=billnojay&utm_medium=header", bundle_js)

    def test_02_picks_hub_ssr_settlement_summary_bar(self):
        now_k = datetime.now(KST)
        past_iso = (now_k - timedelta(hours=3)).isoformat(timespec="seconds")
        future_iso = (now_k + timedelta(hours=5)).isoformat(timespec="seconds")

        # Seed 1 hit (settled), 1 locked pending (past kickoff), 1 open pre-kickoff, 1 deleted (excluded)
        id_hit = qp.create_pick_record({
            "league": "EPL",
            "match_label": "아스널 vs 첼시",
            "pick_code": "HOME",
            "confidence": 5,
            "headline": "아스널 홈 압박 우세 분석",
            "line1_reason": "최근 홈 5경기 평균 슈팅과 점유율 지표가 안정적으로 상승 중입니다.",
            "line2_factor": "원정팀 수비 라인 로테이션 부담이 커서 후반 체력 변수가 존재합니다.",
            "line3_pick": "홈 경기 운영 우세를 반영해 아스널 2-1 홈승을 예상합니다.",
            "author_name": "전술리더",
            "author_slug": "전술리더",
            "pin_hash": qp._hash_pin("1234"),
            "match_key": "epl-hit-1",
            "kickoff_at": past_iso,
        })
        with qp._db_tx() as ctx:
            qp._q_exec(
                ctx,
                "UPDATE quick_picks SET settlement_status = 'hit', final_score = '2:1', settled_at = :sa WHERE id = :id",
                {"sa": now_k.isoformat(timespec="seconds"), "id": id_hit},
            )
        qp.create_pick_record({
            "league": "NBA",
            "match_label": "보스턴 셀틱스 vs LA 레이커스",
            "pick_code": "HOME",
            "confidence": 4,
            "headline": "보스턴 홈 외곽 우세",
            "line1_reason": "홈 경기 리바운드와 3점 성공률 지표가 리그 최상위권입니다.",
            "line2_factor": "원정 백투백 일정에 따른 벤치 체력 변수를 체크해야 합니다.",
            "line3_pick": "보스턴 홈승 방향을 유지합니다.",
            "author_name": "코트분석가",
            "author_slug": "코트분석가",
            "pin_hash": qp._hash_pin("1234"),
            "match_key": "nba-locked-1",
            "kickoff_at": past_iso,
        })
        qp.create_pick_record({
            "league": "KLEAGUE",
            "match_label": "FC 서울 vs 울산 HD",
            "pick_code": "DRAW",
            "confidence": 3,
            "headline": "서울 vs 울산 팽팽한 중원전",
            "line1_reason": "양 팀 최근 5경기 실점 억제력이 매우 견고합니다.",
            "line2_factor": "중원 경고 누적과 교체 카드 활용 시점이 핵심 변수입니다.",
            "line3_pick": "1-1 무승부 흐름을 예상합니다.",
            "author_name": "케이리그팬",
            "author_slug": "케이리그팬",
            "pin_hash": qp._hash_pin("1234"),
            "match_key": "kl-open-1",
            "kickoff_at": future_iso,
        })
        id_del = qp.create_pick_record({
            "league": "EPL",
            "match_label": "리버풀 vs 맨시티",
            "pick_code": "AWAY",
            "confidence": 3,
            "headline": "삭제 테스트 픽",
            "line1_reason": "삭제될 게시글의 근거 문장입니다. 충분히 길게 작성합니다.",
            "line2_factor": "삭제될 게시글의 변수 문장입니다. 충분히 길게 작성합니다.",
            "line3_pick": "삭제될 게시글의 최종픽 문장입니다.",
            "author_name": "테스터",
            "author_slug": "테스터",
            "pin_hash": qp._hash_pin("1234"),
            "match_key": "epl-del-1",
            "kickoff_at": future_iso,
        })
        with qp._db_tx() as ctx:
            qp._q_exec(ctx, "UPDATE quick_picks SET status = 'deleted' WHERE id = :id", {"id": id_del})

        with patch.object(pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(qp, "_today_match_chips", return_value=qp.FALLBACK_MATCH_CHIPS), \
             patch.object(qp, "_chip_stamp_lookup", return_value={}), \
             patch.object(qp, "_match_cards_html", return_value=""):
            res = CLIENT.get("/picks")

        self.assertEqual(res.status_code, 200)
        body = res.text
        self.assertIn('id="qpSettlementSummaryBar"', body)
        self.assertIn('href="/leaderboard"', body)
        self.assertIn("실측 리더보드 보기 →", body)
        self.assertIn("전체 등록 픽 <strong>3건</strong>", body)
        self.assertIn("정산 완료 <strong>1건</strong>", body)
        self.assertIn("적중 1건", body)
        self.assertIn("실시간 잠금 · 채점 대기 <strong>1건</strong>", body)
        self.assertIn("킥오프 전 참여 가능 <strong>1건</strong>", body)
        self.assertIn("flex-wrap:wrap", body)
        self.assertIn("min-height:32px", body)

    def test_03_pick_detail_cold_boot_harvest_fallback_renders_model_card(self):
        future_iso = (datetime.now(KST) + timedelta(hours=6)).isoformat(timespec="seconds")
        pid = qp.create_pick_record({
            "league": "EPL",
            "match_label": "아스널 vs 첼시",
            "pick_code": "HOME",
            "confidence": 5,
            "headline": "아스널 홈 우세 — 콜드 부트 모델 비교 검증",
            "line1_reason": "아스널의 최근 홈 전방 압박과 세트피스 기대득점 지표가 꾸준히 높습니다.",
            "line2_factor": "첼시 측 수비 전환 속도와 측면 뒷공간 커버 여부가 핵심 변수입니다.",
            "line3_pick": "아스널 2-1 홈승을 주력 승부픽으로 선택합니다.",
            "author_name": "데이터분석가",
            "author_slug": "데이터분석가",
            "pin_hash": qp._hash_pin("4321"),
            "match_key": "epl-ars-che-coldboot",
            "kickoff_at": future_iso,
        })

        harvested_match = {
            "match_key": "epl-ars-che-coldboot",
            "sport": "soccer",
            "league": "EPL",
            "home_team": "아스널",
            "away_team": "첼시",
            "state": "pre",
            "kickoff_kst": future_iso,
            "match_date": datetime.now(KST).strftime("%Y-%m-%d"),
            "canonical_path": "/match/arsenal-vs-chelsea",
        }
        fake_forecast = {
            "available": True,
            "model_version": "poisson-form-v0.2",
            "probabilities": {"home": 0.562, "draw": 0.241, "away": 0.197},
            "expected_goals": {"home": 1.84, "away": 1.02},
            "most_likely_score": {"home": 2, "away": 1},
            "samples": {"home": 10, "away": 10},
        }

        with patch.object(pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(qp, "_persisted_hub_matches_safe", return_value=[]), \
             patch.object(ph, "harvest_live_matches", return_value=[harvested_match]) as mock_harvest, \
             patch.object(ph, "_lookup_match_forecast", return_value=fake_forecast):
            res = CLIENT.get(f"/picks/{pid}")

        self.assertEqual(res.status_code, 200)
        mock_harvest.assert_called()
        self.assertIn("qp-model-card", res.text)
        self.assertIn("poisson-form-v0.2", res.text)
        self.assertIn("/tools/win-expectancy?", res.text)
        self.assertIn("1.84", res.text)
        self.assertIn("1.02", res.text)

        # Also verify safe empty fallback when harvest_live_matches raises
        with patch.object(qp, "_persisted_hub_matches_safe", return_value=[]), \
             patch.object(ph, "harvest_live_matches", side_effect=RuntimeError("network down")):
            pick_row, _cmts, _cnt = qp.get_pick_with_comments(pid)
            self.assertEqual(qp._pick_model_forecast_html(pick_row, []), "")

    def test_04_home_top_quick_pick_btn_mobile_touch_height_and_guards(self):
        html_snip = seo.home_links_html()
        compact = re.sub(r"\s+", "", html_snip)
        # Base rule & mobile @media(max-width:640px) rule both enforce min-height:32px + flex centering
        self.assertRegex(compact, r"#sqTopQuickPickBtn\{[^}]*min-height:32px")
        self.assertRegex(compact, r"#sqTopQuickPickBtn\{[^}]*display:inline-flex")
        self.assertRegex(compact, r"#sqTopQuickPickBtn\{[^}]*align-items:center")
        self.assertRegex(compact, r"#sqTopQuickPickBtn\{[^}]*justify-content:center")
        self.assertRegex(compact, r"#sqTopQuickPickBtn\{[^}]*box-sizing:border-box")
        self.assertRegex(
            compact,
            r"@media\(max-width:640px\)\{#sqTopQuickPickBtn\{[^}]*min-height:32px[^}]*\}\}",
        )
        # Header wrap guard, overflow-x:clip guard, and SITEMAP_KINDS tuple preserved
        self.assertIn("header.mx-auto{flex-wrap:wrap!important}", compact)
        self.assertIn("overflow-x:clip", compact)
        self.assertEqual(seo.SITEMAP_KINDS, ("pages", "teams", "picks", "matches", "shorts"))

    def test_05_no_forbidden_wagering_terms_in_modified_user_outputs(self):
        # 1. Static check on modified SSR/SEO modules (full user-facing HTML builders & sources)
        self.assertEqual(_find_forbidden(seo.home_links_html()), [])
        self.assertEqual(_find_forbidden(qp._settlement_summary_bar_html()), [])
        self.assertEqual(_find_forbidden(mu.IQ_DUAL_DOCK_AND_MOBILE_V15_JS), [])

        # 2. Live route responses for modified endpoints
        with patch.object(pl, "maybe_settle_pending_picks", return_value=None), \
             patch.object(qp, "_today_match_chips", return_value=qp.FALLBACK_MATCH_CHIPS), \
             patch.object(qp, "_chip_stamp_lookup", return_value={}), \
             patch.object(qp, "_match_cards_html", return_value=""):
            picks_html = CLIENT.get("/picks").text
        self.assertEqual(_find_forbidden(picks_html), [])

        status_json = CLIENT.get("/api/picks/settlement-status").text
        self.assertEqual(_find_forbidden(status_json), [])

        home_html = CLIENT.get("/").text
        self.assertEqual(_find_forbidden(home_html), [])


if __name__ == "__main__":
    unittest.main()
