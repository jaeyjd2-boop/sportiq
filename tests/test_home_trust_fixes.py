"""Home trust fixes (2026-12-09): no invented vote counts, no stale LIVE,
sport-aware team names, no draw button outside football, admin-only buttons."""

import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app import sportiq_lounge_router as lr
from app import sportiq_pro_hub as ph

APP = Path(__file__).resolve().parent.parent / "app"


def _read(name: str) -> str:
    return (APP / name).read_text(encoding="utf-8")


class StaleHubMatchTests(unittest.TestCase):
    def test_stuck_live_match_from_days_ago_is_dropped(self):
        now = time.time()
        old_day = (datetime.fromtimestamp(now, ph.KST) - timedelta(days=3)).strftime("%Y-%m-%d")
        today = datetime.fromtimestamp(now, ph.KST).strftime("%Y-%m-%d")
        stuck = {"league": "EPL", "state": "in", "match_date": old_day, "updated_at": now - 3 * 86400}
        frozen_today = {"league": "NBA", "state": "in", "match_date": today, "updated_at": now - 8 * 3600}
        live_now = {"league": "K리그1", "state": "in", "match_date": today, "updated_at": now - 60}
        upcoming = {"league": "EPL", "state": "pre", "match_date": today, "updated_at": now - 3600}
        self.assertTrue(ph._is_stale_hub_match(stuck, now))
        self.assertTrue(ph._is_stale_hub_match(frozen_today, now))
        self.assertFalse(ph._is_stale_hub_match(live_now, now))
        self.assertFalse(ph._is_stale_hub_match(upcoming, now))
        picked = ph.select_bowling_pin_top3([stuck, frozen_today, live_now, upcoming])
        self.assertNotIn(stuck, picked)
        self.assertNotIn(frozen_today, picked)
        self.assertIn(live_now, picked)


class TeamNameSportTests(unittest.TestCase):
    def test_nba_spurs_is_not_tottenham(self):
        self.assertEqual(lr._localize_team_ko_v37("Spurs", "basketball", "NBA"), "샌안토니오 스퍼스")
        self.assertEqual(lr._repair_cross_sport_team_ko_v4668("토트넘 홋스퍼", "basketball", "NBA"), "샌안토니오 스퍼스")
        self.assertEqual(lr._repair_cross_sport_team_ko_v4668("샌안토니오 스퍼스", "soccer", "EPL"), "토트넘 홋스퍼")

    def test_espn_rankings_use_sport_aware_names(self):
        src = _read("sportiq_autonomous_sec.py")
        self.assertIn("home_name = _team_ko(home_name, sport, league)", src)


class KLeagueClubNameTests(unittest.TestCase):
    def test_seoul_e_land_in_k1_listing_is_not_fc_seoul(self):
        # Promotion play-off games are listed under K League 1.
        self.assertEqual(lr._resolve_fsm_kr_club_v4639("Seoul E-Land", "KLEAGUE"), "서울 이랜드")
        self.assertEqual(lr._resolve_fsm_kr_club_v4639("FC Seoul", "KLEAGUE"), "FC 서울")
        self.assertEqual(lr._resolve_fsm_kr_club_v4639("Gwangju FC", "KLEAGUE"), "광주 FC")
        self.assertEqual(lr._resolve_fsm_kr_club_v4639("Suwon FC", "KLEAGUE2"), "수원 FC")
        self.assertEqual(lr._resolve_fsm_kr_club_v4639("Suwon Bluewings", "KLEAGUE2"), "수원 삼성")
        self.assertEqual(lr._resolve_fsm_kr_club_v4639("Tokyo Verdy", "JLEAGUE"), "도쿄 베르디")
        self.assertEqual(lr._resolve_fsm_kr_club_v4639("FC Tokyo", "JLEAGUE"), "FC 도쿄")


class NoInventedNumbersTests(unittest.TestCase):
    def test_rankings_start_at_zero_and_old_seeds_are_reset(self):
        src = _read("sportiq_autonomous_sec.py")
        self.assertIn('"buzz_score": 0,', src)
        self.assertIn('0,  # real "관심 +1" clicks only', src)
        self.assertIn("SET votes = MAX(0, votes - 1350), buzz_score = 0", src)

    def test_posts_do_not_quote_votes_or_buzz(self):
        src = _read("sportiq_auto_analyst.py")
        self.assertNotIn("버즈 {buzz_score}점", src)
        self.assertNotIn("평균 버즈", src)

    def test_home_hides_buzz_score_and_ai_confidence(self):
        html = _read("sportiq_community.html")
        self.assertNotIn("m.buzz_score", html)
        self.assertNotIn("2026년 11월 3~4주", html)
        self.assertNotIn("커뮤니티 여론 게이지", html)
        # The made-up "신뢰도 NN%" badge is gone for every post (FeedHonestyTests).
        self.assertNotIn("text-amber-400\">신뢰도", html)
        self.assertIn("const hv = 0, dv = 0, av = 0;", html)


class DrawButtonTests(unittest.TestCase):
    def test_draw_only_for_football(self):
        html = _read("sportiq_community.html")
        self.assertIn("const hasDraw = detectMatchSport(m) === '축구';", html)
        self.assertNotIn("접전/연장 승부", html)


class AdminOnlyButtonsTests(unittest.TestCase):
    def test_delete_buttons_need_admin_view(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn("function sqAdminViewV5()", src)
        self.assertIn('!actionBar.querySelector("[data-sq-del]") && sqAdminViewV5()', src)
        self.assertIn("if (!sqAdminViewV5()) return;", src)
        self.assertIn("var canDelPostV5 = sqAdminViewV5() ||", src)

    def test_admin_triggers_hidden_and_no_internal_terms(self):
        self.assertIn('id="btnRunAutoAnalyst" onclick="runAutoAnalystNow()" style="display:none"',
                      _read("sportiq_community.html"))
        self.assertIn('sq_admin_view', _read("sportiq_datacenter_ui.js"))
        for name in ("sportiq_lounge_router.py", "sportiq_member_upgrade.py"):
            self.assertNotIn("워드프레스 통합", _read(name), name)


class WomensSoccerLabelTests(unittest.TestCase):
    def _game(self, slug, home="Barcelona", away="Espanyol"):
        return {
            "id": "401882440", "uid": "s:600~l:20956~e:401882440", "date": "2026-12-08T17:00Z",
            "season": {"year": 2026, "slug": slug},
            "competitions": [{
                "id": "401882440", "date": "2026-12-08T17:00Z",
                "status": {"type": {"state": "post", "shortDetail": "FT"}},
                "competitors": [
                    {"homeAway": "home", "score": "4", "team": {"shortDisplayName": home, "displayName": home}},
                    {"homeAway": "away", "score": "1", "team": {"shortDisplayName": away, "displayName": away}},
                ],
            }],
        }

    def test_liga_f_game_says_womens_league(self):
        from app import sportiq_lounge_router as slr
        payload = {"leagues": [{"calendar": []}], "events": [self._game("2026-27-spanish-liga-f")]}
        parsed = slr._parse_espn_scoreboard_payload_v4616(
            payload, "soccer", "해외축구", "SOCCER_ALL", "글로벌 축구", "12.09", False)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["league"], "여자축구")
        self.assertEqual(parsed[0]["league_full"], "스페인 리가 F (여자)")
        self.assertEqual(parsed[0]["league_code"], "SOCCER_ALL")

    def test_mens_and_ncaa_labels_unchanged(self):
        from app import sportiq_lounge_router as slr
        self.assertEqual(slr._womens_soccer_league_ko("2026-27-spanish-laliga", "LaLiga"), "")
        self.assertEqual(slr._womens_soccer_league_ko("2026-27-english-womens-super-league"), "잉글랜드 WSL (여자)")
        self.assertEqual(slr._womens_soccer_league_ko("", "Primera División Femenina"), "여자 축구")
        # 12-12: Women's FA Cup and Première Ligue events say only "third-round" / "regular-season".
        self.assertEqual(slr._womens_soccer_league_ko("third-round", league_id="20226"), "잉글랜드 여자 FA컵")
        self.assertEqual(slr._womens_soccer_league_ko("regular-season", league_id="20955"), "프랑스 프리미에르 리그 (여자)")
        self.assertEqual(slr._womens_soccer_league_ko("regular-season", league_id="700"), "")  # Premier League stays men's
        payload = {"events": [self._game("2026-ncaa-division-i-women", "Michigan State", "Kansas")]}
        parsed = slr._parse_espn_scoreboard_payload_v4616(
            payload, "soccer", "해외축구", "SOCCER_ALL", "글로벌 축구", "12.09", False)
        self.assertEqual(parsed[0]["league"], "NCAA 여자축구")


class MobileHeaderTests(unittest.TestCase):
    def test_phone_trim_keeps_ai_search_in_header(self):
        html = _read("sportiq_community.html")
        self.assertIn('<style id="sqMobileTrimCss">', html)
        self.assertIn("#sqDualFloatingDock { display: none !important; }", html)
        self.assertNotIn("PARTNER SPONSOR", html)
        # The floating dock is hidden on phones, so the AI 아이큐 search lives in the header there.
        self.assertIn('id="sqHeaderAiIqBtn" type="button" data-sq-ai-iq-trigger="1"', html)
        self.assertIn("#sqHeaderAiIqBtn { display: inline-flex !important; }", html)
        # The launcher script opens the AI 아이큐 window for any data-sq-ai-iq-trigger button.
        self.assertIn('btn.hasAttribute("data-sq-ai-iq-trigger")', _read("sportiq_member_upgrade.py"))


class MobileBoardTests(unittest.TestCase):
    def test_phone_first_screen_is_the_scoreboard(self):
        html = _read("sportiq_community.html")
        self.assertIn('<section id="sqMobileBoard" aria-label="오늘 경기">', html)
        self.assertLess(html.index('id="sqMobileBoard"'), html.index('id="proLiveTickerBar"'))
        self.assertIn('<section id="sqHeroBanner"', html)
        # Phones fold the long desktop panels until "전체 경기 보기" adds sq-mb-full.
        self.assertIn("body:not(.sq-mb-full) #proLiveTickerBar", html)
        self.assertIn('document.body.classList.add("sq-mb-full")', html)
        self.assertIn("/api/member/scoreboard-v30?date_offset=0", html)
        # Real games only: no sample rows and no made-up vote ratios on the board.
        board = html[html.index('<style id="sqMobileBoardCss">'):html.index('<div id="proLiveTickerBar"')]
        self.assertIn("!x.is_sample", board)
        self.assertNotIn("home_pct", board)
        self.assertNotIn("odds", board)


class TeamLogoTests(unittest.TestCase):
    def test_espn_logo_is_https_only(self):
        self.assertEqual(lr._espn_team_logo_v116({"team": {"logo": "https://a.espncdn.com/i/teamlogos/soccer/500/83.png"}}),
                         "https://a.espncdn.com/i/teamlogos/soccer/500/83.png")
        self.assertEqual(lr._espn_team_logo_v116({"team": {"logos": [{"href": "https://a.espncdn.com/x.png"}]}}), "https://a.espncdn.com/x.png")
        self.assertEqual(lr._espn_team_logo_v116({"team": {"logo": "http://insecure/x.png"}}), "")
        self.assertEqual(lr._espn_team_logo_v116({}), "")

    def test_korean_league_games_get_official_emblems(self):
        items = [
            {"sport": "soccer", "home": "서울 이랜드", "away": "광주 FC"},
            {"sport": "basketball", "home": "서울 삼성", "away": "부산 KCC"},
            {"sport": "basketball", "home": "BNK썸", "away": "하나은행"},
            {"sport": "soccer", "home": "Arsenal", "away": "Chelsea", "home_logo": "https://a.espncdn.com/ars.png"},
        ]
        lr._attach_kr_team_logos_v116(items)
        self.assertTrue(items[0]["home_logo"].endswith("emblem_K31.png"))
        self.assertTrue(items[0]["away_logo"].endswith("emblem_K22.png"))
        self.assertTrue(items[1]["home_logo"].endswith("ic-ss.svg"))
        self.assertTrue(items[1]["away_logo"].endswith("ic-kcc.svg"))
        self.assertTrue(items[2]["home_logo"].endswith("teamlogo_11.png"))
        # An ESPN logo that is already there stays, and unknown names get none.
        self.assertEqual(items[3]["home_logo"], "https://a.espncdn.com/ars.png")
        self.assertNotIn("away_logo", items[3])


class FeedHonestyTests(unittest.TestCase):
    def test_feed_has_no_made_up_posts_or_trust_scores(self):
        html = _read("sportiq_community.html")
        for fake in ("데이터헌터 PRO", "세이버매니아 PRO", "클러치랩"):
            self.assertNotIn(fake, html)
        self.assertIn("      posts: [],", html)
        # The fixed "신뢰도 NN%" badge was not measured from anything, so it is gone.
        self.assertNotIn("신뢰도 ${p.trust}%", html)
        self.assertNotIn('<option value="trust">', html)

    def test_edit_delete_only_on_posts_with_a_pin(self):
        self.assertIn(
            'if (postObj.isMemberServerPost && postObj.hasPin && !art.querySelector(".sq-edit-del-bar"))',
            _read("sportiq_member_upgrade.py"),
        )

class NoPlantedCommunityDataTests(unittest.TestCase):
    def test_issue_votes_count_only_recorded_votes(self):
        import sqlite3
        from app import sportiq_issues_ranking as ir

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE issue_vote_actions (id INTEGER PRIMARY KEY, action_group TEXT, target_id TEXT,
                actor_key TEXT, choice TEXT, created_at TEXT);
            CREATE TABLE hot_issue_votes (issue_id TEXT PRIMARY KEY, opt_a_votes INTEGER, opt_b_votes INTEGER);
            INSERT INTO hot_issue_votes VALUES ('iss-1', 142, 98);
            INSERT INTO issue_vote_actions (action_group, target_id, actor_key, choice) VALUES
                ('issue_vote', 'iss-1', 'u1', 'a'), ('issue_vote', 'iss-1', 'u2', 'b'), ('issue_vote', 'iss-1', 'u3', 'a'),
                ('shorts_vote', 'iss-1', 'u4', 'a');
            """
        )
        # The planted 142:98 baseline is ignored; only the three recorded issue votes count.
        self.assertEqual(ir._real_issue_counts(conn), {"iss-1": {"opt_a_votes": 2, "opt_b_votes": 1}})
        self.assertEqual(ir._real_issue_counts(conn, "iss-2"), {})

    def test_planted_rows_are_not_listed_or_created(self):
        ir_src = _read("sportiq_issues_ranking.py")
        self.assertNotIn("seed-member-01", ir_src)
        self.assertNotIn("seed-cheer-1", ir_src)
        self.assertNotIn("('iss-1', 142, 98)", ir_src)
        self.assertIn("WHERE actor_key NOT LIKE 'seed-%'", ir_src)
        self.assertIn("AND COALESCE(c.session_id, '') NOT LIKE 'seed-%'", ir_src)
        lr_src = _read("sportiq_lounge_router.py")
        self.assertNotIn('("seed-2", "야구덕후K"', lr_src)
        self.assertIn("FROM community_member_posts WHERE id NOT LIKE 'mp_seed_%' ORDER BY created_at DESC LIMIT 60", lr_src)
        self.assertIn("FROM community_member_posts WHERE id NOT LIKE 'mp_seed_%' ORDER BY created_at DESC LIMIT 60",
                      _read("sportiq_member_upgrade.py"))
    def test_issue_with_no_votes_reads_zero_on_both_sides(self):
        self.assertIn("const pctB = (item.aVotes || 0) + (item.bVotes || 0) ? 100 - pctA : 0;", _read("sportiq_community.html"))


class EaslGameTests(unittest.TestCase):
    def test_easl_game_in_kbl_schedule_is_labelled_and_has_no_fake_score(self):
        items = [
            {"league_code": "KBL", "league": "KBL", "league_full": "KBL 남자프로농구", "state": "in",
             "status_badge": "LIVE 경기중", "home": "고양 소노", "away": "알바크 도쿄", "home_score": 0, "away_score": 0,
             "period_scores": "공식 기록 수신 대기중"},
            {"league_code": "KBL", "league": "KBL", "state": "in", "status_badge": "LIVE 1쿼터",
             "home": "서울 삼성", "away": "부산 KCC", "home_score": 18, "away_score": 24},
        ]
        lr._relabel_international_kbl_games_v121(items)
        easl, kbl = items
        self.assertEqual((easl["league_code"], easl["league"], easl["league_full"]), ("EASL", "EASL", "EASL 동아시아 슈퍼리그"))
        self.assertIs(easl["score_available"], False)
        self.assertEqual(easl["status_badge"], "진행 중")
        self.assertIn("점수 미제공", easl["period_scores"])
        # A normal KBL game is left alone.
        self.assertEqual(kbl["league_code"], "KBL")
        self.assertNotIn("score_available", kbl)

    def test_phone_board_shows_no_digits_without_a_score(self):
        html = _read("sportiq_community.html")
        self.assertIn('st === "pre" || it.score_available === false ? ""', html)
        self.assertIn("<small>점수 미제공</small>", html)


class NoSeededMatchVotesTests(unittest.TestCase):
    def test_no_invented_starter_matches_in_rankings(self):
        src = _read("sportiq_lounge_router.py")
        self.assertNotIn("'epl-liv-mun', 'football'", src)
        self.assertNotIn("SET votes = 2980", src)
        self.assertNotIn("_seed_fan_vote_baseline_v32", src)
        self.assertNotIn('"votes_include_seed_baseline": True', src)

    def test_fan_vote_counts_come_from_real_ballots(self):
        import sqlite3
        from app import sportiq_lounge_router as lr

        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE match_fan_votes_v32 (match_key TEXT, actor_key TEXT, pick TEXT, rewarded INTEGER, updated_at REAL);
            CREATE TABLE match_fan_vote_totals_v32 (match_key TEXT PRIMARY KEY, home_votes INTEGER, draw_votes INTEGER, away_votes INTEGER, updated_at REAL);
            INSERT INTO match_fan_vote_totals_v32 VALUES ('m1', 31, 12, 19, 0);
            INSERT INTO match_fan_votes_v32 VALUES ('m1', 'a', 'H', 1, 0), ('m1', 'b', 'H', 1, 0), ('m1', 'c', 'A', 1, 0), ('m2', 'd', 'D', 1, 0);
            """
        )
        self.assertEqual(lr._real_fan_vote_counts_v122(conn, "m1"), (2, 0, 1))
        self.assertEqual(lr._real_fan_vote_counts_v122(conn, "none"), (0, 0, 0))


class RealHotIssuesTests(unittest.TestCase):
    def test_hot_issues_come_from_real_upcoming_games(self):
        html = _read("sportiq_community.html")
        self.assertIn("var ISSUE_DATA = [];", html)
        self.assertIn("ISSUE_DATA = buildIssuesFromMatches(gmData.matches);", html)
        for invented in ("포체티노", "한일전 도쿄돔 결승", "NBA 파이널 리매치", "스탠리컵 리턴", "뮌헨 글로벌 게임", "경기당 3점 시도 42회"):
            self.assertNotIn(invented, html)
        self.assertIn("${escIssue(item.title)}", html)


class HonestAutoBriefingTests(unittest.TestCase):
    def test_match_card_has_no_invented_sentiment_or_pick(self):
        from app import sportiq_auto_analyst as aa

        row = {"match_key": "k1", "sport": "soccer", "league": "EPL", "matchup": "Liverpool vs Manchester United",
               "schedule_venue": "12.13 00:00 · Anfield", "votes": 3, "buzz_score": 0}
        post = aa._build_match_analysis(row, 1, "2026-12-10")
        self.assertEqual((post["confidence_score"], post["sentiment_home_pct"], post["sentiment_away_pct"]), (0, 0, 0))
        self.assertEqual(post["recommended_pick"], "")
        self.assertIn("3번", post["content"])
        for word in ("포체티노", "여론", "우세"):
            self.assertNotIn(word, post["title"] + post["content"])

    def test_summary_with_no_matches_says_so(self):
        from app import sportiq_auto_analyst as aa

        post = aa._build_summary_post([], "2026-12-10")
        self.assertIn("아직 없어요", post["content"])
        self.assertNotIn("TOP 0", post["content"])
        self.assertEqual(post["sentiment_home_pct"], 0)

    def test_no_votes_means_kickoff_order_not_interest_ranking(self):
        # 2026-12-16: all 20 games had '관심 0' yet the post said "관심 순위 1위" (insertion order).
        import sqlite3 as _sq
        from app import sportiq_auto_analyst as aa

        conn = _sq.connect(":memory:")
        conn.row_factory = _sq.Row
        conn.execute(
            "CREATE TABLE global_match_rankings (id INTEGER PRIMARY KEY, match_key TEXT, sport TEXT, league TEXT,"
            " league_color TEXT, matchup TEXT, schedule_venue TEXT, votes INTEGER, buzz_score INTEGER, rank_change INTEGER)"
        )
        rows = [("a", "NHL", "A vs B", "12.16 13:00 · X"), ("b", "NBA", "C vs D", "12.16 09:30 · Y"), ("c", "EPL", "E vs F", "12.17 00:00 · Z")]
        for key, lg, mu, sv in rows:
            conn.execute(
                "INSERT INTO global_match_rankings (match_key, sport, league, league_color, matchup, schedule_venue, votes, buzz_score, rank_change)"
                " VALUES (?, '', ?, '', ?, ?, 0, 0, 0)",
                (key, lg, mu, sv),
            )
        top = aa._fetch_top_20_matches(conn)
        self.assertEqual([m["match_key"] for m in top], ["b", "a", "c"])
        summary = aa._build_summary_post(top, "2026-12-16")
        card = aa._build_match_analysis(top[0], 1, "2026-12-16", ranked=False)
        self.assertNotIn("관심 순위", summary["title"] + summary["content"] + summary["badge_text"])
        self.assertNotIn("1위", summary["content"])
        self.assertNotIn("관심 순위", card["title"] + card["content"] + card["badge_text"])
        self.assertEqual(summary["league"], "오늘 예정 경기")

        conn.execute("UPDATE global_match_rankings SET votes = 2 WHERE match_key = 'c'")
        top = aa._fetch_top_20_matches(conn)
        self.assertEqual(top[0]["match_key"], "c")
        self.assertIn("관심 순위", aa._build_summary_post(top, "2026-12-16")["title"])

    def test_feed_does_not_default_to_made_up_ratios(self):
        html = _read("sportiq_community.html")
        self.assertNotIn("item.sentiment_home_pct || 55", html)
        self.assertNotIn("item.confidence_score || 85", html)


class RealHashtagTests(unittest.TestCase):
    def test_no_starter_tags_or_fixed_minimum_scores(self):
        src = _read("sportiq_lounge_router.py")
        self.assertNotIn('("#UCL결승", 142)', src)
        self.assertNotIn("baseline_in_season", src)
        self.assertNotIn("cnt not in (128, 96, 84, 63)", src)
        self.assertIn("cnt -= _OLD_HASHTAG_SEED_COUNTS_V125.get(tg, 0)", src)

    def test_hashtag_chips_do_not_show_a_score(self):
        html = _read("sportiq_community.html")
        self.assertNotIn('${h.tag} <span class="text-slate-500 ml-1">${h.count}</span>', html)


class NoFakeAnalystsTests(unittest.TestCase):
    def test_hall_of_fame_has_no_invented_analysts(self):
        src = _read("sportiq_datacenter.py")
        for name in ("잠실불펜연구소", "코트비전NBA", "라리가마에스트로", "옥타곤전략가", "설원퍽마스터"):
            self.assertNotIn(name, src)
        self.assertNotIn("accuracy_pct = 75.0", src)
        self.assertIn("seeds: List[Dict[str, Any]] = []", src)

    def test_votes_have_no_padding(self):
        src = _read("sportiq_datacenter.py")
        self.assertNotIn("base_agree = round(10 * ", src)
        self.assertIn("def _real_vote_split_v126", src)
        self.assertIn("WHERE user_key NOT LIKE 'sample%'", src)

    def test_sample_briefings_are_not_created(self):
        src = _read("sportiq_datacenter.py")
        start = src.index("def _ensure_sample_briefings_for_best() -> None:")
        body = src[start:start + 300]
        self.assertIn("return None", body)

    def test_shared_briefing_has_no_default_confidence(self):
        src = _read("sportiq_datacenter.py")
        self.assertNotIn('card.get("confidence") or 72', src)
        self.assertNotIn('card.get("my_win_pct") or 55', src)

    def test_vote_split_counts_only_real_votes(self):
        import importlib
        try:
            dc = importlib.import_module("app.sportiq_datacenter")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"datacenter import failed: {exc}")
        self.assertEqual(dc._real_vote_split_v126(0, 0), (0, 0, 0, 0, 0))
        self.assertEqual(dc._real_vote_split_v126(3, 1), (3, 1, 4, 75, 25))
        self.assertTrue(dc._is_sample_briefing_key_v126("best-sample-liverpool-southampton"))
        self.assertFalse(dc._is_sample_briefing_key_v126("briefing_토트넘_첼시"))


class HonestWeeklyBriefingTests(unittest.TestCase):
    def test_no_invented_fixtures_or_rank_labels(self):
        src = _read("sportiq_datacenter.py")
        self.assertNotIn("_WEEKLY_FIXTURE_SEED = {", src)
        self.assertNotIn("입스위치 타운", src)
        self.assertNotIn("상위권 전력 · 최근 호조", src)
        self.assertNotIn('or "WWDWL"', src)
        self.assertIn("teams_without_fixture.append(team_name)", src)

    def test_no_invented_pick_confidence_or_odds(self):
        src = _read("sportiq_datacenter.py")
        self.assertNotIn("핸디캡 승 추천", src)
        self.assertNotIn("급락 스팀 포착", src)
        self.assertNotIn("confidence = max(62, min(88", src)

    def test_ui_hides_pick_when_there_is_none(self):
        ui = _read("sportiq_datacenter_ui.js")
        self.assertIn("승부 예측은 하지 않아요", ui)
        self.assertNotIn("정배 우세가 유력", ui)
        self.assertNotIn("주간 최고 신뢰도 추천 픽", ui)


class WeeklyBriefingFindsRealFixturesTests(unittest.TestCase):
    def test_live_score_home_away_fields_are_matched(self):
        import importlib
        from unittest import mock
        try:
            dc = importlib.import_module("app.sportiq_datacenter")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"datacenter import failed: {exc}")
        fake_day = {"matches": [{
            "state": "pre", "league": "EPL", "home": "토트넘 홋스퍼", "away": "리버풀",
            "match_dt_kst": "12.13 (일) 00:00", "venue": "토트넘 홋스퍼 스타디움", "is_sample": False,
        }]}
        with mock.patch.object(dc, "get_live_scores", return_value=fake_day),              mock.patch.object(dc, "get_standings", return_value={}),              mock.patch.object(dc, "get_injuries", return_value={}):
            res = dc.get_my_weekly_briefing(teams="토트넘", user_key="guest")
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["cards"]), 1)
        card = res["cards"][0]
        self.assertEqual(card["opponent"], "리버풀")
        self.assertEqual(card["home_away"], "홈")
        self.assertEqual(card["match_dt_kst"], "12.13 (일) 00:00")
        self.assertEqual(card["confidence"], 0)
        self.assertEqual(res["summary"]["teams_without_fixture"], [])


class WeeklyBriefingMatchQualityTests(unittest.TestCase):
    def _dc(self):
        import importlib
        try:
            return importlib.import_module("app.sportiq_datacenter")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"datacenter import failed: {exc}")

    def test_mens_fixture_is_preferred(self):
        dc = self._dc()
        women = {"league": "여자축구", "home": "토트넘", "away": "찰턴"}
        men = {"league": "EPL", "home": "토트넘 홋스퍼", "away": "첼시"}
        self.assertIs(dc._pick_weekly_fixture_v129("토트넘", [women, men]), men)
        self.assertIs(dc._pick_weekly_fixture_v129("토트넘 여자", [women, men]), women)
        self.assertIs(dc._pick_weekly_fixture_v129("토트넘", [women]), women)
        self.assertIsNone(dc._pick_weekly_fixture_v129("토트넘", []))

    def test_english_standings_names_match_korean_teams_and_show_draws(self):
        from unittest import mock
        dc = self._dc()
        rows = [
            {"rank": 5, "team": "Leeds", "team_full": "Leeds United", "w": 7, "d": 3, "l": 4, "_pts": 24, "form": []},
            {"rank": 2, "team": "Bayern", "team_full": "Bayern Munich", "w": 7, "d": 5, "l": 0, "_pts": 26, "form": []},
        ]
        ko = {"leeds": "리즈 유나이티드", "leeds united": "리즈 유나이티드", "bayern munich": "바이에른 뮌헨", "bayern": "바이에른 뮌헨"}
        with mock.patch.object(dc, "_ko_team_map_v129", return_value=ko):
            self.assertEqual(dc._extract_rank_info(rows, "리즈 유나이티드", "EPL", ""), (5, "EPL 5위 (24점 · 7승 3무 4패)"))
            self.assertEqual(dc._extract_rank_info(rows, "바이에른", "분데스리가", ""), (2, "분데스리가 2위 (26점 · 7승 5무 0패)"))
            self.assertEqual(dc._extract_rank_info(rows, "호펜하임", "분데스리가", ""), (0, "순위 정보 없음"))


class WeeklyBriefingLeagueCodeTests(unittest.TestCase):
    def test_standings_are_looked_up_by_league_code(self):
        import importlib
        from unittest import mock
        try:
            dc = importlib.import_module("app.sportiq_datacenter")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"datacenter import failed: {exc}")
        fake_day = {"matches": [{
            "state": "pre", "league": "분데스리가", "league_code": "BUNDESLIGA",
            "home": "호펜하임", "away": "바이에른 뮌헨", "match_dt_kst": "12.14 (월) 01:30", "is_sample": False,
        }]}
        table = {"standings": [{"rank": 2, "team": "Bayern", "team_full": "Bayern Munich", "w": 7, "d": 5, "l": 0, "_pts": 26}]}
        calls = []

        def fake_standings(lg):
            calls.append(lg)
            return table if lg == "BUNDESLIGA" else {}

        with mock.patch.object(dc, "get_live_scores", return_value=fake_day), \
             mock.patch.object(dc, "get_standings", side_effect=fake_standings), \
             mock.patch.object(dc, "get_injuries", return_value={}), \
             mock.patch.object(dc, "_ko_team_map_v129", return_value={"bayern munich": "바이에른 뮌헨"}):
            res = dc.get_my_weekly_briefing(teams="바이에른", user_key="guest")
        self.assertIn("BUNDESLIGA", calls)
        self.assertEqual(res["cards"][0]["my_rank_summary"], "분데스리가 2위 (26점 · 7승 5무 0패)")
        self.assertEqual(res["cards"][0]["home_away"], "원정")


class HonestScorecardTests(unittest.TestCase):
    def test_scorecard_has_no_invented_models_or_members(self):
        src = _read("sportiq_datacenter.py")
        for fake in ("SportiQ Ensemble v4", "Form-Momentum NN", "데이터장인", "K리그분석가", "\"high_conf_acc\": 76.8"):
            self.assertNotIn(fake, src)
        self.assertIn("\"has_records\": False", src)

    def test_daily_datacenter_post_has_no_fake_confidence(self):
        src = _read("sportiq_datacenter.py")
        self.assertNotIn("데이터 정배 우세", src)
        self.assertNotIn("실시간 브리핑\", 89, 64, 36", src)

    def test_scorecard_endpoint_returns_honest_empty_result(self):
        import importlib
        try:
            dc = importlib.import_module("app.sportiq_datacenter")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"datacenter import failed: {exc}")
        res = dc.get_scorecard()
        self.assertTrue(res["ok"])
        self.assertFalse(res["has_records"])
        self.assertEqual(res["models"], [])
        self.assertEqual(res["member_leaderboard"], [])


class HideSampleDatacenterRowsTests(unittest.TestCase):
    def test_ui_drops_sample_standings_market_values_and_injuries(self):
        src = _read("sportiq_datacenter_ui.js")
        self.assertIn("var rows=d.is_sample?[]:(d.standings||[]);", src)
        self.assertIn("var leaders=d.leaders_is_sample?{}:(d.leaders||{});", src)
        self.assertIn("var mv=d.market_values_is_sample?[]:(d.market_values||[]);", src)
        self.assertIn("var hl=d.highlights_is_sample?{}:(d.highlights||{});", src)
        self.assertIn("var items=d.is_sample?[]:(d.items||[]);", src)
        self.assertNotIn("예시 데이터를 표시 중입니다", src)

    def test_lounge_match_card_ignores_sample_standings(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn("stData.standings.length && !stData.is_sample)", src)


class HonestTransferFeedTests(unittest.TestCase):
    def test_transfer_items_are_not_labelled_ai_summary(self):
        src = _read("sportiq_datacenter.py")
        self.assertNotIn("AI 요약: [{cat}]", src)
        self.assertNotIn("🤖 AI 이적 브리핑", _read("sportiq_datacenter_ui.js"))

    def test_daily_post_does_not_claim_live_injury_tracking(self):
        src = _read("sportiq_datacenter.py")
        self.assertNotIn("실시간 추적 중", src)
        self.assertNotIn("유럽 5대 리그 루머·오피셜 30분 주기 동기화", src)
        self.assertIn("if inj_live:", src)
class HomeV2LayoutTests(unittest.TestCase):
    def test_home_route_injects_v2_block(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn("_home_v2.inject_home_v2(rendered)", src)

    def test_v2_block_uses_real_data_only(self):
        src = _read("sportiq_home_v2.py")
        for sid in ("sqHomeV2Results", "sqHomeV2News", "sqHomeV2Shorts", "sqHomeV2Sim"):
            self.assertIn(sid, src)
        self.assertIn("m.is_sample", src)
        self.assertIn("youtube_rss", src)
        for banned in ("배당", "적중", "픽", "AI 예측", "승률"):
            self.assertNotIn(banned, src)

    def test_v2_keeps_existing_sections(self):
        src = _read("sportiq_home_v2.py")
        # 기존 칸은 지우지 않고 순서만 바꾼다.
        self.assertNotIn(".remove()", src)
        self.assertIn("proLiveTickerBar", src)
        self.assertIn("dcMainHubSection", src)
        self.assertIn("sqHeroBanner", src)

    def test_inject_is_idempotent(self):
        import importlib
        try:
            hv = importlib.import_module("app.sportiq_home_v2")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"import failed: {exc}")
        once = hv.inject_home_v2("<html><body><p>x</p></body></html>")
        twice = hv.inject_home_v2(once)
        self.assertEqual(once, twice)
        self.assertEqual(once.count('id="sqHomeV2"'), 1)


class HomePredictionLeftoverTests(unittest.TestCase):
    def test_no_certified_first_place_from_tiny_sample(self):
        src = _read("sportiq_pro_hub.py")
        self.assertNotIn("공인 1위", src)
        self.assertIn("Number(bp.top_predictor.settled_total || 0) >= 10", src)

    def test_datacenter_tabs_have_no_ai_prediction_names(self):
        src = _read("sportiq_datacenter_ui.js")
        self.assertNotIn("AI 시즌 예측", src)
        self.assertNotIn("{id:'scorecard',t:", src)
        self.assertNotIn("AI 브리핑·유럽/코리안 몸값", src)

    def test_empty_battle_column_is_hidden(self):
        src = _read("sportiq_community.html")
        self.assertIn("bCard.style.display = 'none'", src)


class HomeV2MobileNoDuplicateTests(unittest.TestCase):
    def test_results_box_hidden_where_mobile_board_shows(self):
        board = _read("sportiq_community.html")
        self.assertIn("@media (max-width: 640px)", board)
        src = _read("sportiq_home_v2.py")
        self.assertIn("@media (max-width:640px){#sqHomeV2 #sqHomeV2Results{display:none}}", src)


class HomeTabsTidyTests(unittest.TestCase):
    def test_battle_widget_hidden_on_home(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("#shortsHighlightsWidget{display:none!important}", src)
        self.assertNotIn(".remove()", src)

    def test_duplicate_tabs_hidden_and_row_aligned(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("tidyTabs();", src)
        self.assertIn("sqTopTacticalShortsBtn", src)
        self.assertIn("/데이터센터/.test", src)
        self.assertIn("calc((100% - 80rem) / 2)", src)
        self.assertIn("data-sq-home-hidden", src)
        router = _read("sportiq_lounge_router.py")
        self.assertIn('if (ch.getAttribute("data-sq-home-hidden") === "1") return;', router)


class PcScoreboardCardsTests(unittest.TestCase):
    def test_live_score_code_hands_filtered_items_to_home(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn("window.__sqScoreCardsV2 = {", src)
        self.assertIn("filterScoreItemsV30(items || [])", src)
        self.assertIn("window.__sqOpenMatchV2 = function (it) { openMatchInsightModalByItemV30(it); };", src)
        self.assertIn("home_logo: String(raw.home_logo || \"\").trim(),", src)

    def test_home_draws_scoreboard_cards_without_removing_old_track(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("window.__sqRenderScoreCardsV2 = renderScoreCards;", src)
        self.assertIn('#dcLiveTickerTrack[data-sq-sb="1"]{display:none!important}', src)
        self.assertIn("track.insertAdjacentElement('afterend', box)", src)
        self.assertIn("!e.it.is_sample", src)
        self.assertNotIn(".remove()", src)
        # 승률·배당은 카드에 넣지 않는다.
        self.assertNotIn("home_pct", src)
        self.assertNotIn(".odds", src)


class NoFakeMatchInsightsTests(unittest.TestCase):
    def test_model_has_no_made_up_notes(self):
        src = _read("sportiq_pro_lab.py")
        for phrase in ("경미한 피로 누적", "출전 의심(GTD)", "후반 교체 카드 투입", "W-W-D-W-W", "AI 밸류 포착", "최근 5전"):
            self.assertNotIn(phrase, src)

    def test_model_output_is_empty_and_flagged(self):
        import importlib
        try:
            lab = importlib.import_module("app.sportiq_pro_lab")
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"import failed: {exc}")
        out = lab._build_match_model("k1", "축구", "EPL", "아스널", "첼시")
        self.assertEqual(out["injury_note"], "")
        self.assertEqual(out["risk_note"], "")
        self.assertEqual(out["value_badge"], "")
        self.assertEqual(set(out["quick_stats"].values()), {""})
        self.assertTrue(out["is_sample"])

    def test_ui_skips_sample_insights(self):
        src = _read("sportiq_community.html")
        self.assertIn(".filter(it => it && !it.is_sample)", src)
        self.assertIn("if (ins && !ins.is_sample && !card.querySelector(", src)
        self.assertIn("부상·결장 정보는 아직 공식 출처와 연결하지 않았어요.", src)


class HomeMainWidthTests(unittest.TestCase):
    def test_main_area_matches_top_column(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("html body > main.grid{max-width:80rem!important", src)
        self.assertIn("#autonomousStatusBadge{display:none!important}", src)

    def test_no_fake_live_badges(self):
        html = _read("sportiq_community.html")
        self.assertNotIn("실시간 빅매치 TOP 5", html)
        self.assertNotIn("border-emerald-500/30\">LIVE</span><span id=\"autonomousStatusBadge\"", html)
        hub = _read("sportiq_pro_hub.py")
        self.assertNotIn("9:16 3D 전술숏츠 <span", hub)


class FeedFoldAutoPostsTests(unittest.TestCase):
    def test_empty_summary_hidden_and_auto_posts_grouped(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("/경기 0개/.test(title)", src)
        self.assertIn("/징크 기록봇/.test(head)", src)
        self.assertIn('#feedList>[data-sq-fold-hidden="1"],#feedList>[data-sq-empty-auto="1"]{display:none!important}', src)
        self.assertIn("개 보기 ▾", src)
        self.assertIn("observe(fl, {childList: true})", src)
        self.assertNotIn(".remove()", src)

    def test_interest_cards_without_votes_show_no_empty_bar(self):
        html = _read("sportiq_community.html")
        self.assertIn("아직 관심 표시 없음", html)
        self.assertIn("(hasVotes ? '<div class=\"text-[10px] text-slate-400\">' + '관심 '", html)

    def test_overseas_today_post_folds_with_daily_records(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("if (tag === '오늘 경기') tag = '출전 기록';", src)


class ScoreTableNoFakeOddsTests(unittest.TestCase):
    def test_table_has_no_ai_or_odds_columns(self):
        src = _read("sportiq_lounge_router.py")
        self.assertNotIn("<th>AI 승률 예측 · 적중</th>", src)
        self.assertNotIn("<th>기준 배당</th>", src)
        self.assertNotIn("var barHtml = (", src)
        self.assertNotIn("var oddsHtml = (", src)
        self.assertNotIn("<td colspan='7'>", src)
        self.assertNotIn("예상 주도권", src)

    def test_hover_edge_only_with_real_odds(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn("(ai.is_sample !== false ? \"\" : \"  <div style='margin-top:2px;'>💎 <strong>AI·시장 격차:</strong>", src)


class HomeShortsCarouselTests(unittest.TestCase):
    def test_shorts_rotate_and_refresh(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("x.source_type === 'youtube_rss' && x.video_id; }).slice(0, 12);", src)
        self.assertIn("scroll-snap-type:x mandatory", src)
        self.assertIn('aria-label="다음 영상"', src)
        self.assertIn("setInterval(loadShorts, 30 * 60 * 1000)", src)
        self.assertIn("prefers-reduced-motion: reduce", src)
        self.assertIn("if (!shortsHold && !document.hidden) shortsStep(1)", src)


class NoFakeShortsCountsTests(unittest.TestCase):
    def test_shorts_counts_are_real_only(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn('"likes": max(0, lk_delta),', src)
        self.assertIn('"votes_a": max(0, va_delta),', src)
        self.assertIn('"comments": user_cmts[:12],', src)
        self.assertIn("tot_lk = max(0, lk_d)", src)
        self.assertNotIn('int(it.get("base_likes") or 50)', src)
        self.assertNotIn("fire: 38, bolt: 29", src)
        self.assertNotIn("Number(clip.votes_a || 58)", src)

    def test_top3_box_has_no_3d_shorts_links(self):
        hub = _read("sportiq_pro_hub.py")
        self.assertNotIn("sq-card-shorts-btn", hub)
        self.assertNotIn("실측 매치 투표", hub)
        self.assertIn("승부 투표하러 가기 →", hub)


class Top20ZeroInterestTests(unittest.TestCase):
    def test_no_medals_for_zero_interest(self):
        html = _read("sportiq_community.html")
        self.assertEqual(html.count("const hasVotes = Number(m.votes || 0) > 0;"), 2)
        self.assertEqual(html.count("(hasVotes ? formatRankBadge(m.rank) : '')"), 2)
        self.assertNotIn("'\" class=\"sq-card-shorts-btn", html)

    def test_no_3d_tactics_links_left(self):
        for name in ("sportiq_community.html", "sportiq_pro_hub.py"):
            self.assertNotIn("3D 전술 반박", _read(name), name)


class NoFakeShortsQuizTests(unittest.TestCase):
    """/shorts must not invent scenes, quizzes, tactical analysis or a stove-league clip."""

    def setUp(self):
        self.src = _read("sportiq_lounge_router.py")

    def test_no_invented_quiz_scenes(self):
        for phrase in ("00:14 하프스페이스", "00:14 클러치", "00:14 블루라인", "00:14 볼카운트", "🎯 +15P 예측 퀴즈", "미니 예측 퀴즈 (+15P"):
            self.assertNotIn(phrase, self.src)

    def test_quiz_action_gives_no_points(self):
        self.assertIn("이 영상에는 퀴즈가 없어요.", self.src)

    def test_no_fake_tactical_text(self):
        for phrase in ("측면 하프스페이스 침투 및 페널티박스 컷백 패턴", "9:16 AI 전술 시뮬레이션", "득점 구간 포메이션 움직임 집중 분석",
                       "9:16 전술보드 & 실영상 연동", "PITCH TUNNEL", "세이버메트릭스 브리핑", "전술스카우터"):
            self.assertNotIn(phrase, self.src)

    def test_honest_fan_vote(self):
        self.assertIn("이 경기, 어느 팀을 응원하나요?", self.src)
        self.assertIn("⚖️ 팬 투표", self.src)
        self.assertNotIn("VAR 밸런스 투표</button>", self.src)


class ShortsBadgeAndBoardTests(unittest.TestCase):
    """Unknown-sport videos must not be labelled soccer; the board draws no invented plays."""

    def setUp(self):
        self.src = _read("sportiq_lounge_router.py")

    def test_unknown_sport_not_soccer(self):
        self.assertIn('return ("other", "📺 스포츠")', self.src)
        self.assertNotIn('"⚽ 축구 TACTICAL"', self.src)
        self.assertNotIn('"🏀 농구 NBA"', self.src)

    def test_board_has_no_invented_play_labels(self):
        start = self.src.index("function buildTacticalSvgBoardV4655")
        board = self.src[start:self.src.index("function awardShortsPointsUiV4655", start)]
        for label in ("하프스페이스", "컷백 슈팅", "코너 3점", "원타이머", "스플리터", "PG 볼핸들러"):
            self.assertNotIn(label, board)
        self.assertNotIn("sq-v55-tac-line' d=", board)


class DemoPostsHiddenTests(unittest.TestCase):
    """Old demo posts (mp_seed_*) stay in the DB but are never planted or served."""

    def setUp(self):
        self.src = _read("sportiq_lounge_router.py")

    def test_no_seed_bodies_left(self):
        for phrase in ("mp_seed_epl_nwd", "mp_seed_nba_bos_dal", "mp_seed_kbo_kia", "def _seed_op"):
            self.assertNotIn(phrase, self.src)

    def test_detail_and_og_block_demo_ids(self):
        d = self.src.index("def get_single_post_detail_v4637")
        self.assertIn('pid.startswith("mp_seed_")', self.src[d:d + 600])
        o = self.src.index("def resolve_post_og_meta_v29")
        self.assertIn('pid.startswith("mp_seed_")', self.src[o:o + 300])

    def test_hashtags_skip_demo_posts(self):
        self.assertIn("FROM community_member_posts WHERE id NOT LIKE 'mp_seed_%' LIMIT 60", self.src)


class Top20KoreanNamesTests(unittest.TestCase):
    """TOP 20 / TOP 5 show Korean team names even when the row was stored in English."""

    def setUp(self):
        self.src = _read("sportiq_lounge_router.py")

    def test_helper_localizes_both_sides(self):
        start = self.src.index("def _gm_matchup_ko")
        body = self.src[start:start + 900]
        self.assertIn("_localize_team_ko_v37(parts[0].strip()", body)
        self.assertIn("_localize_team_ko_v37(parts[1].strip()", body)
        self.assertIn("_HANGUL_RE_V4653.search(mu)", body)

    def test_list_and_vote_responses_use_helper(self):
        self.assertEqual(self.src.count('"matchup": _gm_matchup_ko(r["matchup"], r["sport"], r["league"])'), 2)

    def test_names_in_tables(self):
        for key in ('"fulham"', '"man city"', '"patriots"', '"ipswich"'):
            self.assertIn(key, self.src)


class HomeKoreanNewsTests(unittest.TestCase):
    """Home news box prefers Korean headlines and falls back to BBC/ESPN originals."""

    def test_endpoint_and_queries(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn('@router.get("/api/lounge/ko-news")', src)
        self.assertIn('("야구", "프로야구 KBO")', src)
        self.assertIn('pool.submit(_fetch_gnews_rss, q, "ko", 8)', src)

    def test_home_uses_ko_news_with_fallback(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("getJson('/api/lounge/ko-news')", src)
        self.assertIn("if (!items.length) return loadOverseasNews();", src)
        self.assertIn("setNewsSrc('BBC·ESPN 원문');", src)
        self.assertIn('id="sqHomeV2NewsSrc">국내 언론<', src)

    def test_fetch_ko_news_parses_and_dedupes(self):
        try:
            from app import sportiq_lounge_router as slr
        except Exception as exc:  # pragma: no cover - import guard for slim envs
            self.skipTest(f"router import failed: {exc}")
        from unittest.mock import patch
        rows = [
            {"title": "LG 트윈스 FA 계약", "url": "https://example.com/a", "source": "연합뉴스", "published_kst": "12.10 10:00 KST", "published_ts": 2.0},
            {"title": "LG 트윈스 FA 계약", "url": "https://example.com/b", "source": "스포츠조선", "published_kst": "12.10 09:00 KST", "published_ts": 1.0},
        ]
        with patch.object(slr, "_fetch_gnews_rss", return_value=rows):
            items = slr.collect_korean_sports_news(force=True)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source"], "연합뉴스")
        self.assertIn(items[0]["sport_badge"], ("야구", "축구", "농구", "배구"))


class SeasonSimNoSampleTests(unittest.TestCase):
    """Season simulation never runs on hard-coded sample tables; no invented FIFA/club tables."""

    def test_sample_standings_give_empty_sim(self):
        try:
            from app import sportiq_datacenter as dc
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"datacenter import failed: {exc}")
        from unittest.mock import patch
        sample = {"ok": True, "league": "KBO", "league_name": "KBO 리그", "sport": "baseball", "is_sample": True,
                  "standings": [{"rank": 1, "team": "KIA 타이거즈", "gp": 144, "w": 87, "d": 2, "l": 55, "gf": 858, "ga": 695, "gd": 163, "_pts": 87}]}
        with patch.object(dc, "get_standings", return_value=sample):
            sim = dc.get_season_sim("KBO")
        self.assertEqual(sim["table"], [])
        self.assertTrue(sim["unavailable"])
        self.assertEqual(sim["fifa_ranking"], [])
        self.assertEqual(sim["club_ranking"], [])

    def test_no_hardcoded_rank_tables(self):
        dc_src = _read("sportiq_datacenter.py")
        self.assertNotIn('"country": "아르헨티나"', dc_src)
        self.assertNotIn('"club": "리버풀", "league": "EPL", "elo": 2034', dc_src)
        lr = _read("sportiq_lounge_router.py")
        self.assertIn('rows = [] if st.get("is_sample") else st["standings"]', lr)
        self.assertNotIn("fifa_rk = [dict(x) for x in _DOM_FIFA_RK_V4633]", lr)

    def test_ui_shows_notice_instead_of_sim(self):
        ui = _read("sportiq_datacenter_ui.js")
        self.assertIn("실시간 순위를 지금 불러오지 못해 시즌 예측을 계산하지 않았어요.", ui)
        self.assertNotIn("Elo·5,000회 시뮬·FIFA/클럽", ui)


class CheersAndRankingCleanupTests(unittest.TestCase):
    """Seed cheers stay out of /api/cheers; default nicknames don't fill the ranking; names are escaped."""

    def test_cheers_list_skips_seed_sessions(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn("WHERE COALESCE(session_id, '') NOT LIKE 'seed-%' ORDER BY id DESC LIMIT 50", src)

    def test_leaderboard_skips_default_nicknames(self):
        import sqlite3
        try:
            from app import sportiq_issues_ranking as ir
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"issues_ranking import failed: {exc}")
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE member_leaderboard (actor_key TEXT PRIMARY KEY, nickname TEXT, role_badge TEXT, points INTEGER, predictions_count INTEGER, updated_at TEXT)")
        rows = [("a1", "스포츠팬", "M", 900, 0, "2026-12-01"), ("a2", "칸지", "M", 141, 0, "2026-12-02"),
                ("a3", "", "M", 500, 0, "2026-12-03"), ("seed-1", "데모", "M", 999, 0, "2026-12-01")]
        conn.executemany("INSERT INTO member_leaderboard VALUES (?, ?, ?, ?, ?, ?)", rows)
        res = ir._fetch_leaderboard_payload(conn, actor_key="a2")
        self.assertEqual([m["nickname"] for m in res["members"]], ["칸지"])
        self.assertEqual(res.get("my_rank"), 1)

    def test_ui_escapes_names_and_has_empty_state(self):
        html = _read("sportiq_community.html")
        self.assertIn("${escHtml(m.nickname || '회원')}", html)
        self.assertIn("닉네임을 정하면 랭킹에 올라가요.", html)


class EscapeUserContentTests(unittest.TestCase):
    """Posts, comments, cheers and hashtags are shown as text, and HTML is refused when saved."""

    def test_ui_escapes_user_fields(self):
        html = _read("sportiq_community.html")
        for needle in ("${escHtml(p.author)}", "${escHtml(p.title)}", ">${escHtml(p.body)}</p>",
                       "${escHtml(c.user)}", "${escHtml(c.text)}", "${escHtml(h.tag)}",
                       "${escHtml(c.author)}", "${escHtml(c.message)}", "${escHtml(c.comment)}"):
            self.assertIn(needle, html)
        self.assertNotIn("filterByTag('${h.tag}')", html)
        self.assertNotIn("<strong class=\"ml-1.5 text-white\">${c.author}</strong>", html)
        # escHtml is available before any render runs
        self.assertLess(html.index("window.escHtml=window.escHtml||"), html.index("function renderFeed"))

    def test_server_refuses_angle_brackets(self):
        try:
            from app import sportiq_lounge_router as lr
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"router import failed: {exc}")
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as ctx:
            lr._validate_clean_content_v4613(["<img src=x onerror=alert(1)>"], kind_label="테스트", actor="t", check_flood=False)
        self.assertEqual(ctx.exception.status_code, 400)
        lr._validate_clean_content_v4613(["손흥민 골 3:1 승리!"], kind_label="테스트", actor="t2", check_flood=False)

    def test_unofficial_stream_links_and_keyboard_mash_kept_out(self):
        # 2026-12-16: the home feed showed a guest post linking "짱돌TV 중계 목록" and a post "432432 / 23423432".
        try:
            from app import sportiq_lounge_router as lr
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"router import failed: {exc}")
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            lr._validate_clean_content_v4613(
                ["경기 흐름은 [짱돌TV 중계 목록](https://jjangdoltv.com/sports)에서"], kind_label="테스트", actor="t3", check_flood=False
            )
        self.assertTrue(lr._post_hidden_from_feed_v4613("울산 vs 전북", "https://jjangdoltv.com/sports?utm_source=billnojay.com"))
        self.assertTrue(lr._post_hidden_from_feed_v4613("432432", "23423432"))
        self.assertFalse(lr._post_hidden_from_feed_v4613("울산 HD vs 전북 현대", "3-1 승리 예상"))
        self.assertFalse(lr._post_hidden_from_feed_v4613("EPL 2-1", "1-0"))

    def test_hashtag_charset(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn('re.fullmatch(r"#[0-9A-Za-z_가-힣]{1,31}", tag)', src)
class DockAboveBottomNavTests(unittest.TestCase):
    """The AI 아이큐 dock sits above any bottom-fixed tab bar instead of covering its last tab."""

    def test_dock_counts_any_bottom_fixed_nav(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn('document.querySelectorAll("nav").forEach(function (nv) {', src)
        self.assertIn("if (nr.bottom < window.innerHeight - 4 || nr.width < window.innerWidth * 0.6) return;", src)

    def test_wide_layout_also_clears_nav(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn('dockWrapper.style.setProperty("bottom", (14 + mobNavH) + "px", "important");', src)
        self.assertNotIn('dockWrapper.style.setProperty("bottom", "14px", "important");', src)


class AnalysisShortsLabelTests(unittest.TestCase):
    def test_top_button_reads_analysis_shorts_live(self):
        html = _read("sportiq_community.html")
        self.assertIn('⚡ 분석숏츠 <span class="rounded-full bg-rose-500 px-1.5 py-0.5 text-[10px] font-black text-white">LIVE</span>', html)
        self.assertNotIn("9:16 3D 전술숏츠", html)
        # The button opens the home shorts tab (real clips) instead of the near-empty /shorts page.
        self.assertIn("switchTab('shorts');document.getElementById('tab-shorts').scrollIntoView", html)
class YoutubeAnalysisShortsTests(unittest.TestCase):
    """/shorts lists shorts from the Korean leagues' official channels; the old 짱돌TV channel is gone."""

    FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
 <entry><yt:videoId>shortAAA111</yt:videoId><title>그림 같은 원더골 #Shorts</title>
  <link rel="alternate" href="https://www.youtube.com/shorts/shortAAA111"/><published>2026-12-10T07:21:00+00:00</published></entry>
 <entry><yt:videoId>longVideo12</yt:videoId><title>[KBL D리그] LG vs KT 풀영상</title>
  <link rel="alternate" href="https://www.youtube.com/watch?v=longVideo12"/><published>2026-12-10T08:00:00+00:00</published></entry>
</feed>"""

    def _mod(self):
        try:
            from routers import shorts_router as sr
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"shorts_router import failed: {exc}")
        return sr

    def test_no_jjangdol_channel(self):
        src = (Path(__file__).resolve().parents[1] / "routers" / "shorts_router.py").read_text(encoding="utf-8")
        self.assertNotIn("UC4L8SD33F45rxyfqNH88Tvg", src)
        self.assertNotIn("짱돌", src)

    def test_feed_keeps_only_shorts(self):
        sr = self._mod()
        items = sr._yt_parse_feed(self.FEED, "K리그 공식")
        self.assertEqual([i["video_id"] for i in items], ["shortAAA111"])
        self.assertEqual(items[0]["title"], "그림 같은 원더골")
        self.assertEqual(items[0]["channel"], "K리그 공식")

    def test_merges_official_channels(self):
        sr = self._mod()
        from unittest import mock
        sr._yt_cache.update({"feed_at": 0.0, "feed": []})
        with mock.patch.object(sr, "_yt_http_get", return_value=self.FEED):
            res = sr.get_youtube_analysis_shorts(now=1_000_000.0)
        self.assertTrue(res["enabled"])
        self.assertEqual({i["channel"] for i in res["items"]}, {c[0] for c in sr._YT_OFFICIAL_SHORTS_CHANNELS})

    def test_page_section_uses_nocookie_embed(self):
        tpl = (Path(__file__).resolve().parents[1] / "templates" / "shorts.html").read_text(encoding="utf-8")
        self.assertIn('id="sqYtShorts" hidden', tpl)
        self.assertIn("https://www.youtube-nocookie.com/embed/", tpl)
        self.assertIn('fetch("/api/shorts/youtube")', tpl)


class HomeOfficialShortsRowTests(unittest.TestCase):
    """The home shorts tab opens with the Korean leagues' official shorts row."""

    def test_row_added_and_kept_visible(self):
        src = _read("sportiq_lounge_router.py")
        self.assertIn("function ensureHomeOfficialShortsRowV4671(shortsSec) {", src)
        self.assertIn('ch.id !== "sqAutoShortsStudioV4655" && ch.id !== "sqHomeOfficialShorts"', src)
        self.assertIn("    ensureHomeOfficialShortsRowV4671(shortsSec);", src)
        self.assertIn("shortsSec.insertBefore(sec, shortsSec.firstChild);", src)

    def test_row_uses_official_endpoint_and_escapes(self):
        src = _read("sportiq_lounge_router.py")
        start = src.index("function ensureHomeOfficialShortsRowV4671")
        body = src[start:start + 5000]
        self.assertIn('fetch("/api/shorts/youtube")', body)
        self.assertIn("https://www.youtube-nocookie.com/embed/", body)
        self.assertIn("escHtmlShortsV55(it.title)", body)


class VerifiedPicksNeedKickoffTests(unittest.TestCase):
    """'실측 적중' is only claimed for picks posted before a recorded kick-off."""

    def test_rules(self):
        from app import sportiq_pick_ledger as pl
        self.assertTrue(pl.is_verifiable_pick("2026-11-29T15:05:40+09:00", "2026-11-29T16:30:00+09:00"))
        self.assertFalse(pl.is_verifiable_pick("2026-11-30T12:39:00+09:00", ""))
        self.assertFalse(pl.is_verifiable_pick("2026-11-30T12:39:00+09:00", None))
        self.assertFalse(pl.is_verifiable_pick("2026-11-29T17:00:00+09:00", "2026-11-29T16:30:00+09:00"))
        self.assertTrue(pl.has_recorded_kickoff("2026-11-29T16:30:00+09:00"))
        self.assertFalse(pl.has_recorded_kickoff(""))

    def test_home_chip_and_feed_use_rule(self):
        hub = _read("sportiq_pro_hub.py")
        self.assertIn('if not pl.is_verifiable_pick(p.get("created_at"), p.get("kickoff_at")):', hub)
        seo = _read("sportiq_seo.py")
        self.assertIn('prefix = "[실측 적중] " if (st == "hit" and _verified) else ""', seo)

    def test_stats_skip_picks_without_kickoff(self):
        src = _read("sportiq_pick_ledger.py")
        self.assertEqual(src.count('if st in ("hit", "miss") and not has_recorded_kickoff(r.get("kickoff_at")):'), 2)


class StandingsUnknownLeagueTests(unittest.TestCase):
    """An unknown league code gets an empty table, not the EPL table under another name."""

    def test_unknown_league_is_empty(self):
        from app import sportiq_datacenter as dc
        orig = getattr(dc.get_standings, "__wrapped__", None)
        fn = dc.get_standings
        # The router wraps get_standings for KBL/WKBL; call the datacenter module's route function directly.
        for route in getattr(dc, "router").routes:
            if getattr(route, "path", "").endswith("/standings"):
                fn = route.endpoint
        res = fn("XYZ")
        self.assertTrue(res["unavailable"])
        self.assertEqual(res["standings"], [])
        self.assertEqual(res["league"], "XYZ")
        self.assertIsNone(orig)


class ShortsDeepLinkNoAutoOpenTests(unittest.TestCase):
    """A /shorts?match_id=... link (경기판 '공식 숏츠') must not pop the create form over the official shorts."""

    def test_deeplink_only_remembers_match(self):
        html = (Path(__file__).resolve().parents[1] / "templates" / "shorts.html").read_text(encoding="utf-8")
        start = html.index("function handleIncomingDeepLink()")
        body = html[start:html.index("renderTicker();", start)]
        self.assertNotIn("openCreateModalWithMatch(", body)
        self.assertIn("state.deeplinkMatch = {", body)
        self.assertEqual(html.count("openCreateModalWithMatch(state.deeplinkMatch || state.matches[0]); });"), 2)


class EspnBadgeKoreanTests(unittest.TestCase):
    """ESPN English status text ('Final', '12/10 - 8:00 AM EST') is shown in Korean."""

    def badge(self, state, detail):
        from app import sportiq_datacenter as dc
        return dc._espn_state({"type": {"state": state, "shortDetail": detail}})[1]

    def test_final_and_scheduled(self):
        self.assertEqual(self.badge("post", "Final"), "종료")
        self.assertEqual(self.badge("post", "Final/OT"), "종료")
        self.assertEqual(self.badge("pre", "12/10 - 8:00 AM EST"), "예정")
        self.assertEqual(self.badge("pre", "Thu, December 11th at 7:00 PM EST"), "예정")

    def test_other_text_kept(self):
        self.assertEqual(self.badge("post", "Postponed"), "Postponed")
        self.assertEqual(self.badge("in", "3rd 05:12"), "3rd 05:12")
        self.assertEqual(self.badge("pre", "TBD"), "TBD")


class NoInventedInjuriesTests(unittest.TestCase):
    """No hand-written injuries of real players: when there is no official list, say so with an empty list."""

    def test_domestic_injuries_empty(self):
        for code in ("KBL", "WKBL", "VLEAGUE_M", "VLEAGUE_W"):
            res = lr._build_domestic_bball_injuries_v341(code)
            self.assertEqual(res["items"], [], code)
            self.assertTrue(res["is_sample"], code)
            self.assertIn("연동되지 않았습니다", res["sample_note"])

    def test_datacenter_injuries_failure_and_unknown_league(self):
        from unittest import mock
        from app import sportiq_datacenter as dc
        route = [r for r in dc.router.routes if getattr(r, "path", "").endswith("/injuries")][0].endpoint
        dc._CACHE.pop("injuries_EPL", None)
        with mock.patch.object(dc, "_fetch_json", return_value=None), \
                mock.patch.object(dc, "get_standings", return_value={"standings": [{"team": "Arsenal"}]}):
            res = route("EPL", "all", "")
        dc._CACHE.pop("injuries_EPL", None)
        self.assertEqual(res["items"], [])
        self.assertTrue(res["is_sample"])
        self.assertEqual(res["kpis"]["full_squad"], [])
        self.assertEqual(res["kpis"]["top_part"], "")
        unk = route("KBL", "all", "")
        self.assertEqual(unk["items"], [])
        self.assertTrue(unk["unavailable"])


class KrJpSoccerStandingsTests(unittest.TestCase):
    """K리그·J리그 match details use the official table, never the hand-written one."""

    def test_official_table_used(self):
        from unittest import mock
        from app import sportiq_datacenter as dc
        real = {"standings": [{"rank": 1, "team": "FC 서울", "gp": 38, "w": 22, "d": 8, "l": 8, "pts_label": "74점"}],
                "source": "K리그1 공식 순위 연동", "is_sample": False}
        with mock.patch.object(dc, "get_standings", return_value=real):
            res = lr._build_kr_jp_soccer_meta_v4640("standings", "KLEAGUE")
        self.assertFalse(res["is_sample"])
        self.assertEqual(res["standings"][0]["gp"], 38)
        self.assertEqual(res["standings"][0]["pts"], 74)

    def test_no_official_table_is_empty(self):
        from unittest import mock
        from app import sportiq_datacenter as dc
        with mock.patch.object(dc, "get_standings", return_value={"standings": [], "unavailable": True}):
            res = lr._build_kr_jp_soccer_meta_v4640("standings", "KLEAGUE2")
        self.assertEqual(res["standings"], [])
        self.assertTrue(res["is_sample"])


class DcNoSourcePillsTests(unittest.TestCase):
    """Leagues with no standings source get no pill and an honest 'not connected' answer."""

    def test_kbo_not_connected(self):
        from unittest import mock
        from app import sportiq_datacenter as dc
        dc._CACHE.pop("standings_KBO", None)
        with mock.patch.object(dc, "_fetch_json", return_value=None):
            res = dc.get_standings("KBO")
        dc._CACHE.pop("standings_KBO", None)
        self.assertTrue(res["unavailable"])
        self.assertTrue(res.get("not_connected"))

    def test_espn_failure_is_not_not_connected(self):
        from unittest import mock
        from app import sportiq_datacenter as dc
        dc._CACHE.pop("standings_NHL", None)
        with mock.patch.object(dc, "_fetch_json", return_value=None):
            res = dc.get_standings("NHL")
        dc._CACHE.pop("standings_NHL", None)
        self.assertTrue(res["unavailable"])
        self.assertFalse(res.get("not_connected"))

    def test_widget_pills(self):
        js = _read("sportiq_datacenter_ui.js")
        self.assertIn("var LEAGUES11=['EPL','LALIGA','BUNDESLIGA','SERIEA','LIGUE1','KLEAGUE','NBA','MLB','NHL','NFL'];", js)
        self.assertNotIn("UFC 랭킹", js)
        self.assertIn("순위는 아직 연동되지 않았어요.", js)


class RankingUsesSiteNicknameTests(unittest.TestCase):
    """Ranking picks up a nickname set anywhere on the site (회원 가입, 글쓰기, 손님), not only its own box."""

    def test_reads_all_nickname_keys(self):
        html = _read("sportiq_community.html")
        self.assertIn("const keys = ['sportiq_nickname', 'sportiq_member_nick', 'sportiq_sync_nick', 'sportiq_guest_nick'];", html)
        self.assertEqual(html.count("window.__sqSafeLS.get('sportiq_nickname') || '스포츠팬'"), 0)
        self.assertIn('onclick="focusMyNickname()"', html)

    def test_server_trims_nickname(self):
        src = _read("sportiq_issues_ranking.py")
        self.assertIn('nickname = payload.nickname.replace("<", "").replace(">", "").strip()[:20]', src)


class SafeLsNameClashTests(unittest.TestCase):
    """The injected localStorage fallback must not reuse window.__sqSafeLS (the page's get/set helper)."""

    def test_injected_prelude_uses_own_name(self):
        src = _read("sportiq_lounge_router.py")
        self.assertNotIn("'var __sqSafeLS = (function", src)
        self.assertIn("'var __sqLSv22 = (function", src)

    def test_served_upgrade_js_does_not_declare_page_helper(self):
        import app.sportiq_member_upgrade as smu  # noqa: F401
        js = getattr(smu, "UPGRADE_JS", "")
        self.assertNotIn("var __sqSafeLS =", js)


class ScoreAlertSpamTests(unittest.TestCase):
    """Score popups: only goal-type sports, one popup per refresh, sport icon (not ⚽ for NBA)."""

    def test_alert_rules(self):
        js = _read("sportiq_datacenter_ui.js")
        self.assertIn("var DC_ALERT_ICON={soccer:'⚽',hockey:'🏒',baseball:'⚾',american_football:'🏈'};", js)
        self.assertNotIn("showToast('⚽ 득점 알림 ['+m.league+']", js)
        self.assertIn("' 외 '+(changed.length-1)+'경기'", js)


class BriefVoteNoInventedCountTests(unittest.TestCase):
    """Briefing vote box: no votes means zero, not a made-up 10-person split."""

    def test_no_invented_fallback(self):
        js = _read("sportiq_datacenter_ui.js")
        self.assertNotIn("var ag=Math.round(10*basePct/100)", js)
        self.assertIn("return {agree:0,oppose:0,total:0,agree_pct:0,oppose_pct:0};}", js)
        self.assertIn("아직 투표가 없어요 · 첫 의견 +5P", js)
        self.assertIn("if(!none)syncCardGauge(card,st.agree_pct);", js)


class ScoreboardStableOrderTests(unittest.TestCase):
    """Games with the same state and kickoff keep one order, whatever order the sources answer in."""

    def test_same_kickoff_order_is_fixed(self):
        base = {"state": "pre", "match_dt_kst": "12.11 (금) 19:00"}
        games = [
            dict(base, id="w", league_code="WKBL", home="삼성생명"),
            dict(base, id="v", league_code="VLEAGUE_M", home="KB손해보험"),
            dict(base, id="k", league_code="KBL", home="서울 SK"),
            dict(base, id="f", league_code="VLEAGUE_W", home="흥국생명"),
            {"state": "in", "match_dt_kst": "12.11 (금) 09:00", "id": "n", "league_code": "NBA", "home": "샬럿"},
        ]
        a = sorted(games, key=lr._sb_sort_key_v4717)
        b = sorted(list(reversed(games)), key=lr._sb_sort_key_v4717)
        self.assertEqual([g["id"] for g in a], [g["id"] for g in b])
        self.assertEqual([g["id"] for g in a], ["n", "k", "w", "v", "f"])

    def test_no_unstable_sort_left(self):
        src = _read("sportiq_lounge_router.py")
        self.assertNotIn('3), str(x.get("match_dt_kst") or "")))', src)


class FinalLatchTests(unittest.TestCase):
    """A game seen final does not flip back to LIVE with the same score (ESPN alternates near the end)."""

    def setUp(self):
        lr._FINAL_LATCH_V4717.clear()
        lr._LIVE_SCORE_LATCH_V5.clear()
        self._latch_file = lr._LIVE_LATCH_FILE_V5
        lr._LIVE_LATCH_FILE_V5 = None

    def tearDown(self):
        lr._LIVE_LATCH_FILE_V5 = self._latch_file

    def _g(self, state, hs=1, as_=3, badge=None):
        return {"id": "nhl1", "league_code": "NHL", "home": "버펄로", "away": "X", "state": state,
                "status_badge": badge or ("종료" if state == "post" else "LIVE End of 3rd"), "home_score": hs, "away_score": as_}

    def test_same_score_stays_final(self):
        lr._apply_final_latch_v4717([self._g("post")], now_m=100.0)
        g = self._g("in")
        self.assertEqual(lr._apply_final_latch_v4717([g], now_m=110.0), 1)
        self.assertEqual((g["state"], g["status_badge"]), ("post", "종료"))

    def test_new_score_goes_back_live(self):
        lr._apply_final_latch_v4717([self._g("post", 88, 90)], now_m=100.0)
        g = self._g("in", 88, 92)
        self.assertEqual(lr._apply_final_latch_v4717([g], now_m=110.0), 0)
        self.assertEqual(g["state"], "in")
        g2 = self._g("in", 88, 90)
        lr._apply_final_latch_v4717([g2], now_m=111.0)
        self.assertEqual(g2["state"], "in")

    def test_started_game_does_not_go_back_to_scheduled(self):
        g = self._g("in", 0, 0, "LIVE 20:00 - 1st")
        lr._apply_final_latch_v4717([g], now_m=100.0)
        g2 = self._g("pre", 0, 0, "예정")
        self.assertEqual(lr._apply_final_latch_v4717([g2], now_m=103.0), 1)
        self.assertEqual((g2["state"], g2["status_badge"]), ("in", "LIVE 20:00 - 1st"))

    def test_latch_runs_after_espn_reprobe(self):
        src = _read("sportiq_lounge_router.py")
        i = src.index("_reconcile_stale_live_matches_v4668(deduped, target_k, now_k_fin, probe_espn=True)")
        self.assertIn("_apply_final_latch_v4717(deduped)", src[i:i + 300])

    def test_live_score_does_not_step_back(self):
        lr._LIVE_SCORE_LATCH_V5.clear()
        g = self._g("in", 61, 67, "LIVE 11:23 - 3rd")
        g["id"] = "NBA-live-back"
        g["period_scores"] = ["1Q 39-24", "2Q 22-38", "3Q 0-5"]
        lr._apply_final_latch_v4717([g], now_m=500.0)
        old = self._g("in", 61, 64, "LIVE 11:58 - 3rd")
        old["id"] = "NBA-live-back"
        old["period_scores"] = ["1Q 39-24", "2Q 22-38", "3Q 0-2"]
        self.assertEqual(lr._apply_final_latch_v4717([old], now_m=505.0), 1)
        self.assertEqual((old["home_score"], old["away_score"], old["status_badge"]), (61, 67, "LIVE 11:23 - 3rd"))
        self.assertEqual(old["period_scores"][-1], "3Q 0-5")
        new = self._g("in", 63, 67, "LIVE 10:40 - 3rd")
        new["id"] = "NBA-live-back"
        self.assertEqual(lr._apply_final_latch_v4717([new], now_m=510.0), 0)
        self.assertEqual(new["home_score"], 63)

    def test_lower_live_score_accepted_after_correction_window(self):
        lr._LIVE_SCORE_LATCH_V5.clear()
        g = self._g("in", 2, 1, "LIVE 70\u0027")
        g["id"] = "EPL-var"
        lr._apply_final_latch_v4717([g], now_m=1000.0)
        for t in (1010.0, 1100.0):
            v = self._g("in", 1, 1, "LIVE 72\u0027")
            v["id"] = "EPL-var"
            lr._apply_final_latch_v4717([v], now_m=t)
            self.assertEqual(v["home_score"], 2)
        v = self._g("in", 1, 1, "LIVE 75\u0027")
        v["id"] = "EPL-var"
        lr._apply_final_latch_v4717([v], now_m=1000.0 + 10 + lr._LIVE_SCORE_CORRECTION_SEC_V5 + 1)
        self.assertEqual(v["home_score"], 1)

    def test_live_latch_is_shared_between_workers(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "latch.json")
        lr._LIVE_LATCH_FILE_V5 = path
        g = self._g("in", 76, 86, "LIVE 4:50 - 3rd")
        g["id"] = "NBA-shared"
        lr._apply_final_latch_v4717([g])
        # The other worker starts with an empty in-memory latch and an older snapshot.
        lr._LIVE_SCORE_LATCH_V5.clear()
        old = self._g("in", 76, 84, "LIVE 5:19 - 3rd")
        old["id"] = "NBA-shared"
        self.assertEqual(lr._apply_final_latch_v4717([old]), 1)
        self.assertEqual((old["away_score"], old["status_badge"]), (86, "LIVE 4:50 - 3rd"))

    def test_final_seen_by_other_worker_stays_final(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "latch.json")
        lr._LIVE_LATCH_FILE_V5 = path
        built = time.monotonic() - 5.0
        lr._apply_final_latch_v4717([self._g("post", 110, 104, "종료")])
        lr._FINAL_LATCH_V4717.clear()  # the other worker's memory
        live = self._g("in", 110, 104, "LIVE 0.0 - 4th")
        self.assertEqual(lr._apply_final_latch_v4717([live]), 1)
        self.assertEqual((live["state"], live["status_badge"]), ("post", "종료"))
        cached = [self._g("in", 110, 104, "LIVE 0.0 - 4th")]
        self.assertEqual(lr._serve_live_latch_v5(cached, lr._newer_shared_latch_v5(built)), 1)
        self.assertEqual(cached[0]["state"], "post")

    def test_cached_snapshot_is_brought_up_to_other_workers_latch(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "latch.json")
        lr._LIVE_LATCH_FILE_V5 = path
        built = time.monotonic() - 10.0  # this worker built its cache 10 s ago
        g = self._g("in", 79, 92, "LIVE 3:27 - 3rd")
        g["id"] = "NBA-serve"
        lr._apply_final_latch_v4717([g])  # the other worker saw a newer score
        cached = [self._g("in", 79, 88, "LIVE 4:18 - 3rd")]
        cached[0]["id"] = "NBA-serve"
        latch = lr._newer_shared_latch_v5(built)
        self.assertIsNotNone(latch)
        self.assertEqual(lr._serve_live_latch_v5(cached, latch), 1)
        self.assertEqual((cached[0]["away_score"], cached[0]["status_badge"]), (92, "LIVE 3:27 - 3rd"))
        self.assertIsNone(lr._newer_shared_latch_v5(time.monotonic() + 5.0))

    def test_latch_expires(self):
        lr._apply_final_latch_v4717([self._g("post")], now_m=100.0)
        g = self._g("in")
        lr._apply_final_latch_v4717([g], now_m=100.0 + lr._FINAL_LATCH_TTL_V4717 + 1)
        self.assertEqual(g["state"], "in")


class ScoreLeaderHighlightTests(unittest.TestCase):
    """Scores show who is ahead: leader bright, trailer dim, tie plain (not fixed home-green / away-red)."""

    def test_pc_cards_split_score_by_leader(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("function sbScore(hs, as)", src)
        self.assertIn("'<div class=\"sb-clock live\">' + sbScore(hs, as)", src)
        self.assertIn("#sqSb .sb-clock .l{", src)

    def test_mobile_rows_and_board_mark_leader(self):
        src = _read("sportiq_community.html")
        self.assertIn('(live && mine > theirs ? " lead" : "")', src)
        self.assertIn("#sqMobileBoard .mb-tm.lead b", src)

    def test_ticker_no_fixed_home_green_away_red(self):
        src = _read("sportiq_community.html")
        self.assertIn("function proScoreCls(mine, theirs)", src)
        self.assertNotIn('<b class="text-rose-400">\' + (it.away_score', src)


class HomeResultsByLeagueTests(unittest.TestCase):
    """Home 결과 box: every league gets its own heading (no '다른 리그' lump); draws are not shown as losses."""

    def test_no_other_league_lump(self):
        src = _read("sportiq_home_v2.py")
        self.assertNotIn("다른 리그</div>", src)
        self.assertIn("resultLeagueName(rows[0])", src)

    def test_draw_and_score_split(self):
        src = _read("sportiq_home_v2.py")
        self.assertIn("x > y ? 'w' : (x < y ? 'l' : 'd')", src)
        self.assertIn('<span class="h2s"><i class="', src)


class MatchesHubTidyTests(unittest.TestCase):
    """/matches: one row per game (newest wins) and no '진행 중' rows the feed stopped sending."""

    def _r(self, key, home, away, state, hs, as_, ts, ko="12.11 (금) 05:00"):
        return {"match_key": key, "home_team": home, "away_team": away, "state": state,
                "home_score": hs, "away_score": as_, "updated_at": ts, "kickoff_kst": ko}

    def test_duplicate_keeps_newest(self):
        from app import sportiq_pro_hub as ph
        rows = [self._r("SOCCER-1", "벤피카", "OFI 크레타", "in", "5", "0", 1000.0),
                self._r("UEL-9", "벤피카", "OFI 크레타", "post", "6", "1", 5000.0)]
        out = ph.tidy_display_matches(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["match_key"], out[0]["home_score"], out[0]["away_score"]), ("UEL-9", "6", "1"))

    def test_stale_live_row_hidden(self):
        from app import sportiq_pro_hub as ph
        rows = [self._r("A", "스페인", "세네갈", "in", "0", "0", 1000.0, "12.10 (목) 22:00"),
                self._r("B", "LA 레이커스", "유타 재즈", "in", "23", "22", 1000.0 + 21 * 60, "12.11 (금) 12:00")]
        keys = [r["match_key"] for r in ph.tidy_display_matches(rows)]
        self.assertEqual(keys, ["B"])

    def test_hub_page_uses_tidy(self):
        src = _read("sportiq_pro_hub.py")
        self.assertIn("matches = tidy_display_matches(harvest_live_matches())", src)


class NavAndCopyCleanupTests(unittest.TestCase):
    """Header tabs review (12-11): one menu, plain words, Korean names, domestic games first."""

    def test_header_has_no_duplicate_home(self):
        self.assertNotIn("승부예측 투표·커뮤니티", _read("sportiq_seo.py"))
        qp = _read("sportiq_quick_picks.py")
        self.assertIn('<a href="/livescore">라이브스코어</a><a href="/standings">리그 순위표</a><a href="/matches">매치 허브</a>', qp)

    def test_dev_speak_removed(self):
        for name, bad in (("sportiq_pro_hub.py", "모달에 갇히지"), ("sportiq_pro_hub.py", "독립 페이지로 분리"),
                          ("sportiq_pick_ledger.py", "가짜 시드 적중률을 완전히 배제하고"),
                          ("sportiq_quick_picks.py", "실시간 원장 정산 요약")):
            self.assertNotIn(bad, _read(name))

    def test_zero_votes_label(self):
        from app import sportiq_pro_hub as ph
        self.assertEqual(ph._votes_label(0), "투표 전")
        self.assertEqual(ph._votes_label(3), "3표")

    def test_domestic_beats_live_nhl(self):
        from app import sportiq_pro_hub as ph
        now = time.time()
        today = datetime.fromtimestamp(now, ph.KST).strftime("%Y-%m-%d")
        nhl = [{"league": "NHL", "state": "in", "match_date": today, "updated_at": now - 60, "home_team": f"h{i}"} for i in range(3)]
        kbl = {"league": "KBL", "state": "pre", "match_date": today, "updated_at": now - 60, "home_team": "kbl"}
        self.assertIn(kbl, ph.select_bowling_pin_top3(nhl + [kbl]))

    def test_standings_index_groups_domestic_first(self):
        from app import sportiq_seo as seo
        html = seo.build_standings_index_html()
        self.assertLess(html.index("/standings/kleague"), html.index("/standings/epl"))
        self.assertIn("<h2>국내</h2>", html)


class StandingsOnlyLeaguesTests(unittest.TestCase):
    """EFL Championship, Eredivisie, Primeira Liga: ESPN tables, not part of live scores (2026-12-13)."""

    def _espn(self, names):
        def stat(n, v):
            return {"name": n, "value": v}
        ents = [{"team": {"displayName": n, "shortDisplayName": n},
                 "stats": [stat("gamesPlayed", 20), stat("wins", 24 - i), stat("ties", 0), stat("losses", i),
                           stat("pointsFor", 40), stat("pointsAgainst", 20), stat("points", (24 - i) * 3)]}
                for i, n in enumerate(names)]
        return {"children": [{"standings": {"entries": ents}}]}

    def test_championship_keeps_all_24_and_korean_names(self):
        from unittest import mock
        from app import sportiq_datacenter as dc
        from app import sportiq_seo as seo
        names = ["Middlesbrough", "Swansea City"] + [f"Club {i}" for i in range(22)]
        dc._CACHE.pop("standings_CHAMPIONSHIP", None)
        with mock.patch.object(dc, "_fetch_json", return_value=self._espn(names)) as f:
            res = dc.get_standings("CHAMPIONSHIP")
        self.assertIn("soccer/eng.2/standings", f.call_args[0][0])
        self.assertEqual(len(res["standings"]), 24)
        self.assertFalse(res.get("unavailable"))
        self.assertNotIn("CHAMPIONSHIP", dc.LEAGUE_CONFIG)  # not fetched for live scores
        with mock.patch.object(seo, "_standings", return_value=res):
            page = seo.build_standings_league_html("championship")
        self.assertIn("스완지 시티", page)
        self.assertIn("미들즈브러", page)
        dc._CACHE.pop("standings_CHAMPIONSHIP", None)

    def test_listed_on_index(self):
        from app import sportiq_seo as seo
        html = seo.build_standings_index_html()
        for slug in ("championship", "eredivisie", "primeira-liga", "scottish-premiership", "belgian-pro-league",
                     "austrian-bundesliga", "super-lig", "danish-superliga"):
            self.assertIn(f"/standings/{slug}", html)

    def test_five_more_leagues_have_standings_team_pages_and_leaders(self):
        from app import sportiq_datacenter as dc
        from app import sportiq_seo as seo
        from app import sportiq_team_pages as tp
        from app import soccer_leaders
        for slug, code, path in (("scottish-premiership", "SCOTLAND", "sco.1"), ("belgian-pro-league", "BELGIUM", "bel.1"),
                                 ("austrian-bundesliga", "AUSTRIA", "aut.1"), ("super-lig", "TURKEY", "tur.1"),
                                 ("danish-superliga", "DENMARK", "den.1"), ("2-bundesliga", "BUNDESLIGA2", "ger.2"),
                                 ("a-league", "ALEAGUE", "aus.1"), ("csl", "CSL", "chn.1"),
                                 ("eerste-divisie", "EERSTE", "ned.2")):
            self.assertEqual(seo.STANDINGS_LEAGUES[slug][0], code)
            self.assertEqual(dc.STANDINGS_ONLY[code][1], f"soccer/{path}")
            self.assertEqual(tp.TEAM_LEAGUES[slug][1], f"soccer/{path}")
            self.assertEqual(soccer_leaders.LEAGUES[slug], path)
            self.assertNotIn(code, dc.LEAGUE_CONFIG)
        self.assertEqual(tp.korean_name("Union St.-Gilloise", "soccer"), "위니옹 생질루아즈")
        self.assertEqual(tp.korean_name("F.C. København", "soccer"), "코펜하겐")


class DomesticStandingsPagesTests(unittest.TestCase):
    """/standings/kbl, wkbl, vleague-men, vleague-women from the official records feed only."""

    def setUp(self):
        from app import sportiq_seo as seo
        seo._DOMESTIC_CACHE.clear()
        self.addCleanup(seo._DOMESTIC_CACHE.clear)

    def _res(self, sport, source="KOVO 공식 기록 실시간 연동", sample=False):
        return {"league": "VLEAGUE_M", "sport": sport, "source": source, "is_sample": sample,
                "updated_at_kst": "2026.12.11 (금) 13:08 KST",
                "standings": [{"rank": 1, "team": "현대캐피탈", "gp": 10, "w": 7, "d": 0, "l": 3, "pts": 20, "pts_label": "20점"},
                              {"rank": 2, "team": "한국전력", "gp": 10, "w": 7, "d": 0, "l": 3, "pts": 20, "pts_label": "20점"}]}

    def test_volleyball_page_shows_points(self):
        from app import sportiq_seo as seo
        from app import sportiq_lounge_router as lr2
        from unittest import mock
        with mock.patch.object(lr2, "_build_domestic_bball_standings_v341", return_value=self._res("volleyball")):
            html = seo.build_standings_league_html("vleague-men")
        self.assertIn("V-리그 남자부 순위표", html)
        self.assertIn('<th class="num">승점</th>', html)
        self.assertIn('<td class="num">20</td>', html)
        self.assertIn("승점 순", html)
        self.assertNotIn(seo.NOINDEX, html)
        self.assertIn("gyeonggipan.com/watch/vleague/", html)

    def test_sample_feed_is_not_shown(self):
        from app import sportiq_seo as seo
        from app import sportiq_lounge_router as lr2
        from unittest import mock
        with mock.patch.object(lr2, "_build_domestic_bball_standings_v341", return_value=self._res("basketball", "예시", True)):
            html = seo.build_standings_league_html("kbl")
        self.assertIn(seo.NOINDEX, html)
        self.assertNotIn("현대캐피탈", html)

    def test_index_lists_domestic(self):
        from app import sportiq_seo as seo
        html = seo.build_standings_index_html()
        for slug in ("kbl", "wkbl", "vleague-men", "vleague-women"):
            self.assertIn(f'href="/standings/{slug}"', html)


class StandingsMobileWidthTests(unittest.TestCase):
    """The mobile rule must beat '.tbl-scroll table{min-width:520px}' (same specificity, later in the CSS)."""

    def test_mobile_rule_is_more_specific(self):
        src = _read("sportiq_seo.py")
        self.assertIn(".tbl-scroll.st-tbl table{min-width:0}", src)
        self.assertNotIn("{.st-tbl table{min-width:0}", src)


class HomeLiveClockKoTests(unittest.TestCase):
    """Home scoreboard: ESPN clocks in Korean ('4Q 1:17', '하프타임'), like /livescore."""

    def test_home_and_mobile_use_ko_clock(self):
        home = _read("sportiq_home_v2.py")
        self.assertIn("function koClock(raw, sport)", home)
        self.assertIn("esc(koClock(m.status_badge, m.sport))", home)
        comm = _read("sportiq_community.html")
        self.assertIn("function koClock(raw, sport)", comm)
        self.assertEqual(comm.count("esc(koClock(it.status_badge, it.sport))"), 2)
        for src in (home, comm):
            self.assertIn('"하프타임"', src)
            self.assertNotIn(".replace(/^LIVE\\s*/, \"\")) + \"</small>", src)


class PicksDomesticFirstTests(unittest.TestCase):
    """/picks: tonight's KBL·WKBL·V-리그 cards and chips before A-League/Czech games; WKBL says WKBL."""

    def test_priority_order(self):
        from app import sportiq_quick_picks as qp
        self.assertEqual([qp._pick_priority(x) for x in ("KBL", "VLEAGUE", "NBA", None)], [0, 0, 1, 2])

    def test_cards_sorted_and_wkbl_label(self):
        from unittest import mock
        from app import sportiq_quick_picks as qp
        from app import sportiq_sister_links as sl
        overseas = [{"sport": "football", "league": "해외축구", "home": f"H{i}", "away": f"A{i}", "kickoff": "", "pick_league": None,
                     "match_label": f"H{i} vs A{i}", "links": {}} for i in range(8)]
        wkbl = {"sport": "basketball", "league": "WKBL", "home": "삼성생명", "away": "KB스타즈", "kickoff": "", "pick_league": "KBL",
                "match_label": "삼성생명 vs KB스타즈", "links": {}}
        with mock.patch.object(sl, "upcoming_match_cards", return_value=[]), \
             mock.patch.object(sl, "supplement_upcoming_match_cards", return_value=overseas + [wkbl]), \
             mock.patch.object(qp, "_active_pick_counts_for_cards", return_value=[]):
            html = qp._match_cards_html(hub_pool=[])
        self.assertIn("삼성생명", html)
        self.assertIn("<span>WKBL</span>", html)
        self.assertLess(html.index("삼성생명"), html.index(">H0 <"))
        src = _read("sportiq_sister_links.py")
        self.assertIn('lg_disp = "WKBL"', src)
        self.assertNotIn("구글 토론 포럼", _read("sportiq_quick_picks.py"))


class ALeagueNamesTests(unittest.TestCase):
    """A-League Newcastle Jets is not the EPL club; Sydney clubs in Korean."""

    def test_newcastle_jets_full_name_wins(self):
        side = {"team": {"shortDisplayName": "Newcastle", "displayName": "Newcastle Jets", "name": "Newcastle Jets", "location": "Newcastle"}}
        raw = lr._espn_side_name_v4666(side, "soccer")
        self.assertEqual(raw, "Newcastle Jets")
        self.assertEqual(lr._localize_team_ko_v37(raw, "soccer", ""), "뉴캐슬 제츠")

    def test_epl_newcastle_unchanged(self):
        side = {"team": {"shortDisplayName": "Newcastle", "displayName": "Newcastle United", "name": "Newcastle", "location": "Newcastle"}}
        raw = lr._espn_side_name_v4666(side, "soccer")
        self.assertEqual(lr._localize_team_ko_v37(raw, "soccer", "EPL"), "뉴캐슬 유나이티드")

    def test_sydney_clubs(self):
        self.assertEqual(lr._localize_team_ko_v37("Sydney FC", "soccer", ""), "시드니 FC")
        self.assertEqual(lr._localize_team_ko_v37("Western Sydney Wanderers", "soccer", ""), "웨스턴 시드니 원더러스")


class SecondTierSoccerNamesTests(unittest.TestCase):
    """12-11 scoreboard: 2. Bundesliga, Ligue 2, Eerste Divisie, Saudi clubs in Korean; Al Ahli stays English."""

    def test_names(self):
        cases = {"Bielefeld": "아르미니아 빌레펠트", "Hertha": "헤르타 베를린", "Guingamp": "갱강", "NAC Breda": "NAC 브레다",
                 "St. Étienne": "생테티엔", "Al Hilal": "알힐랄", "CC Mariners": "센트럴코스트 매리너스", "Colo Colo": "콜로콜로"}
        for en, ko in cases.items():
            self.assertEqual(lr._localize_team_ko_v37(en, "soccer", ""), ko, en)
        from app.sportiq_team_names_ko import SOCCER_KO
        self.assertNotIn("al ahli", SOCCER_KO)
        self.assertNotIn("red star", SOCCER_KO)


class AnalysisDuplicateResultsTests(unittest.TestCase):
    """12-11: games stored twice a day apart (K League schedule: the earlier date is right); the earlier stays."""

    def test_keeps_one_row_per_game(self):
        from app.details import dedupe_results
        g = 153447
        rows = [
            {"id": 248270, "start_time": "2026-12-06T05:00:00+00:00", "updated_at": "2026-12-06T00:12:37+00:00", "home_team_id": 8, "away_team_id": g, "home_score": 1, "away_score": 0},
            {"id": 207627, "start_time": "2026-12-05T05:00:00+00:00", "updated_at": "2026-12-07T14:22:26+00:00", "home_team_id": 8, "away_team_id": g, "home_score": 1, "away_score": 0},
            {"id": 144980, "start_time": "2026-11-29T07:30:00+00:00", "updated_at": "2026-11-29T01:03:31+00:00", "home_team_id": 7, "away_team_id": g, "home_score": 2, "away_score": 4},
            {"id": 118637, "start_time": "2026-11-28T07:30:00+00:00", "updated_at": "2026-11-30T13:38:01+00:00", "home_team_id": 7, "away_team_id": g, "home_score": 2, "away_score": 4},
            {"id": 99, "start_time": "2026-11-21T05:00:00+00:00", "updated_at": None, "home_team_id": 8, "away_team_id": g, "home_score": 1, "away_score": 0},
        ]
        self.assertEqual([r["id"] for r in dedupe_results(rows)], [207627, 118637, 99])
        self.assertEqual([r["id"] for r in dedupe_results(rows, 2)], [207627, 118637])
        # 서울 이랜드-부산 1-1 was on 12-02; its 12-03 copy was updated later, and must still go.
        pair = [
            {"id": 207346, "start_time": "2026-12-03T10:00:00+00:00", "updated_at": "2026-12-05T07:02:37+00:00", "home_team_id": 1, "away_team_id": 2, "home_score": 1, "away_score": 1},
            {"id": 164368, "start_time": "2026-12-02T10:00:00+00:00", "updated_at": "2026-12-04T14:02:42+00:00", "home_team_id": 1, "away_team_id": 2, "home_score": 1, "away_score": 1},
        ]
        self.assertEqual([r["id"] for r in dedupe_results(pair)], [164368])


class KrScoreboardLateCopyTests(unittest.TestCase):
    """The next day's scoreboard repeated finished K League games under its own date (11-28..12-06)."""

    def _item(self, day, hs=2, as_=4):
        return {"league_code": "KLEAGUE", "home": "포항 스틸러스", "away": "광주 FC", "state": "post",
                "home_score": hs, "away_score": as_, "match_dt_full_kst": f"{day} (토) 16:30 KST"}

    def test_late_copy_dropped_real_rematch_kept(self):
        from app.providers import kr_scoreboard as kr
        real = kr.normalize(self._item("2026.11.28"))[1]
        copy = kr.normalize(self._item("2026.11.29"))[1]
        other = kr.normalize(self._item("2026.11.29", 1, 1))[1]
        self.assertNotEqual(real["fixture"]["id"], copy["fixture"]["id"])
        kept = kr.drop_late_copies([copy, real, other])
        self.assertEqual([f["fixture"]["id"] for f in kept], [real["fixture"]["id"], other["fixture"]["id"]])

    def test_scheduled_games_untouched(self):
        from app.providers import kr_scoreboard as kr
        a = kr.normalize(dict(self._item("2026.12.12"), state="pre"))[1]
        b = kr.normalize(dict(self._item("2026.12.13"), state="pre"))[1]
        self.assertEqual(len(kr.drop_late_copies([a, b])), 2)


class TopFlightSoccerNamesBatch2Tests(unittest.TestCase):
    """12-13 scoreboard: Eredivisie, Ligue 1, Süper Lig, Scotland, Portugal clubs in Korean; Fortuna alone stays English."""

    def test_names(self):
        cases = {"FC Utrecht": "FC 위트레흐트", "Heerenveen": "헤이렌베인", "Montpellier": "몽펠리에", "Goztepe": "괴즈테페",
                 "Dundee Utd": "던디 유나이티드", "Estoril": "에스토릴", "Standard Liege": "스탕다르 리에주", "Cádiz": "카디스"}
        for en, ko in cases.items():
            self.assertEqual(lr._localize_team_ko_v37(en, "soccer", ""), ko, en)
        from app.sportiq_team_names_ko import SOCCER_KO
        self.assertNotIn("fortuna", SOCCER_KO)  # Düsseldorf or Sittard


if __name__ == "__main__":
    unittest.main()
