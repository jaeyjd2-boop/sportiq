"""/api/leaderboard/sync-me: one visitor's sync must not swallow another's, and a nickname save always lands."""
import os
import tempfile
import time
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_issues_ranking as ir  # noqa: E402
from app.main import app  # noqa: E402


def _nick(actor_key):
    conn = ir._get_conn()
    try:
        row = conn.execute("SELECT nickname FROM member_leaderboard WHERE actor_key = ?", (actor_key,)).fetchone()
        return row["nickname"] if row else None
    finally:
        conn.close()


def _body(actor_key, nickname):
    return {"actor_key": actor_key, "nickname": nickname, "role_badge": "x", "points": 1, "predictions_count": 0}


class SyncShieldTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.tag = str(time.time_ns())

    def test_two_visitors_both_recorded(self):
        a, b = "test:a" + self.tag, "test:b" + self.tag
        self.client.post("/api/leaderboard/sync-me", json=_body(a, "첫째팬"), headers={"X-Forwarded-For": "8.8.8.8"})
        self.client.post("/api/leaderboard/sync-me", json=_body(b, "둘째팬"), headers={"X-Forwarded-For": "9.9.9.9"})
        self.assertEqual(_nick(a), "첫째팬")
        self.assertEqual(_nick(b), "둘째팬")

    def test_nickname_change_goes_through(self):
        a = "test:c" + self.tag
        h = {"X-Forwarded-For": "8.8.4.4"}
        self.client.post("/api/leaderboard/sync-me", json=_body(a, "스포츠팬"), headers=h)
        self.client.post("/api/leaderboard/sync-me", json=_body(a, "새이름"), headers=dict(h, **{"X-SQ-Nick-Change": "1"}))
        self.assertEqual(_nick(a), "새이름")

    def test_page_sends_nick_change_header(self):
        from pathlib import Path
        html = (Path(__file__).resolve().parents[1] / "app" / "sportiq_community.html").read_text(encoding="utf-8")
        self.assertIn("syncMemberLeaderboard(true);", html)
        self.assertIn("'X-SQ-Nick-Change': '1'", html)


if __name__ == "__main__":
    unittest.main()
