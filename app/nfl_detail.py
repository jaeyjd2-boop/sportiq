"""NFL, NBA and NHL game detail from ESPN's public game summary, slimmed for ZYNK match pages (2026-12-12).

GET /v1/matches/{id}/nfl, /nba and /nhl: quarter scores, team stats (this game once it has started, season per-game
averages before), each team's leaders, the week, and (NFL only) both teams' division tables.
NBA and NHL pages already carry conference standings, so they give no division tables.

Betting is never passed on: ESPN's odds, pickcenter, againstTheSpread, predictor and win probability
are dropped here, not filtered later. Values are ESPN's own display strings; nothing is computed or
estimated. A failed or odd response gives 502, never made-up numbers.
"""
import re
import threading
import time

import httpx
from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from app.db import engine

router = APIRouter(prefix="/v1/matches", tags=["nfl"])

SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary"
NBA_SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary"
NHL_SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/summary"
TIMEOUT = 8.0

# (ESPN stat name, Korean label). Only these are passed on, in this order.
GAME_STATS = [
    ("totalYards", "총 전진 야드"),
    ("netPassingYards", "패스 야드"),
    ("rushingYards", "러시 야드"),
    ("firstDowns", "퍼스트 다운"),
    ("thirdDownEff", "3rd 다운 성공"),
    ("fourthDownEff", "4th 다운 성공"),
    ("redZoneAttempts", "레드존 득점"),
    ("turnovers", "턴오버"),
    ("sacksYardsLost", "색 허용(횟수-야드)"),
    ("totalPenaltiesYards", "반칙(횟수-야드)"),
    ("possessionTime", "공격 시간"),
]
SEASON_STATS = [
    ("totalPointsPerGame", "경기당 득점"),
    ("totalPointsPerGameAllowed", "경기당 실점"),
    ("yardsPerGame", "경기당 전진 야드"),
    ("yardsPerGameAllowed", "경기당 허용 야드"),
    ("passingYardsPerGame", "경기당 패스 야드"),
    ("rushingYardsPerGame", "경기당 러시 야드"),
]
LEADERS = [
    ("passingYards", "패스"),
    ("rushingYards", "러시"),
    ("receivingYards", "리시브"),
    ("sacks", "색"),
    ("totalTackles", "태클"),
]
NBA_GAME_STATS = [
    ("fieldGoalsMade-fieldGoalsAttempted", "야투(성공-시도)"),
    ("fieldGoalPct", "야투율(%)"),
    ("threePointFieldGoalsMade-threePointFieldGoalsAttempted", "3점슛(성공-시도)"),
    ("threePointFieldGoalPct", "3점슛 성공률(%)"),
    ("freeThrowsMade-freeThrowsAttempted", "자유투(성공-시도)"),
    ("freeThrowPct", "자유투 성공률(%)"),
    ("totalRebounds", "리바운드"),
    ("offensiveRebounds", "공격 리바운드"),
    ("assists", "어시스트"),
    ("steals", "스틸"),
    ("blocks", "블록"),
    ("totalTurnovers", "턴오버"),
    ("pointsInPaint", "페인트존 득점"),
    ("fastBreakPoints", "속공 득점"),
    ("largestLead", "최대 점수 차 리드"),
]
NBA_SEASON_STATS = [
    ("avgPoints", "경기당 득점"),
    ("avgPointsAgainst", "경기당 실점"),
    ("fieldGoalPct", "야투율(%)"),
    ("threePointFieldGoalPct", "3점슛 성공률(%)"),
    ("avgRebounds", "경기당 리바운드"),
    ("avgAssists", "경기당 어시스트"),
    ("avgTotalTurnovers", "경기당 턴오버"),
    ("Last Ten Games", "최근 10경기(승-패)"),
]
NBA_LEADERS = [
    ("points", "득점"),
    ("rebounds", "리바운드"),
    ("assists", "어시스트"),
    ("pointsPerGame", "경기당 득점"),
    ("reboundsPerGame", "경기당 리바운드"),
    ("assistsPerGame", "경기당 어시스트"),
]
NHL_GAME_STATS = [
    ("shotsTotal", "슈팅"),
    ("powerPlayGoals", "파워플레이 골"),
    ("powerPlayOpportunities", "파워플레이 기회"),
    ("faceoffPercent", "페이스오프 승률(%)"),
    ("hits", "히트"),
    ("blockedShots", "블록샷"),
    ("takeaways", "테이크어웨이"),
    ("giveaways", "기브어웨이"),
    ("penaltyMinutes", "페널티(분)"),
]
NHL_SEASON_STATS = [
    ("avgGoals", "경기당 득점"),
    ("avgGoalsAgainst", "경기당 실점"),
    ("avgShots", "경기당 슈팅"),
    ("avgShotsAgainst", "경기당 허용 슈팅"),
    ("powerPlayPct", "파워플레이 성공률(%)"),
    ("penaltyKillPct", "페널티킬 성공률(%)"),
]
NHL_LEADERS = [
    ("goals", "골"),
    ("assists", "어시스트"),
    ("points", "포인트"),
]
_DIVISION = {"East": "동부", "West": "서부", "North": "북부", "South": "남부"}
_CACHE: dict = {}
_LOCK = threading.Lock()


def _ttl(state: str) -> int:
    return {"pre": 3600, "in": 120}.get(state, 6 * 3600)


def _team_name_from_link(link: str) -> str:
    """'.../name/nyg/new-york-giants' -> 'New York Giants' (standings rows carry only the city)."""
    slug = (link or "").rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[a-z0-9-]+", slug or ""):
        return ""
    return " ".join(w if w[:1].isdigit() else w.capitalize() for w in slug.split("-"))


def _division_label(header: str) -> str:
    m = re.search(r"\b(AFC|NFC) (East|West|North|South)\b", header or "")
    return f"{m.group(1)} {_DIVISION[m.group(2)]}" if m else ""


def slim_summary(data: dict, league: str = "NFL") -> dict:
    """The parts of an ESPN NFL/NBA summary a match page shows; raises ValueError on an unexpected shape."""
    nba = league == "NBA"
    nhl = league == "NHL"
    comp = (data.get("header") or {}).get("competitions", [None])[0]
    if not isinstance(comp, dict):
        raise ValueError("no competition")
    state = ((comp.get("status") or {}).get("type") or {}).get("state") or "pre"
    sides = {}
    for c in comp.get("competitors") or []:
        side = c.get("homeAway")
        if side in ("home", "away"):
            team = c.get("team") or {}
            sides[side] = {
                "abbr": team.get("abbreviation") or "",
                "name": team.get("displayName") or "",
                "quarters": [str(q.get("displayValue")) for q in c.get("linescores") or [] if q.get("displayValue") is not None],
            }
    if set(sides) != {"home", "away"}:
        raise ValueError("no home/away")
    abbr_side = {v["abbr"]: k for k, v in sides.items()}

    game = state != "pre"
    if nhl:
        wanted = NHL_GAME_STATS if game else NHL_SEASON_STATS
    elif nba:
        wanted = NBA_GAME_STATS if game else NBA_SEASON_STATS
    else:
        wanted = GAME_STATS if game else SEASON_STATS
    by_side = {}
    for t in (data.get("boxscore") or {}).get("teams") or []:
        side = t.get("homeAway") or abbr_side.get((t.get("team") or {}).get("abbreviation"))
        if side in sides:
            by_side[side] = {s.get("name"): s.get("displayValue") for s in t.get("statistics") or [] if s.get("name")}
    stats = []
    for key, label in wanted:
        h, a = by_side.get("home", {}).get(key), by_side.get("away", {}).get(key)
        if h not in (None, "") and a not in (None, ""):
            stats.append({"key": key, "label": label, "home": str(h), "away": str(a)})

    leaders = []
    for t in data.get("leaders") or []:
        side = abbr_side.get((t.get("team") or {}).get("abbreviation"))
        if not side:
            continue
        cats = {c.get("name"): c for c in t.get("leaders") or []}
        for key, label in (NHL_LEADERS if nhl else NBA_LEADERS if nba else LEADERS):
            top = ((cats.get(key) or {}).get("leaders") or [None])[0]
            if top and (top.get("athlete") or {}).get("displayName") and top.get("displayValue"):
                leaders.append({"side": side, "category": label, "player": top["athlete"]["displayName"],
                                "line": str(top["displayValue"])})

    divisions = []
    for g in [] if (nba or nhl) else (data.get("standings") or {}).get("groups") or []:
        label = _division_label(g.get("header") or "")
        rows = []
        for e in (g.get("standings") or {}).get("entries") or []:
            st = {s.get("name"): s.get("displayValue") for s in e.get("stats") or []}
            name = _team_name_from_link(e.get("link") or "") or e.get("team") or ""
            if name and st.get("wins") is not None and st.get("losses") is not None:
                rows.append({"team": name, "wins": st["wins"], "losses": st["losses"], "ties": st.get("ties") or "0",
                             "pct": st.get("winPercent") or ""})
        if label and rows:
            divisions.append({"division": label, "teams": rows})

    week = (data.get("header") or {}).get("week")
    season = (data.get("header") or {}).get("season") or {}
    return {
        "league": league,
        "state": state,
        "week": week if isinstance(week, int) else None,
        "season_type": {1: "프리시즌", 2: "정규 시즌", 3: "플레이오프"}.get(season.get("type")),
        "home": sides["home"],
        "away": sides["away"],
        "stats_scope": "game" if game else "season",
        "team_stats": stats,
        "leaders_scope": "game" if game else "season",
        "leaders": leaders,
        "divisions": divisions,
        "source": "ESPN",
    }


def _fetch(event_id: str, url: str = SUMMARY_URL):
    with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "SportIQ-Collector/1.0"}) as c:
        r = c.get(url, params={"event": event_id})
    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code}")
    return r.json()


@router.get("/{match_id}/nfl")
def nfl_detail(match_id: int):
    return _detail(match_id, "NFL")


@router.get("/{match_id}/nba")
def nba_detail(match_id: int):
    return _detail(match_id, "NBA")


@router.get("/{match_id}/nhl")
def nhl_detail(match_id: int):
    return _detail(match_id, "NHL")


_LEAGUE_SQL = {
    "NFL": "s.code='american_football'",
    "NBA": "s.code='basketball' AND l.name='NBA'",
    "NHL": "s.code='hockey' AND l.name='NHL'",
}
_URL = {"NFL": SUMMARY_URL, "NBA": NBA_SUMMARY_URL, "NHL": NHL_SUMMARY_URL}


def _detail(match_id: int, league: str):
    with engine.connect() as c:
        row = c.execute(text(
            "SELECT m.provider_match_id FROM matches m JOIN sports s ON s.id=m.sport_id "
            "JOIN leagues l ON l.id=m.league_id "
            f"WHERE m.id=:id AND {_LEAGUE_SQL[league]}"), {"id": match_id}).mappings().first()
    pid = str((row or {}).get("provider_match_id") or "")
    if not pid.startswith("espn:") or not pid[5:].isdigit():
        raise HTTPException(404, f"not an ESPN {league} game")
    event_id = pid[5:]
    cache_key = f"{league}:{event_id}"
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(cache_key)
    if hit and hit[0] > now:
        return hit[1]
    try:
        out = slim_summary(_fetch(event_id, _URL[league]), league)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
        if hit:  # an older copy beats an error page
            return hit[1]
        raise HTTPException(502, f"ESPN summary unavailable: {type(exc).__name__}") from None
    with _LOCK:
        _CACHE[cache_key] = (now + _ttl(out["state"]), out)
        if len(_CACHE) > 500:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:100]:
                _CACHE.pop(k, None)
    return out
