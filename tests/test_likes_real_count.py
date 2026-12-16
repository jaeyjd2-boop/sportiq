"""Lounge like counts are the number of people who pressed like. Every post used to start at 1
(and the page could send base_likes 12/14/50 that went into the total)."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "app"


class LikesAreRealCounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.main import app
        cls.client = TestClient(app)

    def like(self, actor, base=50):
        r = self.client.post("/api/posts/test_like_real_pid/like", json={"actor_key": actor, "base_likes": base})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_count_ignores_base_likes(self):
        self.assertEqual(self.like("actor-real-a")["likes"], 1)
        self.assertEqual(self.like("actor-real-b", base=14)["likes"], 2)
        self.assertEqual(self.like("actor-real-a")["likes"], 1)  # second press takes the like back
        counts = self.client.get("/api/posts/reactions").json()["like_counts"]
        self.assertEqual(counts.get("test_like_real_pid"), 1)

    def test_new_posts_start_at_zero(self):
        smu = (ROOT / "sportiq_member_upgrade.py").read_text(encoding="utf-8")
        self.assertIn(") VALUES (?, ?, ?, ?, ?, 90, ?, ?, ?, 0, ?, ?, ?)", smu)
        self.assertNotIn('"likes": 1,', smu)
        html = (ROOT / "sportiq_community.html").read_text(encoding="utf-8")
        self.assertNotIn("likes: 1, bookmarked", html)


if __name__ == "__main__":
    unittest.main()
