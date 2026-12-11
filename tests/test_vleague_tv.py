"""KOVO per-match channels: parser keeps gtv as display labels; /v1/broadcasts/vleague serves one date."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import sportiq_lounge_router as lr
from app.main import app

_ROW = {
    "leagueCode": "201", "gender": "1", "gdate": "2026-12-11", "gstime": "19:00", "hsname": "KB STARS", "asname": "HYUNDAI CAPITAL",
    "hname": "의정부 KB손해보험 스타즈", "aname": "천안 현대캐피탈 스카이워커스", "place": "평택이충문화체육관",
    "result": "", "hspoint": 0, "aspoint": 0, "gtv": "NAVER,SOOP,KBSN Sports",
}


class KovoTvTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(lr._kovo_tv_labels_v4710("NAVER,SOOP,KBSN Sports"), ["KBS N SPORTS", "네이버 스포츠", "SOOP"])
        self.assertEqual(lr._kovo_tv_labels_v4710("NAVER,SOOP"), ["네이버 스포츠", "SOOP"])
        self.assertEqual(lr._kovo_tv_labels_v4710(""), [])

    def test_parser_keeps_tv_and_full_names(self):
        g = lr._parse_kovo_game_schedule_v4710([_ROW])["VLEAGUE_M"][0]
        self.assertEqual(g["tv"], ["KBS N SPORTS", "네이버 스포츠", "SOOP"])
        self.assertEqual(g["home_full"], "의정부 KB손해보험 스타즈")

    def test_endpoint_filters_by_date(self):
        parsed = lr._parse_kovo_game_schedule_v4710([_ROW, dict(_ROW, gdate="2026-12-12")])

        def fake(cu):
            return [dict(x) for x in parsed.get(cu, [])], "KOVO 공식 일정·결과"

        with patch.object(lr, "_fetch_official_kr_schedule_v4710", side_effect=fake):
            j = TestClient(app).get("/v1/broadcasts/vleague?date=2026-12-11").json()
        self.assertEqual(len(j["games"]), 1)
        self.assertEqual(j["games"][0]["tv"][0], "KBS N SPORTS")
        self.assertEqual(j["games"][0]["time"], "19:00")

    def test_bad_date(self):
        self.assertEqual(TestClient(app).get("/v1/broadcasts/vleague?date=x").json()["games"], [])


if __name__ == "__main__":
    unittest.main()
