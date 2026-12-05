"""Regression tests for 2026-12-05 main scoreboard recovery:
1) /api/datacenter/live-scores normalizes str/None period_scores to list[str]
2) /api/datacenter/widget.js uses dcFormatPeriods & dcSafeLSGet with 0 direct .period_scores.join( calls
3) GET / (and split /static/home-chunk/*.js) uses window.__sqSafeLS and var state = window.state = (0 `let state =`)
4) Bridge sync (items + matches) and no initial top20 forced fold, plus zero wagering forbidden terms.
"""
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch


class ScoreboardRecoveryDec05Tests(unittest.TestCase):
    _tmpdir = None
    client = None
    dc = None

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="sportiq_sb_dec05_")
        os.environ["SPORTIQ_FORCE_SQLITE_PICKS"] = "1"
        os.environ["SPORTIQ_RESULTS_WARM"] = "0"
        os.environ["INDEXNOW_ENABLED"] = "0"
        os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(cls._tmpdir.name, "lounge.db"))
        os.environ.setdefault("SPORTIQ_PRO_HUB_DB", os.path.join(cls._tmpdir.name, "pro_hub.db"))

        from fastapi.testclient import TestClient
        from app import sportiq_datacenter as dc_mod
        from app.main import app

        cls.dc = dc_mod
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()

    def test_01_live_scores_normalizes_string_and_missing_period_scores_to_list(self) -> None:
        sample_rows = [
            {
                "id": "KLEAGUE-991001",
                "sport": "soccer",
                "league": "K리그1",
                "league_code": "KLEAGUE",
                "state": "in",
                "status_badge": "후반 70'",
                "match_dt_kst": "12.05 (토) 14:00",
                "home": "울산 HD",
                "away": "전북 현대",
                "home_score": 2,
                "away_score": 1,
                "period_scores": "전반 1-0 · 후반 1-1",
                "is_sample": False,
            },
            {
                "id": "WKBL-991002",
                "sport": "basketball",
                "league": "WKBL",
                "league_code": "WKBL",
                "state": "pre",
                "status_badge": "예정",
                "match_dt_kst": "12.05 (토) 19:00",
                "home": "우리은행",
                "away": "신한은행",
                "home_score": 0,
                "away_score": 0,
                "period_scores": "",
                "is_sample": False,
            },
            {
                "id": "NBA-991003",
                "sport": "basketball",
                "league": "NBA",
                "league_code": "NBA",
                "state": "post",
                "status_badge": "종료",
                "match_dt_kst": "12.05 (토) 11:00",
                "home": "보스턴 셀틱스",
                "away": "LA 레이커스",
                "home_score": 112,
                "away_score": 104,
                "period_scores": None,
                "is_sample": False,
            },
        ]

        with patch.object(self.dc, "_collect_all_matches", return_value=sample_rows), \
             patch.object(self.dc, "_supplement_espn_matches", side_effect=lambda ms, off=0: ms):
            res = self.dc.get_live_scores(sport="all", league="all", date_offset=0)

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["matches"]), 3)
        for m in res["matches"]:
            self.assertIsInstance(m["period_scores"], list)
        by_id = {m["id"]: m for m in res["matches"]}
        self.assertEqual(by_id["KLEAGUE-991001"]["period_scores"], ["전반 1-0", "후반 1-1"])
        self.assertEqual(by_id["WKBL-991002"]["period_scores"], [])
        self.assertEqual(by_id["NBA-991003"]["period_scores"], [])

        # Zero wagering forbidden terms in live-scores JSON payload
        payload_low = json.dumps(res, ensure_ascii=False).lower()
        for bad in ("배당", "오즈", "드롭오즈", "켈리", "kelly", "no-vig", "적중금", "합성배당"):
            self.assertNotIn(bad, payload_low)

    def test_02_widget_js_has_safe_helpers_and_no_direct_period_scores_join(self) -> None:
        resp = self.client.get("/api/datacenter/widget.js")
        self.assertEqual(resp.status_code, 200)
        js = resp.text
        self.assertIn("dcFormatPeriods", js)
        self.assertIn("dcSafeLSGet", js)
        self.assertIn("dcSafeLSSet", js)
        self.assertNotIn(".period_scores.join(", js)

    def test_03_home_html_and_chunks_have_safe_ls_var_state_and_no_tdz(self) -> None:
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html_body = resp.text
        self.assertIn("window.__sqSafeLS", html_body)
        self.assertIn("/api/datacenter/widget.js?v=20261205r2", html_body)

        chunk_urls = re.findall(r'src="(/static/home-chunk/[^"]+)"', html_body)
        combined = html_body
        for cu in chunk_urls:
            cr = self.client.get(cu)
            self.assertEqual(cr.status_code, 200, cu)
            combined += "\n" + cr.text

        self.assertIn("var state = window.state =", combined)
        self.assertNotIn("let state =", combined)

        # Verify visible HTML (outside script tags) contains zero wagering forbidden words
        visible_only = re.sub(r"<script\b[^>]*>.*?</script>", " ", html_body, flags=re.IGNORECASE | re.DOTALL).lower()
        for bad in ("배당", "오즈", "드롭오즈", "켈리", "kelly", "no-vig", "적중금", "합성배당"):
            self.assertNotIn(bad, visible_only, f"Forbidden term in visible HTML: {bad}")

    def test_04_lounge_bridge_sync_and_top20_expanded_by_default(self) -> None:
        from app import sportiq_lounge_router as lr
        with open(lr.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("var dcSourceArr = Array.isArray(dcJson.items) && dcJson.items.length ? dcJson.items : (Array.isArray(dcJson.matches) ? dcJson.matches : []);", src)
        self.assertIn("dcJson.matches = curItems.map(", src)
        self.assertIn("var lsItems = (d && Array.isArray(d.items) && d.items.length > 0) ? d.items : ((d && Array.isArray(d.matches)) ? d.matches : []);", src)
        self.assertNotIn('top20Box.setAttribute("data-sq-top20-folded", "1");', src)
        self.assertIn("syncTop20FoldButtonLabelV4638(top20Box);", src)


if __name__ == "__main__":
    unittest.main()
