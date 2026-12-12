"""NFL game detail from ESPN's public game summary, slimmed for ZYNK match pages (2026-12-12).

GET /v1/matches/{id}/nfl: quarter scores, team stats (this game once it has started, season per-game
averages before), each team's leaders, the week, and both teams' division tables.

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


def slim_summary(data: dict) -> dict:
    """The parts of an ESPN NFL summary a match page shows; raises ValueError on an unexpected shape."""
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
        for key, label in LEADERS:
            top = ((cats.get(key) or {}).get("leaders") or [None])[0]
            if top and (top.get("athlete") or {}).get("displayName") and top.get("displayValue"):
                leaders.append({"side": side, "category": label, "player": top["athlete"]["displayName"],
                                "line": str(top["displayValue"])})

    divisions = []
    for g in (data.get("standings") or {}).get("groups") or []:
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


def _fetch(event_id: str):
    with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "SportIQ-Collector/1.0"}) as c:
        r = c.get(SUMMARY_URL, params={"event": event_id})
    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code}")
    return r.json()


@router.get("/{match_id}/nfl")
def nfl_detail(match_id: int):
    with engine.connect() as c:
        row = c.execute(text(
            "SELECT m.provider_match_id FROM matches m JOIN sports s ON s.id=m.sport_id "
            "WHERE m.id=:id AND s.code='american_football'"), {"id": match_id}).mappings().first()
    pid = str((row or {}).get("provider_match_id") or "")
    if not pid.startswith("espn:") or not pid[5:].isdigit():
        raise HTTPException(404, "not an ESPN NFL game")
    event_id = pid[5:]
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(event_id)
    if hit and hit[0] > now:
        return hit[1]
    try:
        out = slim_summary(_fetch(event_id))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
        if hit:  # an older copy beats an error page
            return hit[1]
        raise HTTPException(502, f"ESPN summary unavailable: {type(exc).__name__}") from None
    with _LOCK:
        _CACHE[event_id] = (now + _ttl(out["state"]), out)
        if len(_CACHE) > 500:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:100]:
                _CACHE.pop(k, None)
    return out
