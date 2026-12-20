"""Home "unslop" layer: appended once, last, and free of the slop it removes."""
import os
import re
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sportiq_home_unslop as hu  # noqa: E402
from app.main import app  # noqa: E402

CLIENT = TestClient(app)


class HomeUnslopTest(unittest.TestCase):
    def test_inject_once_before_body_end(self):
        html = "<html><body><p>x</p></body></html>"
        out = hu.inject(html)
        self.assertEqual(out.count('id="sqUnslopV1"'), 1)
        self.assertLess(out.index('id="sqUnslopV1Js"'), out.index("</body>"))
        self.assertEqual(hu.inject(out), out)
        self.assertEqual(hu.inject("no body"), "no body")

    def test_layer_adds_no_gradients_glows_or_loops(self):
        css = hu.UNSLOP_CSS
        self.assertNotIn("gradient(", css)
        self.assertNotIn("@keyframes", css)
        self.assertNotRegex(css, r"0 0 (?:[4-9]|\d{2,})px rgba")  # a 1px hairline highlight is fine, a blur is a glow
        self.assertIn("--uq-acc:#539bf5", css)
        self.assertIn('#sqProHubTopFunnel a[href="/leaderboard"]{color:var(--uq-t1)', css)
        self.assertIn("#dcHofLaunchCard [style*=", css)

    def test_label_cleaner_keeps_content_and_icon_only_buttons(self):
        js = hu.UNSLOP_JS
        self.assertIn("article", js)
        self.assertIn("#feedList", js)
        self.assertIn("replace(EMO,'').trim()", js)
        self.assertIn("#feedList span.rounded-md", js)
        self.assertIn("!(el.matches&&el.matches(CHIP))", js)

    def test_home_page_ends_with_the_layer(self):
        r = CLIENT.get("/")
        self.assertEqual(r.status_code, 200)
        t = r.text
        if "</body>" not in t:
            self.skipTest("home HTML file missing in this checkout")
        self.assertEqual(t.count('id="sqUnslopV1"'), 1)
        tail = t[t.index('id="sqUnslopV1"'):t.rindex("</body>")]
        # nothing styled after the layer, so it wins over the older ones
        self.assertEqual(tail.count("<style"), 0)
        for word in ("배당", "오즈", "jjangdoltv"):
            self.assertNotIn(word, hu.UNSLOP_CSS + hu.UNSLOP_JS)
        self.assertIsNone(re.search("[\U0001F300-\U0001FAFF]", hu.UNSLOP_CSS + hu.UNSLOP_JS))


if __name__ == "__main__":
    unittest.main()
