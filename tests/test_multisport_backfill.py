"""Backfill of past finished matches for ESPN sports, and /analysis on top of it.

Scratch SQLite + fake ESPN (httpx.MockTransport); no network.
"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import collector, details, multisport, multisport_backfill as bf
from app.providers import api_sports, espn
from tests.test_multisport import FIXTURE_FOR, load, make_engine

NOW = datetime(2026, 11, 23, 3, tzinfo=timezone.utc)
TEAMS = ["1", "2"]


def sched_event(eid, when, home, away, hs, as_, state="post", name="STATUS_FINAL"):
    return {"id": str(eid), "date": when, "competitions": [{
        "id": str(eid), "date": when,
        "status": {"type": {"name": name, "state": state, "completed": state == "post", "shortDetail": "Final"}},
        "competitors": [
            {"homeAway": "home", "team": {"id": home, "displayName": f"Team {home}"}, "score": {"value": hs, "displayValue": str(hs)}},
            {"homeAway": "away", "team": {"id": away, "displayName": f"Team {away}"}, "score": {"value": as_, "displayValue": str(as_)}},
        ]}]}


def team_schedule(team_id, season=None):
    if season:
        # Previous season: eight older meetings of teams 1 and 2.
        evs = [sched_event(800 + i, (NOW - timedelta(days=400 - 10 * i)).strftime("%Y-%m-%dT%H:%MZ"),
                           "2" if i % 2 else "1", "1" if i % 2 else "2", 90 + i, 95) for i in range(8)]
        return {"events": evs}
    # Current season: six finished meetings of teams 1 and 2 plus one future game.
    evs = [sched_event(900 + i, (NOW - timedelta(days=60 - 7 * i)).strftime("%Y-%m-%dT%H:%MZ"),
                       "1" if i % 2 else "2", "2" if i % 2 else "1", 100 + i, 98) for i in range(6)]
    evs.append(sched_event(999, (NOW + timedelta(days=3)).strftime("%Y-%m-%dT%H:%MZ"), "1", "2", 0, 0, "pre", "STATUS_SCHEDULED"))
    return {"events": evs}


class FakeEspn:
    def __init__(self, fail=()):
        self.requests, self.fail = [], set(fail)

    def handler(self, request):
        path = request.url.path.removeprefix("/apis/site/v2/sports/")
        self.requests.append((path, dict(request.url.params)))
        lg = next((x for x in espn.LEAGUES + espn.SOCCER_LEAGUES if path.startswith(x.slug + "/")), None)
        if lg is None or lg.key in self.fail:
            return httpx.Response(500, json={})
        rest = path[len(lg.slug) + 1:]
        if rest == "teams":
            return httpx.Response(200, json={"sports": [{"leagues": [{"teams": [{"team": {"id": t}} for t in TEAMS]}]}]})
        if rest.startswith("teams/") and rest.endswith("/schedule"):
            season = dict(request.url.params).get("season")
            if lg.key == "MLB" and season == "2026":
                season = None          # MLB's "current" (just finished) season in the fake
            return httpx.Response(200, json=team_schedule(rest.split("/")[1], season))
        return httpx.Response(200, json=load(FIXTURE_FOR[lg.key]))


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.eng = make_engine()
        self.patches = [patch.object(collector, "engine", self.eng), patch.object(multisport, "engine", self.eng),
                        patch.object(bf, "engine", self.eng), patch.object(details, "engine", self.eng),
                        patch.object(api_sports.settings, "api_sports_key", ""), patch.object(espn.time, "sleep")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def run_bf(self, fake, now=NOW, max_requests=25):
        client = espn.EspnClient(transport=httpx.MockTransport(fake.handler))
        return bf.collect_backfill(espn_client=client, now=now, max_requests=max_requests)

    def statuses(self):
        with self.eng.connect() as c:
            return {r[0] for r in c.execute(text("SELECT DISTINCT status FROM matches")).all()}

    def test_backfill_in_capped_runs_then_nothing_then_one_day(self):
        fake = FakeEspn()
        runs = []
        for _ in range(20):
            before = len(fake.requests)
            res = self.run_bf(fake)
            runs.append(len(fake.requests) - before)
            if res["progress"]["tasks_left"] == 0:
                break
        self.assertTrue(all(n <= 25 for n in runs), runs)
        self.assertGreater(len(runs), 1)
        # 5 date leagues x 29 days (2..30 days ago) + 3 event ranges + team lists (4 US + the ESPN
        # football leagues) + those leagues x 2 teams x 2 seasons (current, previous). Football: no day tasks.
        n_team = 4 + len(espn.SOCCER_LEAGUES)
        self.assertEqual(sum(runs), 5 * 29 + 3 + n_team + n_team * 4)
        self.assertTrue(self.statuses() <= set(bf.FINISHED))     # finished matches only

        # Done tasks are never fetched again (e.g. after a redeploy).
        before = len(fake.requests)
        self.assertEqual(self.run_bf(fake)["progress"]["tasks_done"], 0)
        self.assertEqual(len(fake.requests), before)

        # Next day: one new day per league (date and event leagues).
        before = len(fake.requests)
        self.run_bf(fake, now=NOW + timedelta(days=1))
        self.assertEqual(len(fake.requests) - before, 5 + 3)

    def test_mlb_team_schedule_asks_for_finished_season(self):
        fake = FakeEspn()
        for _ in range(20):
            if self.run_bf(fake)["progress"]["tasks_left"] == 0:
                break
        def seasons(prefix):
            return sorted(p.get("season") or "default" for path, p in fake.requests
                          if path.startswith(prefix) and path.endswith("/schedule"))
        # Labels are start years (2026 = current); ESPN wants end years for NBA/NHL.
        self.assertEqual(seasons("baseball/mlb/teams/"), ["2025", "2025", "2026", "2026"])
        self.assertEqual(seasons("football/nfl/teams/"), ["2025", "2025", "default", "default"])
        self.assertEqual(seasons("basketball/nba/teams/"), ["2026", "2026", "default", "default"])
        self.assertEqual(seasons("hockey/nhl/teams/"), ["2026", "2026", "default", "default"])
        # ESPN football: start year, like NFL (2025 = 2025-26)
        self.assertEqual(seasons("soccer/jpn.1/teams/"), ["2025", "2025", "default", "default"])

    def test_season_param_format(self):
        self.assertEqual(bf.espn_season_param("NBA", "2025"), "2026")
        self.assertEqual(bf.espn_season_param("NHL", "2026"), "2027")
        self.assertEqual(bf.espn_season_param("NFL", "2025"), "2025")
        self.assertEqual(bf.espn_season_param("MLB", "2025"), "2025")

    def test_failed_request_is_retried_later(self):
        fake = FakeEspn(fail={"NBA"})
        self.run_bf(fake, max_requests=200)
        with self.eng.connect() as c:
            nba_done = c.execute(text("SELECT COUNT(*) FROM espn_backfill_progress WHERE task LIKE '%:NBA:%'")).scalar()
        self.assertEqual(nba_done, 0)
        fake.fail.clear()
        self.run_bf(fake, max_requests=200)
        with self.eng.connect() as c:
            nba_done = c.execute(text("SELECT COUNT(*) FROM espn_backfill_progress WHERE task LIKE '%:NBA:%'")).scalar()
        self.assertGreater(nba_done, 0)

    def test_analysis_gets_recent_form_and_head_to_head(self):
        fake = FakeEspn()
        for _ in range(20):
            if self.run_bf(fake)["progress"]["tasks_left"] == 0:
                break
        # Upcoming game from the regular schedule job.
        upcoming = espn.parse_scoreboard(team_schedule("1"), next(lg for lg in espn.LEAGUES if lg.key == "NBA"))
        multisport._store([x for x in upcoming if x["fixture"]["status"]["short"] == "NS"], "basketball", "espn:")
        with self.eng.connect() as c:
            mid = c.execute(text("SELECT id FROM matches WHERE provider_match_id='espn:999'")).scalar()
        app = FastAPI()
        app.include_router(details.router)
        an = TestClient(app).get(f"/v1/matches/{mid}/analysis").json()
        self.assertEqual(an["match"]["sport"], "basketball")
        self.assertEqual(len(an["home"]["recent"]), 5)
        self.assertEqual(len(an["away"]["recent"]), 5)
        # 6 meetings this season + 8 last season = 14; the existing cap keeps the 10 newest.
        h2h = an["head_to_head"]
        self.assertEqual(len(h2h), 10)
        dates = [str(x["start_time"])[:10] for x in h2h]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertTrue(any(d < (NOW - timedelta(days=300)).date().isoformat() for d in dates))  # last season included
        self.assertEqual(an["home"]["form"]["played"], 5)

    def test_espn_football_backfill_leaves_football_data_rows_alone(self):
        # A football-data game with the same names and kickoff as an ESPN J1 game must keep its fd: id.
        when = (NOW - timedelta(days=60)).strftime("%Y-%m-%dT%H:%M:00Z")
        collector.store_fixtures([{"fixture": {"id": "fd:77", "date": when, "status": {"short": "FT", "long": "FT"},
                                               "venue": {"name": None}, "referee": None},
                                   "league": {"id": "fd:2021", "name": "PL"}, "country": {"name": "England"},
                                   "teams": {"home": {"id": "fd:1", "name": "Team 2"}, "away": {"id": "fd:2", "name": "Team 1"}},
                                   "goals": {"home": 1, "away": 0}}])
        fake = FakeEspn()
        for _ in range(30):
            if self.run_bf(fake)["progress"]["tasks_left"] == 0:
                break
        with self.eng.connect() as c:
            rows = c.execute(text("SELECT m.provider_match_id, l.name FROM matches m JOIN sports s ON s.id=m.sport_id "
                                  "JOIN leagues l ON l.id=m.league_id WHERE s.code='football'")).all()
        self.assertIn(("fd:77", "PL"), [tuple(r) for r in rows])
        espn_rows = [r for r in rows if r[0].startswith("espn:")]
        self.assertTrue(espn_rows)
        self.assertTrue({r[1] for r in espn_rows} <= {lg.name for lg in espn.SOCCER_LEAGUES})

    def test_football_analysis_unchanged(self):
        def fd(i, when, status="FT", hs=1, as_=0):
            return {"fixture": {"id": f"fd:{i}", "date": when, "status": {"short": status, "long": status},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": "fd:2021", "name": "PL"}, "country": {"name": "England"},
                    "teams": {"home": {"id": "fd:1", "name": "A"}, "away": {"id": "fd:2", "name": "B"}},
                    "goals": {"home": hs if status == "FT" else None, "away": as_ if status == "FT" else None}}
        collector.store_fixtures([fd(1, "2026-11-01T15:00:00Z"), fd(2, "2026-11-08T15:00:00Z"),
                                  fd(3, "2026-11-30T15:00:00Z", "NS")])
        with self.eng.connect() as c:
            mid = c.execute(text("SELECT id FROM matches WHERE provider_match_id='fd:3'")).scalar()
        app = FastAPI()
        app.include_router(details.router)
        an = TestClient(app).get(f"/v1/matches/{mid}/analysis").json()
        self.assertEqual(an["match"]["sport"], "football")
        self.assertEqual(an["match"]["source"], "football-data.org")
        self.assertEqual(len(an["head_to_head"]), 2)

    def test_finished_game_analysis_uses_only_earlier_games(self):
        # 2026-12-15: the 11-25 Real Madrid-PSV page listed both teams' 12-14 games as "recent".
        def fd(i, when, hs=1, as_=0):
            return {"fixture": {"id": f"fd:{i}", "date": when, "status": {"short": "FT", "long": "FT"},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": "fd:2021", "name": "PL"}, "country": {"name": "England"},
                    "teams": {"home": {"id": "fd:1", "name": "A"}, "away": {"id": "fd:2", "name": "B"}},
                    "goals": {"home": hs, "away": as_}}
        collector.store_fixtures([fd(1, "2026-11-01T15:00:00Z"), fd(2, "2026-11-08T15:00:00Z", 2, 2),
                                  fd(3, "2026-11-20T15:00:00Z", 0, 3)])
        with self.eng.connect() as c:
            mid = c.execute(text("SELECT id FROM matches WHERE provider_match_id='fd:2'")).scalar()
        app = FastAPI()
        app.include_router(details.router)
        an = TestClient(app).get(f"/v1/matches/{mid}/analysis").json()
        self.assertEqual([str(r["start_time"])[:10] for r in an["home"]["recent"]], ["2026-11-01"])
        self.assertEqual(an["home"]["form"]["played"], 1)
        self.assertEqual([str(r["start_time"])[:10] for r in an["head_to_head"]], ["2026-11-01"])


    def test_korean_club_with_two_league_rows_is_one_team(self):
        # 2026-12-11: 서울 이랜드 played K League 2 as "kr:KLEAGUE2:..." and the promotion playoff (filed
        # under K League 1) as "kr:KLEAGUE:...", so the playoff page showed one game instead of all of them.
        def kr(i, code, league, when, home, away, hs=None, as_=None, status="FT"):
            return {"fixture": {"id": f"kr:{i}", "date": when, "status": {"short": status, "long": status},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": f"kr:{code}", "name": league}, "country": {"name": "South Korea"},
                    "teams": {"home": {"id": f"kr:{code}:{home}", "name": home}, "away": {"id": f"kr:{code}:{away}", "name": away}},
                    "goals": {"home": hs, "away": as_}}
        collector.store_fixtures([
            kr(1, "KLEAGUE2", "K League 2", "2026-11-28T05:00:00Z", "경남 FC", "서울 이랜드", 0, 2),
            kr(2, "KLEAGUE2", "K League 2", "2026-12-05T07:30:00Z", "서울 이랜드", "대구 FC", 0, 2),
            kr(3, "KLEAGUE", "K League 1", "2026-12-05T05:00:00Z", "FC 안양", "광주 FC", 1, 0),
            kr(4, "KLEAGUE", "K League 1", "2026-12-09T10:00:00Z", "서울 이랜드", "광주 FC", 1, 1),
            kr(5, "KLEAGUE", "K League 1", "2026-12-12T05:00:00Z", "광주 FC", "서울 이랜드", status="NS"),
        ])
        with self.eng.connect() as c:
            mid = c.execute(text("SELECT id FROM matches WHERE provider_match_id='kr:5'")).scalar()
        app = FastAPI()
        app.include_router(details.router)
        an = TestClient(app).get(f"/v1/matches/{mid}/analysis").json()
        away_id = an["match"]["away_team_id"]
        rec = an["away"]["recent"]
        self.assertEqual([str(r["start_time"])[:10] for r in rec], ["2026-12-09", "2026-12-05", "2026-11-28"])
        self.assertTrue(all(away_id in (r["home_team_id"], r["away_team_id"]) for r in rec))  # read as one id
        self.assertEqual(an["away"]["form"], {"played": 3, "wins": 1, "draws": 1, "losses": 1,
                                              "goals_for": 3, "goals_against": 3, "points_per_game": 1.33})
        self.assertEqual(len(an["home"]["recent"]), 2)
        self.assertEqual(len(an["head_to_head"]), 1)

    def test_same_name_outside_korea_stays_apart(self):
        def fd(i, when, home, away, hs=None, as_=None, status="FT"):
            return {"fixture": {"id": f"fd:{i}", "date": when, "status": {"short": status, "long": status},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": f"fd:{i}", "name": "L"}, "country": {"name": "X"},
                    "teams": {"home": {"id": f"fd:{home}{i}", "name": home}, "away": {"id": f"fd:{away}", "name": away}},
                    "goals": {"home": hs, "away": as_}}
        collector.store_fixtures([fd(1, "2026-11-01T15:00:00Z", "Nacional", "B", 1, 0),
                                  fd(2, "2026-11-30T15:00:00Z", "Nacional", "B", status="NS")])
        with self.eng.connect() as c:
            mid = c.execute(text("SELECT id FROM matches WHERE provider_match_id='fd:2'")).scalar()
        app = FastAPI()
        app.include_router(details.router)
        an = TestClient(app).get(f"/v1/matches/{mid}/analysis").json()
        self.assertEqual(an["home"]["recent"], [])  # another club's "Nacional" row is not merged


    def test_match_list_hides_a_day_late_copy(self):
        from app import main
        def kr(i, when, hs=2, as_=4, status="FT"):
            return {"fixture": {"id": f"kr:{i}", "date": when, "status": {"short": status, "long": status},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": "kr:KLEAGUE", "name": "K League 1"}, "country": {"name": "South Korea"},
                    "teams": {"home": {"id": "kr:KLEAGUE:pohang", "name": "포항 스틸러스"},
                              "away": {"id": "kr:KLEAGUE:gwangju", "name": "광주 FC"}},
                    "goals": {"home": hs if status == "FT" else None, "away": as_ if status == "FT" else None}}
        collector.store_fixtures([kr(1, "2026-11-28T07:30:00Z"), kr(2, "2026-11-29T07:30:00Z"),
                                  kr(3, "2026-12-20T07:30:00Z", status="NS")])
        app = FastAPI()
        app.get("/v1/matches")(main.matches)
        with patch.object(main, "engine", self.eng):
            cl = TestClient(app)
            day1 = cl.get("/v1/matches", params={"date": "2026-11-28"}).json()
            day2 = cl.get("/v1/matches", params={"date": "2026-11-29"}).json()
            later = cl.get("/v1/matches", params={"date": "2026-12-20"}).json()
        self.assertEqual(len(day1["items"]), 1)                 # the real game stays
        self.assertEqual(day2["items"], [])                     # its copy a day later is hidden
        self.assertEqual(day2["total"], 0)
        self.assertEqual(len(later["items"]), 1)                # scheduled games are never touched
        self.assertNotIn("_hid", day1["items"][0])
        app.get("/v1/matches/{match_id}")(main.match_detail)
        with patch.object(main, "engine", self.eng):
            cl = TestClient(app)
            real_id = day1["items"][0]["id"]
            with self.eng.connect() as c:
                copy_id = c.execute(text("SELECT id FROM matches WHERE provider_match_id='kr:2'")).scalar()
            copy = cl.get(f"/v1/matches/{copy_id}").json()
            real = cl.get(f"/v1/matches/{real_id}").json()
        self.assertEqual(copy["duplicate_of"], real_id)        # the copy names the original
        self.assertNotIn("duplicate_of", real)
        self.assertNotIn("_hid", copy)

    def _two_day_list(self, sport, first, second):
        """Lists of 12-03 and 12-04 after storing the same two teams on both days, and the 12-04 row's detail."""
        from app import main
        def kr(i, when, score):
            return {"fixture": {"id": f"kr:{i}", "date": when, "status": {"short": "FT", "long": "종료"},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": f"kr:{sport}", "name": f"League {sport}"}, "country": {"name": "South Korea"},
                    "teams": {"home": {"id": f"kr:{sport}:gs", "name": "GS칼텍스"},
                              "away": {"id": f"kr:{sport}:ibk", "name": "IBK기업은행"}},
                    "goals": {"home": score[0], "away": score[1]}}
        collector.store_fixtures([kr(1, "2026-12-03T10:00:00Z", first), kr(2, "2026-12-04T10:00:00Z", second)], sport_code=sport)
        app = FastAPI()
        app.get("/v1/matches")(main.matches)
        app.get("/v1/matches/{match_id}")(main.match_detail)
        with patch.object(main, "engine", self.eng):
            cl = TestClient(app)
            days = [cl.get("/v1/matches", params={"sport": sport, "date": d}).json()["items"]
                    for d in ("2026-12-03", "2026-12-04")]
            with self.eng.connect() as c:
                second_id = c.execute(text("SELECT id FROM matches WHERE provider_match_id='kr:2'")).scalar()
            return days[0], days[1], cl.get(f"/v1/matches/{second_id}").json()

    def test_volleyball_zero_final_copy_is_hidden(self):
        real, copies, detail = self._two_day_list("volleyball", (3, 2), (0, 0))
        self.assertEqual(len(real), 1)
        self.assertEqual(copies, [])
        self.assertEqual(detail["duplicate_of"], real[0]["id"])

    def test_zero_draw_in_football_the_next_day_stays(self):
        real, second, detail = self._two_day_list("football", (3, 2), (0, 0))
        self.assertEqual((len(real), len(second)), (1, 1))  # 0-0 is a real football result
        self.assertNotIn("duplicate_of", detail)

    def test_unplayed_misnamed_copy_is_hidden(self):
        # 12-09: the 승강 PO 1st leg was also stored as 'FC 서울 vs 광주 FC', never updated from NS.
        from app import main
        def kr(i, home, hs, as_, status):
            return {"fixture": {"id": f"kr:{i}", "date": "2026-12-09T10:00:00Z", "status": {"short": status, "long": status},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": "kr:KLEAGUE", "name": "K League 1"}, "country": {"name": "South Korea"},
                    "teams": {"home": {"id": f"kr:KLEAGUE:{home}", "name": home},
                              "away": {"id": "kr:KLEAGUE:gwangju", "name": "광주 FC"}},
                    "goals": {"home": hs, "away": as_}}
        collector.store_fixtures([kr(1, "FC 서울", None, None, "NS"), kr(2, "서울 이랜드", 1, 1, "FT")])
        app = FastAPI()
        app.get("/v1/matches")(main.matches)
        app.get("/v1/matches/{match_id}")(main.match_detail)
        with patch.object(main, "engine", self.eng):
            cl = TestClient(app)
            day = cl.get("/v1/matches", params={"date": "2026-12-09"}).json()
            with self.eng.connect() as c:
                ghost = c.execute(text("SELECT id FROM matches WHERE provider_match_id='kr:1'")).scalar()
            detail = cl.get(f"/v1/matches/{ghost}").json()
        self.assertEqual([i["home_team"] for i in day["items"]], ["서울 이랜드"])
        self.assertEqual(detail["duplicate_of"], day["items"][0]["id"])

    def test_game_moved_a_day_earlier_hides_the_unplayed_row(self):
        # 42916: NCAA volleyball Pitt–NC State kept at 11-29 NS; it was played 11-28 (42904, 3-0).
        from app import main
        def ev(i, when, status, hs=None, as_=None):
            return {"fixture": {"id": f"espn:{i}", "date": when, "status": {"short": status, "long": status},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": "espn:ncaaw", "name": "NCAA Women's Volleyball"}, "country": {"name": "USA"},
                    "teams": {"home": {"id": "espn:pitt", "name": "Pittsburgh Panthers"},
                              "away": {"id": "espn:ncst", "name": "NC State Wolfpack"}},
                    "goals": {"home": hs, "away": as_}}
        collector.store_fixtures([ev(1, "2026-11-28T18:00:00Z", "FT", 3, 0), ev(2, "2026-11-29T18:00:00Z", "NS"),
                                  ev(3, "2026-12-01T18:00:00Z", "NS")])
        app = FastAPI()
        app.get("/v1/matches")(main.matches)
        with patch.object(main, "engine", self.eng):
            cl = TestClient(app)
            moved = cl.get("/v1/matches", params={"date": "2026-11-29"}).json()
            later = cl.get("/v1/matches", params={"date": "2026-12-01"}).json()
        self.assertEqual(moved["items"], [])                    # the unplayed 11-29 row is the moved game
        self.assertEqual(len(later["items"]), 1)                 # 3 days later is a different game

    def test_vleague_unconfirmed_zero_draw_excluded_from_analysis(self):
        # 2026-12-04: Korean scoreboard stored a day-late 0-0 FT copy (207355) of 12-03 대한항공 0-3 한국전력 (121616),
        # creating a fake draw in 대한항공's recent 5 on /match/317689/ and pushing out 11-27 3-1 vs KB손해보험 (118650).
        def vl(i, when, home, away, hs=None, as_=None, status="FT"):
            return {"fixture": {"id": f"kr:vl:{i}", "date": when, "status": {"short": status, "long": "종료" if status == "FT" else "예정"},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": "kr:VLEAGUE_M", "name": "V-League"}, "country": {"name": "South Korea"},
                    "teams": {"home": {"id": f"kr:VLEAGUE_M:{home}", "name": home},
                              "away": {"id": f"kr:VLEAGUE_M:{away}", "name": away}},
                    "goals": {"home": hs, "away": as_}}
        collector.store_fixtures([
            vl(1, "2026-11-27T10:00:00Z", "대한항공", "KB손해보험", 3, 1),
            vl(2, "2026-12-03T10:00:00Z", "대한항공", "한국전력", 0, 3),
            vl(3, "2026-12-04T10:00:00Z", "대한항공", "한국전력", 0, 0),  # stale day-late 0-0 copy
            vl(4, "2026-12-06T05:00:00Z", "현대캐피탈", "대한항공", 3, 0),
            vl(5, "2026-12-10T10:00:00Z", "대한항공", "우리카드", 3, 0),
            vl(6, "2026-12-13T05:00:00Z", "대한항공", "OK저축은행", 3, 0),
            vl(7, "2026-12-17T10:00:00Z", "삼성화재", "대한항공", None, None, status="NS"),
        ], sport_code="volleyball")
        with self.eng.connect() as c:
            upcoming_id = c.execute(text("SELECT id FROM matches WHERE provider_match_id='kr:vl:7'")).scalar()
        app = FastAPI()
        app.include_router(details.router)
        an = TestClient(app).get(f"/v1/matches/{upcoming_id}/analysis").json()
        rec = an["away"]["recent"]
        self.assertEqual([str(r["start_time"])[:10] for r in rec],
                         ["2026-12-13", "2026-12-10", "2026-12-06", "2026-12-03", "2026-11-27"])
        self.assertEqual([(r["home_team"], r["away_team"], int(r["home_score"]), int(r["away_score"])) for r in rec], [
            ("대한항공", "OK저축은행", 3, 0),
            ("대한항공", "우리카드", 3, 0),
            ("현대캐피탈", "대한항공", 3, 0),
            ("대한항공", "한국전력", 0, 3),
            ("대한항공", "KB손해보험", 3, 1),
        ])
        self.assertEqual(an["away"]["form"], {"played": 5, "wins": 3, "draws": 0, "losses": 2,
                                              "goals_for": 9, "goals_against": 7, "points_per_game": 1.8})

    def test_football_zero_zero_draw_preserved(self):
        def fb(i, when, hs, as_, status="FT"):
            return {"fixture": {"id": f"kr:fb:{i}", "date": when, "status": {"short": status, "long": status},
                                "venue": {"name": None}, "referee": None},
                    "league": {"id": "kr:KLEAGUE", "name": "K League 1"}, "country": {"name": "South Korea"},
                    "teams": {"home": {"id": "kr:KLEAGUE:a", "name": "A"}, "away": {"id": "kr:KLEAGUE:b", "name": "B"}},
                    "goals": {"home": hs, "away": as_}}
        collector.store_fixtures([fb(1, "2026-12-01T10:00:00Z", 0, 0), fb(2, "2026-12-10T10:00:00Z", None, None, "NS")])
        with self.eng.connect() as c:
            mid = c.execute(text("SELECT id FROM matches WHERE provider_match_id='kr:fb:2'")).scalar()
        app = FastAPI()
        app.include_router(details.router)
        an = TestClient(app).get(f"/v1/matches/{mid}/analysis").json()
        self.assertEqual(len(an["home"]["recent"]), 1)
        self.assertEqual((int(an["home"]["recent"][0]["home_score"]), int(an["home"]["recent"][0]["away_score"])), (0, 0))
        self.assertEqual(an["home"]["form"]["draws"], 1)

    def test_kr_scoreboard_skips_volleyball_unconfirmed_zero_final_keeps_football(self):
        from app.providers import kr_scoreboard as kr
        bad_vl = {"league_code": "VLEAGUE_M", "home": "대한항공", "away": "한국전력", "state": "post",
                  "status_badge": "종료", "home_score": 0, "away_score": 0, "match_dt_full_kst": "2026.12.04 (금) 19:00 KST"}
        pending_vl = dict(bad_vl, status_badge="종료·집계중")
        good_vl = dict(bad_vl, home_score=0, away_score=3, match_dt_full_kst="2026.12.03 (목) 19:00 KST")
        good_fb = {"league_code": "KLEAGUE", "home": "울산 HD", "away": "FC 서울", "state": "post",
                   "status_badge": "종료", "home_score": 0, "away_score": 0, "match_dt_full_kst": "2026.12.04 (금) 19:00 KST"}
        self.assertIsNone(kr.normalize(bad_vl))
        self.assertIsNone(kr.normalize(pending_vl))
        self.assertIsNotNone(kr.normalize(good_vl))
        fb_norm = kr.normalize(good_fb)
        self.assertIsNotNone(fb_norm)
        self.assertEqual(fb_norm[1]["goals"], {"home": 0, "away": 0})


class WorkerTests(unittest.TestCase):
    def test_backfill_job_registered(self):
        from app import worker
        job = worker.scheduler.get_job("multisport_backfill")
        self.assertEqual(job.trigger.interval, timedelta(minutes=10))


if __name__ == "__main__":
    unittest.main()
