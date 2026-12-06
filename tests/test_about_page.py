"""/about page, its old-spelling redirects, sitemap entry and footer links (Search Console 2026-12-06 404s)."""
import os
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_seo  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)


class AboutPageTests(unittest.TestCase):
    def test_page_is_indexable_and_complete(self):
        r = CLIENT.get("/about")
        self.assertEqual(r.status_code, 200)
        html = r.text
        self.assertIn('<link rel="canonical" href="https://billnojay.com/about" />', html)
        self.assertIn('content="index, follow', html)
        self.assertIn('"AboutPage"', html)
        for part in ("라이브스코어", "리그 순위표", "3줄 퀵 픽", "데이터는 어디서", "zynktv.com", "gyeonggipan.com", 'href="/privacy"'):
            self.assertIn(part, html)
        for banned in ("배당률", "토토", "jjangdol"):
            self.assertNotIn(banned, html)

    def test_old_spellings_redirect(self):
        for old in ("/about/", "/About", "/About/"):
            r = CLIENT.get(old, follow_redirects=False)
            self.assertEqual(r.status_code, 301, old)
            self.assertEqual(r.headers["location"], "/about")
        r = CLIENT.get("/index.html", follow_redirects=False)
        self.assertEqual(r.status_code, 301)
        self.assertEqual(r.headers["location"], "/")

    def test_in_pages_sitemap_and_footer(self):
        self.assertIn("<loc>https://billnojay.com/about</loc>", CLIENT.get("/sitemap-pages.xml").text)
        self.assertIn('<a href="/about">SportIQ 소개</a>', sportiq_seo._page("/livescore", "t", "d", "h", "<p>x</p>"))
        self.assertIn('href="/about"', sportiq_seo.home_links_html())


if __name__ == "__main__":
    unittest.main()
