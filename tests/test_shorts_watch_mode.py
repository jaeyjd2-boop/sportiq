"""/shorts: 이용자 숏츠가 없으면 빈 화면 대신 리그 공식 영상을 큰 화면으로 보여 준다."""
import unittest
from unittest import mock

from routers import shorts_router as sr


def _page(items):
    with mock.patch.object(sr, "list_tactical_shorts", return_value=items):
        return sr._render_shorts_page().body.decode("utf-8")


class ShortsWatchModeTests(unittest.TestCase):
    def test_no_member_shorts_opens_on_official_videos(self):
        body = _page([])
        self.assertIn('<body class="sq-watch">', body)
        self.assertIn('id="sqWatchScreen"', body)
        self.assertNotIn("__BODY_CLASS__", body)

    def test_feed_limit(self):
        rows = [{"video_id": f"video{i:03d}", "published": ""} for i in range(50)]
        with mock.patch.dict(sr._yt_cache, {"feed": rows, "feed_at": 1000.0}):
            self.assertEqual(len(sr.get_youtube_analysis_shorts(now=1001.0)["items"]), 12)
            self.assertEqual(len(sr.get_youtube_analysis_shorts(now=1001.0, limit=60)["items"]), 50)


if __name__ == "__main__":
    unittest.main()
