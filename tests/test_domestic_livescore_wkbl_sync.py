"""Unit tests for domestic Korean league real-time livescore sync (WKBL/KBL/V-League/KBO)."""
from __future__ import annotations

import os
import unittest
from datetime import datetime
from unittest.mock import patch

os.environ["SPORTIQ_RESULTS_WARM"] = "0"
os.environ["INDEXNOW_ENABLED"] = "0"

from app import domestic_livescore_sync as dls  # noqa: E402
from app import sportiq_lounge_router as slr  # noqa: E402


SAMPLE_WKBL_SCH_HTML = """
<li>
  <div class='date'>
    <span class='language' data-kr='26.11.30(월) 19:00'>26.11.30(월) 19:00</span>
    <span class='bar'></span>
    <span class='language' data-kr='아산'>아산</span>
  </div>
  <div class='teams'>
    <div class='inner'><p class='name'>아산 우리은행 우리WON</p><p class='score '></p></div>
    <div class='inner'><p class='name'>인천 신한은행 에스버드</p><p class='score '></p></div>
  </div>
  <div class='game_eng'><a href="javascript:;" onClick="goLive0()">문자중계</a></div>
</li>
<form name='gr0' method='post' action='/live11/realtime2.asp'>
  <input type='hidden' name='season_gu0' value='047'>
  <input type='hidden' name='game_type0' value='01'>
  <input type='hidden' name='game_no0' value='26'>
</form>
"""

SAMPLE_WKBL_PLAYER_XML_LIVE = """<?xml version="1.0" encoding="utf-8" ?>
<livePlayer>
  <team>
    <home_qu1>24</home_qu1><home_qu2>45</home_qu2><home_qu3>59</home_qu3><home_qu4>0</home_qu4>
    <away_qu1>12</away_qu1><away_qu2>27</away_qu2><away_qu3>35</away_qu3><away_qu4>0</away_qu4>
    <home_qu5>0</home_qu5><away_qu5>0</away_qu5>
  </team>
</livePlayer>
"""

SAMPLE_WKBL_SMS_XML_LIVE = """<?xml version="1.0" encoding="utf-8" ?>
<playHistory>
  <playhistory>Q3|1|강이슬 3점슛성공|59|35|03:40</playhistory>
  <playhistory>Q3|2|김지영 파울|||03:23</playhistory>
</playHistory>
"""

SAMPLE_WKBL_SMS_XML_HT = """<?xml version="1.0" encoding="utf-8" ?>
<playHistory>
  <playhistory>Q2|1|김단비 2점슛성공|45|27|00:12</playhistory>
  <playhistory>Q2|2|쿼터종료|||00:00</playhistory>
</playHistory>
"""

SAMPLE_WKBL_PLAYER_XML_FINAL = """<?xml version="1.0" encoding="utf-8" ?>
<livePlayer>
  <team>
    <home_qu1>21</home_qu1><home_qu2>45</home_qu2><home_qu3>66</home_qu3><home_qu4>84</home_qu4>
    <away_qu1>10</away_qu1><away_qu2>38</away_qu2><away_qu3>56</away_qu3><away_qu4>72</away_qu4>
  </team>
</livePlayer>
"""

SAMPLE_WKBL_SMS_XML_FINAL = """<?xml version="1.0" encoding="utf-8" ?>
<playHistory>
  <playhistory>Q4|1|김정은 2점슛성공|84|72|00:36</playhistory>
  <playhistory>Q4|2|쿼터종료|||00:00</playhistory>
  <playhistory>Q4|2|게임종료|||00:00</playhistory>
</playHistory>
"""


class DomesticLivescoreSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        dls.reset_domestic_live_caches()

    def test_01_wkbl_and_domestic_team_name_normalization(self) -> None:
        cases = [
            ("WKBL", "아산 우리은행", "우리은행"),
            ("WKBL", "우리은행 우리WON", "우리은행"),
            ("WKBL", "Woori WON W", "우리은행"),
            ("WKBL", "Hansae Woori W", "우리은행"),
            ("WKBL", "인천 신한은행", "신한은행"),
            ("WKBL", "신한은행 에스버드", "신한은행"),
            ("WKBL", "S-Birds W", "신한은행"),
            ("WKBL", "청주 KB국민은행 스타즈", "KB스타즈"),
            ("WKBL", "용인 삼성생명 블루밍스", "삼성생명"),
            ("WKBL", "부천 하나원큐", "하나은행"),
            ("WKBL", "부산 BNK 썸", "BNK썸"),
            ("KBL", "서울 SK 나이츠", "서울 SK"),
            ("KBL", "DB", "원주 DB"),
            ("VLEAGUE_M", "서울 우리카드 우리WON 프로배구단", "우리카드"),
            ("VLEAGUE_W", "광주 페퍼저축은행", "SOOP 수퍼스"),
            ("KBO", "LG", "LG 트윈스"),
            ("KBO", "기아 타이거즈", "KIA 타이거즈"),
        ]
        for lg, raw, expected in cases:
            self.assertEqual(dls.normalize_domestic_team_name(raw, lg), expected, msg=(lg, raw))

    def test_02_wkbl_schedule_and_live_xml_parsing(self) -> None:
        cards = dls.parse_wkbl_main_schedule_html(SAMPLE_WKBL_SCH_HTML, "2026-11-30")
        self.assertEqual(len(cards), 1)
        c = cards[0]
        self.assertEqual(c["home"], "우리은행")
        self.assertEqual(c["away"], "신한은행")
        self.assertEqual(c["hhmm"], "19:00")
        self.assertEqual(c["live_key"], {"season_gu": "047", "game_type": "01", "game_no": "26"})

        live = dls.parse_wkbl_live_xml(SAMPLE_WKBL_PLAYER_XML_LIVE, SAMPLE_WKBL_SMS_XML_LIVE)
        self.assertIsNotNone(live)
        self.assertEqual(live["state"], "in")
        self.assertEqual(live["home_score"], 59)
        self.assertEqual(live["away_score"], 35)
        self.assertEqual(live["status_badge"], "LIVE 3Q 03:23")
        self.assertEqual(live["period_scores"], "Q1 24-12 · Q2 21-15 · Q3 14-8")

        ht = dls.parse_wkbl_live_xml("", SAMPLE_WKBL_SMS_XML_HT)
        self.assertIsNotNone(ht)
        self.assertEqual(ht["state"], "in")
        self.assertEqual(ht["status_badge"], "LIVE 전반 종료")
        self.assertEqual(ht["home_score"], 45)
        self.assertEqual(ht["away_score"], 27)

        fin = dls.parse_wkbl_live_xml(SAMPLE_WKBL_PLAYER_XML_FINAL, SAMPLE_WKBL_SMS_XML_FINAL)
        self.assertIsNotNone(fin)
        self.assertEqual(fin["state"], "post")
        self.assertEqual(fin["status_badge"], "종료")
        self.assertEqual(fin["home_score"], 84)
        self.assertEqual(fin["away_score"], 72)

    def test_03_naver_kbl_kovo_live_parsers(self) -> None:
        naver_payload = {
            "result": {
                "games": [
                    {
                        "categoryId": "wkbl",
                        "gameDateTime": "2026-11-30T19:00:00",
                        "statusCode": "STARTED",
                        "statusInfo": "3Q",
                        "homeTeamName": "아산 우리은행 우리WON",
                        "awayTeamName": "인천 신한은행 에스버드",
                        "homeTeamScore": 59,
                        "awayTeamScore": 35,
                        "stadium": "아산이순신체육관",
                    },
                    {
                        "categoryId": "kbo",
                        "gameDateTime": "2026-11-30T18:30:00",
                        "statusCode": "RESULT",
                        "statusInfo": "종료",
                        "homeTeamName": "LG",
                        "awayTeamName": "KIA",
                        "homeTeamScore": 5,
                        "awayTeamScore": 3,
                        "stadium": "잠실",
                    },
                ]
            }
        }
        nv = dls.parse_naver_domestic_games(naver_payload, "2026-11-30")
        self.assertEqual(len(nv), 2)
        self.assertEqual(nv[0]["league_code"], "WKBL")
        self.assertEqual(nv[0]["home"], "우리은행")
        self.assertEqual(nv[0]["away"], "신한은행")
        self.assertEqual(nv[0]["state"], "in")
        self.assertEqual(nv[0]["home_score"], 59)
        self.assertEqual(nv[1]["league_code"], "KBO")
        self.assertEqual(nv[1]["state"], "post")
        self.assertEqual(nv[1]["home"], "LG 트윈스")

        kbl_rows = dls.parse_kbl_match_list_live(
            [
                {
                    "gameDate": "20261130",
                    "gameStart": "1900",
                    "tnameH": "서울 SK 나이츠",
                    "tnameA": "창원 LG 세이커스",
                    "scoreH": 68,
                    "scoreA": 64,
                    "isEnded": 0,
                    "quarter": "3",
                    "stadiumnameF": "잠실학생체육관",
                }
            ],
            "2026-11-30",
        )
        self.assertEqual(len(kbl_rows), 1)
        self.assertEqual(kbl_rows[0]["home"], "서울 SK")
        self.assertEqual(kbl_rows[0]["away"], "창원 LG")
        self.assertEqual(kbl_rows[0]["status_badge"], "LIVE 3Q")

        kovo_rows = dls.parse_kovo_schedule_live(
            {
                "content": [
                    {
                        "gdate": "2026-11-30",
                        "gstime": "19:00",
                        "leagueCode": "201",
                        "gender": "2",
                        "hsname": "현대건설",
                        "asname": "흥국생명",
                        "hspoint": 2,
                        "aspoint": 1,
                        "hscore1": 25,
                        "ascore1": 21,
                        "hscore2": 22,
                        "ascore2": 25,
                        "hscore3": 25,
                        "ascore3": 19,
                        "result": "",
                        "place": "수원실내체육관",
                    }
                ]
            },
            "2026-11-30",
        )
        self.assertEqual(len(kovo_rows), 1)
        self.assertEqual(kovo_rows[0]["league_code"], "VLEAGUE_W")
        self.assertEqual(kovo_rows[0]["state"], "in")
        # Three sets done at 2:1, so the 4th set is being played.
        self.assertEqual(kovo_rows[0]["status_badge"], "LIVE 4세트")
        self.assertIn("1세트 25-21", kovo_rows[0]["period_scores"])

    def test_03b_kovo_leader_result_flag_is_not_full_time(self) -> None:
        # Real KOVO row on 2026-12-10 after the 1st set: "result" is already "W" but no end time.
        live = {
            "gdate": "2026-12-10", "gstime": "19:00", "getime": "", "leagueCode": "201", "gender": "1",
            "hsname": "대한항공", "asname": "우리카드", "hspoint": 1, "aspoint": 0,
            "hs1point": 25, "as1point": 23, "hs2point": 0, "as2point": 0, "result": "W", "place": "인천계양체육관",
        }
        done = dict(live, gdate="2026-12-10", hsname="OK저축은행", asname="삼성화재", getime="21:53",
                    hspoint=3, aspoint=2, result="W")
        rows = dls.parse_kovo_schedule_live({"content": [live, done]}, "2026-12-10")
        self.assertEqual(rows[0]["state"], "in")
        self.assertEqual(rows[0]["status_badge"], "LIVE 2세트")
        self.assertEqual(rows[0]["period_scores"], "1세트 25-23")
        # 2:0 in sets but KOVO has only the 1st set's points so far
        later = dict(live, hspoint=2)
        rows2 = dls.parse_kovo_schedule_live({"content": [later]}, "2026-12-10")
        self.assertEqual(rows2[0]["period_scores"], "1세트 25-23 · 2세트 기록 대기")
        self.assertEqual(rows2[0]["status_badge"], "LIVE 3세트")
        self.assertEqual(rows[1]["state"], "post")
        self.assertEqual(rows[1]["status_badge"], "종료")

    def test_04_timeout_safe_fallback_and_last_known_score_guard(self) -> None:
        target_k = datetime(2026, 11, 30, 20, 15, tzinfo=dls.KST)
        with patch.object(dls, "_http_request_text", return_value=""):
            res = dls.fetch_domestic_realtime_scores(target_k, date_offset=0, timeout=1.0)
        self.assertEqual(res, [])

        # Unscored live item gets honest waiting copy ("공식 기록 수신 대기중")
        unscored = [
            {
                "league_code": "WKBL",
                "home": "우리은행",
                "away": "신한은행",
                "home_score": 0,
                "away_score": 0,
                "state": "in",
                "status_badge": "LIVE 경기중",
                "period_scores": "실시간 스코어 연동중",
            }
        ]
        dls.apply_domestic_last_known_guard(unscored, target_k)
        self.assertEqual(unscored[0]["period_scores"], "공식 기록 수신 대기중")

        # Record real live score, then verify transient 0:0 outage preserves previous score
        scored = [
            {
                "league_code": "WKBL",
                "home": "우리은행",
                "away": "신한은행",
                "home_score": 59,
                "away_score": 35,
                "state": "in",
                "status_badge": "LIVE 3Q 03:23",
                "period_scores": "Q1 24-12 · Q2 21-15 · Q3 14-8",
            }
        ]
        dls.apply_domestic_last_known_guard(scored, target_k)

        dropped = [
            {
                "league_code": "WKBL",
                "home": "아산 우리은행",
                "away": "인천 신한은행",
                "home_score": 0,
                "away_score": 0,
                "state": "in",
                "status_badge": "LIVE 경기중",
                "period_scores": "",
            }
        ]
        restored = dls.apply_domestic_last_known_guard(dropped, target_k)
        self.assertEqual(restored, 1)
        self.assertEqual(dropped[0]["home_score"], 59)
        self.assertEqual(dropped[0]["away_score"], 35)
        self.assertEqual(dropped[0]["status_badge"], "LIVE 3Q 03:23")

    def test_05_live_wkbl_wins_dedup_over_unscored_flashscore_and_official_cal(self) -> None:
        target_k = datetime(2026, 11, 30, 20, 15, tzinfo=dls.KST)
        fsm_item = slr._build_rt_item_v4616(
            "flashscore_mobi", "basketball", "WKBL", "WKBL", "WKBL 여자프로농구",
            "pre", "예정", target_k, "19:00", "우리은행", "신한은행", 0, 0,
        )
        live_item = slr._build_rt_item_v4616(
            "wkbl_live", "basketball", "WKBL", "WKBL", "WKBL 여자프로농구",
            "in", "LIVE 3Q 03:23", target_k, "19:00", "우리은행", "신한은행", 59, 35,
            period_scores="Q1 24-12 · Q2 21-15 · Q3 14-8", venue="아산",
        )
        merged = slr._reconcile_domestic_with_official_cal_v4623(
            slr._merge_and_filter_official_matches_v4616([fsm_item, live_item], expected_mmdd="11.30", is_today=True),
            target_k,
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["home_score"], 59)
        self.assertEqual(merged[0]["away_score"], 35)
        self.assertEqual(merged[0]["status_badge"], "LIVE 3Q 03:23")
        self.assertEqual(merged[0]["venue"], "아산 이순신체육관")


if __name__ == "__main__":
    unittest.main()
