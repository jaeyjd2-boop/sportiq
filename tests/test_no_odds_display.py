"""No odds on billnojay: the drop-odds tab, odds alert buttons, odds in match cards and the
made-up "dropping odds" data are gone (2026-11-29). Odds were never market data here."""
import os
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

CLIENT = TestClient(app)
ROOT = os.path.join(os.path.dirname(__file__), "..", "app")


def src(name):
    return open(os.path.join(ROOT, name), encoding="utf-8").read()


class NoOddsTests(unittest.TestCase):
    def test_dropping_odds_endpoint_returns_nothing(self):
        d = CLIENT.get("/api/datacenter/dropping-odds?sport=all").json()
        self.assertEqual(d["items"], [])
        self.assertFalse(d["data_available"])

    def test_value_odds_endpoint_returns_nothing(self):
        self.assertEqual(CLIENT.get("/api/autonomous/value-odds").json()["items"], [])

    def test_widget_has_no_odds_ui(self):
        js = src("sportiq_datacenter_ui.js")
        for gone in ("dcOddsAlertToggleBtn", "{id:'dropping-odds'", "배당급변 알림", "· 배당 ", "드롭오즈 실시간 연동"):
            self.assertNotIn(gone, js)

    def test_visible_texts_have_no_odds(self):
        lounge, member = src("sportiq_lounge_router.py"), src("sportiq_member_upgrade.py")
        for gone in ("sqModalDropTogV4631' style", "data-sq-tpl='odds'", "⚡ 경기·배당", "📉 배당·켈리 모니터",
                     "⚡ 드롭오즈 헌터", "전력·배당 핵심 분석", "AI 승률 / 기준 배당"):
            self.assertNotIn(gone, lounge)
        for gone in ("배당 급변 드롭오즈", "실시간 드롭오즈 빠른 실행", "⚡ 드롭오즈 헌터", "매치 · 배당 연동"):
            self.assertNotIn(gone, member)
        self.assertNotIn("배당 흐름 체크", src("sportiq_auto_analyst.py"))
        self.assertNotIn("오즈 변동", src("sportiq_pro_lab.py"))


if __name__ == "__main__":
    unittest.main()
