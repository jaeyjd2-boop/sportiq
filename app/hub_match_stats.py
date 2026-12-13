"""'경기 기록' block on billnojay /match/{slug} pages (2026-12-12).

Hub matches keep the live feed's id. Ids of ESPN-fed games look like 'NBA-401937117',
'NHL-…', 'NFL-…' or '<soccer code>-401900859'; for those the ESPN game summary is read
and slimmed by nfl_detail / soccer_detail (odds, predictor and win-probability parts are
never read). Other games (KBL, V-리그, tennis …) draw nothing.
"""
from __future__ import annotations

import html
import re
import threading
import time

import httpx

from app import nfl_detail, soccer_detail
from app.kr_players_ko import KR_PLAYERS

HOSTS = ("https://site.api.espn.com", "https://site.web.api.espn.com")
TIMEOUT = 4.0
_US = {"NFL": "football/nfl", "NBA": "basketball/nba", "NHL": "hockey/nhl"}
_KEY = re.compile(r"([A-Z][A-Z0-9_]*)-(\d{6,})")
_CACHE: dict = {}
_LOCK = threading.Lock()


def espn_ref(match_key: str, sport: str):
    """(league, ESPN path, event id) for an ESPN-fed hub match, else None."""
    m = _KEY.fullmatch(str(match_key or "").strip())
    if not m:
        return None
    code, event = m.groups()
    if code in _US:
        return code, _US[code], event
    if str(sport or "").lower() == "soccer":
        return "SOCCER", "soccer/all", event
    return None


def _fetch(path: str, event: str) -> dict:
    last = None
    for host in HOSTS:
        try:
            with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "SportIQ-Collector/1.0"}) as c:
                r = c.get(f"{host}/apis/site/v2/sports/{path}/summary", params={"event": event})
            if r.status_code == 200:
                return r.json()
            last = ValueError(f"HTTP {r.status_code}")
        except (httpx.HTTPError, ValueError) as e:
            last = e
    raise last or ValueError("no host")


def detail(match_key: str, sport: str):
    ref = espn_ref(match_key, sport)
    if not ref:
        return None
    league, path, event = ref
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(f"{path}:{event}")
    if hit and hit[0] > now:
        return hit[1]
    try:
        data = _fetch(path, event)
        d = soccer_detail.slim_summary(data) if league == "SOCCER" else nfl_detail.slim_summary(data, league)
        ttl = {"pre": 3600, "in": 120}.get(d["state"], 6 * 3600)
    except Exception:
        d, ttl = (hit[1] if hit else None), 600
    with _LOCK:
        _CACHE[f"{path}:{event}"] = (now + ttl, d)
    return d


def _period_labels(league: str, n: int) -> list:
    out = []
    for i in range(n):
        if league == "NHL":
            out.append(f"{i + 1}P" if i < 3 else ("OT" if i == 3 else "SO"))
        else:
            out.append(f"{i + 1}Q" if i < 4 else ("OT" if n == 5 else f"OT{i - 3}"))
    return out


_KIND = {"goal": ("골", "#6cb2ff"), "penalty": ("페널티킥 골", "#6cb2ff"), "own_goal": ("자책골", "#6cb2ff"),
         "yellow": ("경고", "#facc15"), "red": ("퇴장", "#f87171")}
_TH = 'style="padding:6px 8px;color:#9aa4b2;font-weight:700;font-size:.8rem"'
_TH_R = 'style="padding:6px 8px;color:#9aa4b2;font-weight:700;font-size:.8rem;text-align:right"'
_TH_L = 'style="padding:6px 8px;color:#9aa4b2;font-weight:700;font-size:.8rem;text-align:left"'


def render(d: dict, home: str, away: str) -> str:
    """HTML section; '' when there is nothing to show."""
    if not d:
        return ""
    e = html.escape
    league = d.get("league") or ""
    name = {"home": home, "away": away}
    parts = []

    q_h, q_a = d["home"].get("quarters") or [], d["away"].get("quarters") or []
    if q_h and len(q_h) == len(q_a) and league != "SOCCER":
        labels = _period_labels(league, len(q_h))
        title = "피리어드별 점수" if league == "NHL" else "쿼터별 점수"
        head = "".join(f'<th {_TH}>{e(x)}</th>' for x in labels)
        row = lambda side, qs: (f'<tr style="border-top:1px solid #2c3038"><td style="padding:6px 8px;font-weight:700">{e(name[side])}</td>'
                                + "".join(f'<td style="padding:6px 8px;text-align:center">{e(q)}</td>' for q in qs) + "</tr>")
        parts.append(f'<h3 style="font-size:.95rem;margin:12px 0 6px">{title}</h3><div style="overflow-x:auto">'
                     '<table style="width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums">'
                     f'<tr><th {_TH}></th>{head}</tr>{row("home", q_h)}{row("away", q_a)}</table></div>')

    events = d.get("events") or []
    kr = []
    for p in d.get("lineup") or []:
        ko = KR_PLAYERS.get(str(p.get("id") or ""))
        if not ko or any(x[0] == ko for x in kr):
            continue
        g = sum(1 for ev in events if ev.get("kind") in ("goal", "penalty") and ev.get("player_id") == p["id"])
        a = sum(1 for ev in events if ev.get("kind") == "goal" and ev.get("assist_id") == p["id"])
        bits = [name.get(p.get("side"), ""), "선발" if p.get("starter") else "교체"] + ([f"{g}골"] if g else []) + ([f"{a}도움"] if a else [])
        kr.append((ko, " · ".join(b for b in bits if b)))
    if kr:
        chips = "".join(f'<li style="display:inline-block;margin:0 6px 6px 0;padding:5px 10px;border:1px solid #2c3038;border-radius:8px">'
                        f'<b>{e(ko)}</b> <span style="color:#9aa4b2;font-size:.84rem">{e(t)}</span></li>' for ko, t in kr)
        parts.append('<h3 style="font-size:.95rem;margin:12px 0 6px">이 경기에 뛴 해외파 한국 선수</h3>'
                     f'<ul style="list-style:none;margin:0;padding:0">{chips}</ul>')
    if events:
        items = []
        for ev in events:
            label, color = _KIND.get(ev.get("kind"), ("", "#9aa4b2"))
            team = name.get(ev.get("side"), "") + (" 득점" if ev.get("kind") == "own_goal" else "")
            a_ko = KR_PLAYERS.get(str(ev.get("assist_id") or ""))
            assist = f' <span style="color:#9aa4b2;font-size:.82rem">(도움 {e(a_ko or ev["assist"])})</span>' if ev.get("assist") else ""
            p_ko = KR_PLAYERS.get(str(ev.get("player_id") or ""))
            who = f'<b>{e(p_ko)}</b> <span style="color:#9aa4b2;font-size:.82rem">{e(ev.get("player") or "")}</span>' if p_ko else e(ev.get("player") or "")
            items.append(f'<li style="padding:5px 0;border-top:1px solid #2c3038"><span style="display:inline-block;min-width:52px;color:#9aa4b2;font-weight:700">{e(ev.get("minute") or "")}</span>'
                         f'<span style="color:{color};font-weight:700;font-size:.82rem;margin-right:6px">{label}</span>{who}{assist}'
                         f' <span style="color:#9aa4b2;font-size:.82rem">· {e(team)}</span></li>')
        parts.append('<h3 style="font-size:.95rem;margin:12px 0 6px">득점·카드</h3>'
                     f'<ol style="list-style:none;margin:0;padding:0">{"".join(items)}</ol>')

    stats = d.get("team_stats") or []
    if stats:
        title = "팀 기록 비교" if d.get("stats_scope") == "game" else "시즌 팀 기록 (경기당 평균)"
        rows = "".join(f'<tr style="border-top:1px solid #2c3038"><td style="padding:6px 8px;text-align:right;font-weight:800">{e(s["home"])}</td>'
                       f'<td style="padding:6px 8px;text-align:center;color:#9aa4b2;font-size:.84rem">{e(s["label"])}</td>'
                       f'<td style="padding:6px 8px;text-align:left;font-weight:800">{e(s["away"])}</td></tr>' for s in stats)
        parts.append(f'<h3 style="font-size:.95rem;margin:12px 0 6px">{title}</h3>'
                     '<table style="width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums">'
                     f'<tr><th {_TH_R}>{e(home)}</th><th {_TH}></th><th {_TH_L}>{e(away)}</th></tr>{rows}</table>')

    leaders = d.get("leaders") or []
    if leaders:
        title = "양 팀 최고 기록 선수" if d.get("leaders_scope") == "game" else "시즌 팀 내 최고 기록 선수"
        items = "".join(f'<li style="padding:5px 0;border-top:1px solid #2c3038"><span style="color:#9aa4b2;font-size:.82rem">{e(name.get(l["side"], ""))} · {e(l["category"])}</span><br>'
                        f'<strong>{e(l["player"])}</strong> <span style="color:#9aa4b2">{e(l["line"])}</span></li>' for l in leaders)
        parts.append(f'<h3 style="font-size:.95rem;margin:12px 0 6px">{title}</h3><ul style="list-style:none;margin:0;padding:0">{items}</ul>')

    if not parts:
        return ""
    return ('<section class="ph-card" style="margin-top:14px"><h2>경기 기록</h2>' + "".join(parts)
            + '<p class="muted" style="font-size:.8rem;margin-top:10px">데이터: ESPN 경기 요약. 선수 이름은 영문 표기이고, 배당·예측 정보는 싣지 않습니다.</p></section>')


def block_html(match_key: str, sport: str, home: str, away: str) -> str:
    try:
        return render(detail(match_key, sport), home, away)
    except Exception:
        return ""
