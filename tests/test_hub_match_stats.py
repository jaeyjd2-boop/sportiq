"""'경기 기록' block on billnojay /match/{slug} pages, read from ESPN game summaries (2026-12-12)."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from app import hub_match_stats as hs

FIX = Path(__file__).parent / "fixtures" / "espn"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class RefTests(unittest.TestCase):
    def test_espn_fed_keys(self):
        self.assertEqual(hs.espn_ref("NBA-401937117", "basketball"), ("NBA", "basketball/nba", "401937117"))
        self.assertEqual(hs.espn_ref("NHL-401892904", "hockey"), ("NHL", "hockey/nhl", "401892904"))
        self.assertEqual(hs.espn_ref("NFL-401873109", "american_football"), ("NFL", "football/nfl", "401873109"))
        self.assertEqual(hs.espn_ref("SOCCER_ALL-401900859", "soccer"), ("SOCCER", "soccer/all", "401900859"))
        self.assertEqual(hs.espn_ref("UEL-401915494", "soccer"), ("SOCCER", "soccer/all", "401915494"))

    def test_other_keys_draw_nothing(self):
        for key, sport in (("rt4616-bas-b221d619ad", "basketball"), ("ATP-187755", "tennis"),
                           ("2026-12-12:KBL:서울 삼성:원주 DB:0", "basketball"), ("", "soccer")):
            self.assertIsNone(hs.espn_ref(key, sport))
            self.assertEqual(hs.block_html(key, sport, "A", "B"), "")


class RenderTests(unittest.TestCase):
    def setUp(self):
        hs._CACHE.clear()

    def test_nba_final(self):
        with patch.object(hs, "_fetch", return_value=load("nba_summary_final.json")) as f:
            out = hs.block_html("NBA-401810123", "basketball", "샬럿 호네츠", "뉴욕 닉스")
            hs.block_html("NBA-401810123", "basketball", "샬럿 호네츠", "뉴욕 닉스")
        self.assertEqual(f.call_count, 1)                      # cached
        self.assertIn("<h2>경기 기록</h2>", out)
        self.assertIn("쿼터별 점수", out)
        self.assertIn("1Q", out)
        self.assertIn("팀 기록 비교", out)
        self.assertIn("양 팀 최고 기록 선수", out)
        self.assertIn("샬럿 호네츠", out)

    def test_nhl_periods(self):
        with patch.object(hs, "_fetch", return_value=load("nhl_summary_final.json")):
            out = hs.block_html("NHL-401892894", "hockey", "버펄로 세이버스", "에드먼턴 오일러스")
        self.assertIn("피리어드별 점수", out)
        self.assertIn("1P", out)

    def test_soccer_goals_and_no_odds(self):
        with patch.object(hs, "_fetch", return_value=load("soccer_summary_final.json")):
            out = hs.block_html("SOCCER_ALL-401879212", "soccer", "에버턴", "풀럼")
        self.assertIn("득점·카드", out)
        self.assertIn("Thierno Barry", out)
        self.assertIn("(도움 Rodrigo Muniz)", out)
        self.assertIn("점유율(%)", out)
        self.assertNotIn("쿼터별", out)
        for word in ("odds", "spread", "moneyline", "배당률"):
            self.assertNotIn(word, out.lower())

    def test_names_are_escaped(self):
        with patch.object(hs, "_fetch", return_value=load("soccer_summary_final.json")):
            out = hs.block_html("SOCCER_ALL-401879212", "soccer", "<b>x</b>", "풀럼")
        self.assertNotIn("<b>x</b>", out)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", out)

    def test_fetch_failure_draws_nothing(self):
        with patch.object(hs, "_fetch", side_effect=ValueError("HTTP 404")):
            self.assertEqual(hs.block_html("NBA-401810999", "basketball", "A", "B"), "")


if __name__ == "__main__":
    unittest.main()
