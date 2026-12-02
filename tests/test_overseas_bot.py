"""라운지 '해외파' 자동 기록 글: 글 만들기(시간 창·스코어 순서·묶기), 한 번만 넣기, 일정.

Scratch SQLite only: no network, no production database.
"""
import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

from app import sportiq_overseas_bot as bot


def _card(name, team, recent=(), nxt=()):
    return {"name_ko": name, "team_ko": team, "available": True, "recent": list(recent), "next": list(nxt)}


def _fx(utc, home, away, is_home, score=None, outcome=None, app=None, comp="분데스리가"):
    return {"kickoff_utc": utc, "home": home, "away": away, "home_ko": home, "away_ko": away, "is_home": is_home,
            "score": score, "outcome": outcome, "competition": comp, "appearance": app}


NOW = datetime(2026, 11, 30, 9, 5, tzinfo=bot.KST)


class PostTextTest(unittest.TestCase):
    def test_daily_window_and_home_away_order(self):
        cards = [
            _card("권혁규", "카를스루에", recent=[
                _fx("2026-11-29T12:00Z", "Hertha Berlin", "카를스루에", False, "4-0", "패", {"status": "명단 제외"}),
                _fx("2026-11-20T12:00Z", "카를스루에", "X", True, "1-0", "승", {"status": "선발"}),  # 창 밖
            ]),
            _card("손흥민", "LAFC", recent=[
                _fx("2026-11-29T03:00Z", "LAFC", "Y", True, "4-1", "승", {"status": "선발", "goals": 2}),
            ]),
        ]
        pid, title, body, tags = bot.daily_post(cards, NOW)
        self.assertEqual(pid, "mp_bot_overseas_daily_20261130")
        self.assertIn("1명 출전", title)
        self.assertIn("손흥민 2골", title)
        # 원정 경기도 홈 4-0 원정 순서로 쓴다
        self.assertIn("명단 제외: 권혁규", body)
        self.assertIn("손흥민 — LAFC 4-1 Y (LAFC 승) · 선발 · 2골", body)
        self.assertNotIn("1-0 X", body)
        self.assertIn("#해외파", tags)
        self.assertIn("zynktv.com/briefing", body)

    def test_daily_no_one_played_shows_games_not_zero(self):
        cards = [
            _card("오현규", "베식타스", recent=[
                _fx("2026-11-29T18:00Z", "베식타스", "Galatasaray", True, "2-1", "승", {"status": "벤치(미출전)"}),
            ]),
        ]
        _, title, body, _ = bot.daily_post(cards, NOW)
        self.assertNotIn("0명", title)
        self.assertEqual(title, "[출전 기록] 11/30(월) 해외파 출전 없음 — 오현규 벤치")
        self.assertIn("  - 베식타스 2-1 Galatasaray — 오현규 벤치(미출전)", body)

    def test_daily_no_one_played_many_players_counts_and_groups(self):
        g = ("2026-11-29T12:00Z", "묀헨글라트바흐", "Z", True, "1-1", "무")
        cards = [
            _card("A", "묀헨글라트바흐", recent=[_fx(*g, app={"status": "벤치(미출전)"})]),
            _card("B", "묀헨글라트바흐", recent=[_fx(*g, app={"status": "명단 제외"})]),
            _card("C", "T", recent=[_fx("2026-11-29T14:00Z", "T", "U", True, "0-2", "패", app=None)]),
        ]
        _, title, body, _ = bot.daily_post(cards, NOW)
        self.assertEqual(title, "[출전 기록] 11/30(월) 해외파 출전 없음 — 3명 미출전")
        self.assertIn("  - 묀헨글라트바흐 1-1 Z — A 벤치(미출전), B 명단 제외", body)
        self.assertIn("  - T 0-2 U — C 출전 기록 확인 중", body)

    def test_daily_none_without_finished_games(self):
        self.assertIsNone(bot.daily_post([_card("A", "T")], NOW))

    def test_weekly_groups_players_in_same_game_until_sunday(self):
        g = _fx("2026-12-03T01:00Z", "St. Louis", "LAFC", False)
        cards = [_card("손흥민", "LAFC", nxt=[g]), _card("정상빈", "세인트루이스 시티", nxt=[dict(g, is_home=True)]),
                 _card("B", "T", nxt=[_fx("2026-12-09T01:00Z", "T", "Z", True)])]  # 다음 주
        pid, title, body, _ = bot.weekly_post(cards, NOW)
        self.assertEqual(pid, "mp_bot_overseas_week_20261130")
        self.assertIn("1경기", title)
        self.assertIn("10:00 손흥민·정상빈", body)
        self.assertNotIn("12/9", body)

    def test_appearance_text(self):
        self.assertEqual(bot._appearance_text({"status": "선발", "subbed_out": True, "goals": 1, "yellow": 1}),
                         "선발(교체 아웃) · 1골 · 경고")


class StoreAndScheduleTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "lounge.db")
        conn = sqlite3.connect(self.path)
        conn.executescript("""
            CREATE TABLE community_member_posts (id TEXT PRIMARY KEY, league TEXT, author TEXT, author_badge TEXT,
              is_pro INTEGER, trust INTEGER, title TEXT, body TEXT, tags_json TEXT, likes INTEGER, pin_hash TEXT,
              created_at REAL, updated_at REAL);
            CREATE TABLE community_post_like_totals (post_id TEXT PRIMARY KEY, like_count INTEGER, updated_at REAL);
            CREATE TABLE admin_deleted_tombstones (tombstone_key TEXT PRIMARY KEY, target_type TEXT, target_id TEXT,
              deleted_at REAL);
        """)
        conn.commit()
        conn.close()

        @contextmanager
        def session(write=False):
            c = sqlite3.connect(self.path)
            try:
                yield c
                c.commit()
            finally:
                c.close()
        self.patch = patch.object(bot, "_session", session)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def _rows(self):
        c = sqlite3.connect(self.path)
        try:
            return c.execute("SELECT id, league, author FROM community_member_posts").fetchall()
        finally:
            c.close()

    def test_insert_once_and_respect_tombstone(self):
        with patch("threading.Thread"):
            self.assertTrue(bot.insert_post("mp_bot_x", "t", "b", ["#해외파"]))
            self.assertFalse(bot.insert_post("mp_bot_x", "t", "b", ["#해외파"]))
        self.assertEqual(self._rows(), [("mp_bot_x", "OVERSEAS", "징크 기록봇")])
        c = sqlite3.connect(self.path)
        c.execute("INSERT INTO admin_deleted_tombstones VALUES ('k', 'post', 'mp_bot_gone', 0)")
        c.commit()
        c.close()
        self.assertFalse(bot.insert_post("mp_bot_gone", "t", "b", []))

    def test_due_and_tick(self):
        before = datetime(2026, 12, 3, 8, 59, tzinfo=bot.KST)  # 목요일 09시 전
        self.assertEqual(bot.due(before), [])
        thu = datetime(2026, 12, 3, 9, 31, tzinfo=bot.KST)
        self.assertEqual(bot.due(thu), ["daily", "weekly"])
        self.assertEqual(bot.due(datetime(2026, 12, 2, 9, 31, tzinfo=bot.KST)), ["daily"])  # 수요일엔 주간 글 없음
        self.assertEqual(bot.due(datetime(2026, 12, 4, 20, 0, tzinfo=bot.KST)), ["daily", "weekly"])  # 금요일엔 밀린 글
        self.assertEqual(bot.due(datetime(2026, 12, 5, 10, 0, tzinfo=bot.KST)), ["daily"])  # 토요일엔 건너뜀
        self.assertEqual(bot.due(datetime(2026, 12, 6, 10, 0, tzinfo=bot.KST)), ["daily"])  # 일요일도
        cards = [_card("손흥민", "LAFC",
                       recent=[_fx("2026-12-02T03:00Z", "LAFC", "Y", True, "1-0", "승", {"status": "선발"})],
                       nxt=[_fx("2026-12-05T03:00Z", "LAFC", "Z", True)])]
        with patch("threading.Thread"):
            posted = bot.tick(thu, cards_fn=lambda: cards)
            self.assertEqual(posted, ["mp_bot_overseas_daily_20261203", "mp_bot_overseas_week_20261130"])
            self.assertEqual(bot.due(thu), [])  # 이미 올렸다
            self.assertEqual(bot.tick(thu, cards_fn=lambda: cards), [])

    def test_not_started_under_tests(self):
        self.assertFalse(bot.start_overseas_bot())


if __name__ == "__main__":
    unittest.main()


class NothingToPostTest(unittest.TestCase):
    def test_empty_day_is_not_refetched(self):
        bot._nothing.clear()
        calls = []

        def cards():
            calls.append(1)
            return [_card("A", "T")]  # 끝난 경기도 다음 경기도 없음
        thu = datetime(2026, 12, 3, 9, 31, tzinfo=bot.KST)
        with patch.object(bot, "exists", lambda pid: False):
            self.assertEqual(bot.tick(thu, cards_fn=cards), [])
            self.assertEqual(bot.tick(thu, cards_fn=cards), [])
        self.assertEqual(len(calls), 1)
        bot._nothing.clear()


class QuietDayTest(unittest.TestCase):
    """밤사이 끝난 경기가 없는 날: '오늘 해외파 경기' 글(2026-12-02~). 목·금과 시간표가 있는 주말에는 올리지 않는다."""
    WED = datetime(2026, 12, 2, 9, 5, tzinfo=bot.KST)

    def _cards(self):
        return [
            _card("김태현", "가시마 앤틀러스", nxt=[_fx("2026-12-02T12:15Z", "Port FC", "가시마 앤틀러스", False, comp="ACL 엘리트")]),
            _card("양현준", "셀틱", nxt=[_fx("2026-12-02T19:45Z", "셀틱", "하츠", True, comp="스코티시 프리미어십")]),
            _card("김민수", "셀틱", nxt=[_fx("2026-12-02T19:45Z", "셀틱", "하츠", True, comp="스코티시 프리미어십")]),
            _card("손흥민", "LAFC", nxt=[_fx("2026-12-03T01:30Z", "LAFC", "Z", True, comp="MLS")]),  # 내일 10:30: 창 밖
        ]

    def test_today_post_text(self):
        pid, title, body, tags = bot.today_post(self._cards(), self.WED)
        self.assertEqual(pid, "mp_bot_overseas_daily_20261202")  # 아침 글과 같은 id: 하루 한 글
        self.assertEqual(title, "[오늘 경기] 12/2(수) 해외파 2경기 — 김태현·양현준·김민수")
        self.assertIn("• 21:15 김태현 — 가시마 앤틀러스 원정 vs Port FC (ACL 엘리트)", body)
        self.assertIn("• 12/3(목) 04:45 양현준·김민수 — 셀틱 vs 하츠", body)
        self.assertNotIn("손흥민", body)
        self.assertIn("zynktv.com/players", body)
        self.assertEqual(tags, ["#해외파", "#오늘경기"])
        self.assertIsNone(bot.today_post([_card("A", "T")], self.WED))

    def test_allowed_days(self):
        with patch.object(bot, "exists", lambda pid: False):
            self.assertTrue(bot.quiet_day_post_allowed(self.WED))
            self.assertFalse(bot.quiet_day_post_allowed(datetime(2026, 12, 3, 9, 5, tzinfo=bot.KST)))  # 목
            self.assertFalse(bot.quiet_day_post_allowed(datetime(2026, 12, 4, 9, 5, tzinfo=bot.KST)))  # 금
            self.assertTrue(bot.quiet_day_post_allowed(datetime(2026, 12, 5, 9, 5, tzinfo=bot.KST)))  # 토, 시간표 없음
        with patch.object(bot, "exists", lambda pid: pid == "mp_bot_overseas_week_20261130"):
            self.assertFalse(bot.quiet_day_post_allowed(datetime(2026, 12, 5, 9, 5, tzinfo=bot.KST)))  # 토, 시간표 있음

    def test_tick_posts_today_on_quiet_wednesday(self):
        bot._nothing.clear()
        posted = []
        with patch.object(bot, "exists", lambda pid: False),                 patch.object(bot, "insert_post", lambda *a: posted.append(a[1]) or True):
            self.assertEqual(bot.tick(self.WED, cards_fn=self._cards), ["mp_bot_overseas_daily_20261202"])
        self.assertTrue(posted[0].startswith("[오늘 경기]"))
        bot._nothing.clear()
