"""'Inter Kashi' (Indian Super League) showed as '인터 밀란' on the scoreboard (2026-12-16):
the short key 'inter' matched inside the longer name."""
import os
import tempfile
import unittest

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_lounge_router as lr  # noqa: E402


class InterNotSubstring(unittest.TestCase):
    def setUp(self):
        lr._TEAM_KO_MEMO_V4653.clear()

    def test_other_inter_clubs_keep_their_name(self):
        self.assertNotEqual(lr._localize_team_ko_v37("Inter Kashi", "soccer"), "인터 밀란")
        self.assertNotEqual(lr._localize_team_ko_v37("Inter Turku", "soccer"), "인터 밀란")

    def test_inter_milan_still_localised(self):
        for raw in ("Inter", "Inter Milan", "Internazionale"):
            self.assertEqual(lr._localize_team_ko_v37(raw, "soccer"), "인터 밀란", raw)
        self.assertEqual(lr._localize_team_ko_v37("AC Milan", "soccer"), "AC 밀란")
        self.assertEqual(lr._localize_team_ko_v37("Inter Miami", "soccer"), lr._KO_SOCCER_TEAMS_V37["inter miami"])


if __name__ == "__main__":
    unittest.main()
