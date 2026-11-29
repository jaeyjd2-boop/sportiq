"""Tests for SportIQ Stage 4: Pre-Kickoff Lock, Auto FT Settlement & Dynamic OG Cards."""
import os
import struct
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_datacenter as dc  # noqa: E402
from app import sportiq_pick_ledger as pl  # noqa: E402
from app import sportiq_quick_picks as qp  # noqa: E402
from app import sportiq_sister_links as sl  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)
KST = timezone(timedelta(hours=9))


class Stage4PickLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp_db.close()
        self._prev_db = os.environ.get("SPORTIQ_LOUNGE_DB")
        os.environ["SPORTIQ_LOUNGE_DB"] = self.tmp_db.name
        os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
        qp._DB_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None
        qp._WRITE_BUCKETS.clear()

    def tearDown(self) -> None:
        os.environ.pop("SPORTIQ_FORCE_SQLITE_PICKS", None)
        if self._prev_db:
            os.environ["SPORTIQ_LOUNGE_DB"] = self._prev_db
        qp._DB_READY = False
        pl._SCHEMA_Migrated_DB_KEY = None
        if os.path.exists(self.tmp_db.name):
            os.unlink(self.tmp_db.name)

    def test_hindsight_submission_on_live_or_finished_match_is_blocked(self) -> None:
        live_feed = {
            "matches": [
                {
                    "id": "epl-live-99",
                    "sport": "soccer",
                    "league": "EPL",
                    "home": "아스널",
                    "away": "첼시",
                    "state": "in",
                    "home_score": 1,
                    "away_score": 0,
                    "is_sample": False,
                }
            ]
        }
        with patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(dc, "get_live_scores", return_value=live_feed):
            r = CLIENT.post(
                "/api/picks",
                json={
                    "league": "EPL",
                    "match_label": "아스널 vs 첼시",
                    "pick_code": "HOME",
                    "confidence": 5,
                    "line1_reason": "아스널 홈 압박 우위가 뚜렷합니다.",
                    "line2_factor": "첼시 원정 수비 흔들림이 변수입니다.",
                    "line3_pick": "아스널 2-0 홈승 예상합니다.",
                    "author_name": "북런던검증러",
                    "pin": "2026",
                },
            )
        self.assertEqual(r.status_code, 409)

    def test_pre_kickoff_edit_allowed_then_kickoff_locks_edit_and_delete(self) -> None:
        future_ko = (datetime.now(KST) + timedelta(hours=2)).isoformat(timespec="seconds")
        with patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}):
            r_create = CLIENT.post(
                "/api/picks",
                json={
                    "league": "KLEAGUE",
                    "match_label": "FC 서울 vs 울산 HD",
                    "pick_code": "HOME",
                    "confidence": 4,
                    "line1_reason": "서울 최근 홈 3연승 흐름이 탄탄합니다.",
                    "line2_factor": "울산 주중 원정 피로도가 누적된 구간입니다.",
                    "line3_pick": "서울 2-1 홈승 선택합니다.",
                    "author_name": "상암데이터러",
                    "pin": "1357",
                    "match_key": "kl1-seoul-ulsan",
                    "kickoff_at": future_ko,
                },
            )
            self.assertEqual(r_create.status_code, 201, r_create.text)
            pid = r_create.json()["id"]

            # Before kickoff -> edit with valid PIN succeeds
            r_edit_ok = CLIENT.put(
                f"/api/picks/{pid}",
                json={
                    "pick_code": "DRAW",
                    "confidence": 3,
                    "line1_reason": "양 팀 중원 압박이 팽팽하게 맞물립니다.",
                    "line2_factor": "후반 체력 저하 시 수비 라인이 내려앉을 전망입니다.",
                    "line3_pick": "1-1 무승부로 수정합니다.",
                    "pin": "1357",
                },
            )
            self.assertEqual(r_edit_ok.status_code, 200, r_edit_ok.text)

            # Simulate kickoff passed -> both PUT and DELETE return 423 Locked
            past_ko = (datetime.now(KST) - timedelta(minutes=5)).isoformat(timespec="seconds")
            with qp._db_tx() as ctx:
                qp._q_exec(ctx, "UPDATE quick_picks SET kickoff_at = :ko WHERE id = :id", {"ko": past_ko, "id": pid})

            r_edit_locked = CLIENT.put(
                f"/api/picks/{pid}",
                json={
                    "line1_reason": "사후 조작 시도 문장입니다.",
                    "line2_factor": "사후 조작 시도 변수입니다.",
                    "line3_pick": "사후 조작 픽입니다.",
                    "pin": "1357",
                },
            )
            self.assertEqual(r_edit_locked.status_code, 423)

            r_del_locked = CLIENT.request("DELETE", f"/api/picks/{pid}", json={"pin": "1357"})
            self.assertEqual(r_del_locked.status_code, 423)

    def test_auto_ft_settlement_author_hit_rate_and_dynamic_og_cards(self) -> None:
        future_ko = (datetime.now(KST) + timedelta(hours=3)).isoformat(timespec="seconds")
        with patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(dc, "get_live_scores", return_value={"matches": []}):
            r1 = CLIENT.post(
                "/api/picks",
                json={
                    "league": "EPL",
                    "match_label": "리버풀 vs 토트넘",
                    "pick_code": "HOME",
                    "confidence": 5,
                    "line1_reason": "리버풀 안필드 전방 압박 강도가 압도적입니다.",
                    "line2_factor": "토트넘 수비 뒷공간 노출 빈도가 높습니다.",
                    "line3_pick": "리버풀 3-1 홈승 봅니다.",
                    "author_name": "실측원장장인",
                    "pin": "2468",
                    "match_key": "epl-liv-tot",
                    "kickoff_at": future_ko,
                },
            )
            r2 = CLIENT.post(
                "/api/picks",
                json={
                    "league": "NBA",
                    "match_label": "보스턴 셀틱스 vs 마이애미 히트",
                    "pick_code": "AWAY",
                    "confidence": 3,
                    "line1_reason": "마이애미 지역방어 변칙 전술을 기대합니다.",
                    "line2_factor": "보스턴 외곽 3점 기복 가능성을 체크합니다.",
                    "line3_pick": "마이애미 원정 이변 승 선택합니다.",
                    "author_name": "실측원장장인",
                    "pin": "2468",
                    "match_key": "nba-bos-mia",
                    "kickoff_at": future_ko,
                },
            )
            pid1, pid2 = r1.json()["id"], r2.json()["id"]

        finished_feed = {
            "matches": [
                {"id": "epl-liv-tot", "sport": "soccer", "league": "EPL", "home": "리버풀", "away": "토트넘", "state": "post", "home_score": 3, "away_score": 1, "is_sample": False},
                {"id": "nba-bos-mia", "sport": "basketball", "league": "NBA", "home": "보스턴 셀틱스", "away": "마이애미 히트", "state": "post", "home_score": 114, "away_score": 102, "is_sample": False},
            ]
        }
        with patch.object(sl, "upcoming_match_cards", return_value=[]), \
             patch.object(dc, "get_live_scores", return_value=finished_feed):
            res = CLIENT.post("/api/picks/settle").json()
            self.assertEqual(res["settled_count"], 2)

            # Verify detail page shows 적중 (3 : 1) and dynamic OG PNG meta tag
            detail_html = CLIENT.get(f"/picks/{pid1}").text
            self.assertIn("적중 (3 : 1)", detail_html)
            self.assertIn(f'content="https://billnojay.com/og/picks/{pid1}.png"', detail_html)

            # Verify author profile shows 2전 1적중 1미적중 (50.0%)
            slug = qp._author_slug("실측원장장인")
            prof_html = CLIENT.get(f"/picks/author/{slug}").text
            self.assertIn("50.0", prof_html)

            # Verify 1200x630 PNG & SVG OG image endpoints
            r_png = CLIENT.get(f"/og/picks/{pid1}.png")
            self.assertEqual(r_png.status_code, 200)
            self.assertEqual(r_png.headers["content-type"], "image/png")
            self.assertTrue(r_png.content.startswith(b"\x89PNG\r\n\x1a\n"))
            w, h = struct.unpack(">II", r_png.content[16:24])
            self.assertEqual((w, h), (1200, 630))

            r_svg = CLIENT.get(f"/og/picks/{pid1}.svg")
            self.assertEqual(r_svg.status_code, 200)
            self.assertIn("적중 (3 : 1)", r_svg.text)

            r_au_png = CLIENT.get(f"/og/author/{slug}.png")
            self.assertEqual(r_au_png.status_code, 200)
            self.assertEqual(r_au_png.headers["content-type"], "image/png")


if __name__ == "__main__":
    unittest.main()
