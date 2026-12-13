"""GET /v1/soccer/leaders/{code}: a league's top scorers and assist leaders (ESPN, 2026-12-13).

ZYNK league pages show them. Numbers are ESPN's season statistics as given (goals or
assists, appearances); nothing is computed. Ties keep ESPN's order and share a rank.
"""
from __future__ import annotations

import threading
import time

import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/v1/soccer", tags=["soccer"])

HOSTS = ("https://site.api.espn.com", "https://site.web.api.espn.com")
TIMEOUT = 8.0
TTL = 30 * 60
TOP = 10
LEAGUES = {
    "epl": "eng.1", "championship": "eng.2", "laliga": "esp.1", "seriea": "ita.1", "bundesliga": "ger.1",
    "ligue1": "fra.1", "eredivisie": "ned.1", "primeira-liga": "por.1", "ucl": "uefa.champions", "brasileirao": "bra.1",
    "scottish-premiership": "sco.1", "belgian-pro-league": "bel.1", "austrian-bundesliga": "aut.1", "super-lig": "tur.1",
    "danish-superliga": "den.1", "2-bundesliga": "ger.2", "a-league": "aus.1", "csl": "chn.1",
    "eerste-divisie": "ned.2",
}
_KINDS = (("goalsLeaders", "goals", "totalGoals"), ("assistsLeaders", "assists", "goalAssists"))
_CACHE: dict = {}
_LOCK = threading.Lock()


def _stat(athlete: dict, name: str):
    for s in athlete.get("statistics") or []:
        if s.get("name") == name and isinstance(s.get("value"), (int, float)):
            return int(s["value"])
    return None


def slim(data: dict) -> dict:
    """Top scorers and assist leaders; raises ValueError when ESPN sends neither list."""
    out = {"season": ((data.get("season") or {}).get("displayName")) or None, "goals": [], "assists": [], "source": "ESPN"}
    by_name = {s.get("name"): s for s in data.get("stats") or []}
    for espn_name, key, stat in _KINDS:
        rows, rank, prev = [], 0, None
        for i, l in enumerate((by_name.get(espn_name) or {}).get("leaders") or []):
            a = l.get("athlete") or {}
            value = l.get("value")
            name = a.get("displayName")
            team = (a.get("team") or {}).get("displayName")
            if not name or not team or not isinstance(value, (int, float)):
                continue
            value = int(value)
            if value != prev:
                rank, prev = i + 1, value
            if rank > TOP:
                break
            rows.append({"rank": rank, "player": name, "team": team, "value": value,
                         "appearances": _stat(a, "appearances")})
        out[key] = rows
    if not out["goals"] and not out["assists"]:
        raise ValueError("no leaders")
    return out


def _fetch(slug: str) -> dict:
    last: Exception | None = None
    for host in HOSTS:
        try:
            with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "SportIQ-Collector/1.0"}) as c:
                r = c.get(f"{host}/apis/site/v2/sports/soccer/{slug}/statistics")
            if r.status_code == 200:
                return r.json()
            last = ValueError(f"HTTP {r.status_code}")
        except (httpx.HTTPError, ValueError) as e:
            last = e
    raise last or ValueError("no host")


@router.get("/leaders/{code}")
def soccer_leaders(code: str):
    slug = LEAGUES.get(code)
    if not slug:
        raise HTTPException(status_code=404, detail="league not covered")
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(code)
    if hit and hit[0] > now:
        return hit[1]
    try:
        d = {"league": code, **slim(_fetch(slug))}
    except Exception:
        if hit:
            return hit[1]
        raise HTTPException(status_code=502, detail="ESPN statistics unavailable") from None
    with _LOCK:
        _CACHE[code] = (now + TTL, d)
    return d


def leaders_html(code: str, team_name) -> str:
    """득점·도움 순위 section for billnojay /standings/<code> pages; '' when not covered or unavailable.

    team_name(espn_name) -> display name (the standings page's own Korean names)."""
    import html

    if code not in LEAGUES:
        return ""
    try:
        d = soccer_leaders(code)
    except Exception:
        return ""
    e = html.escape

    def table(caption: str, unit: str, rows: list) -> str:
        if not rows:
            return ""
        trs = "".join(
            f'<tr><td>{r["rank"]}</td><td>{e(r["player"])}</td><td>{e(team_name(r["team"]))}</td>'
            f'<td class="num">{"" if r.get("appearances") is None else r["appearances"]}</td><td class="num">{r["value"]}</td></tr>'
            for r in rows)
        return (f"<h3>{caption}</h3><div class='tbl-scroll st-tbl'><table><thead><tr><th>순위</th><th>선수</th><th>팀</th>"
                f"<th class=\"num\">경기</th><th class=\"num\">{unit}</th></tr></thead><tbody>{trs}</tbody></table></div>")

    inner = table("득점 순위", "골", d.get("goals") or []) + table("도움 순위", "도움", d.get("assists") or [])
    if not inner:
        return ""
    season = f" ({e(d['season'])})" if d.get("season") else ""
    return ("<h2>득점·도움 순위</h2>" + inner
            + f'<p class="note">데이터: ESPN 시즌 기록{season}. 같은 기록은 같은 순위이고, 선수 이름은 영문 표기입니다.</p>')
