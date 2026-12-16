from fastapi import APIRouter, HTTPException
from sqlalchemy import bindparam, text
from app.db import engine
from app import team_elo
from app.match_status import SOURCE_SQL, with_stale_flag

router = APIRouter(prefix="/v1/matches", tags=["analysis"])

DUP_WINDOW_SEC = 48 * 3600


def is_unconfirmed_volleyball_final(row, sport=None):
    """True for volleyball FT rows with 0-0 or NULL scores (impossible final in volleyball).

    2026-12-04: Korean scoreboard stored day-late 0-0 FT copies of 12-03 V-League games
    (id=207355 대한항공-한국전력, id=207356 GS칼텍스-IBK기업은행). Excluding them before slicing
    recent games keeps the true 5th official match and avoids fake draws; football 0-0 stays intact."""
    if sport != "volleyball":
        return False
    hs, as_ = row.get("home_score"), row.get("away_score")
    if hs is None or as_ is None:
        return True
    try:
        return float(hs) == 0.0 and float(as_) == 0.0
    except (TypeError, ValueError):
        return True


def dedupe_results(rows, limit=None, sport=None):
    """One row per game. The feed sometimes stores a finished game twice, the copy a day late
    (2026-12-11: 광주 FC had 'FC 안양 1-0' on 12-05 and 12-06, '포항 2-4' on 11-28 and 11-29; the K League
    schedule has 12-05 and 11-28). Same home, away and score within 48 h is one game; the earlier
    date wins. All 15 copies found (K League 1 and 2, 11-28..12-06) were exactly a day late, and
    'updated last' was not a safe rule: 서울 이랜드-부산 1-1 (12-02) had its 12-03 copy updated later."""
    filtered = [r for r in rows if not is_unconfirmed_volleyball_final(r, sport)]
    groups = []
    for r in filtered:
        t = _as_datetime(r["start_time"]).timestamp() if r.get("start_time") else None
        key = (r.get("home_team_id"), r.get("away_team_id"), r.get("home_score"), r.get("away_score"))
        for g in groups:
            o = g[0]
            same = (o.get("home_team_id"), o.get("away_team_id"), o.get("home_score"), o.get("away_score")) == key
            if same and t is not None and o.get("start_time") \
                    and abs(_as_datetime(o["start_time"]).timestamp() - t) <= DUP_WINDOW_SEC:
                g.append(r)
                break
        else:
            groups.append([r])

    def start(r):
        return _as_datetime(r["start_time"]).timestamp() if r.get("start_time") else float("inf")
    kept = {id(min(g, key=start)) for g in groups}
    out = [r for r in filtered if id(r) in kept]
    return out[:limit] if limit else out


@router.get("/{match_id}/analysis")
def analysis(match_id: int):
    with engine.connect() as c:
        m = c.execute(text("""SELECT m.id,s.code AS sport,m.home_team_id,m.away_team_id,m.start_time,m.status,m.status_detail,m.home_score,m.away_score,m.updated_at,""" + SOURCE_SQL + """ AS source,l.name AS league,l.logo_url AS league_logo_url,ht.name AS home_team,ht.logo_url AS home_team_logo_url,at.name AS away_team,at.logo_url AS away_team_logo_url FROM matches m JOIN sports s ON s.id=m.sport_id LEFT JOIN leagues l ON l.id=m.league_id LEFT JOIN teams ht ON ht.id=m.home_team_id LEFT JOIN teams at ON at.id=m.away_team_id WHERE m.id=:id"""),{"id":match_id}).mappings().first()
        if not m: raise HTTPException(404,"match not found")
        # A Korean club gets one team row per league code ("kr:KLEAGUE2:..." and "kr:KLEAGUE:..."), so
        # 서울 이랜드 in the 12-09 promotion playoff (filed under K League 1) had none of its K League 2 games.
        # Korean rows with the same name in the same sport are one club; their ids read as the match's id.
        alias_sql = text("""SELECT t2.id FROM teams t1 JOIN teams t2 ON t2.sport_id=t1.sport_id AND t2.name=t1.name WHERE t1.id=:team AND t1.provider_team_id LIKE 'kr:%' AND t2.provider_team_id LIKE 'kr:%'""")

        def _ids(team):
            return sorted({team, *(r[0] for r in c.execute(alias_sql, {"team": team}).all())})
        home_ids = _ids(m["home_team_id"]) if m["home_team_id"] else []
        away_ids = _ids(m["away_team_id"]) if m["away_team_id"] else []

        def _as_match_ids(r):
            if r.get("home_team_id") in home_ids: r["home_team_id"] = m["home_team_id"]
            elif r.get("home_team_id") in away_ids: r["home_team_id"] = m["away_team_id"]
            if r.get("away_team_id") in home_ids: r["away_team_id"] = m["home_team_id"]
            elif r.get("away_team_id") in away_ids: r["away_team_id"] = m["away_team_id"]
            return r
        # Only games before this one (2026-12-15). Without this a finished game's page showed the teams' games
        # played after it, so every page of a team carried the same "recent 5" and the 11-25 Real Madrid-PSV
        # page listed 12-14 games. Upcoming games are unaffected: all their finished games are earlier.
        before = " AND m.start_time<:start" if m["start_time"] is not None else ""
        recent_sql = text("""SELECT m.id,m.start_time,m.status,m.home_score,m.away_score,m.home_team_id,m.away_team_id,m.updated_at,ht.name AS home_team,at.name AS away_team FROM matches m LEFT JOIN teams ht ON ht.id=m.home_team_id LEFT JOIN teams at ON at.id=m.away_team_id WHERE (m.home_team_id IN :teams OR m.away_team_id IN :teams) AND m.status IN ('FT','AET','PEN') AND m.id<>:id""" + before + """ ORDER BY m.start_time DESC,m.id DESC LIMIT 15""").bindparams(bindparam("teams", expanding=True))

        def _recent(ids):
            rows = [_as_match_ids(dict(x)) for x in c.execute(recent_sql, {"teams": ids, "id": match_id, "start": m["start_time"]}).mappings().all()]
            return [{k: v for k, v in r.items() if k != "updated_at"} for r in dedupe_results(rows, 5, sport=m["sport"])]
        home = _recent(home_ids) if home_ids else []
        away = _recent(away_ids) if away_ids else []
        h2h = c.execute(text("""SELECT m.id,m.start_time,m.status,m.home_score,m.away_score,m.home_team_id,m.away_team_id,m.updated_at,ht.name AS home_team,at.name AS away_team FROM matches m LEFT JOIN teams ht ON ht.id=m.home_team_id LEFT JOIN teams at ON at.id=m.away_team_id WHERE ((m.home_team_id IN :h AND m.away_team_id IN :a) OR (m.home_team_id IN :a AND m.away_team_id IN :h)) AND m.status IN ('FT','AET','PEN') AND m.id<>:id""" + before + """ ORDER BY m.start_time DESC,m.id DESC LIMIT 20""").bindparams(bindparam("h", expanding=True), bindparam("a", expanding=True)),{"h":home_ids,"a":away_ids,"id":match_id,"start":m["start_time"]}).mappings().all() if home_ids and away_ids else []
        h2h = [{k: v for k, v in r.items() if k not in ("updated_at", "home_team_id", "away_team_id")}
               for r in dedupe_results([_as_match_ids(dict(x)) for x in h2h], 10, sport=m["sport"])]
        stats = c.execute(text("SELECT t.name AS team,ts.statistics,ts.updated_at FROM match_team_stats ts JOIN teams t ON t.id=ts.team_id WHERE ts.match_id=:id"),{"id":match_id}).mappings().all()
        events = c.execute(text("SELECT event_type,event_time,player_name,detail FROM match_events WHERE match_id=:id ORDER BY id LIMIT 100"),{"id":match_id}).mappings().all()
    def form(rows, team):
        w=d=l=gf=ga=0
        for r in rows:
            if r["home_score"] is None or r["away_score"] is None: continue
            own=int(r["home_score"] if r["home_team_id"]==team else r["away_score"])
            opp=int(r["away_score"] if r["home_team_id"]==team else r["home_score"])
            gf+=own;ga+=opp
            if own>opp: w+=1
            elif own==opp: d+=1
            else: l+=1
        played=w+d+l
        return {"played":played,"wins":w,"draws":d,"losses":l,"goals_for":gf,"goals_against":ga,"points_per_game":round((3*w+d)/played,2) if played else None}
    return {"match":with_stale_flag(m),"home":{"recent":[dict(x) for x in home],"form":form(home,m["home_team_id"])},"away":{"recent":[dict(x) for x in away],"form":form(away,m["away_team_id"])},"head_to_head":h2h,"live_statistics":[dict(x) for x in stats],"events":[dict(x) for x in events],"statistics_available":bool(stats),"note":"Only stored data is shown; unavailable statistics are not estimated."}


# Football Poisson model, v0.2 (2026-11-29). v0.1 had no home advantage and used only five matches, so on
# 8,397 matches from eight European leagues (2023-24..2025-26, football-data.co.uk) it predicted home wins
# 37% of the time against 43% actual, with Brier 0.629. Tuned on 2023-25 and checked on 2025-26 it never
# saw: v0.1 0.636 -> v0.2 0.612 (uniform guess 0.667, bookmaker odds about 0.58).
POISSON_MODEL = "poisson-form-v0.2"
POISSON_WINDOW = 20        # recent completed matches per team
POISSON_FORM_WEIGHT = 0.85 # share of the team's own rates; the rest pulls toward 1.3 goals
POISSON_HOME_FACTOR = 1.1  # home expected goals x1.1, away /1.1
POISSON_MIN_MATCHES = 3


def poisson_rates(hf, ha, af, aa):
    """Expected goals (home, away) from each side's scored/conceded per-match averages."""
    w, k = POISSON_FORM_WEIGHT, POISSON_HOME_FACTOR
    home = min(4.0, max(0.2, (w*(hf+aa)/2 + (1-w)*1.3) * k))
    away = min(4.0, max(0.2, (w*(af+ha)/2 + (1-w)*1.3) / k))
    return home, away


@router.get("/{match_id}/forecast")
def forecast(match_id: int):
    """Experimental pre-match Poisson forecast using only earlier stored results."""
    from math import exp, factorial
    with engine.connect() as c:
        match = c.execute(text("""
            SELECT m.id, m.sport_id, m.home_team_id, m.away_team_id, m.start_time, m.status, s.code AS sport
            FROM matches m JOIN sports s ON s.id=m.sport_id WHERE m.id=:id
        """), {"id": match_id}).mappings().first()
        if not match:
            raise HTTPException(404, "match not found")
        if match["sport"] in team_elo.PARAMS:
            return _elo_forecast(c, match)
        if match["sport"] != "football":
            # The Poisson goal model only makes sense for football.
            return {"match_id": match_id, "available": False, "sport": match["sport"],
                    "reason": "Forecast model covers football, basketball, hockey and American football only"}
        if not match["home_team_id"] or not match["away_team_id"]:
            raise HTTPException(422, "team identifiers unavailable")
        rows = c.execute(text("""
            SELECT home_team_id, away_team_id, home_score, away_score, start_time
            FROM matches
            WHERE start_time < :kickoff AND id <> :id
              AND status IN ('FT','AET','PEN')
              AND home_score IS NOT NULL AND away_score IS NOT NULL
              AND (home_team_id IN (:home,:away) OR away_team_id IN (:home,:away))
            ORDER BY start_time DESC LIMIT 500
        """), {"id":match_id,"kickoff":match["start_time"],
               "home":match["home_team_id"],"away":match["away_team_id"]}).mappings().all()
    # Same score either way, so which copy stays does not change the rates.
    rows = dedupe_results([dict(r) for r in rows])
    def recent(team):
        return [r for r in rows if r["home_team_id"] == team or r["away_team_id"] == team][:POISSON_WINDOW]
    h = recent(match["home_team_id"])
    a = recent(match["away_team_id"])
    if len(h) < POISSON_MIN_MATCHES or len(a) < POISSON_MIN_MATCHES:
        return {"match_id": match_id, "available": False,
                "reason": "At least three completed prior matches per team are required",
                "samples": {"home":len(h),"away":len(a)}}
    def averages(games, team):
        scored = sum(float(r["home_score"] if r["home_team_id"] == team else r["away_score"]) for r in games)
        conceded = sum(float(r["away_score"] if r["home_team_id"] == team else r["home_score"]) for r in games)
        return scored/len(games), conceded/len(games)
    hf, ha = averages(h, match["home_team_id"])
    af, aa = averages(a, match["away_team_id"])
    home_lambda, away_lambda = poisson_rates(hf, ha, af, aa)
    def poisson(k, rate):
        return exp(-rate)*rate**k/factorial(k)
    # Include all scores 0..15; normalize the negligible truncated tail.
    matrix = [(i,j,poisson(i,home_lambda)*poisson(j,away_lambda))
              for i in range(16) for j in range(16)]
    total = sum(p for _,_,p in matrix)
    probs = {
        "home": sum(p for i,j,p in matrix if i>j)/total,
        "draw": sum(p for i,j,p in matrix if i==j)/total,
        "away": sum(p for i,j,p in matrix if i<j)/total,
    }
    score = max(matrix, key=lambda item:item[2])
    return {"match_id":match_id,"available":True,"model_version":POISSON_MODEL,
            "probabilities":{k:round(v,4) for k,v in probs.items()},
            "expected_goals":{"home":round(home_lambda,2),"away":round(away_lambda,2)},
            "most_likely_score":{"home":score[0],"away":score[1]},
            "samples":{"home":len(h),"away":len(a)},
            "disclaimer":"Experimental estimate, not calibrated or validated; historical data may be incomplete."}


def _as_datetime(value):
    """SQLite returns timestamps as text; Postgres returns datetimes."""
    from datetime import datetime, timezone
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _elo_forecast(c, match):
    """Experimental Elo win probability from earlier stored results of the same sport."""
    from datetime import timedelta
    match_id, sport = match["id"], match["sport"]
    if not match["home_team_id"] or not match["away_team_id"]:
        raise HTTPException(422, "team identifiers unavailable")
    params = team_elo.PARAMS[sport]
    kickoff = _as_datetime(match["start_time"])
    # Two seasons of history is enough for Elo to settle and keeps the replay small.
    rows = c.execute(text("""
        SELECT home_team_id, away_team_id, home_score, away_score, start_time
        FROM matches
        WHERE sport_id = :sport_id AND start_time < :kickoff AND start_time >= :since AND id <> :id
          AND status IN ('FT','AET','PEN')
          AND home_score IS NOT NULL AND away_score IS NOT NULL
          AND home_team_id IS NOT NULL AND away_team_id IS NOT NULL
        ORDER BY start_time, id LIMIT 6000
    """), {"sport_id": match["sport_id"], "kickoff": match["start_time"],
           "since": kickoff - timedelta(days=800), "id": match_id}).mappings().all()
    games = [{"home": r["home_team_id"], "away": r["away_team_id"], "home_score": r["home_score"],
              "away_score": r["away_score"], "start_time": _as_datetime(r["start_time"])} for r in rows]
    ratings, played = team_elo.run_ratings(games, params, as_of=kickoff)
    samples = {"home": played.get(match["home_team_id"], 0), "away": played.get(match["away_team_id"], 0)}
    if min(samples.values()) < params.min_games:
        return {"match_id": match_id, "available": False, "sport": sport,
                "reason": f"At least {params.min_games} completed prior games per team are required",
                "samples": samples}
    p_home, p_away, r_home, r_away = team_elo.predict(ratings, match["home_team_id"], match["away_team_id"], params)
    return {"match_id": match_id, "available": True, "sport": sport,
            "model_version": team_elo.MODEL_VERSION[sport],
            # Final winner including overtime/shootout; ties are not modelled.
            "probabilities": {"home": round(p_home, 4), "draw": 0.0, "away": round(p_away, 4)},
            "ratings": {"home": round(r_home, 1), "away": round(r_away, 1),
                        "home_advantage": params.home_advantage},
            "samples": samples,
            "method": "Elo ratings from earlier stored results of this sport; final result including overtime.",
            "disclaimer": "Experimental estimate, not calibrated or validated; historical data may be incomplete."}


@router.get("/forecasts/upcoming")
def upcoming_forecasts(league_provider_id: str = "fd:2013", limit: int = 10):
    """Small, bounded preview for the WordPress match board."""
    from fastapi import Query
    if not 1 <= limit <= 20:
        raise HTTPException(422, "limit must be between 1 and 20")
    with engine.connect() as c:
        fixtures = c.execute(text("""
            SELECT m.id, m.start_time, ht.name AS home_team, at.name AS away_team
            FROM matches m
            JOIN leagues l ON l.id = m.league_id
            JOIN teams ht ON ht.id = m.home_team_id
            JOIN teams at ON at.id = m.away_team_id
            WHERE l.provider_league_id = :league
              AND m.start_time > NOW()
              AND m.status NOT IN ('FT','AET','PEN')
            ORDER BY m.start_time, m.id LIMIT :limit
        """), {"league":league_provider_id, "limit":limit}).mappings().all()
    items = []
    for fixture in fixtures:
        result = forecast(fixture["id"])
        f_dict = dict(fixture)
        entry = {"match": f_dict, "forecast": result}
        try:
            from routers.shorts_router import build_wp_shorts_cta_html, build_shorts_deeplink_url
            mid_wp = f"fd:{f_dict['id']}"
            h_wp = str(f_dict.get("home_team") or "")
            a_wp = str(f_dict.get("away_team") or "")
            entry["shorts_deeplink"] = build_shorts_deeplink_url(
                match_id=mid_wp, league=league_provider_id, home_team=h_wp, away_team=a_wp
            )
            entry["shorts_cta_html"] = build_wp_shorts_cta_html(
                mid_wp, h_wp, a_wp, league=league_provider_id
            )
        except Exception:
            pass
        items.append(entry)
    return {"league_provider_id":league_provider_id, "items":items,
            "total":len(items), "note":"Experimental predictions; not validated or calibrated."}
