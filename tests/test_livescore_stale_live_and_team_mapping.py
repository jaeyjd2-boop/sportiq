"""Tests for cross-sport Korean team name disambiguation, KST<->US date-boundary
ESPN tracking, stale sticky LIVE override, and zombie LIVE safety guards."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_stale_test.db"))
os.environ.setdefault("SPORTIQ_PRO_HUB_DB", os.path.join(tempfile.mkdtemp(), "pro_hub_stale_test.db"))

from app import sportiq_datacenter as dc  # noqa: E402
from app import sportiq_lounge_router as lr  # noqa: E402
from app import sportiq_pro_hub as ph  # noqa: E402

KST = timezone(timedelta(hours=9))


def _espn_nfl_final_payload() -> dict:
    return {
        "events": [
            {
                "id": "401873094",
                "date": "2026-12-01T01:15Z",
                "competitions": [
                    {
                        "id": "401873094",
                        "date": "2026-12-01T01:15Z",
                        "venue": {"fullName": "Raymond James Stadium"},
                        "status": {"type": {"state": "post", "shortDetail": "Final", "description": "Final"}},
                        "competitors": [
                            {
                                "homeAway": "home",
                                "score": "20",
                                "team": {"displayName": "Tampa Bay Buccaneers", "shortDisplayName": "Buccaneers"},
                                "linescores": [{"value": 0}, {"value": 7}, {"value": 6}, {"value": 7}],
                            },
                            {
                                "homeAway": "away",
                                "score": "38",
                                "team": {"displayName": "Carolina Panthers", "shortDisplayName": "Panthers"},
                                "linescores": [{"value": 3}, {"value": 14}, {"value": 14}, {"value": 7}],
                            },
                        ],
                    }
                ],
            }
        ]
    }


class CrossSportTeamMappingTests(unittest.TestCase):
    def setUp(self) -> None:
        lr._TEAM_KO_MEMO_V4653.clear()

    def test_01_ambiguous_short_and_full_names_disambiguated_by_sport(self) -> None:
        cases = [
            # Panthers: NFL vs NHL
            ("Carolina Panthers", "american_football", "NFL", "캐롤라이나 팬서스"),
            ("Panthers", "american_football", "NFL", "캐롤라이나 팬서스"),
            ("Florida Panthers", "hockey", "NHL", "플로리다 팬서스"),
            ("Panthers", "hockey", "NHL", "플로리다 팬서스"),
            # Kings: NBA vs NHL
            ("Sacramento Kings", "basketball", "NBA", "새크라멘토 킹스"),
            ("Kings", "basketball", "NBA", "새크라멘토 킹스"),
            ("Los Angeles Kings", "hockey", "NHL", "LA 킹스"),
            ("Kings", "hockey", "NHL", "LA 킹스"),
            # Cardinals: NFL vs MLB
            ("Arizona Cardinals", "american_football", "NFL", "애리조나 카디널스"),
            ("Cardinals", "american_football", "NFL", "애리조나 카디널스"),
            ("St. Louis Cardinals", "baseball", "MLB", "세인트루이스 카디널스"),
            ("Cardinals", "baseball", "MLB", "세인트루이스 카디널스"),
            # Giants: NFL vs MLB
            ("New York Giants", "american_football", "NFL", "뉴욕 자이언츠"),
            ("Giants", "american_football", "NFL", "뉴욕 자이언츠"),
            ("San Francisco Giants", "baseball", "MLB", "샌프란시스코 자이언츠"),
            ("Giants", "baseball", "MLB", "샌프란시스코 자이언츠"),
            # Jets: NFL vs NHL
            ("New York Jets", "american_football", "NFL", "뉴욕 제츠"),
            ("Jets", "american_football", "NFL", "뉴욕 제츠"),
            ("Winnipeg Jets", "hockey", "NHL", "위니펙 제츠"),
            ("Jets", "hockey", "NHL", "위니펙 제츠"),
            # Rangers: NHL vs MLB
            ("New York Rangers", "hockey", "NHL", "뉴욕 레인저스"),
            ("Rangers", "hockey", "NHL", "뉴욕 레인저스"),
            ("Texas Rangers", "baseball", "MLB", "텍사스 레인저스"),
            ("Rangers", "baseball", "MLB", "텍사스 레인저스"),
            # Full-name priority even without sport hint
            ("Carolina Panthers", "", "", "캐롤라이나 팬서스"),
            ("Florida Panthers", "", "", "플로리다 팬서스"),
            ("Arizona Cardinals", "", "", "애리조나 카디널스"),
            ("St. Louis Cardinals", "", "", "세인트루이스 카디널스"),
            # Existing corrupted Korean name repair
            ("플로리다 팬서스", "american_football", "NFL", "캐롤라이나 팬서스"),
            ("위니펙 제츠", "american_football", "NFL", "뉴욕 제츠"),
            ("샌프란시스코 자이언츠", "american_football", "NFL", "뉴욕 자이언츠"),
            ("세인트루이스 카디널스", "american_football", "NFL", "애리조나 카디널스"),
        ]
        for raw, sp, lg, expected in cases:
            with self.subTest(raw=raw, sport=sp, league=lg):
                self.assertEqual(lr._localize_team_ko_v37(raw, sp, lg), expected)

    def test_02_espn_competitor_name_prefers_fullname_for_ambiguous_nicknames(self) -> None:
        nfl_panthers = {"team": {"displayName": "Carolina Panthers", "shortDisplayName": "Panthers"}}
        nhl_panthers = {"team": {"displayName": "Florida Panthers", "shortDisplayName": "Panthers"}}
        self.assertEqual(dc._espn_competitor_name(nfl_panthers), "Carolina Panthers")
        self.assertEqual(dc._espn_competitor_name(nhl_panthers), "Florida Panthers")
        self.assertEqual(lr._espn_side_name_v4666(nfl_panthers, "american_football"), "Carolina Panthers")
        self.assertEqual(lr._espn_side_name_v4666(nhl_panthers, "hockey"), "Florida Panthers")


class StaleLiveAndDateBoundaryTests(unittest.TestCase):
    def setUp(self) -> None:
        lr._TEAM_KO_MEMO_V4653.clear()
        lr._STALE_LIVE_PROBE_CACHE_V4668.clear()
        dc._CACHE.clear()

    def test_03_date_boundary_d0_fetch_and_fresh_final_supersedes_stale_sticky_live(self) -> None:
        fake_now = datetime(2026, 12, 1, 16, 30, 0, tzinfo=KST)
        seen_urls = []

        def fake_fetch_json(url, timeout=5):
            seen_urls.append(url)
            if "football/nfl/scoreboard" in url and "dates=20261130" in url:
                return _espn_nfl_final_payload()
            return {"events": []}

        stale_sticky_nfl = {
            "id": "NFL-401873094",
            "espn_event_id": "401873094",
            "sport": "american_football",
            "league": "NFL",
            "league_code": "NFL",
            "state": "in",
            "status_badge": "14:24 - 2nd",
            "match_dt_kst": "12.01 (화) 10:15",
            "start_kst_iso": "2026-12-01T10:15:00+09:00",
            "home": "탬파베이 버커니어스",
            "away": "플로리다 팬서스",
            "home_score": 0,
            "away_score": 3,
        }

        with patch.object(dc, "_now_kst", return_value=fake_now), \
             patch.object(dc, "_fetch_json", side_effect=fake_fetch_json):
            out = lr._with_espn_supplement_v50([stale_sticky_nfl], 0)

        self.assertTrue(any("dates=20261130" in u for u in seen_urls))
        self.assertTrue(any("dates=20261201" in u for u in seen_urls))
        self.assertEqual(len(out), 1)
        row = out[0]
        self.assertEqual(row["state"], "post")
        self.assertEqual(row["status_badge"], "종료")
        self.assertEqual((row["home"], row["away"]), ("탬파베이 버커니어스", "캐롤라이나 팬서스"))
        self.assertEqual((row["home_score"], row["away_score"]), (20, 38))

    def test_04_stale_live_probe_and_zombie_safety_guard(self) -> None:
        now_k = datetime(2026, 12, 1, 16, 30, 0, tzinfo=KST)
        target_k = now_k

        # 1) Aged NFL LIVE (6h15m past kickoff) resolved via ESPN (d0/d1) probe to Final 20:38 + fixed team name
        aged_nfl = {
            "id": "NFL-401873094",
            "espn_event_id": "401873094",
            "sport": "american_football",
            "league": "NFL",
            "league_code": "NFL",
            "state": "in",
            "status_badge": "14:24 - 2nd",
            "match_dt_kst": "12.01 (화) 10:15",
            "start_kst_iso": "2026-12-01T10:15:00+09:00",
            "home": "탬파베이 버커니어스",
            "away": "플로리다 팬서스",
            "home_score": 0,
            "away_score": 3,
        }
        # 2) Aged Soccer LIVE (4h past kickoff > 3.5h cap) with unreachable feed -> safety guard flips to post
        aged_soccer = {
            "id": "EPL-9990001",
            "espn_event_id": "9990001",
            "sport": "soccer",
            "league": "EPL",
            "league_code": "EPL",
            "state": "in",
            "status_badge": "78'",
            "match_dt_kst": "12.01 (화) 12:00",
            "start_kst_iso": "2026-12-01T12:00:00+09:00",
            "home": "아스널",
            "away": "첼시",
            "home_score": 2,
            "away_score": 1,
        }
        # 3) Truly active NBA LIVE (1h past kickoff < 4.0h cap) -> must remain LIVE untouched
        active_nba = {
            "id": "NBA-9990002",
            "espn_event_id": "9990002",
            "sport": "basketball",
            "league": "NBA",
            "league_code": "NBA",
            "state": "in",
            "status_badge": "3Q 05:12",
            "match_dt_kst": "12.01 (화) 15:30",
            "start_kst_iso": "2026-12-01T15:30:00+09:00",
            "home": "보스턴 셀틱스",
            "away": "LA 레이커스",
            "home_score": 78,
            "away_score": 74,
        }

        def fake_probe_fetch(url, timeout=4):
            if "football/nfl/scoreboard" in url and "dates=20261130" in url:
                return _espn_nfl_final_payload()
            return None

        items = [aged_nfl, aged_soccer, active_nba]
        with patch.object(dc, "_fetch_json", side_effect=fake_probe_fetch):
            reconciled = lr._reconcile_stale_live_matches_v4668(items, target_k, now_k, probe_espn=True)

        self.assertEqual(reconciled, 2)
        self.assertEqual(aged_nfl["state"], "post")
        self.assertEqual(aged_nfl["status_badge"], "종료")
        self.assertEqual(aged_nfl["away"], "캐롤라이나 팬서스")
        self.assertEqual((aged_nfl["home_score"], aged_nfl["away_score"]), (20, 38))

        self.assertEqual(aged_soccer["state"], "post")
        self.assertEqual(aged_soccer["status_badge"], "종료")
        self.assertTrue(aged_soccer.get("_stale_live_guarded_v4668"))

        self.assertEqual(active_nba["state"], "in")
        self.assertEqual(active_nba["status_badge"], "3Q 05:12")

    def test_05_pro_hub_reconciles_corrupted_nfl_team_name_and_updates_on_conflict(self) -> None:
        ph._init_tables()
        ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "NFL-401873094",
                    "sport": "american_football",
                    "league": "NFL",
                    "home_team": "탬파베이 버커니어스",
                    "away_team": "플로리다 팬서스",
                    "home_score": "0",
                    "away_score": "3",
                    "state": "in",
                    "status_text": "14:24 - 2nd",
                    "kickoff_kst": "12.01 (화) 10:15",
                    "match_date": "2026-12-01",
                }
            ],
            notify_indexnow=False,
        )
        fixed1 = ph.reconcile_mismatched_pro_hub_teams()
        fixed2 = ph.reconcile_mismatched_pro_hub_teams()
        self.assertGreaterEqual(fixed1, 1)
        self.assertEqual(fixed2, 0)

        # Upsert Final update also refreshes both team names and final score
        ph.upsert_matches_to_hub(
            [
                {
                    "match_key": "NFL-401873094",
                    "sport": "american_football",
                    "league": "NFL",
                    "home_team": "탬파베이 버커니어스",
                    "away_team": "캐롤라이나 팬서스",
                    "home_score": "20",
                    "away_score": "38",
                    "state": "post",
                    "status_text": "종료",
                    "kickoff_kst": "12.01 (화) 10:15",
                    "match_date": "2026-12-01",
                }
            ],
            notify_indexnow=False,
        )
        rows = [m for m in ph.list_persisted_matches(limit=20) if m["match_key"] == "NFL-401873094"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["away_team"], "캐롤라이나 팬서스")
        self.assertEqual(rows[0]["state"], "post")
        self.assertEqual((rows[0]["home_score"], rows[0]["away_score"]), ("20", "38"))


if __name__ == "__main__":
    unittest.main()
