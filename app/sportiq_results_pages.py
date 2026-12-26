"""Server-rendered daily results: /livescore/{YYYY-MM-DD}.

Scores and results only (billnojay's role). Schedules, previews and
head-to-head belong to zynktv/ergrow, so:
  * only past KST dates in the last WINDOW_DAYS days get a page,
  * today redirects (301) to /livescore, future and older dates are 404,
  * only finished games are listed (final scores), nothing scheduled.

Data: ESPN's public scoreboards for the team-page leagues plus UCL and
K League 1. A KST day spans two ESPN (US) dates, so both are read and games
are kept by their KST start date. A finished day never changes, so it is
fetched once and stored in the lounge SQLite table seo_daily_results (also
in the PG snapshot list, so it survives redeploys). The table has one row
per date, so widening the window later needs no schema change.

KBL, WKBL and the V-League are not on ESPN: their finished games come from the
leagues' own season schedules (kept in memory by the server's background loop)
and are added when the page is drawn, not stored in the table.

Index rule (2026-11-26): date pages are noindex,follow and not in the sitemap
or IndexNow. Date search ("11월 24일 경기 결과") belongs to zynktv's
/schedule/{date} (three-site roles, sports-creator-ai docs/match-pages-design.md
A-2), so the two sites do not compete for it. The pages stay for visitors and
link to the same day on zynktv. INDEX_DATE_PAGES = True restores the old rule
(at least MIN_FINISHED finished games -> index + sitemap).
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

KST = timezone(timedelta(hours=9))
SITE = "https://billnojay.com"
ESPN_SITE = "https://site.api.espn.com/apis/site/v2/sports"
WINDOW_DAYS = 60
MIN_FINISHED = 5
TABLE = "seo_daily_results"
INDEX_DATE_PAGES = False
ZYNKTV = "https://zynktv.com"
ZYNKTV_PAST_DAYS = 30          # zynktv /schedule/{date} covers today-30 .. today+7
WD_KO = ["월", "화", "수", "목", "금", "토", "일"]

# (key, ESPN path, sport, Korean league name, team-page league or None)
RESULT_LEAGUES: List[Tuple[str, str, str, str, Optional[str]]] = [
    ("EPL", "soccer/eng.1", "soccer", "프리미어리그", "epl"),
    ("LALIGA", "soccer/esp.1", "soccer", "라리가", "laliga"),
    ("BUNDESLIGA", "soccer/ger.1", "soccer", "분데스리가", "bundesliga"),
    ("SERIEA", "soccer/ita.1", "soccer", "세리에 A", "seriea"),
    ("LIGUE1", "soccer/fra.1", "soccer", "리그 1", "ligue1"),
    ("UCL", "soccer/uefa.champions", "soccer", "UEFA 챔피언스리그", None),
    ("KLEAGUE", "soccer/kor.1", "soccer", "K리그1", None),
    ("JLEAGUE", "soccer/jpn.1", "soccer", "J1리그", "jleague"),
    ("MLS", "soccer/usa.1", "soccer", "MLS", "mls"),
    ("NBA", "basketball/nba", "basketball", "NBA", "nba"),
    ("WNBA", "basketball/wnba", "basketball", "WNBA", "wnba"),
    ("NHL", "hockey/nhl", "hockey", "NHL", "nhl"),
    ("NFL", "football/nfl", "american_football", "NFL", "nfl"),
    ("MLB", "baseball/mlb", "baseball", "MLB", "mlb"),
]

# Korean leagues ESPN does not carry: (key, sport, Korean league name)
DOMESTIC_LEAGUES: List[Tuple[str, str, str]] = [
    ("KBL", "basketball", "KBL"),
    ("WKBL", "basketball", "WKBL"),
    ("VLEAGUE_M", "volleyball", "V-리그 남자부"),
    ("VLEAGUE_W", "volleyball", "V-리그 여자부"),
]

router = APIRouter(tags=["result-pages"])
_READY = [False]
_WARM_LOCK = threading.Lock()
_WARMING = [False]
_MEM: Dict[str, Tuple[float, Dict[str, Any]]] = {}     # unfinished days (yesterday) cached in memory
_MEM_TTL = 1800.0


def today_kst() -> date:
    return datetime.now(KST).date()


def window(today: Optional[date] = None) -> List[date]:
    """Past dates that get a page, newest first (yesterday .. today-WINDOW_DAYS)."""
    t = today or today_kst()
    return [t - timedelta(days=i) for i in range(1, WINDOW_DAYS + 1)]


# --------------------------------------------------------------------------
# storage
# --------------------------------------------------------------------------
def _conn():
    from app import sportiq_auto_analyst as aa

    return aa._get_conn()


def _ensure_table() -> None:
    if _READY[0]:
        return
    with _conn() as c:
        c.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
            day TEXT PRIMARY KEY, payload TEXT NOT NULL, finished INTEGER NOT NULL, fetched_at REAL NOT NULL)""")
    try:
        from app import sportiq_auto_analyst as aa
        tables = aa._PG_SNAPSHOT_TABLES
        if TABLE not in tables:
            aa._PG_SNAPSHOT_TABLES = (list(tables) + [TABLE]) if isinstance(tables, list) else tuple(tables) + (TABLE,)
        aa._restore_snapshots_from_pg()
    except Exception:
        pass
    _READY[0] = True


_SWR_LOCK = threading.Lock()
_SWR_INFLIGHT: set = set()
_SWR_FRESH_TTL = 1800.0
_SWR_STALE_MAX = 7200.0


def _load_with_ts(day: date) -> Tuple[Optional[Dict[str, Any]], float]:
    _ensure_table()
    with _conn() as c:
        row = c.execute(f"SELECT payload, fetched_at FROM {TABLE} WHERE day = ?", (day.isoformat(),)).fetchone()
    if not row:
        return None, 0.0
    try:
        return json.loads(row[0]), float(row[1] or 0.0)
    except (TypeError, ValueError):
        return None, 0.0


def _load(day: date) -> Optional[Dict[str, Any]]:
    data, _ts = _load_with_ts(day)
    return data


def _save(day: date, payload: Dict[str, Any]) -> None:
    _ensure_table()
    with _conn() as c:
        c.execute(f"INSERT OR REPLACE INTO {TABLE} (day, payload, finished, fetched_at) VALUES (?, ?, ?, ?)",
                  (day.isoformat(), json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                   int(payload.get("finished") or 0), time.time()))
    try:
        from app import sportiq_auto_analyst as aa
        aa._backup_tables_to_pg(TABLE)
    except Exception:
        pass


def stored_counts() -> Dict[str, int]:
    """day -> finished games for every stored day."""
    _ensure_table()
    with _conn() as c:
        return {r[0]: int(r[1]) for r in c.execute(f"SELECT day, finished FROM {TABLE}").fetchall()}


# --------------------------------------------------------------------------
# ESPN
# --------------------------------------------------------------------------
_RESULT_FETCH_SLOTS = threading.BoundedSemaphore(10)


def _fetch(url: str) -> Optional[Dict[str, Any]]:
    from app import sportiq_datacenter as dc
    with _RESULT_FETCH_SLOTS:
        data = dc._fetch_json(url, timeout=3.5)
    return data if isinstance(data, dict) else None


def _score(c: Dict[str, Any]) -> Optional[int]:
    s = c.get("score")
    if isinstance(s, dict):
        s = s.get("value", s.get("displayValue"))
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def _parse(data: Optional[Dict[str, Any]], day: date) -> List[Dict[str, Any]]:
    out = []
    for ev in (data or {}).get("events") or []:
        try:
            comp = (ev.get("competitions") or [])[0]
            st = (((comp.get("status") or ev.get("status") or {}).get("type")) or {})
            if str(st.get("state")) != "post" or st.get("completed") is False:
                continue
            when = datetime.fromisoformat(str(comp.get("date") or ev.get("date")).replace("Z", "+00:00")).astimezone(KST)
            if when.date() != day:
                continue
            cs = comp.get("competitors") or []
            home = next(c for c in cs if c.get("homeAway") == "home")
            away = next(c for c in cs if c.get("homeAway") == "away")
            hs, as_ = _score(home), _score(away)
            if hs is None or as_ is None:
                continue
            out.append({
                "id": str(ev.get("id") or ""), "start": when.isoformat(),
                "home": {"id": str((home.get("team") or {}).get("id") or ""), "name": str((home.get("team") or {}).get("displayName") or "")},
                "away": {"id": str((away.get("team") or {}).get("id") or ""), "name": str((away.get("team") or {}).get("displayName") or "")},
                "hs": hs, "as": as_, "detail": str(st.get("shortDetail") or st.get("detail") or ""),
            })
        except (StopIteration, IndexError, ValueError, TypeError, AttributeError):
            continue
    return out


def _backfill_day_matches_to_hub(day: date, res: Optional[Dict[str, Any]]) -> None:
    """Backfills finished archive matches for `day` into pro_hub_matches without IndexNow ping."""
    if not isinstance(res, dict) or not res.get("leagues"):
        return
    try:
        from app import sportiq_pro_hub as ph
        from app import sportiq_team_pages as tp
        day_iso = day.isoformat()
        meta = {k: (path, sport, name, tl) for k, path, sport, name, tl in RESULT_LEAGUES}
        to_upsert: List[Dict[str, Any]] = []
        for lg in (res.get("leagues") or []):
            lg_key = str(lg.get("key") or "")
            if lg_key not in meta:
                continue
            _path, sport, lg_name, _tl = meta[lg_key]
            for g in (lg.get("games") or []):
                h_raw = str((g.get("home") or {}).get("name") or "").strip()
                a_raw = str((g.get("away") or {}).get("name") or "").strip()
                if not h_raw or not a_raw:
                    continue
                h_ko = tp.korean_name(h_raw, sport) or h_raw
                a_ko = tp.korean_name(a_raw, sport) or a_raw
                gid = str(g.get("id") or f"{h_raw}:{a_raw}")
                m_key = f"espn:{lg_key.lower()}:{gid}"
                to_upsert.append({
                    "match_key": m_key,
                    "sport": sport,
                    "league": lg_name,
                    "home_team": h_ko,
                    "away_team": a_ko,
                    "home_score": str(g.get("hs")) if g.get("hs") is not None else "",
                    "away_score": str(g.get("as")) if g.get("as") is not None else "",
                    "state": "post",
                    "status_text": str(g.get("detail") or "종료"),
                    "kickoff_kst": str(g.get("start") or day_iso)[:16].replace("T", " "),
                    "match_date": day_iso,
                })
        if to_upsert:
            ph.upsert_matches_to_hub(to_upsert, notify_indexnow=False)
    except Exception:
        pass


def _collect_league_day(args: Tuple[str, str, date]) -> Tuple[str, int, List[Dict[str, Any]]]:
    key, path, day = args
    games: Dict[str, Dict[str, Any]] = {}
    ok = 0
    for d in (day - timedelta(days=1), day):
        data = _fetch(f"{ESPN_SITE}/{path}/scoreboard?dates={d.strftime('%Y%m%d')}&limit=200")
        if data is not None:
            ok += 1
        for g in _parse(data, day):
            games[g["id"]] = g
    return key, ok, sorted(games.values(), key=lambda g: g["start"])


def _collect(day: date, timeout_sec: float = 4.5) -> Optional[Dict[str, Any]]:
    """All finished games of one KST day, or None when every request failed."""
    from app import sportiq_team_pages as tp
    tasks = [(key, path, day) for key, path, _sport, _name, _tl in RESULT_LEAGUES]
    leagues: List[Dict[str, Any]] = []
    ok = 0
    if tp._espn_is_mocked():
        results = [_collect_league_day(t) for t in tasks]
    else:
        results = []
        with ThreadPoolExecutor(max_workers=10) as ex:
            fut_map = {ex.submit(_collect_league_day, t): t[0] for t in tasks}
            try:
                for fut in as_completed(fut_map, timeout=timeout_sec):
                    try:
                        results.append(fut.result())
                    except Exception:
                        pass
            except FuturesTimeoutError:
                for fut in fut_map:
                    if not fut.done():
                        fut.cancel()
    for key, lg_ok, lg_games in results:
        ok += lg_ok
        if lg_games:
            leagues.append({"key": key, "games": lg_games})
    if ok == 0:
        return None
    return {"day": day.isoformat(), "leagues": leagues, "finished": sum(len(l["games"]) for l in leagues)}


def _refresh_day_results_bg(day: date) -> None:
    day_iso = day.isoformat()
    try:
        res = _collect(day)
        if res is not None:
            _MEM[day_iso] = (time.time(), res)
            _save(day, res)
            _backfill_day_matches_to_hub(day, res)
    except Exception:
        pass
    finally:
        with _SWR_LOCK:
            _SWR_INFLIGHT.discard(day_iso)


def day_results(day: date) -> Optional[Dict[str, Any]]:
    """Stored results with SQLite SWR for recent days (fresh <= 1800s, stale-while-revalidate 1800..7200s)."""
    day_iso = day.isoformat()
    final = day <= today_kst() - timedelta(days=2)
    if final:
        hit = _load(day)
        if hit is not None:
            _backfill_day_matches_to_hub(day, hit)
            return hit
    else:
        now_t = time.time()
        mem = _MEM.get(day_iso)
        if mem and (now_t - mem[0]) < _MEM_TTL:
            return mem[1]
        stored, fetched_at = _load_with_ts(day)
        if stored is not None and fetched_at > 0:
            age = now_t - fetched_at
            if age < _SWR_FRESH_TTL:
                _MEM[day_iso] = (fetched_at, stored)
                return stored
            if age <= _SWR_STALE_MAX:
                _MEM[day_iso] = (now_t, stored)
                with _SWR_LOCK:
                    if day_iso not in _SWR_INFLIGHT:
                        _SWR_INFLIGHT.add(day_iso)
                        threading.Thread(
                            target=_refresh_day_results_bg,
                            args=(day,),
                            daemon=True,
                            name=f"sq-res-swr-{day_iso}",
                        ).start()
                return stored
    res = _collect(day)
    if res is None:
        return _load(day)
    if final:
        _save(day, res)
    else:
        _MEM[day_iso] = (time.time(), res)
        _save(day, res)          # replaced once the day is final
    _backfill_day_matches_to_hub(day, res)
    return res


def warm_window_async() -> None:
    """Fill missing stored days in the background (one at a time).
    SPORTIQ_RESULTS_WARM=0 turns it off (tests)."""
    import os

    if os.environ.get("SPORTIQ_RESULTS_WARM") == "0":
        return
    with _WARM_LOCK:
        if _WARMING[0]:
            return
        _WARMING[0] = True

    def run():
        try:
            have = stored_counts()
            for d in window():
                if d.isoformat() not in have and d <= today_kst() - timedelta(days=2):
                    day_results(d)
                    time.sleep(1.0)      # about 28 ESPN requests per day: keep the pace gentle
        except Exception:
            pass
        finally:
            _WARMING[0] = False

    threading.Thread(target=run, name="seo-results-warm", daemon=True).start()


def sitemap_result_days() -> List[str]:
    """Indexable stored days in the window (newest first); none while INDEX_DATE_PAGES is off."""
    if not INDEX_DATE_PAGES:
        return []
    try:
        have = stored_counts()
    except Exception:
        return []
    days = [d.isoformat() for d in window()]
    return [d for d in days if have.get(d, 0) >= MIN_FINISHED]


# --------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------
def _e(v: Any) -> str:
    import html

    return html.escape(str(v if v is not None else ""), quote=True)


def date_ko(d: date) -> str:
    return f"{d.year}년 {d.month}월 {d.day}일"


def _team_link(league: Optional[str], team: Dict[str, Any], sport: str) -> str:
    from app import sportiq_team_pages as tp

    name = tp.korean_name(team["name"], sport) or team["name"]
    if league:
        slug = next((t["slug"] for t in tp.league_teams(league) if t["id"] == team["id"]), None)
        if slug:
            return f'<a href="/team/{_e(league)}/{_e(slug)}">{_e(name)}</a>'
    return _e(name)


def _league_meta() -> Dict[str, Tuple[str, str, Optional[str]]]:
    """key -> (sport, Korean league name, team-page league or None)"""
    meta: Dict[str, Tuple[str, str, Optional[str]]] = {k: (sport, name, tl) for k, _path, sport, name, tl in RESULT_LEAGUES}
    meta.update({k: (sport, name, None) for k, sport, name in DOMESTIC_LEAGUES})
    return meta


def with_domestic(day: date, res: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """`res` plus that day's finished KBL, WKBL and V-League games. Memory only, so no visitor waits for a fetch."""
    leagues: List[Dict[str, Any]] = []
    try:
        from app import sportiq_lounge_router as lr
        from app.domestic_livescore_sync import normalize_domestic_team_name as norm
        for key, _sport, _name in DOMESTIC_LEAGUES:
            hit = lr._KR_SCHED_CACHE_V4710.get(key)
            games = [
                {"home": {"name": norm(str(g.get("home") or ""), key), "id": ""},
                 "away": {"name": norm(str(g.get("away") or ""), key), "id": ""},
                 "hs": int(g["hs"]), "as": int(g["as"]), "detail": "종료"}
                for g in (hit[1] if hit else [])
                if g.get("date") == day.isoformat() and g.get("hs") is not None and g.get("as") is not None
            ]
            if games:
                leagues.append({"key": key, "games": games})
    except Exception:
        return res
    if not leagues:
        return res
    base = res or {"day": day.isoformat(), "leagues": [], "finished": 0}
    return {**base, "leagues": leagues + list(base.get("leagues") or []),
            "finished": int(base.get("finished") or 0) + sum(len(x["games"]) for x in leagues)}


def _stored_results_no_fetch(day: date) -> Optional[Dict[str, Any]]:
    """Results already in memory or SQLite; never calls ESPN (the home page must stay fast)."""
    mem = _MEM.get(day.isoformat())
    if mem:
        return mem[1]
    try:
        return _load(day)
    except Exception:
        return None


_WARM_TEAMS_INFLIGHT: set = set()


def _warm_team_leagues_bg(leagues: List[str]) -> None:
    """Load standings for leagues missing from the team-page cache, off the request thread.

    The site runs several worker processes with their own caches, so the home
    page linked team names on some responses and not on others."""
    from app import sportiq_team_pages as tp

    todo = []
    with _SWR_LOCK:
        for lg in leagues:
            if lg not in _WARM_TEAMS_INFLIGHT:
                _WARM_TEAMS_INFLIGHT.add(lg)
                todo.append(lg)
    if not todo or tp._espn_is_mocked():
        with _SWR_LOCK:
            _WARM_TEAMS_INFLIGHT.difference_update(todo)
        return

    def run() -> None:
        for lg in todo:
            try:
                tp.league_teams(lg)
            except Exception:
                pass
            finally:
                with _SWR_LOCK:
                    _WARM_TEAMS_INFLIGHT.discard(lg)

    threading.Thread(target=run, daemon=True, name="sq-home-team-warm").start()


def _team_name_cached(league: Optional[str], team: Dict[str, Any], sport: str, missing: Optional[set] = None) -> str:
    """Team name, linked to its team page only when that league's standings are already cached."""
    from app import sportiq_team_pages as tp

    name = tp.korean_name(team["name"], sport) or team["name"]
    hit = tp._CACHE.get(f"teams:{league}") if league else None
    if league and missing is not None and (not hit or time.time() - hit[0] >= tp.STANDINGS_TTL):
        missing.add(league)
    teams = (hit[1] if hit else None) or []
    slug = next((t["slug"] for t in teams if t["id"] == team["id"]), None)
    if slug:
        return f'<a href="/team/{_e(league)}/{_e(slug)}">{_e(name)}</a>'
    return _e(name)


def home_recent_results_html(max_games: int = 12, today: Optional[date] = None) -> str:
    """Yesterday's final scores as plain HTML for the home page's first response.

    The home scoreboard is drawn by JS, so crawlers saw "불러오는 중..." and no
    scores. Only stored results are used; with none, nothing is shown."""
    from app import sportiq_team_pages as tp

    day = (today or today_kst()) - timedelta(days=1)
    res = with_domestic(day, _stored_results_no_fetch(day))
    if not res:
        return ""
    meta = _league_meta()
    rows: List[str] = []
    missing: set = set()
    for lg in res.get("leagues") or []:
        if lg.get("key") not in meta:
            continue
        sport, lg_name, tl = meta[lg["key"]]
        for g in lg.get("games") or []:
            if len(rows) >= max_games:
                break
            rows.append(
                f"<li>{_e(lg_name)} · {_team_name_cached(tl, g['home'], sport, missing)} "
                f"{int(g['hs'])}:{int(g['as'])} {_team_name_cached(tl, g['away'], sport, missing)}</li>"
            )
    if missing:
        _warm_team_leagues_bg(sorted(missing))
    if not rows:
        return ""
    total = int(res.get("finished") or len(rows))
    more = (
        f'<li><a href="{ZYNKTV}/schedule/{day.isoformat()}">{day.month}월 {day.day}일 전체 결과 {total}경기 보기</a></li>'
        if total > len(rows) else ""
    )
    return f"<h2>어제({day.month}월 {day.day}일) 경기 결과</h2><ul>{''.join(rows)}{more}</ul>"


def zynktv_note(day: date, today: Optional[date] = None) -> str:
    """One line to the same day on zynktv (date search is zynktv's role), within its range."""
    today = today or today_kst()
    if not (today - timedelta(days=ZYNKTV_PAST_DAYS) <= day < today):
        return ""
    return (f'<p class="muted">{_e(date_ko(day))} 경기 일정과 경기별 상대전적·AI 예측 채점은 '
            f'<a href="{ZYNKTV}/schedule/{day.isoformat()}">징크 ZYNK</a>에서 볼 수 있습니다.</p>')


def _load_archive_enrichment(day: date, res: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Local-only lookup for persisted hub matches and settled quick picks near `day`.
    If no persisted hub matches exist for `day` yet, backfills them from `res` immediately."""
    day_iso = day.isoformat()
    hub_rows: List[Dict[str, Any]] = []
    pick_rows: List[Dict[str, Any]] = []
    try:
        from app import sportiq_pro_hub as ph
        for m in (ph.list_persisted_matches(limit=240) or []):
            if str(m.get("match_date") or "")[:10] == day_iso:
                hub_rows.append(m)
        if not hub_rows and res and res.get("leagues"):
            _backfill_day_matches_to_hub(day, res)
            for m in (ph.list_persisted_matches(limit=240) or []):
                if str(m.get("match_date") or "")[:10] == day_iso:
                    hub_rows.append(m)
    except Exception:
        hub_rows = []
    try:
        from app import sportiq_pick_ledger as pl
        from app import sportiq_quick_picks as qp
        pl.ensure_ledger_schema()
        with qp._db_tx() as ctx:
            all_settled = qp._q_all(
                ctx,
                "SELECT id, league, match_key, match_label, kickoff_at, settled_at, created_at "
                "FROM quick_picks WHERE status = 'active' AND lower(settlement_status) IN ('hit', 'miss', 'push') "
                "ORDER BY id DESC LIMIT 300",
            )
        for pk in all_settled:
            ref_iso = str(pk.get("kickoff_at") or pk.get("settled_at") or pk.get("created_at") or "")
            dt_ref = pl._parse_iso_kst(ref_iso)
            if dt_ref is None or abs((dt_ref.date() - day).days) <= 2:
                pick_rows.append(pk)
    except Exception:
        pick_rows = []
    return hub_rows, pick_rows


def _match_archive_links_html(
    day: date,
    home_en: str,
    away_en: str,
    home_ko: str,
    away_ko: str,
    hub_rows: List[Dict[str, Any]],
    pick_rows: List[Dict[str, Any]],
) -> str:
    if not hub_rows and not pick_rows:
        return ""
    try:
        from app import sportiq_pick_ledger as pl
    except Exception:
        return ""

    h_cands = [x for x in (home_ko, home_en) if x]
    a_cands = [x for x in (away_ko, away_en) if x]

    def _pair_matches(mh: str, ma: str) -> bool:
        for hc in h_cands:
            for ac in a_cands:
                if pl._teams_match(hc, ac, mh, ma):
                    return True
        return False

    matched_hub: Optional[Dict[str, Any]] = None
    for m in hub_rows:
        if _pair_matches(str(m.get("home_team") or ""), str(m.get("away_team") or "")):
            matched_hub = m
            break

    matched_picks: List[Dict[str, Any]] = []
    hub_mk = str((matched_hub or {}).get("match_key") or "").strip()
    for pk in pick_rows:
        pk_mk = str(pk.get("match_key") or "").strip()
        if hub_mk and pk_mk and hub_mk == pk_mk:
            matched_picks.append(pk)
            continue
        ph_n, pa_n = pl._split_matchup(str(pk.get("match_label") or ""))
        if ph_n and pa_n and _pair_matches(ph_n, pa_n):
            matched_picks.append(pk)

    parts: List[str] = []
    if matched_hub and matched_hub.get("canonical_path"):
        parts.append(
            f'<a href="{_e(matched_hub["canonical_path"])}" '
            'style="min-height:32px;display:inline-flex;align-items:center;padding:4px 9px;border-radius:8px;'
            'background:#22262e;border:1px solid #354156;color:#8ec0ff;font-size:.78rem;font-weight:700;'
            'text-decoration:none;white-space:nowrap;box-sizing:border-box">매치 복기 →</a>'
        )
    if matched_picks:
        first_pid = matched_picks[0]["id"]
        parts.append(
            f'<a href="/picks/{_e(first_pid)}" '
            'style="min-height:32px;display:inline-flex;align-items:center;padding:4px 9px;border-radius:8px;'
            'background:rgba(34,197,94,.14);border:1px solid rgba(34,197,94,.45);color:#4ade80;font-size:.78rem;'
            f'font-weight:700;text-decoration:none;white-space:nowrap;box-sizing:border-box">🎯 실측 픽 {len(matched_picks)}건</a>'
        )
    if not parts:
        return ""
    return f'<div style="display:inline-flex;flex-wrap:wrap;align-items:center;gap:6px;margin-left:6px">{"".join(parts)}</div>'


def build_page(day: date, res: Dict[str, Any]) -> Tuple[str, bool]:
    from app import sportiq_seo as seo
    from app import sportiq_team_pages as tp

    meta = _league_meta()
    finished = int(res.get("finished") or 0)
    indexable = INDEX_DATE_PAGES and finished >= MIN_FINISHED
    hub_rows, pick_rows = _load_archive_enrichment(day, res)
    blocks, samples = [], []
    for lg in res.get("leagues") or []:
        if lg["key"] not in meta:
            continue
        sport, lg_name, tl = meta[lg["key"]]
        trs = []
        for g in lg["games"]:
            h_ko = tp.korean_name(g["home"]["name"], sport) or g["home"]["name"]
            a_ko = tp.korean_name(g["away"]["name"], sport) or g["away"]["name"]
            extra_links = _match_archive_links_html(
                day, g["home"]["name"], g["away"]["name"], h_ko, a_ko, hub_rows, pick_rows
            )
            trs.append(
                f"<tr><td>{_team_link(tl, g['home'], sport)}</td><td class=\"num\">{g['hs']} : {g['as']}</td>"
                f"<td>{_team_link(tl, g['away'], sport)}</td><td>{_e(g.get('detail') or '종료')}{extra_links}</td></tr>"
            )
            if len(samples) < 3:
                samples.append(f"{lg_name} {h_ko} {g['hs']}-{g['as']} {a_ko}")
        blocks.append(
            f"<h2>{_e(lg_name)} ({len(lg['games'])}경기)</h2><div class='tbl-scroll'><table><thead><tr><th>홈</th>"
            f"<th class=\"num\">스코어</th><th>원정</th><th>상태</th></tr></thead><tbody>{''.join(trs)}</tbody></table></div>"
        )
    if not blocks:
        blocks.append('<p class="note">이 날짜에 끝난 주요 리그 경기가 없습니다.</p>')
    nav = []
    today_d = today_kst()
    prev_d, next_d = day - timedelta(days=1), day + timedelta(days=1)
    if prev_d in window(today_d):
        nav.append(f'<a href="/livescore/{prev_d.isoformat()}">← {_e(date_ko(prev_d))} 결과</a>')
    if next_d < today_d:
        nav.append(f'<a href="/livescore/{next_d.isoformat()}">{_e(date_ko(next_d))} 결과 →</a>')
    nav.append('<a href="/livescore">오늘 라이브스코어</a>')
    nav.append('<a href="/matches">매치 허브</a>')
    nav.append('<a href="/leaderboard">리더보드</a>')
    nav_btn_style = (
        "min-height:32px;display:inline-flex;align-items:center;justify-content:center;"
        "padding:5px 12px;border-radius:8px;background:#22262e;border:1px solid #343a46;"
        "color:#d2dae6;font-size:.84rem;font-weight:700;text-decoration:none;box-sizing:border-box"
    )
    top_date_btns: List[str] = []
    if prev_d in window(today_d):
        top_date_btns.append(
            f'<a href="/livescore/{prev_d.isoformat()}" style="{nav_btn_style}">← 전날 ({prev_d.isoformat()})</a>'
        )
    top_date_btns.append(
        f'<a href="/livescore" style="{nav_btn_style};border-color:#539bf5;color:#8ec0ff">오늘 실시간 스코어</a>'
    )
    if next_d < today_d:
        top_date_btns.append(
            f'<a href="/livescore/{next_d.isoformat()}" style="{nav_btn_style}">다음날 ({next_d.isoformat()}) →</a>'
        )
    date_nav_bar = (
        '<nav id="resDateNavBar" aria-label="결과 날짜 이동" '
        'style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:10px 0 14px">'
        f'{"".join(top_date_btns)}</nav>'
    )
    wd = WD_KO[day.weekday()]
    title = f"{date_ko(day)} 스포츠 경기 결과·최종 스코어 | SportIQ"
    desc = f"{date_ko(day)}({wd}) 끝난 {finished}경기 결과" + (f": {', '.join(samples)} 등." if samples else ".")
    intro = (f'<p class="muted">{_e(date_ko(day))}({wd}) 한국 시간 기준 · 끝난 경기 {finished}개 · '
             "축구·농구·배구·야구·하키·미식축구 주요 리그 최종 스코어</p>")
    body = intro + date_nav_bar + f'<p>{" · ".join(nav)}</p>' + "".join(blocks) + zynktv_note(day) + f'<p>{" · ".join(nav)}</p>'
    day_ld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": title,
        "url": f"{SITE}/livescore/{day.isoformat()}",
        "inLanguage": "ko-KR",
    }
    page = seo._page(f"/livescore/{day.isoformat()}", title, desc, f"{date_ko(day)} 경기 결과", body, ld=day_ld)
    if not indexable:
        page = seo.set_robots(page, seo.NOINDEX)
    return page, indexable


@router.api_route("/livescore/{day}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def result_page(day: str, request: Request):
    from app import sportiq_seo as seo

    try:
        d = date.fromisoformat(day)
        if len(day) != 10:
            raise ValueError
    except ValueError:
        d = None
    today = today_kst()
    if d == today:
        return RedirectResponse("/livescore", status_code=301)
    if d is None or d > today or d not in window(today):
        page = seo._page(request.url.path, "결과 페이지가 없습니다 | SportIQ", seo.SHORT_DESC, "결과 페이지가 없습니다",
                         f'<p>최근 {WINDOW_DAYS}일의 지난 경기 결과만 볼 수 있습니다. '
                         '<a href="/livescore">오늘 라이브스코어</a>로 이동해 주세요.</p>')
        return HTMLResponse(seo.set_robots(page, seo.NOINDEX), status_code=404, headers={"X-Robots-Tag": seo.NOINDEX})
    res = with_domestic(d, day_results(d))
    if res is None:
        res = {"day": d.isoformat(), "leagues": [], "finished": 0}
    html_text, indexable = build_page(d, res)
    headers = {"Cache-Control": "public, max-age=300, stale-while-revalidate=3600"}
    if not indexable:
        headers["X-Robots-Tag"] = seo.NOINDEX
    return HTMLResponse(html_text, headers=headers)


def recent_links_html(n: int = 7) -> str:
    days = window()[:n]
    return " · ".join(f'<a href="/livescore/{d.isoformat()}">{d.month}월 {d.day}일</a>' for d in days)
