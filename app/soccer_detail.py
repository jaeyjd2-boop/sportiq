"""Football match detail from ESPN's public game summary, for ZYNK match pages (2026-12-12).

GET /v1/matches/{id}/soccer: team stats (possession, shots, corners, cards ...) and the goal/card
timeline with scorers and assists. Top-league matches are stored from football-data.org, so there is no
ESPN id: the ESPN event is found on that league's scoreboard for the kickoff day, and kept only when the
kickoff is within 30 minutes and both team names match. No match -> 404 (nothing is guessed).

Betting is never passed on (odds, pickcenter dropped). Values are ESPN's own; nothing is estimated.
"""
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from app.db import engine

router = APIRouter(prefix="/v1/matches", tags=["soccer"])

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
TIMEOUT = 8.0

# (billnojay league name, country) -> ESPN league slug. Names repeat across countries ("Premier League" is
# also Armenia, Egypt ...; "Bundesliga" also Austria), so the country is part of the key.
LEAGUES = {
    ("Premier League", "England"): "eng.1",
    ("Championship", "England"): "eng.2",
    ("Primera Division", "Spain"): "esp.1",
    ("Serie A", "Italy"): "ita.1",
    ("Serie A", "Brazil"): "bra.1",
    ("Bundesliga", "Germany"): "ger.1",
    ("Ligue 1", "France"): "fra.1",
    ("Eredivisie", "Netherlands"): "ned.1",
    ("Primeira Liga", "Portugal"): "por.1",
    ("J1 League", "Japan"): "jpn.1",
    ("German 2. Bundesliga", "Germany"): "ger.2",
    ("Scottish Premiership", "Scotland"): "sco.1",
    ("Turkish Super Lig", "Turkey"): "tur.1",
    ("Danish Superliga", "Denmark"): "den.1",
    ("Belgian Pro League", "Belgium"): "bel.1",
    ("Austrian Bundesliga", "Austria"): "aut.1",
    ("Australian A-League Men", "Australia"): "aus.1",
    ("Dutch Keuken Kampioen Divisie", "Netherlands"): "ned.2",
    ("MLS", "USA"): "usa.1",
    ("UEFA Champions League", "Europe"): "uefa.champions",
    ("UEFA Champions League", "World"): "uefa.champions",
    ("UEFA Europa League", "World"): "uefa.europa",
    ("UEFA Europa Conference League", "World"): "uefa.europa.conf",
}

STATS = [
    ("possessionPct", "점유율(%)"),
    ("totalShots", "슈팅"),
    ("shotsOnTarget", "유효 슈팅"),
    ("wonCorners", "코너킥"),
    ("foulsCommitted", "파울"),
    ("offsides", "오프사이드"),
    ("yellowCards", "경고"),
    ("redCards", "퇴장"),
    ("saves", "선방"),
]
_GENERIC = {"fc", "afc", "cf", "sc", "ac", "club", "de", "the", "and", "football", "calcio", "cd", "ud", "rc",
            "sv", "vfb", "vfl", "tsg", "fsv", "1", "04", "05", "1899", "1846", "1909", "1913", "ssc", "as", "us",
            "city", "united", "real", "sporting", "athletic", "hotspur", "albion", "wanderers", "town", "county",
            "stade", "olympique", "olympic", "racing", "29", "1901"}
_CACHE: dict = {}
_LOCK = threading.Lock()


def _ttl(state: str) -> int:
    return {"pre": 3600, "in": 120}.get(state, 6 * 3600)


def _words(name: str) -> set:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = s.replace("&", " ").replace("-", " ").replace(".", " ").replace("'", "")
    return {w for w in re.findall(r"[a-z0-9]+", s) if len(w) > 1}


def _tokens(name: str) -> set:
    """Distinctive words; when a name is only common words (Athletic Club) all of them are used."""
    w = _words(name)
    return (w - _GENERIC) or w


def same_team(a: str, b: str) -> bool:
    """A shared distinctive word, or one a prefix of the other (Lyon / Lyonnais, Brest / Brestois)."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    if ta & tb:
        return True
    return any(len(x) >= 4 and len(y) >= 4 and (x.startswith(y) or y.startswith(x)) for x in ta for y in tb)


def find_event(events: list, kickoff: datetime, home: str, away: str):
    """The one scoreboard event with this kickoff (±30 min) and both team names; else None."""
    hits = []
    for e in events or []:
        try:
            when = datetime.fromisoformat(str(e.get("date", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if abs((when - kickoff).total_seconds()) > 30 * 60:
            continue
        comp = (e.get("competitions") or [{}])[0]
        names = {c.get("homeAway"): (c.get("team") or {}).get("displayName", "") for c in comp.get("competitors") or []}
        if same_team(names.get("home", ""), home) and same_team(names.get("away", ""), away):
            hits.append(e)
    return hits[0] if len(hits) == 1 else None


def _event_kind(k: dict) -> str | None:
    t = ((k.get("type") or {}).get("text") or "").lower()
    if k.get("scoringPlay"):
        if "own goal" in t:
            return "own_goal"
        if "penalty" in t:
            return "penalty"
        return "goal"
    if "red card" in t or "second yellow" in t:
        return "red"
    if "yellow card" in t:
        return "yellow"
    return None


def _lineup(data: dict) -> list:
    """Players who took part (started or came on): ESPN athlete id, side, starter."""
    out = []
    for t in data.get("rosters") or []:
        side = t.get("homeAway")
        if side not in ("home", "away"):
            continue
        for p in t.get("roster") or []:
            aid = str((p.get("athlete") or {}).get("id") or "")
            if aid and (p.get("starter") or p.get("subbedIn")):
                out.append({"id": aid, "side": side, "starter": bool(p.get("starter"))})
    return out


def slim_summary(data: dict) -> dict:
    """Team stats and goal/card timeline; raises ValueError on an unexpected shape."""
    comp = (data.get("header") or {}).get("competitions", [None])[0]
    if not isinstance(comp, dict):
        raise ValueError("no competition")
    state = ((comp.get("status") or {}).get("type") or {}).get("state") or "pre"
    sides, by_name = {}, {}
    for c in comp.get("competitors") or []:
        side = c.get("homeAway")
        team = c.get("team") or {}
        if side in ("home", "away"):
            sides[side] = {"abbr": team.get("abbreviation") or "", "name": team.get("displayName") or "", "quarters": []}
            by_name[team.get("displayName") or ""] = side
    if set(sides) != {"home", "away"}:
        raise ValueError("no home/away")

    stats = []
    if state != "pre":
        vals = {}
        for t in (data.get("boxscore") or {}).get("teams") or []:
            side = by_name.get((t.get("team") or {}).get("displayName") or "")
            if side:
                vals[side] = {s.get("name"): s.get("displayValue") for s in t.get("statistics") or [] if s.get("name")}
        for key, label in STATS:
            h, a = vals.get("home", {}).get(key), vals.get("away", {}).get(key)
            if h not in (None, "") and a not in (None, ""):
                stats.append({"key": key, "label": label, "home": str(h), "away": str(a)})
        hp = vals.get("home", {})
        ap = vals.get("away", {})
        if hp.get("accuratePasses") and hp.get("totalPasses") and ap.get("accuratePasses") and ap.get("totalPasses"):
            stats.append({"key": "passes", "label": "패스(성공/시도)",
                          "home": f"{hp['accuratePasses']}/{hp['totalPasses']}", "away": f"{ap['accuratePasses']}/{ap['totalPasses']}"})

    events = []
    for k in data.get("keyEvents") or []:
        kind = _event_kind(k)
        side = by_name.get((k.get("team") or {}).get("displayName") or "")
        people = [((p.get("athlete") or {}).get("displayName"), str((p.get("athlete") or {}).get("id") or "") or None)
                  for p in k.get("participants") or []]
        people = [p for p in people if p[0]]
        minute = (k.get("clock") or {}).get("displayValue") or ""
        if not kind or not side or not people or not minute:
            continue
        # side = the team credited with the event; for an own goal that is the team that gains the goal
        assist = people[1] if kind == "goal" and len(people) > 1 else (None, None)
        events.append({"minute": minute, "kind": kind, "side": side, "player": people[0][0], "player_id": people[0][1],
                       "assist": assist[0], "assist_id": assist[1]})

    return {
        "league": "SOCCER",
        "state": state,
        "home": sides["home"],
        "away": sides["away"],
        "stats_scope": "game",
        "team_stats": stats,
        "events": events,
        "venue": ((data.get("gameInfo") or {}).get("venue") or {}).get("fullName") or None,
        "lineup": _lineup(data),
        "source": "ESPN",
    }


def _get(url: str, **params):
    with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "SportIQ-Collector/1.0"}) as c:
        r = c.get(url, params=params)
    if r.status_code != 200:
        raise ValueError(f"HTTP {r.status_code}")
    return r.json()


def _slug(league: str, country: str) -> str | None:
    return LEAGUES.get((league or "", country or ""))


@router.get("/{match_id}/soccer")
def soccer_detail(match_id: int):
    with engine.connect() as c:
        row = c.execute(text(
            "SELECT l.name AS league, l.country AS country, ht.name AS home, at.name AS away, m.start_time "
            "FROM matches m JOIN sports s ON s.id=m.sport_id LEFT JOIN leagues l ON l.id=m.league_id "
            "LEFT JOIN teams ht ON ht.id=m.home_team_id LEFT JOIN teams at ON at.id=m.away_team_id "
            "WHERE m.id=:id AND s.code='football'"), {"id": match_id}).mappings().first()
    if not row:
        raise HTTPException(404, "not a football match")
    slug = _slug(row["league"], row["country"])
    if not slug or not row["home"] or not row["away"]:
        raise HTTPException(404, "league not covered")
    kick = row["start_time"]
    if isinstance(kick, str):
        kick = datetime.fromisoformat(kick.replace("Z", "+00:00"))
    if kick.tzinfo is None:
        kick = kick.replace(tzinfo=timezone.utc)

    key = f"soccer:{match_id}"
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
    if hit and hit[0] > now:
        if hit[1] is None:
            raise HTTPException(404, "no ESPN match")
        return hit[1]
    try:
        event = None
        for day in {kick.date(), (kick - timedelta(hours=12)).date(), (kick + timedelta(hours=12)).date()}:
            board = _get(f"{BASE}/{slug}/scoreboard", dates=day.strftime("%Y%m%d"))
            event = find_event(board.get("events"), kick, row["home"], row["away"])
            if event:
                break
        out = slim_summary(_get(f"{BASE}/{slug}/summary", event=event["id"])) if event else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError) as exc:
        if hit and hit[1] is not None:
            return hit[1]
        raise HTTPException(502, f"ESPN unavailable: {type(exc).__name__}") from None
    with _LOCK:
        _CACHE[key] = (now + (_ttl(out["state"]) if out else 6 * 3600), out)
        if len(_CACHE) > 800:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:150]:
                _CACHE.pop(k, None)
    if out is None:
        raise HTTPException(404, "no ESPN match")
    return out
