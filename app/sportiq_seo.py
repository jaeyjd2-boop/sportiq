"""billnojay.com search: shared titles, server-rendered public pages, noindex.

billnojay.com covers live scores, league tables, match-prediction votes and
the community. Analysis and preview articles belong to ergrow, so nothing
here uses "분석" as a search term.

Pages (GET, plain HTML, no JS needed to read them):
  /livescore              today's real (non-sample) matches by league
  /standings              list of league tables
  /standings/<league>     one table, e.g. /standings/epl

Example data is never shown as real: sample matches are skipped, and a sample
or unavailable table renders a notice instead of rows.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs
from typing import Any, Dict, List, Optional, Tuple

KST = timezone(timedelta(hours=9))

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
try:
    from app.sqlite_guard import install_sqlite_guard; install_sqlite_guard()
except Exception:
    pass

SITE = "https://billnojay.com"

HOME_TITLE = "SportIQ 라이브스코어·실시간 스코어 | 리그 순위표·승부예측 투표 커뮤니티"
HOME_H1 = "SportIQ 라이브스코어 · 리그 순위표 · 승부예측 커뮤니티"
TAGLINE = "라이브스코어·순위표·승부예측 커뮤니티"
HOME_DESC = (
    "축구·야구·농구·배구·하키 실시간 라이브스코어와 EPL·K리그·NBA·MLB 리그 순위표, "
    "경기 승부예측 투표와 응원톡 커뮤니티를 가입 없이 이용하세요."
)
SHORT_DESC = "실시간 라이브스코어, 리그 순위표, 승부예측 투표와 응원톡을 가입 없이 보는 스포츠 커뮤니티"
NOINDEX = "noindex, follow"
PUBLIC_REPORT_TITLES: Dict[str, str] = {}

def public_report(post_id: str) -> Optional[Dict[str, str]]:
    title_prefix = PUBLIC_REPORT_TITLES.get(post_id)
    if not title_prefix:
        return None
    from app.sportiq_lounge_router import resolve_post_og_meta_v29

    report = resolve_post_og_meta_v29(post_id)
    if (
        report
        and report["author"] == "SportIQ AI 분석팀"
        and report["title"].startswith(title_prefix)
        and len(report["full_body"].strip()) >= 200
    ):
        return report
    return None


def public_report_response(post_id: str, report: Dict[str, str]) -> HTMLResponse:
    paragraphs = "".join(
        f"<p>{_e(paragraph.strip())}</p>"
        for paragraph in report["full_body"].splitlines()
        if paragraph.strip()
    )
    page = _page(
        f"/?post={post_id}", f'{report["title"]} | SportIQ', report["desc"], report["title"],
        f'<article><p class="muted">{_e(report["author"])}</p>{paragraphs}</article>',
    )
    page = set_robots(page, NOINDEX)
    return HTMLResponse(page, headers={"Cache-Control": "private, no-store", "X-Robots-Tag": NOINDEX})
  
# URL slug -> datacenter league code. ESPN-backed tables only: leagues whose
# table is always an example (KBO, NPB, LCK, V-리그) get no public page.
STANDINGS_LEAGUES: Dict[str, Tuple[str, str]] = {
    "epl": ("EPL", "프리미어리그(EPL)"),
    "laliga": ("LALIGA", "라리가"),
    "bundesliga": ("BUNDESLIGA", "분데스리가"),
    "seriea": ("SERIEA", "세리에 A"),
    "ligue1": ("LIGUE1", "리그 1"),
    "ucl": ("UCL", "UEFA 챔피언스리그"),
    "championship": ("CHAMPIONSHIP", "EFL 챔피언십"),
    "eredivisie": ("EREDIVISIE", "에레디비시"),
    "primeira-liga": ("PRIMEIRA", "프리메이라리가"),
    "kleague": ("KLEAGUE", "K리그1"),
    "kbl": ("KBL", "KBL"),
    "wkbl": ("WKBL", "WKBL"),
    "vleague-men": ("VLEAGUE_M", "V-리그 남자부"),
    "vleague-women": ("VLEAGUE_W", "V-리그 여자부"),
    "jleague": ("JLEAGUE", "J1리그"),
    "mls": ("MLS", "MLS"),
    "mlb": ("MLB", "MLB"),
    "nba": ("NBA", "NBA"),
    "wnba": ("WNBA", "WNBA"),
    "nhl": ("NHL", "NHL"),
    "nfl": ("NFL", "NFL"),
}

PUBLIC_PATHS: List[Tuple[str, str, str]] = (
    [("/livescore", "always", "0.9"), ("/matches", "hourly", "0.8"), ("/leaderboard", "hourly", "0.7"), ("/standings", "daily", "0.8"), ("/tools", "weekly", "0.7"), ("/tools/win-expectancy", "weekly", "0.6"), ("/tools/simulator", "weekly", "0.6"), ("/tools/tactical-board", "weekly", "0.6")]
    + [(f"/standings/{slug}", "daily", "0.7") for slug in STANDINGS_LEAGUES]
    + [("/about", "monthly", "0.3"), ("/privacy", "yearly", "0.2")]
)

SPORT_KO = {
    "soccer": "축구", "baseball": "야구", "basketball": "농구", "hockey": "아이스하키",
    "american_football": "미식축구", "volleyball": "배구", "tennis": "테니스",
    "esports": "e스포츠", "ufc": "UFC", "f1": "F1",
}
STATE_KO = {"in": "진행 중", "pre": "예정", "post": "종료"}

router = APIRouter(tags=["seo-pages"])

_PAGE_CACHE: Dict[str, Tuple[float, str]] = {}
_PAGE_LOCK = threading.Lock()
_PAGE_TTL = 60.0

_e = lambda v: html.escape(str(v if v is not None else ""), quote=True)  # noqa: E731


# --------------------------------------------------------------------------
# Head helpers used by the home page and ?post= pages
# --------------------------------------------------------------------------
def set_robots(html_text: str, content: str) -> str:
    """Replace (or add) <meta name="robots">."""
    if not html_text:
        return html_text
    tag = f'<meta name="robots" content="{_e(content)}" />'
    pat = re.compile(r'<meta\s+name=["\']robots["\'][^>]*>', re.I)
    if pat.search(html_text):
        out = pat.sub(lambda _m: tag, html_text)
    elif "</head>" in html_text:
        out = html_text.replace("</head>", f"  {tag}\n</head>", 1)
    else:
        out = html_text
    if content == NOINDEX and "?post=" in out:
        out = re.sub(
            r'<link\s+rel=["\']canonical["\']\s+href=["\']https://billnojay\.com/\?post=[^"\']*["\']\s*/?>',
            '<link rel="canonical" href="https://billnojay.com/" />',
            out,
            flags=re.I,
        )
    out = out.replace("[00:00 글로벌 TOP 20 종합 리포트]", "[데일리 글로벌 TOP 20 종합 리포트]")
    out = out.replace("[00:00 커뮤니티 자동분석]", "[AI 데일리 자동분석]")
    return out


# --------------------------------------------------------------------------
# Page shell
# --------------------------------------------------------------------------
_SUB_MOBILE_NAV_CSS = (
    "#sqSubMobileNav{display:none}"
    "@media(max-width:768px){"
    "body{padding-bottom:72px}"
    "#sqSubMobileNav{display:grid;grid-template-columns:repeat(5,1fr);position:fixed;left:0;right:0;bottom:0;z-index:45;"
    "background:rgba(22,25,32,.97);border-top:1px solid #343a46;backdrop-filter:blur(10px);padding:4px 4px env(safe-area-inset-bottom,4px);box-sizing:border-box}"
    "#sqSubMobileNav a{min-height:44px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;"
    "margin:0;padding:4px 2px;border-radius:8px;color:#aeb8c7;font-size:.72rem;font-weight:700;text-decoration:none;box-sizing:border-box}"
    "#sqSubMobileNav a[aria-current='page']{color:#8ec0ff;background:rgba(83,155,245,.16)}"
    "}"
)


def build_sub_mobile_nav_html(current_path: str) -> str:
    p = (current_path or "/").split("?", 1)[0].strip().lower()
    if p.startswith("/matches") or p.startswith("/match/"):
        active = "/matches"
    elif p.startswith("/picks"):
        active = "/picks"
    elif p.startswith("/leaderboard"):
        active = "/leaderboard"
    elif p.startswith("/tools"):
        active = "/tools"
    elif p in ("/", ""):
        active = "/"
    else:
        active = ""  # /livescore, /standings ...: none of the five tabs, so none lit (was 홈)
    tabs = (
        ("/", "🏠", "홈"),
        ("/matches", "🏟️", "매치"),
        ("/picks", "⚡", "퀵 픽"),
        ("/leaderboard", "🏆", "리더보드"),
        ("/tools", "📐", "도구"),
    )
    items = "".join(
        f'<a href="{href}"'
        + (' aria-current="page"' if href == active else '')
        + ' style="min-height:44px;display:flex;align-items:center;justify-content:center">'
        f'<span aria-hidden="true">{ico}</span><span>{lbl}</span></a>'
        for href, ico, lbl in tabs
    )
    return f'<nav id="sqSubMobileNav" aria-label="모바일 빠른 탐색">{items}</nav>'


_CSS = (
    "body{margin:0;background:#1a1d23;color:#f6f8fb;font-family:'Pretendard Variable',Pretendard,-apple-system,BlinkMacSystemFont,system-ui,sans-serif;font-weight:450;letter-spacing:-0.014em;line-height:1.65;word-break:keep-all;font-synthesis:none}@media (-webkit-min-device-pixel-ratio:2),(min-resolution:192dpi){body{-webkit-font-smoothing:antialiased}}"
    "a{color:#6cb2ff}a:hover{color:#539bf5}header,main,footer{max-width:960px;margin:0 auto;padding:16px}"
    "header{border-bottom:1px solid #2c3038}header nav{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;align-items:center}header nav::-webkit-scrollbar{display:none}"
    "header nav a{flex:0 0 auto;padding:7px 12px;border-radius:999px;color:#c3cfdf;text-decoration:none;font-weight:600;font-size:.9rem}"
    "header nav a:hover{background:#22262e;color:#fff}header nav a[aria-current=page]{background:rgba(83,155,245,.16);color:#8ec0ff}"
    "header nav a:first-child{color:#fff;font-weight:800;padding-left:0;margin-right:6px}header nav a:first-child:hover{background:none}"
    "main h1{font-size:1.6rem;margin:.4em 0;letter-spacing:-.02em}"
    "h2{font-size:1.15rem;margin:1.4em 0 .4em;color:#ffd166}table{width:100%;border-collapse:collapse;font-size:.92rem}"
    "th,td{padding:6px 8px;border-bottom:1px solid #2c3038;text-align:left;font-variant-numeric:tabular-nums}th{color:#d2dae6;font-weight:600}"
    ".num{text-align:right;font-variant-numeric:tabular-nums}.muted{color:#aeb8c7;font-size:.88rem}"
    ".live{color:#ff4d5e;font-weight:700}.note{background:#22262e;padding:12px;border-radius:8px}"
    "ul.grid{display:flex;flex-wrap:wrap;gap:8px;padding:0;list-style:none}"
    "ul.grid a{display:block;padding:9px 14px;background:#22262e;border:1px solid #2c3038;border-radius:10px;color:#e6ecf5;text-decoration:none;font-weight:600}ul.grid a:hover{border-color:#539bf5;color:#fff}"
    ".st-tbl td:last-child,.st-tbl th:last-child{font-weight:800;color:#fff}"
    "@media(max-width:600px){.tbl-scroll.st-tbl table{min-width:0}.tbl-scroll.st-tbl th,.tbl-scroll.st-tbl td{padding:6px 3px;font-size:.82rem}}"
    "@media(max-width:600px){th,td{padding:5px 4px;font-size:.85rem}}.tbl-scroll{width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;margin:8px 0;border-radius:8px}.tbl-scroll table{min-width:520px;margin:0}@media(max-width:768px){input,select,textarea{font-size:16px!important}}"
    + _SUB_MOBILE_NAV_CSS
)


_HEADER_LINKS = (("/", "SportIQ 홈"), ("/livescore", "라이브스코어"), ("/standings", "리그 순위표"), ("/matches", "매치 허브"),
                 ("/picks", "3줄 퀵 픽"), ("/leaderboard", "리더보드"), ("/tools", "예측 도구"))


def _header_nav_html(path: str) -> str:
    seg = "/" + ((path or "/").split("?", 1)[0].strip("/").split("/")[0])
    seg = "/matches" if seg == "/match" else seg
    links = "".join(
        f'<a href="{href}"' + (' aria-current="page"' if href != "/" and href == seg else "") + f">{label}</a>"
        for href, label in _HEADER_LINKS
    )
    return f"<header><nav>{links}</nav></header>\n"


def _page(path: str, title: str, desc: str, h1: str, body: str, ld: Optional[Dict[str, Any]] = None, og_image: str = "") -> str:
    import json

    url = SITE + path
    crumbs = {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [{"@type": "ListItem", "position": 1, "name": "SportIQ", "item": SITE + "/"}],
    }
    parts = [p for p in path.split("?", 1)[0].strip("/").split("/") if p]
    acc = ""
    for i, p in enumerate(parts, start=2):
        acc += "/" + p
        name = {"livescore": "라이브스코어", "matches": "정규 매치 허브", "leaderboard": "실측 리더보드", "match": "매치 허브", "standings": "리그 순위표", "tools": "승부예측 도구", "win-expectancy": "기대승률 계산기", "simulator": "승부예측 시뮬레이터", "tactical-board": "포메이션 보드", "privacy": "개인정보처리방침"}.get(p) or STANDINGS_LEAGUES.get(p, (None, p))[1]
        crumbs["itemListElement"].append({"@type": "ListItem", "position": i, "name": name, "item": SITE + acc})
    lds = [crumbs] + ([ld] if ld else [])
    ld_html = "".join(
        f'<script type="application/ld+json">{json.dumps(x, ensure_ascii=False, separators=(",", ":"))}</script>'
        for x in lds
    )
    return (
        "<!DOCTYPE html>\n<html lang=\"ko\">\n<head>\n"
        '<meta charset="UTF-8" />\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0" />\n'
        f"<title>{_e(title)}</title>\n"
        f'<meta name="description" content="{_e(desc)}" />\n'
        '<meta name="robots" content="index, follow, max-snippet:-1" />\n'
        f'<link rel="canonical" href="{_e(url)}" />\n'
        '<meta property="og:type" content="website" />\n'
        '<meta property="og:site_name" content="SportIQ" />\n'
        '<meta property="og:locale" content="ko_KR" />\n'
        f'<meta property="og:title" content="{_e(title)}" />\n'
        f'<meta property="og:description" content="{_e(desc)}" />\n'
        f'<meta property="og:url" content="{_e(url)}" />\n'
        f'<meta property="og:image" content="{_e(og_image or (SITE + "/og-cover.png?v=28"))}" />\n'
        '<meta name="theme-color" content="#ff4d5e" />\n'
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml" />\n'
        '<link rel="icon" href="/favicon-32.png" sizes="32x32" type="image/png" />\n'
        '<meta name="twitter:card" content="summary_large_image" />\n'
        f'<meta name="twitter:title" content="{_e(title)}" />\n'
        f'<meta name="twitter:description" content="{_e(desc)}" />\n'
        f'<meta name="twitter:image" content="{_e(og_image or (SITE + "/og-cover.png?v=28"))}" />\n'
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png" />\n'
        '<link rel="preconnect" href="https://cdn.jsdelivr.net" crossorigin />\n'
        '<link rel="stylesheet" as="style" crossorigin href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css" />\n'
        f"<style>{_CSS}</style>\n{ld_html}\n</head>\n<body>\n"
        + _header_nav_html(path)
        + f"<main>\n<h1>{_e(h1)}</h1>\n{body}\n</main>\n"
        '<footer class="muted"><p>데이터: ESPN 등 공개 경기 정보. 실시간 화면과 승부예측 투표, 응원톡은 '
        '<a href="/">SportIQ 홈</a>에서 이용할 수 있습니다.</p><p><a href="/about">SportIQ 소개</a> · <a href="/privacy">개인정보처리방침</a></p></footer>\n'
        + build_sub_mobile_nav_html(path)
        + "\n</body>\n</html>\n"
    )


def _cached(key: str, build) -> str:
    now = time.monotonic()
    with _PAGE_LOCK:
        hit = _PAGE_CACHE.get(key)
        if hit and now - hit[0] < _PAGE_TTL:
            return hit[1]
    out = build()
    with _PAGE_LOCK:
        _PAGE_CACHE[key] = (now, out)
    return out


def _response(text: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        text,
        status_code=status,
        headers={"Cache-Control": "public, max-age=60", "CDN-Cache-Control": "max-age=60"},
    )


# --------------------------------------------------------------------------
# /livescore
# --------------------------------------------------------------------------
def _live_matches() -> Tuple[List[Dict[str, Any]], str]:
    from app import sportiq_datacenter as dc

    res = dc.get_live_scores(sport="all", league="all", date_offset=0) or {}
    rows = [m for m in (res.get("matches") or []) if isinstance(m, dict) and not m.get("is_sample")]
    return rows, str(res.get("server_now_kst") or "")


_LS_LEAGUE_ORDER = ["KBO", "K리그1", "K리그2", "KBL", "WKBL", "V-리그 남자부", "V-리그 여자부", "UCL", "EPL", "라리가", "분데스리가", "세리에 A", "프랑스 리그 1", "UEL", "NBA", "MLB", "NHL", "NFL"]

# /livescore look: the same scoreboard as the home page (night navy, amber for the side that leads,
# condensed numerals), one card per league, one row per game. Scoped to .ls so other pages keep _CSS.
_LS_CSS = (
    ".ls{--n:#0f1b2d;--b:#0a1422;--ln:#233854;--lt:#f2f5f9;--st:#8fa3bf;--am:#ffc53d;--lv:#ff5a5f;--dim:#6c7d96;"
    "--num:'Barlow Condensed','Bahnschrift','DIN Condensed','Roboto Condensed','Arial Narrow',sans-serif}"
    ".ls-top{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 14px;margin:0 0 12px;color:var(--st);font-size:.88rem}"
    ".ls-top b{color:var(--lt);font-weight:700}.ls-top .lv b{color:var(--lv)}"
    ".ls-jump{display:flex;gap:6px;overflow-x:auto;padding:2px 0 10px;margin:0 0 6px;scrollbar-width:none}"
    ".ls-jump::-webkit-scrollbar{display:none}"
    ".ls-jump a{flex:0 0 auto;padding:6px 11px;border:1px solid var(--ln);border-radius:999px;color:#c3cfdf;text-decoration:none;font-size:.82rem;font-weight:600;background:var(--b)}"
    ".ls-jump a:hover{border-color:#4c8dff;color:var(--lt)}.ls-jump a i{font-style:normal;color:var(--lv);margin-left:4px}"
    ".ls-lg{background:var(--b);border:1px solid var(--ln);border-radius:10px;margin:0 0 14px;overflow:hidden;scroll-margin-top:12px}"
    ".ls-lg h2{display:flex;align-items:center;gap:8px;margin:0;padding:10px 14px;font-size:.98rem;color:var(--lt);background:#13233a;border-bottom:1px solid var(--ln)}"
    ".ls-lg h2 small{color:var(--st);font-weight:600;font-size:.78rem}.ls-lg h2 .lvn{color:var(--lv);font-size:.76rem;font-weight:800}"
    ".ls-row{display:grid;grid-template-columns:64px minmax(0,1fr);align-items:center;column-gap:12px;padding:9px 14px;border-top:1px solid #16263b;color:var(--lt);text-decoration:none}"
    ".ls-rows .ls-row:first-child{border-top:0}.ls-row:hover{background:#0f1f33;color:var(--lt)}"
    ".ls-t{font-family:var(--num);font-stretch:condensed;font-size:1.05rem;font-weight:600;color:#c3cfdf;line-height:1.2}"
    ".ls-t{text-align:center}.ls-t.in{font-family:inherit;font-size:.74rem;font-weight:800;color:var(--lv);line-height:1.3}.ls-t.in small{display:block;font-size:.7rem;font-weight:700;font-variant-numeric:tabular-nums}.ls-t.post{font-family:inherit;font-size:.78rem;color:var(--st)}"
    ".ls-tm{display:grid;grid-template-columns:22px minmax(0,1fr) auto;align-items:center;column-gap:9px;min-height:28px}"
    ".ls-tm span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:.93rem;font-weight:600}"
    ".ls-tm b{font-family:var(--num);font-stretch:condensed;font-size:1.25rem;font-weight:700;min-width:34px;text-align:right;font-variant-numeric:tabular-nums}"
    ".ls-tm.w b{color:var(--lt)}.ls-in .ls-tm.w b{color:var(--am)}.ls-tm.l b,.ls-tm.l span{color:var(--dim)}"
    ".ls-cr{width:22px;height:22px;border-radius:50%;background:#f4f6fa;display:grid;place-items:center;overflow:hidden;color:#0f1b2d;font-size:.7rem;font-weight:800}"
    ".ls-cr img{width:18px;height:18px;object-fit:contain}"
    ".ls-desc{margin:16px 0 0;color:var(--st);font-size:.85rem}.ls-past{margin:8px 0 0;font-size:.85rem;color:var(--st)}.ls-past a{color:#c3cfdf}"
    ".ls-rows{display:grid;grid-template-columns:1fr}"
    "@media(min-width:820px){.ls-rows{grid-template-columns:1fr 1fr}.ls-rows .ls-row:nth-child(even){border-left:1px solid #16263b}.ls-rows .ls-row:nth-child(2){border-top:0}}"
    "@media(max-width:600px){.ls-row{grid-template-columns:50px minmax(0,1fr);padding:9px 12px;column-gap:10px}.ls-tm span{font-size:.9rem}main h1{font-size:1.25rem}}"
)


_LS_SHORT = {"V-리그 남자부": "V리그 남자", "V-리그 여자부": "V리그 여자", "NCAA 여자축구": "NCAA 여자축구", "ATP": "테니스 ATP"}


def _ls_crest(url: Any, name: Any) -> str:
    initial = _e(str(name or "?").strip()[:1])
    if url:
        return (f'<span class="ls-cr"><img src="{_e(url)}" alt="" loading="lazy" width="18" height="18" '
                f'referrerpolicy="no-referrer" onerror="this.parentNode.textContent=\'{initial}\'"></span>')
    return f'<span class="ls-cr">{initial}</span>'


def _ls_match_href(m: Dict[str, Any]) -> str:
    try:
        from datetime import datetime as _dt_ls
        from app import sportiq_pro_hub as _ph_ls
        d = _dt_ls.now(_ph_ls.KST).strftime("%Y-%m-%d")
        mk = str(m.get("id") or f"{d}:{m.get('league','')}:{m.get('home','')}:{m.get('away','')}")
        return "/match/" + _ph_ls.build_canonical_match_slug(d, str(m.get("league") or "lg"), str(m.get("home") or ""), str(m.get("away") or ""), mk)
    except Exception:
        return ""


_LS_PERIOD = {"1st": "1", "2nd": "2", "3rd": "3", "4th": "4", "OT": "OT"}


def _ls_live_label(m: Dict[str, Any]) -> str:
    """"6:50 - 4th" -> "4Q" over "6:50" (hockey: "3P"); anything else (후반 47', Halftime) stays one line."""
    raw = str(m.get("status_badge") or "").replace("LIVE", "").strip() or "진행 중"
    if " - " in raw:
        clock, per = [x.strip() for x in raw.split(" - ", 1)]
        unit = "P" if m.get("sport") == "hockey" else "Q"
        p = _LS_PERIOD.get(per)
        if p:
            p = p if p == "OT" else p + unit
            return f"{_e(p)}<small>{_e(clock)}</small>"
    if raw.lower() == "halftime":
        return "하프타임"
    if raw.lower().startswith("end of "):
        p = _LS_PERIOD.get(raw[7:].strip())
        if p:
            return f"{_e(p if p == 'OT' else p + ('P' if m.get('sport') == 'hockey' else 'Q'))}<small>종료</small>"
    return _e(raw)


def _ls_row(m: Dict[str, Any]) -> str:
    st = str(m.get("state") or "")
    hhmm = str(m.get("match_dt_kst") or "").split(" ")[-1]
    if st == "in":
        t = f'<span class="ls-t in">{_ls_live_label(m)}</span>'
    elif st == "post":
        t = '<span class="ls-t post">종료</span>'
    else:
        t = f'<span class="ls-t">{_e(hhmm or "예정")}</span>'
    scored = st in ("in", "post")
    try:
        hs, as_ = float(m.get("home_score")), float(m.get("away_score"))
    except (TypeError, ValueError):
        hs = as_ = None
        scored = False

    def side(name: Any, logo: Any, mine: Any, a: Optional[float], b: Optional[float]) -> str:
        cls = ""
        if scored and a is not None and b is not None and a != b:
            cls = " w" if a > b else " l"
        sc = f"<b>{_e(mine)}</b>" if scored else "<b></b>"
        return f'<div class="ls-tm{cls}">{_ls_crest(logo, name)}<span>{_e(name)}</span>{sc}</div>'

    href = _ls_match_href(m)
    tag_open = f'<a class="ls-row{" ls-in" if st == "in" else ""}" href="{_e(href)}">' if href else f'<div class="ls-row{" ls-in" if st == "in" else ""}">'
    tag_close = "</a>" if href else "</div>"
    return (tag_open + t + "<div>"
            + side(m.get("home"), m.get("home_logo"), m.get("home_score"), hs, as_)
            + side(m.get("away"), m.get("away_logo"), m.get("away_score"), as_, hs)
            + "</div>" + tag_close)


def build_livescore_html() -> str:
    try:
        matches, now_kst = _live_matches()
    except Exception:
        matches, now_kst = [], ""
    order = {"in": 0, "pre": 1, "post": 2}
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for m in matches:
        groups.setdefault(str(m.get("league") or "기타"), []).append(m)
    live_n = sum(1 for m in matches if m.get("state") == "in")
    pre_n = sum(1 for m in matches if m.get("state") == "pre")
    post_n = sum(1 for m in matches if m.get("state") == "post")

    def lg_key(code: str) -> Tuple[int, int, str]:
        has_live = any(x.get("state") == "in" for x in groups[code])
        pri = _LS_LEAGUE_ORDER.index(code) if code in _LS_LEAGUE_ORDER else 50
        return (0 if has_live else 1, pri, code)

    codes = sorted(groups, key=lg_key)
    jump, blocks = [], []
    for i, code in enumerate(codes):
        rows = sorted(groups[code], key=lambda m: (order.get(m.get("state"), 3), str(m.get("match_dt_full_kst") or "")))
        first = rows[0]
        sport = SPORT_KO.get(str(first.get("sport") or ""), "")
        name = str(first.get("league_full") or code)
        n_live = sum(1 for m in rows if m.get("state") == "in")
        aid = f"lg{i}"
        jump.append(f'<a href="#{aid}">{_e(_LS_SHORT.get(code, code))}{f"<i>● {n_live}</i>" if n_live else ""}</a>')
        blocks.append(
            f'<section class="ls-lg" id="{aid}"><h2>{_e(name)} <small>{_e(sport)} · {len(rows)}경기</small>'
            + (f'<span class="lvn">● LIVE {n_live}</span>' if n_live else "")
            + "</h2><div class=\"ls-rows\">" + "".join(_ls_row(m) for m in rows) + "</div></section>"
        )
    if not matches:
        blocks.append('<p class="note">지금 불러온 오늘 경기가 없습니다. 잠시 후 다시 확인해 주세요.</p>')
    try:
        from app import sportiq_results_pages as rp
        past = f'<p class="ls-past">지난 경기 결과: {rp.recent_links_html(7)}</p>'
    except Exception:
        past = ""
    top = (
        f'<p class="ls-top"><span>{_e(now_kst)} 기준</span><span>오늘 경기 <b>{len(matches)}</b></span>'
        f'<span class="lv">진행 중 <b>{live_n}</b></span><span>예정 <b>{pre_n}</b></span><span>종료 <b>{post_n}</b></span></p>'
    )
    desc = (f'<p class="ls-desc">오늘 경기 {len(matches)}개, 진행 중 {live_n}개. 축구·농구·야구·배구·하키·테니스 실시간 스코어를 리그별로 모았습니다. '
            "진행 중인 경기가 있는 리그부터, 국내 리그를 먼저 보여 줍니다. 경기를 누르면 자세한 기록을 볼 수 있습니다.</p>")
    body = (f"<style>{_LS_CSS}</style><div class=\"ls\">" + top
            + (f'<nav class="ls-jump" aria-label="리그 바로가기">{"".join(jump)}</nav>' if jump else "")
            + "".join(blocks) + desc + past + "</div>")
    return _page(
        "/livescore",
        "라이브스코어 · 오늘 실시간 스포츠 스코어 | SportIQ",
        "오늘 축구·농구·야구·배구·하키·테니스 경기의 실시간 스코어와 경기 상태를 리그별로 확인하세요. 진행 중인 경기를 먼저 보여 줍니다.",
        "오늘 라이브스코어 · 실시간 스포츠 스코어",
        body + _sister_note(),
        ld={"@context": "https://schema.org", "@type": "CollectionPage", "name": "라이브스코어 · 오늘 실시간 스포츠 스코어 | SportIQ", "url": f"{SITE}/livescore", "inLanguage": "ko-KR"},
    )


# --------------------------------------------------------------------------
# /standings and /standings/<league>
# --------------------------------------------------------------------------
# KBL·WKBL·V-리그: the official records feed the home cards already use (KBL, WKBL, KOVO). Only a live
# official table is shown; when the feed falls back to example rows the page says so and stays noindex.
_DOMESTIC_STANDINGS = {"KBL", "WKBL", "VLEAGUE_M", "VLEAGUE_W"}


_DOMESTIC_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_DOMESTIC_TTL = 300.0


def _domestic_standings(code: str) -> Dict[str, Any]:
    # One answer per 5 minutes, so the sitemap check and the page agree (the feed is fetched live).
    hit = _DOMESTIC_CACHE.get(code)
    if hit and time.monotonic() - hit[0] < _DOMESTIC_TTL:
        return hit[1]
    from app import sportiq_lounge_router as lr

    res = lr._build_domestic_bball_standings_v341(code) or {}
    src = str(res.get("source") or "")
    if res.get("is_sample") is not False or not src.endswith("공식 기록 실시간 연동"):
        res = {"unavailable": True, "standings": []}
    _DOMESTIC_CACHE[code] = (time.monotonic(), res)
    return res


def _standings(code: str) -> Dict[str, Any]:
    if code in _DOMESTIC_STANDINGS:
        return _domestic_standings(code)
    from app import sportiq_datacenter as dc

    return dc.get_standings(code) or {}


# Clubs of the standings-only leagues (EFL Championship, Eredivisie, Primeira Liga; ESPN full names, 2026-12-13)
# that the shared tables do not name in Korean.
_EXTRA_SOCCER_KO = {
    "Middlesbrough": "미들즈브러", "Wolverhampton Wanderers": "울버햄프턴", "Stoke City": "스토크 시티",
    "West Bromwich Albion": "웨스트 브로미치 앨비언", "Birmingham City": "버밍엄 시티", "Swansea City": "스완지 시티",
    "Southampton": "사우샘프턴", "Sheffield United": "셰필드 유나이티드", "Queens Park Rangers": "퀸스 파크 레인저스",
    "West Ham United": "웨스트햄", "Bolton Wanderers": "볼턴 원더러스", "Wrexham": "렉섬", "Portsmouth": "포츠머스",
    "Blackburn Rovers": "블랙번 로버스", "Norwich City": "노리치 시티", "Cardiff City": "카디프 시티",
    "Charlton Athletic": "찰턴 애슬레틱", "Millwall": "밀월", "Lincoln City": "링컨 시티", "Bristol City": "브리스톨 시티",
    "Derby County": "더비 카운티", "Watford": "왓퍼드", "Burnley": "번리", "Preston North End": "프레스턴 노스 엔드",
    "PSV Eindhoven": "PSV", "Heerenveen": "헤이렌베인", "Ajax Amsterdam": "아약스", "FC Twente": "트벤테",
    "AZ Alkmaar": "AZ 알크마르", "Feyenoord Rotterdam": "페예노르트", "Fortuna Sittard": "포르튀나 시타르트", "Excelsior": "엑셀시오르",
    "Go Ahead Eagles": "고어헤드 이글스", "SC Cambuur": "캄뷔르", "FC Utrecht": "위트레흐트", "FC Groningen": "흐로닝언",
    "NEC Nijmegen": "NEC 네이메헌", "PEC Zwolle": "PEC 즈볼레", "Sparta Rotterdam": "스파르타 로테르담", "Telstar": "텔스타",
    "ADO Den Haag": "ADO 덴하흐", "Willem II": "빌럼 II", "FC Porto": "FC 포르투", "Benfica": "벤피카",
    "Sporting CP": "스포르팅 CP", "Santa Clara": "산타 클라라", "Arouca": "아로카", "Gil Vicente": "질 비센트",
    "Académico de Viseu": "아카데미쿠 비제우", "Braga": "SC 브라가", "Alverca": "알베르카", "FC Famalicao": "파말리캉",
    "Moreirense": "모레이렌세", "Estrela": "이스트렐라 아마도라", "C.D. Nacional": "나시오날", "Rio Ave": "히우 아브",
    "Vitória de Guimaraes": "비토리아 기마랑이스", "Casa Pia": "카사 피아", "Maritimo": "마리티무", "Estoril": "이스토릴",
}


def _ko_team(name: Any, sport: str) -> str:
    """Korean name from the shared tables (home cards, team pages); English when there is none."""
    en = str(name or "")
    extra = _EXTRA_SOCCER_KO.get(en) if sport == "soccer" else None
    try:
        from app import sportiq_team_pages as tp
        return tp.korean_name(en, sport) or extra or en
    except Exception:
        return extra or en


def _row_team_name(r: Dict[str, Any], sport: str) -> str:
    """Korean name by ESPN's full name first (short names like "Atlético" or
    "Miami" miss or fit several clubs), then by the short name, else English."""
    full = str(r.get("team_full") or "")
    if full:
        ko = _ko_team(full, sport)
        if ko != full:
            return ko
    return _ko_team(r.get("team"), sport)


def _table_html(rows: List[Dict[str, Any]], sport: str, links: Optional[Dict[str, str]] = None) -> str:
    # soccer: W-D-L, goal difference, points. NHL: W-L, points (no OTL in the
    # feed). Other US leagues: W-L and win percentage.
    # V-리그: W-L and points (KOVO ranks by points).
    soccer, hockey, volley = sport == "soccer", sport == "hockey", sport == "volleyball"
    cols = ["순위", "팀", "경기", "승"] + (["무"] if soccer else []) + ["패"]
    cols += ["득실", "승점"] if soccer else (["승점"] if (hockey or volley) else ["승률"])
    head = "".join((f"<th>{c}</th>" if c in ("순위", "팀") else f'<th class="num">{c}</th>') for c in cols)
    trs = []
    for r in rows:
        vals = [r.get("gp"), r.get("w")] + ([r.get("d")] if soccer else []) + [r.get("l")]
        vals += [r.get("gd"), r.get("_pts")] if soccer else ([r.get("_pts")] if hockey else ([r.get("pts")] if volley else [r.get("pts_label")]))
        tds = "".join(f'<td class="num">{_e(v)}</td>' for v in vals)
        team_cell = _e(_row_team_name(r, sport))
        href = ((links or {}).get(str(r.get("team_full") or "")) or (links or {}).get(str(r.get("team") or ""))
                or (links or {}).get(str(r.get("team_abbr") or "")))
        if href:
            team_cell = f'<a href="{_e(href)}">{team_cell}</a>'
        trs.append(f'<tr><td>{_e(r.get("rank"))}</td><td>{team_cell}</td>{tds}</tr>')
    return f"<div class='tbl-scroll st-tbl'><table><thead><tr>{head}</tr></thead><tbody>{''.join(trs)}</tbody></table></div>"


# 경기판 league watch guides (official broadcasters, checked each season); other leagues use its index.
GYEONGGIPAN_WATCH = {
    "kleague": "kleague", "epl": "premier-league", "nba": "nba",
    "laliga": "laliga", "bundesliga": "bundesliga", "ucl": "ucl",
    "kbl": "kbl", "wkbl": "wkbl", "vleague-men": "vleague", "vleague-women": "vleague",
}
# ZYNK (zynktv.com) is the sister records site: per-league fixtures/results with
# head-to-head and recent form. Only leagues it has a /league/<slug> page for.
ZYNK = "https://zynktv.com"
ZYNK_LEAGUES = {"epl", "ucl", "laliga", "seriea", "bundesliga", "ligue1", "championship", "eredivisie", "primeira-liga",
                "nba", "nhl", "nfl"}


def _stream_note(slug: str, name: str) -> str:
    """Where to watch: the official broadcasters on 경기판's league watch guide (no unofficial streams)."""
    page = GYEONGGIPAN_WATCH.get(slug)
    href = f"{GYEONGGIPAN}/watch/{page}/" if page else f"{GYEONGGIPAN}/watch/"
    label = f"{name} 중계 안내" if page else "리그별 중계 안내"
    return (
        f'<p class="muted">{_e(name)} 경기를 어디서 보는지(공식 중계처)는 '
        f'<a href="{_e(href)}" target="_blank" rel="noopener">경기판 {_e(label)}</a>에서 볼 수 있습니다.</p>'
        + _zynk_note(slug, name)
    )


def _sister_note() -> str:
    """/livescore and /standings: where to watch (경기판) and per-match records (ZYNK).
    Not in the shared footer: team pages must not link zynktv (tests/test_team_pages.py)."""
    return (
        '<p class="muted">함께 보면 좋은 곳: '
        f'<a href="{GYEONGGIPAN}/this-week/" target="_blank" rel="noopener">경기판 이번 주 볼만한 경기·중계 안내</a> · '
        f'<a href="{ZYNK}/" target="_blank" rel="noopener">징크티비 경기 기록·상대전적</a></p>'
    )


def _zynk_note(slug: str, name: str) -> str:
    """Fixtures, results and head-to-head per league on ZYNK, where it has the league."""
    if slug not in ZYNK_LEAGUES:
        return ""
    return (
        f'<p class="muted">{_e(name)} 경기 일정·결과와 경기별 상대전적은 '
        f'<a href="{ZYNK}/league/{_e(slug)}" target="_blank" rel="noopener">징크티비 {_e(name)} 일정·결과</a>에서 볼 수 있습니다.</p>'
    )


_STANDINGS_MATCH_ALIASES: Dict[str, Tuple[str, ...]] = {
    "epl": ("epl", "프리미어리그", "premier league"),
    "laliga": ("laliga", "la liga", "라리가"),
    "bundesliga": ("bundesliga", "분데스리가"),
    "seriea": ("serie a", "seriea", "세리에"),
    "ligue1": ("ligue 1", "ligue1", "리그 1", "리그1"),
    "ucl": ("ucl", "챔피언스리그", "champions league"),
    "kleague": ("kleague", "k리그", "k league"),
    "jleague": ("jleague", "j1리그", "j리그", "j1 league", "j.league"),
    "mls": ("mls", "major league soccer"),
    "mlb": ("mlb",),
    "nba": ("nba",),
    "wnba": ("wnba",),
    "nhl": ("nhl",),
    "nfl": ("nfl",),
}


def _standings_match_belongs(slug: str, code: str, name: str, raw_league: str) -> bool:
    lg = str(raw_league or "").strip().lower()
    if not lg:
        return False
    if slug == "nba" and "wnba" in lg:
        return False
    aliases = _STANDINGS_MATCH_ALIASES.get(slug, (code.lower(), name.lower()))
    return any(a in lg for a in aliases)


def _standings_today_matches_box_html(slug: str, code: str, name: str) -> str:
    try:
        from urllib.parse import quote
        from app import sportiq_pro_hub as ph
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        persisted = ph.list_persisted_matches(limit=120) or []
        matched = []
        for m in persisted:
            st = str(m.get("state") or "").strip().lower()
            if st not in ("pre", "in"):
                continue
            m_date = str(m.get("match_date") or "").strip()
            if m_date and m_date != today_s:
                continue
            if not _standings_match_belongs(slug, code, name, str(m.get("league") or "")):
                continue
            matched.append(m)
            if len(matched) >= 6:
                break
        if not matched:
            return ""
        pick_leagues = {"EPL", "LALIGA", "BUNDESLIGA", "SERIEA", "LIGUE1", "UCL", "KLEAGUE", "NBA", "MLB", "NHL", "NFL", "VLEAGUE", "KBL"}
        cards = []
        for m in matched:
            st = str(m.get("state") or "pre").strip().lower()
            h_t = str(m.get("home_team") or "").strip()
            a_t = str(m.get("away_team") or "").strip()
            if not h_t or not a_t:
                continue
            m_slug = str(m.get("slug") or "")
            m_href = str(m.get("canonical_path") or f"/match/{quote(m_slug, safe='-._~')}")
            st_badge = (
                '<span style="color:#fca5a5;font-weight:800;font-size:.78rem">🔴 LIVE</span>'
                if st == "in"
                else '<span style="color:#8ec0ff;font-weight:700;font-size:.78rem">⏳ 예정</span>'
            )
            hs, aws = str(m.get("home_score") or "").strip(), str(m.get("away_score") or "").strip()
            meta_txt = f"{hs} : {aws}" if (st == "in" and hs and aws) else str(m.get("kickoff_kst") or today_s)
            pick_btn = ""
            if st == "pre":
                lg_qs = f"league={quote(code, safe='')}&" if code in pick_leagues else ""
                p_href = (
                    f"/picks?{lg_qs}match={quote(f'{h_t} vs {a_t}', safe='')}"
                    f"&mkey={quote(str(m.get('match_key') or ''), safe='')}"
                )
                pick_btn = (
                    f'<a href="{_e(p_href)}" style="display:inline-flex;align-items:center;justify-content:center;min-height:32px;'
                    f'padding:5px 11px;border-radius:8px;background:rgba(255,209,102,.14);border:1px solid rgba(255,209,102,.5);'
                    f'color:#ffd166;font-size:.82rem;font-weight:700;text-decoration:none;box-sizing:border-box">✍️ 3줄 픽 쓰기</a>'
                )
            cards.append(
                '<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;'
                'padding:10px 12px;border-radius:10px;background:#171a21;border:1px solid #2e3440">'
                f'<div style="min-width:0"><div style="display:flex;align-items:center;gap:6px;margin-bottom:2px">{st_badge}'
                f'<span class="muted" style="font-size:.78rem">{_e(meta_txt)}</span></div>'
                f'<div style="font-weight:700;font-size:.94rem">{_e(h_t)} vs {_e(a_t)}</div></div>'
                '<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center">'
                f'<a href="{_e(m_href)}" style="display:inline-flex;align-items:center;justify-content:center;min-height:32px;'
                f'padding:5px 11px;border-radius:8px;background:#22262e;border:1px solid #3c4352;'
                f'color:#8ec0ff;font-size:.82rem;font-weight:700;text-decoration:none;box-sizing:border-box">🏟️ 매치 허브</a>'
                f'{pick_btn}</div></div>'
            )
        if not cards:
            return ""
        return (
            '<section id="stTodayMatchesBox" style="background:#22262e;border:1px solid #343a46;border-radius:12px;padding:14px 16px;margin:12px 0 16px" '
            f'aria-label="오늘 {_e(name)} 경기 매치 허브">'
            f'<h2 style="margin:0 0 10px;font-size:1.05rem;color:#ffd166">🏟️ 오늘 {_e(name)} 경기 · 매치 허브</h2>'
            f'<div style="display:grid;gap:8px">{"".join(cards)}</div>'
            '</section>'
        )
    except Exception:
        return ""


def _leaders_html(slug: str, sport: str) -> str:
    """Player leaders under a table: football goals/assists (app.soccer_leaders), NBA/NHL/NFL (app.us_leaders)."""
    try:
        if sport == "soccer":
            from app import soccer_leaders
            return soccer_leaders.leaders_html(slug, lambda en: _ko_team(en, "soccer"))
        if slug in ("nba", "nhl", "nfl") and sport:
            from app import us_leaders
            return us_leaders.leaders_html(slug, lambda en: _ko_team(en, sport))
    except Exception:
        return ""
    return ""


def build_standings_league_html(slug: str) -> Optional[str]:
    if slug not in STANDINGS_LEAGUES:
        return None
    code, name = STANDINGS_LEAGUES[slug]
    try:
        res = _standings(code)
    except Exception:
        res = {"unavailable": True}
    rows = [r for r in (res.get("standings") or []) if isinstance(r, dict)]
    sport = str(res.get("sport") or "")
    real = bool(rows) and res.get("is_sample") is False and not res.get("unavailable")
    links: Dict[str, str] = {}
    if real:
        try:
            from app import sportiq_team_pages as tp
            if slug in tp.TEAM_LEAGUES:
                links = {k: f"/team/{slug}/{v}" for k, v in tp.team_slug_lookup(code).items()}
        except Exception:
            links = {}
    if real:
        groups = list(dict.fromkeys(r.get("group") for r in rows if r.get("group")))
        if groups:
            body = "".join(
                f"<h2>{_e(g)}</h2>" + _table_html([r for r in rows if r.get("group") == g], sport, links)
                for g in groups
            )
            basis = "컨퍼런스 안 승점 순" if code == "NHL" else "컨퍼런스 안 승률 순"
        else:
            body = _table_html(rows, sport, links)
            basis = "승점 순" if sport in ("soccer", "volleyball") else "승률 순"
        leader = _row_team_name(rows[0], sport) if not groups else " · ".join(
            f"{g} 1위 {_row_team_name(next((r for r in rows if r.get('group') == g), {}), sport)}" for g in groups
        )
        intro = (
            f'<p class="muted">{_e(res.get("updated_at_kst"))} 기준 · {_e(basis)} · 출처 {_e(res.get("source") or "ESPN")}. '
            f"현재 1위: {_e(leader)}.</p>"
        )
    else:
        body = '<p class="note">지금은 이 리그의 실제 순위를 불러오지 못했습니다. 잠시 후 다시 확인해 주세요.</p>'
        intro = ""
    others = "".join(
        f'<li><a href="/standings/{s}">{_e(n)}</a></li>' for s, (_c, n) in STANDINGS_LEAGUES.items() if s != slug
    )
    title = f"{name} 순위표 · 실시간 리그 순위 | SportIQ"
    desc = f"{name} 현재 순위표: 팀별 경기 수, 승·무·패, 득실차, 승점(승률)을 실시간으로 확인하세요."
    ld = None
    if real:
        ld = {
            "@context": "https://schema.org",
            "@type": "WebPage",
            "name": f"{name} 순위표",
            "url": f"{SITE}/standings/{slug}",
            "inLanguage": "ko-KR",
            "dateModified": time.strftime("%Y-%m-%d"),
        }
    pick_leagues = {"EPL", "LALIGA", "BUNDESLIGA", "SERIEA", "LIGUE1", "UCL", "KLEAGUE", "NBA", "MLB", "NHL", "NFL", "VLEAGUE", "KBL"}
    pick_href = f"/picks?league={code}" if code in pick_leagues else "/picks"
    funnel_bar = (
        '<div style="display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 14px">'
        '<a href="/matches" style="display:inline-block;padding:7px 12px;border-radius:8px;background:#22262e;border:1px solid #343a46;color:#8ec0ff;font-size:.86rem;font-weight:700;text-decoration:none">🏟️ 오늘 매치 허브</a>'
        f'<a href="{_e(pick_href)}" style="display:inline-block;padding:7px 12px;border-radius:8px;background:#22262e;border:1px solid #343a46;color:#ffd166;font-size:.86rem;font-weight:700;text-decoration:none">⚡ {_e(name)} 3줄 퀵 픽</a>'
        '<a href="/leaderboard" style="display:inline-block;padding:7px 12px;border-radius:8px;background:#22262e;border:1px solid #343a46;color:#4ade80;font-size:.86rem;font-weight:700;text-decoration:none">🏆 실측 리더보드</a>'
        '<a href="/tools/win-expectancy" style="display:inline-block;padding:7px 12px;border-radius:8px;background:#22262e;border:1px solid #343a46;color:#d2dae6;font-size:.86rem;font-weight:700;text-decoration:none">📐 기대승률 계산기</a>'
        '</div>'
    )
    today_matches_box = _standings_today_matches_box_html(slug, code, name)
    page = _page(
        f"/standings/{slug}",
        title,
        desc,
        f"{name} 순위표",
        intro + funnel_bar + today_matches_box + body + _leaders_html(slug, sport if real else "")
        + _stream_note(slug, name) + f"<h2>다른 리그 순위표</h2><ul class=\"grid\">{others}</ul>",
        ld,
    )
    # No real table (source failed, example data, or no source at all, as for
    # K League 1, which ESPN does not cover): keep it out of the index. The
    # page is rebuilt every minute, so it is indexable again once data returns.
    return page if real else set_robots(page, NOINDEX)


def build_standings_index_html() -> str:
    def items(slugs: Tuple[str, ...]) -> str:
        return "".join(f'<li><a href="/standings/{s}">{_e(STANDINGS_LEAGUES[s][1])}</a></li>' for s in slugs if s in STANDINGS_LEAGUES)

    # Domestic first for Korean fans, then European football, then the US leagues.
    groups = (
        ("국내", ("kleague", "kbl", "wkbl", "vleague-men", "vleague-women")),
        ("해외 축구", ("epl", "laliga", "bundesliga", "seriea", "ligue1", "ucl", "championship", "eredivisie", "primeira-liga",
                     "jleague", "mls")),
        ("미국 프로리그", ("nba", "wnba", "mlb", "nhl", "nfl")),
    )
    listed = "".join(f'<h2>{t}</h2><ul class="grid">{items(sl)}</ul>' for t, sl in groups)
    return _page(
        "/standings",
        "리그 순위표 · EPL·K리그·NBA·MLB 실시간 순위 | SportIQ",
        "프리미어리그, 라리가, 분데스리가, K리그, 챔피언스리그, NBA, MLB, NHL, NFL 등 주요 리그의 현재 순위표를 한곳에서 보세요.",
        "리그 순위표",
        '<p class="muted">리그를 고르면 현재 순위표를 볼 수 있습니다.</p>'
        + listed + _sister_note(),
        ld={"@context": "https://schema.org", "@type": "CollectionPage", "name": "리그 순위표 · EPL·K리그·NBA·MLB 실시간 순위 | SportIQ", "url": f"{SITE}/standings", "inLanguage": "ko-KR"},
    )


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
def _weak_etag_response(page: str, request: Optional[Request], cache_control: str = "public, max-age=60") -> Response:
    digest = hashlib.sha1(page.encode("utf-8")).hexdigest()[:16]
    etag = f'W/"sq-{digest}"'
    hdrs = {"Cache-Control": cache_control, "ETag": etag}
    inm = (request.headers.get("if-none-match") or "").strip() if request else ""
    if inm:
        tokens = [t.strip() for t in inm.split(",")]
        if "*" in tokens or etag in tokens or f'"sq-{digest}"' in tokens:
            return Response(status_code=304, headers=hdrs)
    return HTMLResponse(page, status_code=200, headers=hdrs)


def _param_guarded_response(page: str, request: Request) -> HTMLResponse:
    if request and request.query_params:
        return HTMLResponse(
            set_robots(page, NOINDEX),
            status_code=200,
            headers={"Cache-Control": "private, no-store", "X-Robots-Tag": NOINDEX},
        )
    return _response(page)


@router.api_route("/robots.txt", methods=["GET", "HEAD"])
def seo_robots_txt() -> Response:
    txt = (
        "User-agent: *\nAllow: /\nAllow: /og-cover.png\nAllow: /rss.xml\n"
        "Allow: /picks\nAllow: /matches\nAllow: /match\nAllow: /leaderboard\nAllow: /tools\nAllow: /shorts\n"
        "Allow: /sitemap.xml\nAllow: /sitemap-pages.xml\nAllow: /sitemap-teams.xml\nAllow: /sitemap-picks.xml\nAllow: /sitemap-matches.xml\nAllow: /sitemap-shorts.xml\n"
        "Allow: /pwa-icon-192.png\nAllow: /pwa-icon-512.png\nAllow: /apple-touch-icon.png\n"
        "Allow: /manifest.webmanifest\n"
        # Googlebot rendered the home page and fetched its JSON APIs: 84% of its requests
        # (crawl stats to 2026-11-26), so the HTML pages in the sitemap stayed "discovered,
        # not indexed". Every /api/ path is blocked; only the scripts the pages load stay
        # open (the longer Allow wins), plus the public scorecard CSV linked from home.
        "Allow: /api/member/p0p1-upgrade-bundle\nAllow: /api/member/p0p1-upgrade.js\n"
        "Allow: /api/datacenter/widget.js\nAllow: /api/pro-hub/enhancer.js\nAllow: /api/autonomous/scorecard.csv\n"
        "Disallow: /api/\n"
        f"Sitemap: {SITE}/sitemap.xml\nSitemap: {SITE}/sitemap-shorts.xml\n"
    )
    return Response(content=txt, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=3600"})


          
@router.api_route("/livescore", methods=["GET", "HEAD"], response_class=HTMLResponse)
def seo_livescore_page(request: Request):
    try:
        return _param_guarded_response(_cached("livescore", build_livescore_html), request)
    except Exception:
        return _param_guarded_response(_page("/livescore", "Live Score | SportIQ", SHORT_DESC, "Live Score", "<p>Data is temporarily unavailable.</p>"), request)
      

@router.api_route("/standings", methods=["GET", "HEAD"], response_class=HTMLResponse)
def seo_standings_index_page(request: Request):
    try:
        page = _cached("standings", build_standings_index_html)
    except Exception:
        page = _page("/standings", "Standings | SportIQ", SHORT_DESC, "Standings", "<p>Data is temporarily unavailable.</p>")
    if request and request.query_params:
        return _param_guarded_response(page, request)
    return _weak_etag_response(page, request, cache_control="public, max-age=60")

@router.api_route("/standings/{league}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def seo_standings_league_page(league: str, request: Request):
    slug = (league or "").strip().lower()
    if slug not in STANDINGS_LEAGUES:
        page = _page(
            request.url.path,
            "순위표를 찾을 수 없습니다 | SportIQ",
            SHORT_DESC,
            "순위표를 찾을 수 없습니다",
            '<p><a href="/standings">리그 순위표 목록</a>으로 이동해 주세요.</p>',
        )
        return HTMLResponse(set_robots(page, NOINDEX), status_code=404, headers={"X-Robots-Tag": NOINDEX})
    page = _cached(f"standings:{slug}", lambda: build_standings_league_html(slug) or "")
    if request and request.query_params:
        return _param_guarded_response(page, request)
    resp = _weak_etag_response(page, request, cache_control="public, max-age=60")
    if f'content="{NOINDEX}"' in page:
        resp.headers["X-Robots-Tag"] = NOINDEX
    return resp


def standings_has_data(slug: str) -> bool:
    """True when /standings/<slug> shows a real table (same test as the page)."""
    if slug not in STANDINGS_LEAGUES:
        return False
    if STANDINGS_LEAGUES[slug][0] in _DOMESTIC_STANDINGS:
        # Ask the cached page itself: the feed is live, so a separate fetch could disagree with what the
        # page (cached for a minute) shows.
        try:
            page = _cached(f"standings:{slug}", lambda: build_standings_league_html(slug) or "")
        except Exception:
            return False
        return bool(page) and f'content="{NOINDEX}"' not in page
    try:
        res = _standings(STANDINGS_LEAGUES[slug][0])
    except Exception:
        return False
    rows = [r for r in (res.get("standings") or []) if isinstance(r, dict)]
    return bool(rows) and res.get("is_sample") is False and not res.get("unavailable")


_SITEMAP_PAGES_FRESH_TTL = 600.0
_SITEMAP_PAGES_STALE_TTL = 3600.0
_SITEMAP_PAGES_LOCK = threading.Lock()
_SITEMAP_PAGES_REFRESHING = [False]
_SITEMAP_PAGES_CACHE: Dict[str, Tuple[float, List[Tuple[str, str, str, str]], bytes]] = {}


def _is_mocked_callable(obj: Any) -> bool:
    return "unittest.mock" in type(obj).__module__ or hasattr(obj, "_mock_name")


def _can_use_sitemap_pages_cache() -> bool:
    try:
        from app import sportiq_datacenter as dc
        if (
            _is_mocked_callable(dc.get_standings)
            or _is_mocked_callable(standings_has_data)
            or _is_mocked_callable(public_report)
        ):
            return False
    except Exception:
        pass
    return True


def _check_standings_slugs_parallel(slugs: List[str]) -> Dict[str, bool]:
    has_data_map: Dict[str, bool] = {}
    if not slugs:
        return has_data_map
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {slug: ex.submit(standings_has_data, slug) for slug in slugs}
        for slug, fut in futs.items():
            try:
                has_data_map[slug] = bool(fut.result())
            except Exception:
                has_data_map[slug] = False
    return has_data_map


def _render_urlset_xml_bytes(entries: List[Tuple[str, str, str, str]]) -> bytes:
    rows = []
    for p, lm, freq, prio in entries:
        img = ""
        if p == "/":
            img = (
                "    <image:image>\n      <image:loc>" + SITE + "/og-cover.png?v=28</image:loc>\n"
                "      <image:title>SportIQ 라이브스코어·리그 순위표·승부예측 커뮤니티</image:title>\n    </image:image>\n"
            )
        modified = f"    <lastmod>{lm}</lastmod>\n" if lm else ""
        rows.append(
            f"  <url>\n    <loc>{SITE}{p}</loc>\n{modified}"
            f"    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n{img}  </url>\n"
        )
    body = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">\n'
        + "".join(rows)
        + "</urlset>\n"
    )
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + body).encode("utf-8")


def _build_sitemap_pages_uncached() -> Tuple[List[Tuple[str, str, str, str]], bytes]:
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz

    now_kst = _dt.now(_tz(_td(hours=9)))
    today = now_kst.date().isoformat()
    hour_iso = now_kst.strftime("%Y-%m-%dT%H:00:00+09:00")

    standings_slugs = [
        p.rsplit("/", 1)[1]
        for p, _f, _pr in PUBLIC_PATHS
        if p.startswith("/standings/")
    ]
    has_data_map = _check_standings_slugs_parallel(standings_slugs)

    out: List[Tuple[str, str, str, str]] = [("/", hour_iso, "hourly", "1.0")]
    for p, f, pr in PUBLIC_PATHS:
        if p.startswith("/standings/") and not has_data_map.get(p.rsplit("/", 1)[1], False):
            continue  # noindex page: not in the sitemap
        out.append((p, hour_iso if p == "/livescore" else today, f, pr))
    for post_id in PUBLIC_REPORT_TITLES:
        if public_report(post_id):
            out.append((f"/?post={post_id}", "", "monthly", "0.5"))
    xml_bytes = _render_urlset_xml_bytes(out)
    return out, xml_bytes


def _refresh_sitemap_pages_bg() -> None:
    try:
        entries, xml_bytes = _build_sitemap_pages_uncached()
        with _SITEMAP_PAGES_LOCK:
            _SITEMAP_PAGES_CACHE["pages"] = (time.monotonic(), entries, xml_bytes)
    except Exception:
        pass
    finally:
        with _SITEMAP_PAGES_LOCK:
            _SITEMAP_PAGES_REFRESHING[0] = False


def _get_sitemap_pages_cached() -> Tuple[List[Tuple[str, str, str, str]], bytes]:
    if not _can_use_sitemap_pages_cache():
        return _build_sitemap_pages_uncached()

    now_m = time.monotonic()
    with _SITEMAP_PAGES_LOCK:
        hit = _SITEMAP_PAGES_CACHE.get("pages")
        if hit is not None:
            age = now_m - hit[0]
            if age < _SITEMAP_PAGES_FRESH_TTL:
                return list(hit[1]), hit[2]
            if age < _SITEMAP_PAGES_STALE_TTL:
                if not _SITEMAP_PAGES_REFRESHING[0]:
                    _SITEMAP_PAGES_REFRESHING[0] = True
                    threading.Thread(
                        target=_refresh_sitemap_pages_bg,
                        name="sq-sitemap-pages-swr",
                        daemon=True,
                    ).start()
                return list(hit[1]), hit[2]

    entries, xml_bytes = _build_sitemap_pages_uncached()
    with _SITEMAP_PAGES_LOCK:
        _SITEMAP_PAGES_CACHE["pages"] = (time.monotonic(), entries, xml_bytes)
    return list(entries), xml_bytes


def _sitemap_entries(kind: str) -> List[Tuple[str, str, str, str]]:
    """(path, lastmod date, changefreq, priority) for one sub-sitemap."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz

    if kind == "pages":
        entries, _xml_b = _get_sitemap_pages_cached()
        return entries

    now_kst = _dt.now(_tz(_td(hours=9)))
    today = now_kst.date().isoformat()
    hour_iso = now_kst.strftime("%Y-%m-%dT%H:00:00+09:00")
    if kind == "teams":
        try:
            from app import sportiq_team_pages as tp
            return [(p, today, "daily", "0.6") for p, lg in tp.sitemap_team_urls() if lg in SITEMAP_TEAM_LEAGUES]
        except Exception:
            return []
    if kind == "matches":
        try:
            from app.sportiq_pro_hub import sitemap_match_entries
            return sitemap_match_entries()
        except Exception:
            return []
    if kind == "picks":
        try:
            from app.sportiq_quick_picks import sitemap_pick_entries
            return sitemap_pick_entries()
        except Exception:
            return [("/picks", hour_iso, "hourly", "0.8")]
    if kind == "shorts":
        try:
            from routers.shorts_router import sitemap_shorts_entries
            return sitemap_shorts_entries()
        except Exception:
            return [("/shorts", hour_iso, "hourly", "0.85")]
    if kind == "results":
        try:
            from app import sportiq_results_pages as rp
            rp.warm_window_async()          # fills missing past days in the background
            out = []
            for d in rp.sitemap_result_days():
                nxt = (_dt.fromisoformat(d) + _td(days=1)).date().isoformat()   # final the day after
                out.append((f"/livescore/{d}", nxt, "monthly", "0.5"))
            return out
        except Exception:
            return []
    return []


# "results" (/livescore/{date}) is left out while those pages are noindex
# (sportiq_results_pages.INDEX_DATE_PAGES); /sitemap-results.xml stays as an empty set.
# "matches" (/match/...) is left out since 2026-12-07: 500 auto match pages (some "TBD vs TBD")
# took Google's crawl while only 17 pages were indexed. "A vs B" match data is ZYNK's role
# (zynktv.com did the same on 12-04). The pages stay open and linked from /matches; the
# /sitemap-matches.xml address stays as an empty set because it was submitted in Search Console.
SITEMAP_KINDS = ("pages", "teams", "picks", "shorts")
# Team pages in the sitemap: the leagues Korean fans search most. Other leagues' team pages
# stay open and linked from their standings pages (2026-12-07: 285 -> about 150 URLs).
SITEMAP_TEAM_LEAGUES = {"epl", "laliga", "bundesliga", "seriea", "ligue1", "nba", "mlb"}


def sitemap_url_blocks(now_iso: str) -> List[str]:
    """All URLs except home in one list (kept for the old single sitemap builder)."""
    return [
        "  <url>\n"
        f"    <loc>{SITE}{p}</loc>\n"
        + (f"    <lastmod>{lm}</lastmod>\n" if lm else "")
        + f"    <changefreq>{freq}</changefreq>\n"
        f"    <priority>{prio}</priority>\n"
        "  </url>"
        for kind in SITEMAP_KINDS
        for p, lm, freq, prio in _sitemap_entries(kind)
        if p != "/"
    ]


def _xml(body: str) -> Response:
    return Response(content='<?xml version="1.0" encoding="UTF-8"?>\n' + body, media_type="application/xml; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=600"})


@router.api_route("/sitemap.xml", methods=["GET", "HEAD"])
def sitemap_index():
    """Sitemap index: pages, teams, picks, matches, and shorts."""
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    now_kst = _dt.now(_tz(_td(hours=9)))
    today = now_kst.date().isoformat()
    hour_iso = now_kst.strftime("%Y-%m-%dT%H:00:00+09:00")
    items = "".join(
        f"  <sitemap>\n    <loc>{SITE}/sitemap-{k}.xml</loc>\n    <lastmod>{hour_iso if k in ('pages', 'picks', 'matches', 'shorts') else today}</lastmod>\n  </sitemap>\n"
        for k in SITEMAP_KINDS
    )
    return _xml(f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{items}</sitemapindex>\n')


def _urlset(kind: str) -> Response:
    if kind == "pages":
        _entries, xml_bytes = _get_sitemap_pages_cached()
        return Response(
            content=xml_bytes,
            media_type="application/xml; charset=utf-8",
            headers={"Cache-Control": "public, max-age=600"},
        )
    xml_bytes = _render_urlset_xml_bytes(_sitemap_entries(kind))
    return Response(
        content=xml_bytes,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=600"},
    )


@router.api_route("/sitemap-pages.xml", methods=["GET", "HEAD"])
def sitemap_pages():
    return _urlset("pages")


@router.api_route("/sitemap-teams.xml", methods=["GET", "HEAD"])
def sitemap_teams():
    return _urlset("teams")


@router.api_route("/sitemap-results.xml", methods=["GET", "HEAD"])
def sitemap_results():
    return _urlset("results")


HOME_LINKS_ID = "sqSeoSiteLinks"
# 경기판 (gyeonggipan.com) is the sister watch guide: what to watch, when and where.
# Its indexable pages only (its /match/ pages are noindex).
GYEONGGIPAN = "https://gyeonggipan.com"
SISTER_WATCH_HTML = (
    "<h2>무엇을 볼까 · 시청 가이드 (경기판)</h2><ul>"
    f'<li><a href="{GYEONGGIPAN}/this-week/">이번 주 볼만한 경기</a></li>'
    f'<li><a href="{GYEONGGIPAN}/previews/">경기별 관전 포인트</a></li>'
    f'<li><a href="{GYEONGGIPAN}/watch/">리그별 중계 안내</a></li>'
    f'<li><a href="{GYEONGGIPAN}/guides/">종목별 보는 법</a></li></ul>'
)


def home_links_html() -> str:
    """Plain links for the home page's initial HTML.

    The home screen is drawn by JS, so crawlers saw almost no links. This is a
    visible footer block with public reports, live scores, league tables and
    links to the last 7 days of results on ZynkTV."""
    reports = _cached(
        "home:public-reports",
        lambda: "".join(
            f'<li><a href="/?post={post_id}">{_e(title.partition("] ")[2] or title.strip("[]").split(" ", 1)[-1])}</a></li>'
            for post_id, title in PUBLIC_REPORT_TITLES.items()
            if public_report(post_id)
        ),
    )
    leagues = "".join(f'<li><a href="/standings/{s}">{_e(n)} 순위</a></li>' for s, (_c, n) in STANDINGS_LEAGUES.items())
    try:
        from app import sportiq_results_pages as rp
        # Date search belongs to zynktv (our /livescore/{date} pages are noindex),
        # so the home footer sends crawlers and people to zynktv's page for that day.
        days = "".join(
            f'<li><a href="{rp.ZYNKTV}/schedule/{d.isoformat()}">{d.month}월 {d.day}일 결과</a></li>'
            for d in rp.window()[:7]
        )
    except Exception:
        days = ""
    try:
        recent = rp.home_recent_results_html()
    except Exception:
        recent = ""
    css = (
        f"#{HOME_LINKS_ID}{{max-width:80rem;margin:24px auto 0;padding:16px;border-top:1px solid #2c3038;"
        "font-size:13px;color:#c4c9d1}"
        f"#{HOME_LINKS_ID} h2{{font-size:13px;font-weight:700;color:#f3f5f7;margin:10px 0 6px}}"
        f"#{HOME_LINKS_ID} ul{{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;list-style:none;margin:0;padding:0}}"
        f"#{HOME_LINKS_ID} a{{color:#c4c9d1;text-decoration:none}}#{HOME_LINKS_ID} a:hover{{color:#ff6372}}"
        f"#{HOME_LINKS_ID} a.sq-qp-cta{{display:inline-flex;align-items:center;gap:5px;padding:5px 11px;"
        "border-radius:999px;background:#ff4d5e;color:#14161b;font-weight:800}"
        f"#{HOME_LINKS_ID} a.sq-qp-cta:hover{{background:#ff6372;color:#fff}}"
        "#sqTopQuickPickBtn{min-height:32px;display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box;gap:4px;padding:6px 11px;border-radius:999px;"
        "background:rgba(255,77,94,.16);border:1px solid rgba(255,77,94,.55);color:#ff8590;font-size:12.5px;"
        "font-weight:700;letter-spacing:-0.01em;text-decoration:none;white-space:nowrap;flex-shrink:0}"
        "#sqTopQuickPickBtn:hover{background:#ff4d5e;color:#14161b}"
        "@media(max-width:640px){#sqTopQuickPickBtn{min-height:32px;display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box;padding:5px 8px;font-size:11px}}"
        "header .mx-auto{flex-wrap:wrap !important}"
        "html,body{max-width:100%;overflow-x:hidden}@supports(overflow-x:clip){html,body{overflow-x:clip}}"
        "#sqProHubTopFunnel{grid-column:1 / -1 !important;width:100% !important;max-width:100% !important;min-width:0 !important;box-sizing:border-box !important}"
        "main.grid>*,#sqV4618SportTabs,#sqV31DateCalendarBar,.sq-v39-sf-group,#dcLauncherGrid{min-width:0;max-width:100%;box-sizing:border-box}"
        "#sqV4618SportTabs,#sqV31DateCalendarBar,.sq-v39-sf-group{overflow-x:auto;-webkit-overflow-scrolling:touch}"
        "@media(max-width:768px){select#dcLeagueSel{font-size:16px !important;min-height:36px !important;line-height:1.25 !important}#dcLauncherGrid{max-width:100% !important;overflow-x:auto}}"
    )
    js = (
        "<script>(function(){if(document.getElementById('sqTopQuickPickBtn'))return;"
        "var els=document.querySelectorAll('header button,header a,nav button,nav a,button');"
        "for(var i=0;i<els.length;i++){var t=(els[i].textContent||'').trim();"
        "if(t.indexOf('+ 분석 작성')!==-1&&els[i].parentElement){"
        "var a=document.createElement('a');a.id='sqTopQuickPickBtn';a.href='/picks';a.textContent='⚡ 3줄 퀵 픽';"
        "els[i].parentElement.insertBefore(a,els[i]);break;}}})();</script>"
    )
    return (
        f'<style>{css}</style><nav id="{HOME_LINKS_ID}" aria-label="SportIQ 바로가기">'
        + recent
        + (f"<h2>공개 경기 분석과 리포트</h2><ul>{reports}</ul>" if reports else "")
        + '<h2>승부예측 3줄 퀵 픽 · 실측 리더보드</h2><ul>'
        '<li><a class="sq-qp-cta" href="/picks">⚡ 3줄 퀵 픽 바로 쓰기</a></li>'
        '<li><a href="/picks">전체 3줄 퀵 픽 목록</a></li>'
        '<li><a href="/leaderboard">실측 승부예측 리더보드</a></li>'
        '<li><a href="/matches">오늘 정규 매치 허브</a></li>'
        '<li><a href="/tools/win-expectancy">기대승률 계산기</a></li>'
        '<li><a href="/tools/simulator">승부예측 시뮬레이터</a></li>'
        '<li><a href="/tools/tactical-board">포메이션 전술 보드</a></li>'
        '<li><a href="/sitemap-picks.xml">3줄 퀵 픽 사이트맵</a></li></ul>'
        + '<h2>라이브스코어·순위표</h2><ul>'
        '<li><a href="/livescore">오늘 라이브스코어</a></li><li><a href="/matches">종목별 매치 허브</a></li><li><a href="/standings">리그 순위표 전체</a></li>'
        f"{leagues}</ul>"
        + (f"<h2>지난 경기 결과</h2><ul>{days}</ul>" if days else "")
        + SISTER_WATCH_HTML
        + '<h2>안내</h2><ul><li><a href="/about">SportIQ 소개</a></li><li><a href="/privacy">개인정보처리방침</a></li></ul>'
        + f"</nav>{js}"
    )

def _clean_home_head(html_text: str) -> str:
    if not html_text or "</head>" not in html_text:
        return html_text
    head_end = html_text.find("</head>")
    head = html_text[:head_end]
    tail = html_text[head_end:]
    robots_pat = re.compile(r'[ \t]*<meta\s+name=["\']robots["\'][^>]*>\s*\n?', re.I)
    m_rob = robots_pat.search(head)
    m_desc = re.search(r'<meta\s+name=["\']description["\'][^>]*>', head, re.I)
    if m_rob and m_desc:
        rob_tag = m_rob.group(0).strip()
        head = robots_pat.sub("", head)
        head = re.sub(
            r'(<meta\s+name=["\']description["\'][^>]*>)',
            lambda m: f"{m.group(1)}\n  {rob_tag}",
            head,
            count=1,
            flags=re.I,
        )

    def _strip_search_action(m: re.Match) -> str:
        prefix, raw_json, suffix = m.group(1), m.group(2), m.group(3)
        try:
            data = json.loads(raw_json)
        except Exception:
            return m.group(0)
        changed = False
        if isinstance(data, dict):
            graph = data.get("@graph")
            if isinstance(graph, list):
                for node in graph:
                    if isinstance(node, dict) and node.get("@type") == "WebSite" and "potentialAction" in node:
                        node.pop("potentialAction", None)
                        changed = True
            elif data.get("@type") == "WebSite" and "potentialAction" in data:
                data.pop("potentialAction", None)
                changed = True
        if not changed:
            return m.group(0)
        return f"{prefix}{json.dumps(data, ensure_ascii=False)}{suffix}"

    out = re.sub(
        r'(<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>)(.*?)(</script>)',
        _strip_search_action,
        head + tail,
        flags=re.I | re.S,
    )
    return out



def inject_home_links(html_text: str) -> str:
    if not html_text or HOME_LINKS_ID in html_text or "</body>" not in html_text:
        return html_text
    html_text = _clean_home_head(html_text)
    i = html_text.rfind("</body>")
    return html_text[:i] + home_links_html() + "\n" + html_text[i:]


_RSS_FRESH_TTL = 300.0
_RSS_STALE_TTL = 3600.0
_RSS_LOCK = threading.Lock()
_RSS_REFRESHING = [False]
_RSS_PAGES_CACHE: Dict[str, Tuple[float, List[Tuple[str, str, str]]]] = {}


def _build_rss_pages_uncached() -> List[Tuple[str, str, str]]:
    pages: List[Tuple[str, str, str]] = [
        ("/livescore", "오늘 라이브스코어 · 실시간 스포츠 스코어", "오늘 경기의 실시간 스코어와 경기 상태를 리그별로 모았습니다."),
        ("/matches", "오늘 정규 매치 허브 · 경기별 일정·스코어", "종목·상태별 실시간 경기 현황과 구단 최근 폼 지표를 한곳에서 모았습니다."),
        ("/leaderboard", "실측 승부예측 리더보드 · 킥오프 잠금 전적 순위", "경기 시작 전 잠금 및 종료 스코어로 자동 채점된 3줄 퀵 픽 실측 순위입니다."),
    ]
    has_data_map = _check_standings_slugs_parallel(list(STANDINGS_LEAGUES.keys()))
    pages += [
        (f"/standings/{slug}", f"{name} 순위표", f"{name} 현재 순위표: 경기 수, 승·무·패, 득실차, 승점(승률).")
        for slug, (_c, name) in STANDINGS_LEAGUES.items()
        if has_data_map.get(slug, False)      # no noindex pages in the feed
    ]
    return pages


def _refresh_rss_pages_bg() -> None:
    try:
        pages = _build_rss_pages_uncached()
        with _RSS_LOCK:
            _RSS_PAGES_CACHE["rss"] = (time.monotonic(), pages)
    except Exception:
        pass
    finally:
        with _RSS_LOCK:
            _RSS_REFRESHING[0] = False


def _get_rss_pages_cached() -> List[Tuple[str, str, str]]:
    if not _can_use_sitemap_pages_cache():
        return _build_rss_pages_uncached()

    now_m = time.monotonic()
    with _RSS_LOCK:
        hit = _RSS_PAGES_CACHE.get("rss")
        if hit is not None:
            age = now_m - hit[0]
            if age < _RSS_FRESH_TTL:
                return list(hit[1])
            if age < _RSS_STALE_TTL:
                if not _RSS_REFRESHING[0]:
                    _RSS_REFRESHING[0] = True
                    threading.Thread(
                        target=_refresh_rss_pages_bg,
                        name="sq-rss-pages-swr",
                        daemon=True,
                    ).start()
                return list(hit[1])

    pages = _build_rss_pages_uncached()
    with _RSS_LOCK:
        _RSS_PAGES_CACHE["rss"] = (time.monotonic(), pages)
    return list(pages)


def _rss_pick_items(pub_rfc_xml: str, limit: int = 15) -> List[str]:
    out: List[str] = []
    try:
        from email.utils import format_datetime
        from app import sportiq_quick_picks as qp
        picks = qp.list_recent_picks(limit=max(limit * 2, 20)) or []
        for p in picks:
            if not qp.is_indexable_pick(p):
                continue
            st = str(p.get("settlement_status") or "pending").strip().lower()
            try:
                from app import sportiq_pick_ledger as _pl
                _verified = _pl.is_verifiable_pick(p.get("created_at"), p.get("kickoff_at"))
            except Exception:
                _verified = False
            prefix = "[실측 적중] " if (st == "hit" and _verified) else ""
            raw_title = re.sub(r"분석", "정리", str(p.get("headline") or p.get("match_label") or "").strip())
            lg_name = qp.ALLOWED_LEAGUES.get(str(p.get("league") or ""), str(p.get("league") or ""))
            raw_desc = re.sub(
                r"분석",
                "정리",
                f"[{lg_name}] {p.get('match_label', '')} — {p.get('line1_reason', '')} / {p.get('line3_pick', '')}",
            )[:240]
            pub_str = pub_rfc_xml
            try:
                dt_raw = str(p.get("created_at") or "").strip()
                if dt_raw:
                    dt_obj = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
                    if dt_obj.tzinfo is None:
                        dt_obj = dt_obj.replace(tzinfo=KST)
                    pub_str = _e(format_datetime(dt_obj.astimezone(KST)))
            except Exception:
                pub_str = pub_rfc_xml
            link = f"{SITE}/picks/{int(p['id'])}"
            out.append(
                "    <item>\n"
                f"      <title>{_e(prefix + raw_title)}</title>\n"
                f"      <link>{link}</link>\n"
                f'      <guid isPermaLink="true">{link}</guid>\n'
                f"      <description>{_e(raw_desc)}</description>\n"
                f"      <pubDate>{pub_str}</pubDate>\n"
                "    </item>"
            )
            if len(out) >= limit:
                break
    except Exception:
        return []
    return out


def rss_items(pub_rfc_xml: str) -> List[str]:
    """Feed items for the public pages and indexable quick picks (pub_rfc_xml is already XML-escaped)."""
    pages = _get_rss_pages_cached()
    base_items = [
        "    <item>\n"
        f"      <title>{_e(t)}</title>\n"
        f"      <link>{SITE}{p}</link>\n"
        f'      <guid isPermaLink="true">{SITE}{p}</guid>\n'
        f"      <description>{_e(d)}</description>\n"
        f"      <pubDate>{pub_rfc_xml}</pubDate>\n"
        "    </item>"
        for p, t, d in pages
    ]
    return base_items + _rss_pick_items(pub_rfc_xml)


class ForwardedProtoMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            for k, v in scope.get("headers") or []:
                if k == b"x-forwarded-proto":
                    proto = v.decode("latin-1").split(",")[0].strip().lower()
                    if proto in ("http", "https"):
                        ws = scope["type"] == "websocket"
                        scope = dict(scope, scheme=("wss" if proto == "https" else "ws") if ws else proto)
                    break

        is_http = scope.get("type") == "http"
        is_https = is_http and scope.get("scheme") == "https"
        qs_bytes = scope.get("query_string") or b""
        need_root_no_idx = False
        if is_http and scope.get("method") in ("GET", "HEAD") and scope.get("path") == "/" and qs_bytes:
            qs_map = parse_qs(qs_bytes.decode("latin-1", errors="ignore"), keep_blank_values=True)
            if not (qs_map.get("post") and any(v.strip() for v in qs_map["post"])):
                need_root_no_idx = True

        if is_https or need_root_no_idx:
            start_msg: Dict[str, Any] = {}
            chunks: List[bytes] = []
            buf_html = False

            async def _send(message):
                nonlocal buf_html
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers") or [])
                    if is_https and not any(k.lower() == b"strict-transport-security" for k, _v in headers):
                        headers.append((b"strict-transport-security", HSTS_VALUE.encode("latin-1")))
                    if need_root_no_idx:
                        ctype = next((v for k, v in headers if k.lower() == b"content-type"), b"").lower()
                        enc = next((v for k, v in headers if k.lower() == b"content-encoding"), b"")
                        if not any(k.lower() == b"x-robots-tag" for k, _v in headers):
                            headers.append((b"x-robots-tag", NOINDEX.encode("latin-1")))
                        if ctype.startswith(b"text/html") and not enc and scope.get("method") == "GET":
                            buf_html = True
                            start_msg.update(message)
                            start_msg["headers"] = headers
                            return
                    message = dict(message, headers=headers)
                elif message["type"] == "http.response.body" and buf_html:
                    chunks.append(message.get("body", b""))
                    if message.get("more_body"):
                        return
                    raw_body = b"".join(chunks)
                    try:
                        patched = set_robots(raw_body.decode("utf-8"), NOINDEX).encode("utf-8")
                    except UnicodeDecodeError:
                        patched = raw_body
                    hdrs = [(k, v) for k, v in (start_msg.get("headers") or []) if k.lower() != b"content-length"]
                    hdrs.append((b"content-length", str(len(patched)).encode("latin-1")))
                    await send(dict(start_msg, headers=hdrs))
                    await send({"type": "http.response.body", "body": patched, "more_body": False})
                    return
                await send(message)

            await self.app(scope, receive, _send)
            return
        await self.app(scope, receive, send)


HSTS_VALUE = "max-age=31536000"
