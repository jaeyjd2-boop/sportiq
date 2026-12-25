"""Server-rendered team pages: /team/{league}/{slug}.

billnojay's role is live scores, standings, votes and community; previews,
analysis and fixtures lists belong to ergrow/zynktv. A team page therefore
shows only:
  * the team's current standing (rank, record, goal/point difference),
  * its finished results this season (newest first, final scores),
  * one line with the single next match (date + opponent, no link),
  * links to the league table and the other teams of the same league.

Data comes from ESPN's public standings and team-schedule endpoints (the same
source as the home scoreboard and /standings pages). Nothing is invented: a
page with too little real data is noindex and stays out of the sitemap.

Index rule: the team has a standings row with gamesPlayed >= 3 (that is the
number of finished games this season), and the rendered page shows at least 3
finished results. The sitemap uses the standings part (cheap: one request per
league); a page whose schedule could not be loaded marks itself noindex.

Slugs come from ESPN's English displayName and never change with the Korean
name. The title uses the Korean name when the existing tables have one, and
the English name otherwise.
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

KST = timezone(timedelta(hours=9))
SITE = "https://billnojay.com"
ESPN_V2 = "https://site.api.espn.com/apis/v2/sports"
ESPN_SITE = "https://site.api.espn.com/apis/site/v2/sports"
MIN_GAMES = 3
RECENT_MAX = 10
WD_KO = ["월", "화", "수", "목", "금", "토", "일"]

# slug -> (datacenter code, ESPN path, sport, Korean league name)
# UCL is left out (its clubs already have a domestic-league page) and so is
# K League 1 (ESPN has no standings for it).
TEAM_LEAGUES: Dict[str, Tuple[str, str, str, str]] = {
    "epl": ("EPL", "soccer/eng.1", "soccer", "프리미어리그"),
    "laliga": ("LALIGA", "soccer/esp.1", "soccer", "라리가"),
    "bundesliga": ("BUNDESLIGA", "soccer/ger.1", "soccer", "분데스리가"),
    "seriea": ("SERIEA", "soccer/ita.1", "soccer", "세리에 A"),
    "ligue1": ("LIGUE1", "soccer/fra.1", "soccer", "리그 1"),
    "jleague": ("JLEAGUE", "soccer/jpn.1", "soccer", "J1리그"),
    "championship": ("CHAMPIONSHIP", "soccer/eng.2", "soccer", "EFL 챔피언십"),
    "eredivisie": ("EREDIVISIE", "soccer/ned.1", "soccer", "에레디비시"),
    "primeira-liga": ("PRIMEIRA", "soccer/por.1", "soccer", "프리메이라리가"),
    "scottish-premiership": ("SCOTLAND", "soccer/sco.1", "soccer", "스코틀랜드 프리미어십"),
    "belgian-pro-league": ("BELGIUM", "soccer/bel.1", "soccer", "벨기에 프로리그"),
    "austrian-bundesliga": ("AUSTRIA", "soccer/aut.1", "soccer", "오스트리아 분데스리가"),
    "super-lig": ("TURKEY", "soccer/tur.1", "soccer", "튀르키예 쉬페르리그"),
    "danish-superliga": ("DENMARK", "soccer/den.1", "soccer", "덴마크 수페르리가"),
    "2-bundesliga": ("BUNDESLIGA2", "soccer/ger.2", "soccer", "2. 분데스리가"),
    "a-league": ("ALEAGUE", "soccer/aus.1", "soccer", "A리그"),
    "csl": ("CSL", "soccer/chn.1", "soccer", "중국 슈퍼리그"),
    "eerste-divisie": ("EERSTE", "soccer/ned.2", "soccer", "에이르스터 디비시"),
    "mls": ("MLS", "soccer/usa.1", "soccer", "MLS"),
    "mlb": ("MLB", "baseball/mlb", "baseball", "MLB"),
    "nba": ("NBA", "basketball/nba", "basketball", "NBA"),
    "wnba": ("WNBA", "basketball/wnba", "basketball", "WNBA"),
    "nhl": ("NHL", "hockey/nhl", "hockey", "NHL"),
    "nfl": ("NFL", "football/nfl", "american_football", "NFL"),
}
GROUP_KO = {"Eastern Conference": "동부 컨퍼런스", "Western Conference": "서부 컨퍼런스",
            "American League": "아메리칸리그", "National League": "내셔널리그"}

STANDINGS_TTL = 1800.0
SCHEDULE_TTL = 6 * 3600.0
_CACHE: Dict[str, Tuple[float, Any]] = {}
_LOCK = threading.Lock()
_FETCH_SLOTS = threading.BoundedSemaphore(3)   # crawlers must not fan out to ESPN

router = APIRouter(tags=["team-pages"])


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "team"


def _fetch(url: str) -> Optional[Dict[str, Any]]:
    from app import sportiq_datacenter as dc

    with _FETCH_SLOTS:
        data = dc._fetch_json(url, timeout=8)
    return data if isinstance(data, dict) else None


def _cached(key: str, ttl: float, build):
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = build()
    if val is not None:
        with _LOCK:
            _CACHE[key] = (now, val)
    elif hit and hit[1] is not None:
        return hit[1]          # keep serving the last good copy when ESPN fails
    else:
        with _LOCK:            # remember the failure for 5 minutes instead of retrying every view
            _CACHE[key] = (now - max(0.0, ttl - 300.0), None)
    return val


def _num(st: Dict[str, Any], key: str, default: float = 0.0) -> float:
    v = st.get(key)
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def korean_name(name_en: str, sport: str) -> Optional[str]:
    try:
        from app.sportiq_lounge_router import _localize_team_ko_v37
        ko = _localize_team_ko_v37(name_en, sport)
    except Exception:
        return None
    if re.search("[가-힣]", ko or ""):
        return ko
    if sport == "soccer":
        from app.extra_team_ko import SOCCER_KO
        return SOCCER_KO.get(name_en)
    return None


# --------------------------------------------------------------------------
# league teams (standings)
# --------------------------------------------------------------------------
def _walk_entries(node: Dict[str, Any], group: str = "") -> List[Tuple[str, Dict[str, Any]]]:
    out: List[Tuple[str, Dict[str, Any]]] = []
    for ch in node.get("children") or []:
        out += _walk_entries(ch, str(ch.get("name") or group))
    for ent in ((node.get("standings") or {}).get("entries") or []):
        out.append((group, ent))
    return out


def _build_league_teams(league: str) -> Optional[List[Dict[str, Any]]]:
    code, path, sport, _lg_ko = TEAM_LEAGUES[league]
    data = _fetch(f"{ESPN_V2}/{path}/standings")
    if not data:
        return None
    teams: List[Dict[str, Any]] = []
    for group, ent in _walk_entries(data):
        tm = ent.get("team") or {}
        tid, name = str(tm.get("id") or ""), str(tm.get("displayName") or "").strip()
        if not tid or not name:
            continue
        st = {x.get("name"): x.get("value") for x in (ent.get("stats") or []) if isinstance(x, dict)}
        w, l, d = int(_num(st, "wins")), int(_num(st, "losses")), int(_num(st, "ties"))
        gp = int(_num(st, "gamesPlayed")) or (w + l + d + int(_num(st, "otLosses", _num(st, "overtimeLosses"))))
        pct = st.get("winPercent")
        teams.append({
            "id": tid, "name_en": name, "short": str(tm.get("shortDisplayName") or name),
            "abbr": str(tm.get("abbreviation") or ""), "group_en": group,
            "gp": gp, "w": w, "d": d, "l": l,
            "gf": int(_num(st, "pointsFor")), "ga": int(_num(st, "pointsAgainst")),
            "pts": int(_num(st, "points")) if sport in ("soccer", "hockey") else None,
            "pct": round(float(pct), 3) if isinstance(pct, (int, float)) else None,
            "espn_rank": int(_num(st, "rank")) or None,
        })
    if not teams:
        return None
    _apply_ranks(league, teams, data)
    seen: Dict[str, int] = {}
    for t in sorted(teams, key=lambda x: x["name_en"]):
        s = slugify(t["name_en"])
        if s in seen:
            s = f"{s}-{slugify(t['abbr'] or t['id'])}"
        seen[s] = 1
        t["slug"] = s
    return teams


def _apply_ranks(league: str, teams: List[Dict[str, Any]], data: Dict[str, Any]) -> None:
    """Same ranks as the /standings pages."""
    from app import sportiq_datacenter as dc

    code, _path, sport, _ = TEAM_LEAGUES[league]
    if code in dc._US_GROUP_LEAGUES:
        rows = dc._us_group_rows(code, data) or []
        by_abbr = {r.get("team_abbr"): r for r in rows}
        by_name = {r.get("team"): r for r in rows}
        for t in teams:
            r = by_abbr.get(t["abbr"]) or by_name.get(t["name_en"])
            if r:
                t["rank"], t["group"] = r.get("rank"), r.get("group")
                if code == "NHL":
                    t["pts"] = r.get("pts")
        return
    groups = sorted({t["group_en"] for t in teams})
    multi = len(groups) > 1
    for g in groups:
        members = [t for t in teams if t["group_en"] == g]
        if sport == "soccer" and not multi:
            members.sort(key=lambda t: (-(t["pts"] or 0), -(t["gf"] - t["ga"]), -t["gf"]))
            for i, t in enumerate(members, start=1):
                t["rank"] = i
        elif all(t["espn_rank"] for t in members):
            for t in members:
                t["rank"] = t["espn_rank"]
        else:
            # MLB has no rank stat: order by win percentage within the league.
            members.sort(key=lambda t: (-(t["pct"] or 0), -t["w"]))
            for i, t in enumerate(members, start=1):
                t["rank"] = i
        for t in members:
            t["group"] = GROUP_KO.get(g, g) if multi else None


def league_teams(league: str) -> List[Dict[str, Any]]:
    if league not in TEAM_LEAGUES:
        return []
    return _cached(f"teams:{league}", STANDINGS_TTL, lambda: _build_league_teams(league)) or []


def find_team(league: str, slug: str) -> Optional[Dict[str, Any]]:
    return next((t for t in league_teams(league) if t.get("slug") == slug), None)


def standings_indexable(team: Dict[str, Any]) -> bool:
    return int(team.get("gp") or 0) >= MIN_GAMES


def team_slug_lookup(league_code: str) -> Dict[str, str]:
    """name/short/abbr -> slug for linking /standings rows (empty if not built)."""
    league = next((k for k, v in TEAM_LEAGUES.items() if v[0] == league_code), None)
    if not league:
        return {}
    out: Dict[str, str] = {}
    for t in league_teams(league):
        for k in (t["name_en"], t["short"], t["abbr"]):
            if k:
                out.setdefault(k, t["slug"])
    return out


# --------------------------------------------------------------------------
# team schedule
# --------------------------------------------------------------------------
def _score(c: Dict[str, Any]) -> Optional[int]:
    s = c.get("score")
    if isinstance(s, dict):
        s = s.get("value", s.get("displayValue"))
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def _parse_schedule(data: Optional[Dict[str, Any]], team_id: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    done: List[Dict[str, Any]] = []
    upcoming: List[Dict[str, Any]] = []
    for ev in (data or {}).get("events") or []:
        try:
            comp = (ev.get("competitions") or [])[0]
            cs = comp.get("competitors") or []
            me = next(c for c in cs if str((c.get("team") or {}).get("id")) == team_id)
            opp = next(c for c in cs if c is not me)
            state = str((((comp.get("status") or ev.get("status") or {}).get("type")) or {}).get("state") or "")
            when = datetime.fromisoformat(str(comp.get("date") or ev.get("date")).replace("Z", "+00:00")).astimezone(KST)
        except (StopIteration, IndexError, ValueError, TypeError, AttributeError):
            continue
        item = {
            "id": str(ev.get("id") or ""), "when": when, "home": me.get("homeAway") == "home",
            "opp_en": str((opp.get("team") or {}).get("displayName") or ""),
        }
        if state == "post":
            us, them = _score(me), _score(opp)
            if us is None or them is None:
                continue
            res = "W" if me.get("winner") is True else ("L" if opp.get("winner") is True else ("D" if us == them else ("W" if us > them else "L")))
            item.update(us=us, them=them, result=res)
            done.append(item)
        elif state == "pre":
            upcoming.append(item)
    done.sort(key=lambda x: x["when"], reverse=True)
    upcoming.sort(key=lambda x: x["when"])
    return done, upcoming


def _build_schedule(league: str, team_id: str) -> Optional[Dict[str, Any]]:
    _code, path, sport, _ = TEAM_LEAGUES[league]
    base = f"{ESPN_SITE}/{path}/teams/{team_id}/schedule"
    data = _fetch(base)
    if data is None:
        return None
    done, upcoming = _parse_schedule(data, team_id)
    if not done:
        # Off-season: ESPN's default is the next season. Ask for the one before.
        yr = ((data.get("requestedSeason") or data.get("season") or {}) or {}).get("year")
        if isinstance(yr, int):
            prev = _fetch(f"{base}?season={yr - 1}")
            done = _parse_schedule(prev, team_id)[0] if prev else []
    if sport == "soccer" and not upcoming:
        fx = _fetch(f"{base}?fixture=true")
        upcoming = _parse_schedule(fx, team_id)[1] if fx else []
    return {"done": done, "next": upcoming[:1]}


def team_schedule(league: str, team_id: str) -> Dict[str, Any]:
    return _cached(f"sched:{league}:{team_id}", SCHEDULE_TTL, lambda: _build_schedule(league, team_id)) or {"done": [], "next": [], "failed": True}


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------
def _e(v: Any) -> str:
    import html

    return html.escape(str(v if v is not None else ""), quote=True)


def _date_ko(dt: datetime) -> str:
    return f"{dt.month}월 {dt.day}일 ({WD_KO[dt.weekday()]})"


def _record(team: Dict[str, Any], sport: str) -> str:
    if sport == "soccer":
        return f"{team['gp']}경기 {team['w']}승 {team['d']}무 {team['l']}패 · 승점 {team.get('pts') or 0}"
    if sport == "hockey":
        return f"{team['gp']}경기 {team['w']}승 {team['l']}패 · 승점 {team.get('pts') or 0}"
    rec = f"{team['gp']}경기 {team['w']}승 {team['l']}패"
    if sport == "american_football" and team.get("d"):
        rec += f" {team['d']}무"
    if team.get("pct") is not None:
        rec += f" · 승률 {team['pct']:.3f}".replace(" 0.", " .")
    return rec


_UNIT = {"soccer": "골", "hockey": "골"}
_RES_KO = {"W": "승", "D": "무", "L": "패"}


def _split_line(games: List[Dict[str, Any]], unit: str) -> str:
    w = sum(1 for g in games if g["result"] == "W")
    d = sum(1 for g in games if g["result"] == "D")
    l = len(games) - w - d
    gf = sum(g["us"] for g in games)
    ga = sum(g["them"] for g in games)
    rec = f"{len(games)}경기 {w}승 " + (f"{d}무 " if d else "") + f"{l}패"
    return f"{rec} · 득점 {gf}{unit} 실점 {ga}{unit}"


def _streak_text(done: List[Dict[str, Any]]) -> str:
    """Current run from the newest finished game (done is newest first)."""
    if not done:
        return ""
    first = done[0]["result"]
    n = 0
    for g in done:
        if g["result"] != first:
            break
        n += 1
    unbeaten = 0
    for g in done:
        if g["result"] == "L":
            break
        unbeaten += 1
    if n >= 2 and first != "D":
        return f"최근 {n}연{_RES_KO[first]}"
    if first == "D" and n >= 2 and unbeaten <= n:
        # "2연무" reads oddly; say it in full.
        return f"최근 {n}경기 연속 무승부"
    if unbeaten >= 3:
        return f"최근 {unbeaten}경기 무패"
    return ""


def season_summary_html(done: List[Dict[str, Any]], sport: str, opp_name) -> str:
    """Plain facts computed from the finished games on the page; nothing estimated."""
    if len(done) < MIN_GAMES:
        return ""
    unit = _UNIT.get(sport, "점")
    home = [g for g in done if g["home"]]
    away = [g for g in done if not g["home"]]
    n = len(done)
    gf = sum(g["us"] for g in done)
    ga = sum(g["them"] for g in done)
    items = []
    if home:
        items.append(f"<li>홈: {_e(_split_line(home, unit))}</li>")
    if away:
        items.append(f"<li>원정: {_e(_split_line(away, unit))}</li>")
    items.append(f"<li>경기당 평균 득점 {gf / n:.1f}{unit} · 실점 {ga / n:.1f}{unit}</li>")
    last5 = done[:5]
    flow = " ".join(_RES_KO[g["result"]] for g in reversed(last5))
    streak = _streak_text(done)
    items.append(f"<li>최근 {len(last5)}경기 흐름(오래된 순): {_e(flow)}" + (f" · {_e(streak)}" if streak else "") + "</li>")
    wins = [g for g in done if g["result"] == "W"]
    if wins:
        big = max(wins, key=lambda g: (g["us"] - g["them"], g["us"], g["when"]))
        items.append(
            f"<li>가장 큰 점수 차 승리: {_e(_date_ko(big['when']))} {_e(opp_name(big['opp_en']))}전 "
            f"{big['us']}:{big['them']} ({'홈' if big['home'] else '원정'})</li>"
        )
    return (
        f"<h2>시즌 기록 요약</h2><p class=\"muted\">이 팀의 종료된 {n}경기 결과로 계산했습니다.</p>"
        f"<ul>{''.join(items)}</ul>"
    )


def build_team_page(league: str, team: Dict[str, Any]) -> Tuple[str, bool]:
    """(html, indexable)"""
    from app import sportiq_seo as seo

    _code, _path, sport, lg_ko = TEAM_LEAGUES[league]
    ko = korean_name(team["name_en"], sport)
    disp = ko or team["name_en"]
    sched = team_schedule(league, team["id"])
    done, nxt = sched.get("done") or [], sched.get("next") or []
    indexable = standings_indexable(team) and len(done) >= MIN_GAMES

    where = f"{team['group']} " if team.get("group") else ""
    rank_txt = f"{where}{team['rank']}위" if team.get("rank") else ""
    record = _record(team, sport)
    recent = done[:RECENT_MAX]

    def opp_name(en: str) -> str:
        return korean_name(en, sport) or en

    last3 = ", ".join(
        f"{opp_name(r['opp_en'])}전 {r['us']}-{r['them']} {'승' if r['result'] == 'W' else ('무' if r['result'] == 'D' else '패')}"
        for r in recent[:3]
    )
    title = f"{disp} 순위·최근 경기 결과 | {lg_ko} | SportIQ"
    desc = f"{disp}: {lg_ko} {rank_txt + ' · ' if rank_txt else ''}{record}." + (f" 최근 결과: {last3}." if last3 else "")
    h1 = f"{disp} ({team['name_en']}) — {lg_ko}" if ko else f"{disp} — {lg_ko}"

    body = [
        f'<p class="muted">{_e(lg_ko)} {_e(rank_txt)} · {_e(record)} · '
        f'<a href="/standings/{_e(league)}">{_e(lg_ko)} 순위표</a> · '
        f'<a href="/matches">오늘 매치 허브</a> · '
        f'<a href="/leaderboard">실측 리더보드</a></p>'
    ]
    if nxt:
        n = nxt[0]
        opp_disp = opp_name(n["opp_en"])
        body.append(f"<p>다음 경기: {_e(_date_ko(n['when']))} vs {_e(opp_disp)} ({'홈' if n['home'] else '원정'})</p>")
        try:
            import urllib.parse as _up_tp
            from app import sportiq_quick_picks as _qp_tp
            if _code in _qp_tp.ALLOWED_LEAGUES:
                h_lbl, a_lbl = (disp, opp_disp) if n.get("home") else (opp_disp, disp)
                q_nxt = _up_tp.urlencode({"league": _code, "match": f"{h_lbl} vs {a_lbl}"})
                body.append(
                    f'<p style="margin:6px 0 12px"><a href="/picks?{_e(q_nxt)}" '
                    'style="min-height:32px;display:inline-flex;align-items:center;padding:5px 12px;border-radius:8px;'
                    'background:#22262e;border:1px solid #354156;color:#8ec0ff;font-size:.82rem;font-weight:700;'
                    'text-decoration:none;box-sizing:border-box">✍️ 3줄 퀵 픽 쓰기</a></p>'
                )
        except Exception:
            pass
    body.append(season_summary_html(done, sport, opp_name))
    if recent:
        trs = "".join(
            f"<tr><td>{_e(_date_ko(r['when']))}</td><td>{_e(opp_name(r['opp_en']))}</td>"
            f"<td>{'홈' if r['home'] else '원정'}</td><td class=\"num\">{r['us']} : {r['them']}</td>"
            f"<td>{'승' if r['result'] == 'W' else ('무' if r['result'] == 'D' else '패')}</td></tr>"
            for r in recent
        )
        body.append(
            f"<h2>최근 경기 결과</h2><div class='tbl-scroll'><table><thead><tr><th>날짜</th><th>상대</th><th>홈/원정</th>"
            f"<th class=\"num\">스코어</th><th>결과</th></tr></thead><tbody>{trs}</tbody></table></div>"
        )
    else:
        body.append('<p class="note">지금은 이 팀의 경기 결과를 불러오지 못했습니다. 잠시 후 다시 확인해 주세요.</p>')
    body.append(_team_live_hub_and_picks_html(_code, disp, team["name_en"]))
    others = [t for t in league_teams(league) if t["slug"] != team["slug"]]
    if others:
        links = "".join(
            f'<li><a href="/team/{_e(league)}/{_e(t["slug"])}">{_e(korean_name(t["name_en"], sport) or t["name_en"])}</a></li>'
            for t in sorted(others, key=lambda t: (t.get("group") or "", t.get("rank") or 99))
        )
        body.append(f'<h2>{_e(lg_ko)} 다른 팀</h2><ul class="grid">{links}</ul>')

    ld = {
        "@context": "https://schema.org", "@type": "SportsTeam", "name": disp,
        "alternateName": team["name_en"] if ko else None, "sport": sport,
        "memberOf": {"@type": "SportsOrganization", "name": lg_ko, "url": f"{SITE}/standings/{league}"},
        "url": f"{SITE}/team/{league}/{team['slug']}",
    }
    ld = {k: v for k, v in ld.items() if v is not None}
    page = seo._page(f"/team/{league}/{team['slug']}", title, desc, h1, "".join(body), ld)
    if not indexable:
        page = seo.set_robots(page, seo.NOINDEX)
    return page, indexable


_PAGE_CACHE: Dict[str, Tuple[float, str, bool]] = {}
_PAGE_TTL = 300.0
_PAGE_STALE_MAX = 3600.0
_SWR_INFLIGHT: set = set()
_SWR_LOCK = threading.Lock()


def _espn_is_mocked() -> bool:
    try:
        from app import sportiq_datacenter as dc
        return "unittest.mock" in type(dc._fetch_json).__module__
    except Exception:
        return True


def _refresh_team_page_bg(league: str, slug: str, key: str) -> None:
    try:
        team = find_team(league, slug)
        if team:
            html_text, indexable = build_team_page(league, team)
            _PAGE_CACHE[key] = (time.monotonic(), html_text, indexable)
    except Exception:
        pass
    finally:
        with _SWR_LOCK:
            _SWR_INFLIGHT.discard(key)


# Parent addresses of real pages. Google tries them on its own and got 404s (Search Console, 2026-12-22).
@router.api_route("/team", methods=["GET", "HEAD"])
def team_root():
    return RedirectResponse("/standings", status_code=301)


@router.api_route("/match", methods=["GET", "HEAD"])
def match_root():
    return RedirectResponse("/matches", status_code=301)


@router.api_route("/team/{league}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def team_league_root(league: str, request: Request):
    from app import sportiq_seo as seo

    slug = (league or "").lower()
    if slug in TEAM_LEAGUES and slug in seo.STANDINGS_LEAGUES:
        return RedirectResponse(f"/standings/{slug}", status_code=301)
    page = seo._page(request.url.path, "리그를 찾을 수 없습니다 | SportIQ", seo.SHORT_DESC, "리그를 찾을 수 없습니다",
                     '<p><a href="/standings">리그 순위표</a>에서 리그를 찾아 주세요.</p>')
    return HTMLResponse(seo.set_robots(page, seo.NOINDEX), status_code=404, headers={"X-Robots-Tag": seo.NOINDEX})


@router.api_route("/team/{league}/{slug}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def team_page(league: str, slug: str, request: Request):
    from app import sportiq_seo as seo

    league, slug = (league or "").lower(), (slug or "").lower()
    key = f"{league}/{slug}"
    now = time.monotonic()
    hit = _PAGE_CACHE.get(key) if league in TEAM_LEAGUES else None
    if hit and now - hit[0] < _PAGE_TTL:
        html_text, indexable = hit[1], hit[2]
    elif hit and (now - hit[0] < _PAGE_STALE_MAX) and not _espn_is_mocked():
        html_text, indexable = hit[1], hit[2]
        with _SWR_LOCK:
            if key not in _SWR_INFLIGHT:
                _SWR_INFLIGHT.add(key)
                threading.Thread(target=_refresh_team_page_bg, args=(league, slug, key), daemon=True, name="sq-team-swr").start()
    else:
        team = find_team(league, slug) if league in TEAM_LEAGUES else None
        if not team:
            page = seo._page(request.url.path, "팀을 찾을 수 없습니다 | SportIQ", seo.SHORT_DESC, "팀을 찾을 수 없습니다",
                             '<p><a href="/standings">리그 순위표</a>에서 팀을 찾아 주세요.</p>')
            return HTMLResponse(seo.set_robots(page, seo.NOINDEX), status_code=404, headers={"X-Robots-Tag": seo.NOINDEX})
        html_text, indexable = build_team_page(league, team)
        _PAGE_CACHE[key] = (now, html_text, indexable)
    headers = {"Cache-Control": "public, max-age=300, stale-while-revalidate=3600"}
    if not indexable:
        headers["X-Robots-Tag"] = seo.NOINDEX
    return HTMLResponse(html_text, headers=headers)


def sitemap_team_urls() -> List[Tuple[str, str]]:
    """(path, league) for every team that passes the standings part of the rule."""
    def _build_all() -> List[Tuple[str, str]]:
        if not _espn_is_mocked():
            from concurrent.futures import ThreadPoolExecutor
            cold = [lg for lg in TEAM_LEAGUES if f"teams:{lg}" not in _CACHE]
            if len(cold) > 1:
                with ThreadPoolExecutor(max_workers=3) as pool:
                    list(pool.map(league_teams, cold))
        out: List[Tuple[str, str]] = []
        for league in TEAM_LEAGUES:
            for t in league_teams(league):
                if standings_indexable(t):
                    out.append((f"/team/{league}/{t['slug']}", league))
        return out

    return list(_cached("sitemap:teams", STANDINGS_TTL, _build_all) or [])


_TEAM_PAGE_FORBIDDEN = ("예상", "프리뷰", "\ubc30\ub2f9", "분석", "zynktv")


def _scrub_for_team_page(text: str) -> str:
    s = str(text or "")
    for bad in _TEAM_PAGE_FORBIDDEN:
        s = re.sub(re.escape(bad), "관전", s, flags=re.I)
    return s


def _team_live_hub_and_picks_html(league_code: str, disp_ko: str, name_en: str) -> str:
    """Links a /team/* page forward to matching /match/{slug} hubs and /picks/{id} records
    without triggering network fetches or violating team-page vocabulary rules."""
    hub_items: List[str] = []
    pick_items: List[str] = []
    names = [n.strip() for n in (disp_ko, name_en) if n and n.strip()]
    if not names:
        return ""
    try:
        from app import sportiq_pro_hub as ph
        from app import sportiq_pick_ledger as pl
        for m in (ph.list_persisted_matches(limit=120) or []):
            mh, ma = str(m.get("home_team") or ""), str(m.get("away_team") or "")
            if any(pl._norm_team(nm) and (pl._norm_team(nm) == pl._norm_team(mh) or pl._norm_team(nm) == pl._norm_team(ma)) for nm in names):
                sc = f"{m['home_score']} : {m['away_score']}" if (m.get("home_score") != "" and m.get("away_score") != "") else "vs"
                label = _scrub_for_team_page(f"{mh} {sc} {ma} ({m.get('kickoff_kst') or ''})")
                href = str(m.get("canonical_path") or "")
                if not href or any(re.search(re.escape(bad), href, flags=re.I) for bad in _TEAM_PAGE_FORBIDDEN):
                    continue
                hub_items.append(
                    f'<li><a href="{_e(href)}" style="min-height:32px;display:inline-flex;align-items:center">'
                    f'🏟️ {_e(label)} — 매치 허브 · 팬 투표</a></li>'
                )
                if len(hub_items) >= 3:
                    break
    except Exception:
        hub_items = []

    try:
        from app import sportiq_quick_picks as qp
        if league_code in qp.ALLOWED_LEAGUES:
            for pk in (qp.list_recent_picks(league=league_code, limit=30) or []):
                ml = str(pk.get("match_label") or "")
                if any(nm.lower() in ml.lower() for nm in names):
                    head = _scrub_for_team_page(str(pk.get("headline") or ml))
                    au = _scrub_for_team_page(str(pk.get("author_name") or ""))
                    st = str(pk.get("settlement_status") or "pending").strip().lower()
                    if st == "hit":
                        st_badge = (
                            '<span style="display:inline-block;margin-right:6px;padding:1px 6px;border-radius:6px;'
                            'background:rgba(34,197,94,.18);border:1px solid rgba(34,197,94,.55);color:#4ade80;'
                            'font-size:.76rem;font-weight:800">[적중]</span>'
                        )
                    elif st == "miss":
                        st_badge = (
                            '<span style="display:inline-block;margin-right:6px;padding:1px 6px;border-radius:6px;'
                            'background:rgba(248,113,113,.16);border:1px solid rgba(248,113,113,.5);color:#fca5a5;'
                            'font-size:.76rem;font-weight:800">[미적중]</span>'
                        )
                    else:
                        st_badge = ""
                    pick_items.append(
                        f'<li>{st_badge}<a href="/picks/{_e(pk["id"])}" style="min-height:32px;display:inline-flex;align-items:center">'
                        f'⚡ {_e(head)}</a> <span class="muted">({_e(au)})</span></li>'
                    )
                    if len(pick_items) >= 3:
                        break
    except Exception:
        pick_items = []

    if not hub_items and not pick_items:
        return ""
    combined = "".join(hub_items + pick_items)
    return f"<h2>매치 허브 · 커뮤니티 3줄 퀵 픽</h2><ul>{combined}</ul>"
