"""Collected games must not be relabelled as old examples, and a past game keeps its saved final score."""
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import domestic_livescore_sync as dls  # noqa: E402
from app import sportiq_member_upgrade as mu  # noqa: E402
from app import sportiq_pro_hub as ph  # noqa: E402

KST = timezone(timedelta(hours=9))


def row(home, away, state, hours_ago, **extra):
    t = datetime.now(KST) - timedelta(hours=hours_ago)
    out = {"id": "rt4616-vol-1", "sport": "volleyball", "league": "V-리그 남자부", "home": home, "away": away,
           "state": state, "status_badge": "종료" if state == "post" else "2세트 진행중", "home_score": 1, "away_score": 0,
           "match_dt_kst": t.strftime("%m.%d (수) %H:%M"), "match_dt_full_kst": t.strftime("%Y.%m.%d (수) %H:%M KST"),
           "_verified_live_v4616": True}
    out.update(extra)
    return out


class RealGameTests(unittest.TestCase):
    def test_live_game_between_an_old_example_pair_stays_live(self):
        for h, a in (("한국전력", "OK저축은행"), ("정관장", "현대건설"), ("창원 LG", "서울 삼성")):
            self.assertFalse(mu._is_seed_or_contradictory_match(row(h, a, "in", 1)), h)
        written_in = row("한국전력", "OK저축은행", "in", 1, id="vb-1", _verified_live_v4616=False)
        self.assertTrue(mu._is_seed_or_contradictory_match(written_in))

    def test_game_from_two_days_ago_keeps_its_date(self):
        real = row("흥국생명", "SOOP 수퍼스", "post", 50)
        kept = mu.sanitize_and_sort_matches_hybrid([real], date_offset=-2)
        self.assertEqual([m["match_dt_kst"] for m in kept], [real["match_dt_kst"]])
        nfl = row("A", "B", "post", 50, sport="american_football", _verified_live_v4616=None, espn_event_id="401")
        self.assertFalse(mu._is_seed_or_contradictory_match(nfl))
        old_example = row("C", "D", "post", 50, _verified_live_v4616=None)
        self.assertTrue(mu._is_seed_or_contradictory_match(old_example))


class SavedFinalTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"SPORTIQ_PRO_HUB_DB": os.path.join(tempfile.mkdtemp(), "hub.db")})
        env.start()
        self.addCleanup(env.stop)
        league = patch("app.sportiq_lounge_router._fetch_official_kr_schedule_v4710", return_value=(None, ""))
        self.league = league.start()
        self.addCleanup(league.stop)
        dls.reset_domestic_live_caches()
        self.addCleanup(dls.reset_domestic_live_caches)

    def pending(self, home, away):
        return {"sport": "basketball", "league_code": "WKBL", "home": home, "away": away, "home_score": 0,
                "away_score": 0, "state": "post", "status_badge": "종료·집계중", "period_scores": "최종 스코어 집계중"}

    def save(self, state="post"):
        ph.upsert_matches_to_hub([{"match_key": "W1", "sport": "basketball", "league": "WKBL", "home_team": "KB스타즈",
                                   "away_team": "BNK썸", "home_score": "73", "away_score": "62", "state": state,
                                   "match_date": "2026-12-23"}], notify_indexnow=False)

    def test_pending_past_game_gets_the_saved_score(self):
        self.save()
        a, b = self.pending("KB스타즈", "BNK썸"), self.pending("BNK썸", "KB스타즈")
        self.assertEqual(dls.apply_domestic_last_known_guard([a], datetime(2026, 12, 23, 12, tzinfo=KST)), 1)
        self.assertEqual((a["home_score"], a["away_score"], a["status_badge"], a["period_scores"]), (73, 62, "종료", ""))
        dls.reset_domestic_live_caches()
        dls.apply_domestic_last_known_guard([b], datetime(2026, 12, 23, 12, tzinfo=KST))
        self.assertEqual((b["home_score"], b["away_score"]), (62, 73))

    def test_unfinished_or_other_day_score_is_not_used(self):
        self.save(state="in")
        x = self.pending("KB스타즈", "BNK썸")
        dls.apply_domestic_last_known_guard([x], datetime(2026, 12, 23, 12, tzinfo=KST))
        self.assertEqual((x["home_score"], x["status_badge"]), (0, "종료·집계중"))
        self.save()
        y = self.pending("KB스타즈", "BNK썸")
        dls.apply_domestic_last_known_guard([y], datetime(2026, 12, 22, 12, tzinfo=KST))
        self.assertEqual((y["home_score"], y["status_badge"]), (0, "종료·집계중"))

    def test_game_the_hub_never_finished_gets_the_league_score(self):
        self.league.return_value = ([
            {"date": "2026-12-14", "home": "하나은행", "away": "신한은행", "hs": 60, "as": 50},
            {"date": "2026-12-21", "home": "하나은행", "away": "신한은행", "hs": 47, "as": 72},
        ], "WKBL 공식 일정·결과")
        x = self.pending("하나은행", "신한은행")
        self.assertEqual(dls.apply_domestic_last_known_guard([x], datetime(2026, 12, 21, 12, tzinfo=KST)), 1)
        self.assertEqual((x["home_score"], x["away_score"], x["status_badge"], x["period_scores"]), (47, 72, "종료", ""))

    def test_league_game_without_a_result_stays_pending(self):
        self.league.return_value = ([{"date": "2026-12-21", "home": "하나은행", "away": "신한은행", "hs": None, "as": None}], "")
        x = self.pending("하나은행", "신한은행")
        dls.apply_domestic_last_known_guard([x], datetime(2026, 12, 21, 12, tzinfo=KST))
        self.assertEqual((x["home_score"], x["status_badge"]), (0, "종료·집계중"))


if __name__ == "__main__":
    unittest.main()
