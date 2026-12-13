"""GET /v1/leaders/{code}: NBA / NHL / NFL season stat leaders (ESPN, 2026-12-13).

Three categories per league, ten players each, ESPN's values as displayed (per-game averages
for the NBA, season totals for the NHL and NFL). Equal values share a rank. Nothing computed.
"""
from __future__ import annotations

import html
import threading
import time

import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/v1/leaders", tags=["leaders"])

HOSTS = ("https://site.api.espn.com", "https://site.web.api.espn.com")
TIMEOUT = 8.0
TTL = 30 * 60
TOP = 10
LEAGUES = {
    "nba": ("basketball/nba", (("pointsPerGame", "득점", "경기당 득점"), ("reboundsPerGame", "리바운드", "경기당 리바운드"),
                               ("assistsPerGame", "어시스트", "경기당 어시스트"))),
    "nhl": ("hockey/nhl", (("goals", "골", "골"), ("assists", "어시스트", "어시스트"), ("points", "포인트", "포인트"))),
    "nfl": ("football/nfl", (("passingYards", "패싱 야드", "패싱 야드"), ("rushingYards", "러싱 야드", "러싱 야드"),
                             ("receivingYards", "리시빙 야드", "리시빙 야드"))),
}
_CACHE: dict = {}
_LOCK = threading.Lock()


def slim(code: str, data: dict) -> dict:
    """Wanted categories only; raises ValueError when none has players."""
    _path, wanted = LEAGUES[code]
    cats = {c.get("name"): c for c in ((data.get("leaders") or {}).get("categories") or [])}
    out = []
    for key, label, title in wanted:
        rows, rank, prev = [], 0, None
        for i, l in enumerate((cats.get(key) or {}).get("leaders") or []):
            name = (l.get("athlete") or {}).get("displayName")
            team = (l.get("team") or {}).get("displayName")
            value = l.get("displayValue")
            if not name or not team or value in (None, ""):
                continue
            value = str(value)
            if value != prev:
                rank, prev = i + 1, value
            if rank > TOP:
                break
            rows.append({"rank": rank, "player": name, "team": team, "value": value})
        if rows:
            out.append({"key": key, "label": label, "title": title, "rows": rows})
    if not out:
        raise ValueError("no leaders")
    season = (data.get("requestedSeason") or {}).get("displayName") or None
    return {"league": code, "season": season, "categories": out, "source": "ESPN"}


def _fetch(path: str) -> dict:
    last: Exception | None = None
    for host in HOSTS:
        try:
            with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "SportIQ-Collector/1.0"}) as c:
                r = c.get(f"{host}/apis/site/v3/sports/{path}/leaders", params={"limit": TOP})
            if r.status_code == 200:
                return r.json()
            last = ValueError(f"HTTP {r.status_code}")
        except (httpx.HTTPError, ValueError) as e:
            last = e
    raise last or ValueError("no host")


@router.get("/{code}")
def us_leaders(code: str):
    if code not in LEAGUES:
        raise HTTPException(status_code=404, detail="league not covered")
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(code)
    if hit and hit[0] > now:
        return hit[1]
    try:
        d = slim(code, _fetch(LEAGUES[code][0]))
    except Exception:
        if hit:
            return hit[1]
        raise HTTPException(status_code=502, detail="ESPN leaders unavailable") from None
    with _LOCK:
        _CACHE[code] = (now + TTL, d)
    return d


def leaders_html(code: str, team_name) -> str:
    """기록 순위 section for billnojay /standings/<code>; '' when not covered or unavailable."""
    if code not in LEAGUES:
        return ""
    try:
        d = us_leaders(code)
    except Exception:
        return ""
    e = html.escape
    parts = []
    for c in d["categories"]:
        trs = "".join(f'<tr><td>{r["rank"]}</td><td>{e(r["player"])}</td><td>{e(team_name(r["team"]))}</td>'
                      f'<td class="num">{e(r["value"])}</td></tr>' for r in c["rows"])
        parts.append(f"<h3>{e(c['title'])}</h3><div class='tbl-scroll st-tbl'><table><thead><tr><th>순위</th><th>선수</th>"
                     f"<th>팀</th><th class=\"num\">{e(c['label'])}</th></tr></thead><tbody>{trs}</tbody></table></div>")
    per_game = "NBA는 경기당 평균, " if code == "nba" else ""
    season = f" ({e(d['season'])})" if d.get("season") else ""
    return ("<h2>선수 기록 순위</h2>" + "".join(parts)
            + f'<p class="note">데이터: ESPN 시즌 기록{season}. {per_game}같은 기록은 같은 순위이고, 선수 이름은 영문 표기입니다.</p>')
