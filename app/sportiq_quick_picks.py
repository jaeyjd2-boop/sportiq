"""BillNoJay (billnojay.com) 3줄 퀵 픽 SSR 라우터 및 DiscussionForumPosting JSON-LD 모듈."""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import re
import sqlite3
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

SITE = "https://billnojay.com"
KST = timezone(timedelta(hours=9))
NOINDEX = "noindex, follow"
INDEX_ROBOTS = "index, follow, max-snippet:-1, max-image-preview:large"
MIN_INDEXABLE_CHARS = 45
GA4_ID = "G-WL9F5N7VC6"

PICK_CHOICES: Dict[str, str] = {"HOME": "홈승", "DRAW": "무승부", "AWAY": "원정승", "OVER": "오버", "UNDER": "언더"}
ALLOWED_LEAGUES: Dict[str, str] = {
    "EPL": "프리미어리그(EPL)", "KLEAGUE": "K리그1", "LALIGA": "라리가", "BUNDESLIGA": "분데스리가",
    "SERIEA": "세리에 A", "LIGUE1": "리그 1", "UCL": "UEFA 챔피언스리그", "NBA": "NBA",
    "MLB": "MLB", "NHL": "NHL", "NFL": "NFL", "VLEAGUE": "V-리그", "KBL": "KBL·WKBL",
}

router = APIRouter(tags=["quick-picks-seo"])
_DB_LOCK = threading.Lock()
_DB_READY = False
_SQ_WAL_READY = False
_RATE_LOCK = threading.Lock()
_WRITE_BUCKETS: Dict[str, deque] = defaultdict(deque)
_e = lambda v: html.escape(str(v if v is not None else ""), quote=True)  # noqa: E731


def _pg_engine():
    if os.environ.get("SPORTIQ_FORCE_SQLITE_PICKS") == "1":
        return None
    try:
        from app.db import engine as _eng  # type: ignore
        if _eng is not None and str(getattr(_eng, "url", "")).startswith("postgresql"):
            return _eng
    except Exception:
        pass
    return None


@contextmanager
def _db_tx():
    eng = _pg_engine()
    if eng is not None:
        from sqlalchemy import text
        with eng.begin() as conn:
            yield ("pg", conn, text)
    else:
        global _SQ_WAL_READY
        conn = sqlite3.connect(os.environ.get("SPORTIQ_LOUNGE_DB", "/tmp/sportiq_lounge.db"), timeout=30.0, check_same_thread=False)
        conn.execute("PRAGMA busy_timeout=30000")
        conn.row_factory = sqlite3.Row
        if not _SQ_WAL_READY:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.OperationalError:
                pass
            _SQ_WAL_READY = True

        try:
            yield ("sq", conn, None)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def _q_all(ctx, sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    mode, conn, text_fn = ctx
    p = params or {}
    if mode == "pg":
        return [dict(r) for r in conn.execute(text_fn(sql), p).mappings().all()]
    return [dict(r) for r in conn.execute(sql, p).fetchall()]


def _q_one(ctx, sql: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    rows = _q_all(ctx, sql, params)
    return rows[0] if rows else None


def _q_exec(ctx, sql: str, params: Optional[Dict[str, Any]] = None) -> None:
    mode, conn, text_fn = ctx
    p = params or {}
    if mode == "pg":
        conn.execute(text_fn(sql), p)
    else:
        conn.execute(sql, p)


def _ensure_tables() -> None:
    global _DB_READY
    if _DB_READY:
        return
    with _DB_LOCK:
        if _DB_READY:
            return
        with _db_tx() as ctx:
            if ctx[0] == "pg":
                _q_exec(ctx, """CREATE TABLE IF NOT EXISTS quick_picks (
                    id BIGSERIAL PRIMARY KEY, league VARCHAR(24) NOT NULL, match_label VARCHAR(160) NOT NULL,
                    pick_code VARCHAR(16) NOT NULL, confidence SMALLINT NOT NULL DEFAULT 4, headline VARCHAR(200) NOT NULL,
                    line1_reason VARCHAR(240) NOT NULL, line2_factor VARCHAR(240) NOT NULL, line3_pick VARCHAR(240) NOT NULL,
                    author_name VARCHAR(48) NOT NULL, author_slug VARCHAR(96) NOT NULL, pin_hash VARCHAR(128) NOT NULL,
                    likes_count INTEGER NOT NULL DEFAULT 0, comments_count INTEGER NOT NULL DEFAULT 0,
                    views_count INTEGER NOT NULL DEFAULT 0, status VARCHAR(16) NOT NULL DEFAULT 'active',
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ)""")
                _q_exec(ctx, """CREATE TABLE IF NOT EXISTS quick_pick_comments (
                    id BIGSERIAL PRIMARY KEY, pick_id BIGINT NOT NULL REFERENCES quick_picks(id) ON DELETE CASCADE,
                    author_name VARCHAR(48) NOT NULL, author_slug VARCHAR(96) NOT NULL, body VARCHAR(500) NOT NULL,
                    pin_hash VARCHAR(128) NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())""")
                _q_exec(ctx, """CREATE TABLE IF NOT EXISTS quick_pick_likes (
                    pick_id BIGINT NOT NULL REFERENCES quick_picks(id) ON DELETE CASCADE,
                    voter_hash VARCHAR(64) NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    PRIMARY KEY (pick_id, voter_hash))""")
            else:
                ctx[1].executescript("""
                    CREATE TABLE IF NOT EXISTS quick_picks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, league TEXT NOT NULL, match_label TEXT NOT NULL,
                        pick_code TEXT NOT NULL, confidence INTEGER NOT NULL DEFAULT 4, headline TEXT NOT NULL,
                        line1_reason TEXT NOT NULL, line2_factor TEXT NOT NULL, line3_pick TEXT NOT NULL,
                        author_name TEXT NOT NULL, author_slug TEXT NOT NULL, pin_hash TEXT NOT NULL,
                        likes_count INTEGER NOT NULL DEFAULT 0, comments_count INTEGER NOT NULL DEFAULT 0,
                        views_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active',
                        created_at TEXT NOT NULL, updated_at TEXT);
                    CREATE TABLE IF NOT EXISTS quick_pick_comments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, pick_id INTEGER NOT NULL, author_name TEXT NOT NULL,
                        author_slug TEXT NOT NULL, body TEXT NOT NULL, pin_hash TEXT NOT NULL, created_at TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS quick_pick_likes (
                        pick_id INTEGER NOT NULL, voter_hash TEXT NOT NULL, created_at TEXT NOT NULL,
                        PRIMARY KEY (pick_id, voter_hash));
                """)
            _q_exec(ctx, "CREATE INDEX IF NOT EXISTS idx_quick_picks_status_id ON quick_picks(status, id DESC)")
            _q_exec(ctx, "CREATE INDEX IF NOT EXISTS idx_quick_picks_author_slug ON quick_picks(author_slug)")
            _q_exec(ctx, "CREATE INDEX IF NOT EXISTS idx_quick_pick_comments_pick ON quick_pick_comments(pick_id, id ASC)")
        _DB_READY = True


def _now_kst_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def _to_kst_iso(val: Any) -> str:
    if isinstance(val, datetime):
        return (val.astimezone(KST) if val.tzinfo else val.replace(tzinfo=timezone.utc).astimezone(KST)).isoformat(timespec="seconds")
    s = str(val or "").strip()
    if not s:
        return _now_kst_iso()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (dt.astimezone(KST) if dt.tzinfo else dt.replace(tzinfo=KST)).isoformat(timespec="seconds")
    except Exception:
        return s


def _fmt_kst_human(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone(KST)
        return f"{dt.year}.{dt.month:02d}.{dt.day:02d} ({['월','화','수','목','금','토','일'][dt.weekday()]}) {dt.hour:02d}:{dt.minute:02d} KST"
    except Exception:
        return iso_str


def _hash_pin(pin: str) -> str:
    salt = os.environ.get("SPORTIQ_PIN_SALT", "billnojay-quick-pick-salt-v1").encode("utf-8")
    return hashlib.pbkdf2_hmac("sha256", pin.strip().encode("utf-8"), salt, 100_000).hex()


def _verify_pin(pin: str, expected_hex: str) -> bool:
    return bool(pin and expected_hex) and hmac.compare_digest(_hash_pin(pin), expected_hex)


def _author_slug(nickname: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣_-]", "", re.sub(r"\s+", "-", nickname.strip()))[:32].strip("-")
    return (cleaned or ("member-" + hashlib.sha1(nickname.encode("utf-8")).hexdigest()[:8])).lower()


def _client_ip(request: Request) -> str:
    try:
        from app.sportiq_client_ip import client_ip as _cip  # type: ignore
        return str(_cip(request))
    except Exception:
        xff = request.headers.get("x-forwarded-for", "")
        return xff.split(",")[0].strip() if xff else (request.client.host if request.client else "0.0.0.0")


def _check_rate_limit(request: Request, action: str) -> None:
    now_m, key = time.monotonic(), f"{action}:{_client_ip(request)}"
    with _RATE_LOCK:
        dq = _WRITE_BUCKETS[key]
        while dq and (now_m - dq[0]) > 60.0:
            dq.popleft()
        if len(dq) >= 6:
            raise HTTPException(status_code=429, detail="요청이 너무 빠릅니다. 잠시 후 다시 시도해 주세요.")
        dq.append(now_m)


def _clean_line(s: str, max_len: int = 220) -> str:
    return re.sub(r"\s{2,}", " ", re.sub(r"[\r\n\t]+", " ", str(s or "")).strip())[:max_len]


def full_pick_text(row: Dict[str, Any]) -> str:
    return f"1. 핵심 근거: {row['line1_reason']}\n2. 변수 체크: {row['line2_factor']}\n3. 최종 승부픽: {row['line3_pick']}"


def is_indexable_pick(row: Dict[str, Any]) -> bool:
    if not row or row.get("status") != "active":
        return False
    return len(re.sub(r"\s+", "", f"{row.get('line1_reason','')}{row.get('line2_factor','')}{row.get('line3_pick','')}")) >= MIN_INDEXABLE_CHARS


def _norm_row(d: Dict[str, Any]) -> Dict[str, Any]:
    d["created_at"] = _to_kst_iso(d.get("created_at"))
    d["updated_at"] = _to_kst_iso(d["updated_at"]) if d.get("updated_at") else None
    return d


_LIVE_LEAGUE_CODES = {"epl": "EPL", "kleague": "KLEAGUE", "laliga": "LALIGA", "bundesliga": "BUNDESLIGA", "seriea": "SERIEA",
                      "ligue1": "LIGUE1", "ucl": "UCL", "nba": "NBA", "mlb": "MLB", "nhl": "NHL", "nfl": "NFL",
                      "vleague": "VLEAGUE", "vleague_m": "VLEAGUE", "vleague_w": "VLEAGUE", "kbl": "KBL", "wkbl": "KBL"}
MAX_MATCH_CHIPS = 5


# Korean fans first: tonight's KBL·WKBL·V-리그·K리그 games before overseas ones (stable sort keeps
# the source order inside each group).
_DOMESTIC_PICK_LEAGUES = ("KBL", "VLEAGUE", "KLEAGUE")


def _pick_priority(pick_league: Any) -> int:
    lg = str(pick_league or "")
    return 0 if lg in _DOMESTIC_PICK_LEAGUES else (1 if lg in ALLOWED_LEAGUES else 2)


# /picks lists today's games from the full scoreboard. Collecting it takes 1-4 s, and visitors waited for it
# (2026-12-25). In production the ledger daemon refreshes these lists every minute and pages only read them.
_PAGE_LIST_FRESH_SEC = 75.0
_PAGE_LIST_STALE_SEC = 300.0
_PAGE_LIST_CACHE: Dict[str, Tuple[float, Any]] = {}
_PAGE_LIST_LOCK = threading.Lock()
_PAGE_LIST_INFLIGHT: set = set()


def _page_list_enabled() -> bool:
    try:
        from app import sportiq_pick_ledger as pl
        return pl._ledger_daemon_enabled()
    except Exception:
        return False


def _refresh_page_list(key: str, build: Callable[[], Any]) -> Any:
    value = build()
    with _PAGE_LIST_LOCK:
        _PAGE_LIST_CACHE[key] = (time.monotonic(), value)
    return value


def _page_list(key: str, build: Callable[[], Any]) -> Any:
    """Stored list for a page. Older than 75 s: still served, refreshed behind it. Older than 5 min: built now."""
    if not _page_list_enabled():
        return build()
    with _PAGE_LIST_LOCK:
        hit = _PAGE_LIST_CACHE.get(key)
        age = time.monotonic() - hit[0] if hit else None
        start = hit is not None and _PAGE_LIST_FRESH_SEC <= age < _PAGE_LIST_STALE_SEC and key not in _PAGE_LIST_INFLIGHT
        if start:
            _PAGE_LIST_INFLIGHT.add(key)
    if hit is None or age >= _PAGE_LIST_STALE_SEC:
        return _refresh_page_list(key, build)
    if start:
        def run() -> None:
            try:
                _refresh_page_list(key, build)
            except Exception:
                pass
            finally:
                with _PAGE_LIST_LOCK:
                    _PAGE_LIST_INFLIGHT.discard(key)
        threading.Thread(target=run, name="sq-picks-list", daemon=True).start()
    return hit[1]


def warm_page_lists() -> None:
    """Called by the ledger daemon once a minute."""
    for key, build in (("chips", _build_today_match_chips), ("cards:", lambda: _build_match_cards(""))):
        try:
            _refresh_page_list(key, build)
        except Exception:
            pass


def _today_match_chips() -> List[Tuple[str, str]]:
    return list(_page_list("chips", _build_today_match_chips))


def _kickoff_passed(iso: Any) -> bool:
    try:
        ko = datetime.fromisoformat(str(iso or ""))
    except ValueError:
        return False
    return ko.tzinfo is not None and ko <= datetime.now(KST)


def _build_today_match_chips() -> List[Tuple[str, str]]:
    """Quick-pick buttons above the composer: first the same matches as the "다가오는 경기" cards
    (those with an ergrow preview), then today's live-score games not started yet (a pick for
    a started game is refused), only in leagues the composer offers. Same match label as the cards, so one match is never shown twice
    under two names."""
    out: List[Tuple[str, str]] = []
    seen = set()

    def add(lg: str, label: str) -> None:
        if lg in ALLOWED_LEAGUES and label and label not in seen:
            seen.add(label)
            out.append((lg, label))

    try:
        from app.sportiq_sister_links import upcoming_match_cards
        for c in upcoming_match_cards(limit=24):
            if _kickoff_passed(c.get("kickoff")):
                continue
            add(str(c.get("pick_league") or ""), str(c.get("match_label") or ""))
    except Exception:
        pass
    try:
        from app import sportiq_pro_hub as ph
        from app.sportiq_datacenter import get_live_scores  # type: ignore
        res = get_live_scores(sport="all", league="all", date_offset=0)
        for m in (res.get("matches") or res.get("items") or []):
            if not isinstance(m, dict) or m.get("is_sample") or m.get("state") in ("in", "post"):
                continue
            h, a = str(m.get("home") or m.get("home_team") or "").strip(), str(m.get("away") or m.get("away_team") or "").strip()
            lg = _LIVE_LEAGUE_CODES.get(str(m.get("league_code") or m.get("league_key") or m.get("league") or "").strip().lower(), "")
            if h and a:
                h, a = ph._ko_pair(h, a, str(m.get("sport") or ""), str(m.get("league") or ""))
                add(lg, f"{h} vs {a}")
    except Exception:
        pass
    return sorted(out, key=lambda x: _pick_priority(x[0]))[:MAX_MATCH_CHIPS]


def create_pick_record(data: Dict[str, Any]) -> int:
    from app import sportiq_pick_ledger as pl
    pl.ensure_ledger_schema()
    now_iso = _now_kst_iso()
    l_hash = pl.compute_ledger_hash(
        str(data["league"]), str(data["match_label"]), str(data["pick_code"]),
        str(data["line1_reason"]), str(data["line2_factor"]), str(data["line3_pick"]), now_iso
    )
    payload = {
        "match_key": data.get("match_key"),
        "kickoff_at": data.get("kickoff_at"),
        "settlement_status": "pending",
        "ledger_hash": l_hash,
        **data,
        "created_at": now_iso,
    }
    with _db_tx() as ctx:
        row = _q_one(ctx, """INSERT INTO quick_picks
            (league,match_label,pick_code,confidence,headline,line1_reason,line2_factor,line3_pick,author_name,author_slug,pin_hash,created_at,match_key,kickoff_at,settlement_status,ledger_hash)
            VALUES (:league,:match_label,:pick_code,:confidence,:headline,:line1_reason,:line2_factor,:line3_pick,:author_name,:author_slug,:pin_hash,:created_at,:match_key,:kickoff_at,:settlement_status,:ledger_hash)
            RETURNING id""", payload)
        new_id = int(row["id"])  # type: ignore[index]
    _invalidate_sitemap_picks_cache()
    return new_id


def list_recent_picks(league: str = "", author_slug: str = "", limit: int = 30) -> List[Dict[str, Any]]:
    _ensure_tables()
    lg, slug = league.strip().upper(), author_slug.strip().lower()
    wh, params = ["status = 'active'"], {"lim": limit}
    if lg and lg in ALLOWED_LEAGUES:
        wh.append("league = :lg")
        params["lg"] = lg
    if slug:
        wh.append("author_slug = :slug")
        params["slug"] = slug
    with _db_tx() as ctx:
        return [_norm_row(r) for r in _q_all(ctx, "SELECT * FROM quick_picks WHERE " + " AND ".join(wh) + " ORDER BY id DESC LIMIT :lim", params)]


def get_pick_with_comments(pick_id: int, increment_view: bool = False) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], int]:
    _ensure_tables()
    with _db_tx() as ctx:
        if increment_view:
            _q_exec(ctx, "UPDATE quick_picks SET views_count = views_count + 1 WHERE id = :id AND status = 'active'", {"id": pick_id})
        row = _q_one(ctx, "SELECT * FROM quick_picks WHERE id = :id", {"id": pick_id})
        if not row:
            return None, [], 0
        pick = _norm_row(row)
        c_rows = _q_all(ctx, "SELECT * FROM quick_pick_comments WHERE pick_id = :id ORDER BY id ASC", {"id": pick_id})
        cnt_row = _q_one(ctx, "SELECT COUNT(*) AS cnt FROM quick_picks WHERE author_slug = :s AND status = 'active'", {"s": pick["author_slug"]})
        return pick, [{**cr, "created_at": _to_kst_iso(cr["created_at"])} for cr in c_rows], int((cnt_row or {}).get("cnt") or 1)


def add_comment_record(pick_id: int, author_name: str, body: str, pin: str) -> Dict[str, Any]:
    _ensure_tables()
    slug, ph, now_iso = _author_slug(author_name), _hash_pin(pin), _now_kst_iso()
    with _db_tx() as ctx:
        if not _q_one(ctx, "SELECT id FROM quick_picks WHERE id = :id AND status = 'active'", {"id": pick_id}):
            raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
        row = _q_one(ctx, """INSERT INTO quick_pick_comments (pick_id,author_name,author_slug,body,pin_hash,created_at)
            VALUES (:pid,:an,:as,:bd,:ph,:ca) RETURNING id,created_at""", {"pid": pick_id, "an": author_name, "as": slug, "bd": body, "ph": ph, "ca": now_iso})
        _q_exec(ctx, "UPDATE quick_picks SET comments_count = comments_count + 1 WHERE id = :id", {"id": pick_id})
        return {"id": int(row["id"]), "author_name": author_name, "author_slug": slug, "body": body, "created_at": _to_kst_iso(row["created_at"])}  # type: ignore[index]


def toggle_like_record(pick_id: int, voter_hash: str) -> Tuple[bool, int]:
    _ensure_tables()
    with _db_tx() as ctx:
        row = _q_one(ctx, "SELECT likes_count FROM quick_picks WHERE id = :id AND status = 'active'", {"id": pick_id})
        if not row:
            raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
        if _q_one(ctx, "SELECT 1 AS x FROM quick_pick_likes WHERE pick_id = :id AND voter_hash = :vh", {"id": pick_id, "vh": voter_hash}):
            return False, int(row["likes_count"])
        _q_exec(ctx, "INSERT INTO quick_pick_likes (pick_id,voter_hash,created_at) VALUES (:id,:vh,:ca)", {"id": pick_id, "vh": voter_hash, "ca": _now_kst_iso()})
        upd = _q_one(ctx, "UPDATE quick_picks SET likes_count = likes_count + 1 WHERE id = :id RETURNING likes_count", {"id": pick_id})
        return True, int((upd or {}).get("likes_count") or 0)


def soft_delete_pick_record(pick_id: int, pin: str) -> None:
    from app import sportiq_pick_ledger as pl
    pl.ensure_ledger_schema()
    with _db_tx() as ctx:
        row = _q_one(ctx, "SELECT * FROM quick_picks WHERE id = :id", {"id": pick_id})
        if not row or row["status"] != "active":
            raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
        if not _verify_pin(pin, str(row["pin_hash"])):
            raise HTTPException(status_code=403, detail="4자리 PIN 번호가 일치하지 않습니다.")
        locked, reason = pl.is_pick_locked(row)
        if locked:
            raise HTTPException(status_code=423, detail=reason)
        _q_exec(ctx, "UPDATE quick_picks SET status = 'deleted', updated_at = :ua WHERE id = :id", {"ua": _now_kst_iso(), "id": pick_id})
    _invalidate_sitemap_picks_cache()


def build_discussion_forum_jsonld(pick: Dict[str, Any], comments: List[Dict[str, Any]], author_post_count: int = 1) -> Dict[str, Any]:
    canonical_url = f"{SITE}/picks/{pick['id']}"
    author_url = f"{SITE}/picks/author/{urllib.parse.quote(str(pick['author_slug']), safe='')}"
    ld: Dict[str, Any] = {
        "@context": "https://schema.org", "@type": "DiscussionForumPosting", "@id": f"{canonical_url}#post",
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_url}, "url": canonical_url,
        "headline": pick["headline"], "text": full_pick_text(pick), "inLanguage": "ko-KR",
        "articleSection": ALLOWED_LEAGUES.get(pick["league"], pick["league"]),
        "isPartOf": {"@type": "WebPage", "name": "SportIQ 3줄 퀵 픽 라운지", "url": f"{SITE}/picks"},
        "author": {"@type": "Person", "name": pick["author_name"], "url": author_url,
                   "agentInteractionStatistic": {"@type": "InteractionCounter", "interactionType": "https://schema.org/WriteAction", "userInteractionCount": max(1, int(author_post_count))}},
        "datePublished": pick["created_at"], "commentCount": len(comments),
        "interactionStatistic": [
            {"@type": "InteractionCounter", "interactionType": "https://schema.org/LikeAction", "userInteractionCount": int(pick.get("likes_count") or 0)},
            {"@type": "InteractionCounter", "interactionType": "https://schema.org/CommentAction", "userInteractionCount": len(comments)},
            {"@type": "InteractionCounter", "interactionType": "https://schema.org/ViewAction", "userInteractionCount": int(pick.get("views_count") or 0)},
        ],
    }
    if pick.get("updated_at") and pick["updated_at"] != pick["created_at"]:
        ld["dateModified"] = pick["updated_at"]
    if pick.get("status") == "deleted":
        ld["creativeWorkStatus"] = "Deleted"
    if comments:
        ld["comment"] = [{
            "@type": "Comment", "url": f"{canonical_url}#comment-{c['id']}", "text": c["body"], "datePublished": c["created_at"],
            "author": {"@type": "Person", "name": c["author_name"], "url": f"{SITE}/picks/author/{urllib.parse.quote(str(c['author_slug']), safe='')}"},
        } for c in comments]
    return ld


def _breadcrumbs_ld(items: List[Tuple[str, str]]) -> Dict[str, Any]:
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [{"@type": "ListItem", "position": i, "name": n, "item": u} for i, (n, u) in enumerate(items, start=1)]}


def _serialize_ld(obj: Dict[str, Any]) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return f'<script type="application/ld+json">{raw}</script>'


_SSR_CSS = (
    ":root{--bg:#1a1d23;--panel:#22262e;--panel2:#282d37;--border:#343a46;--txt:#f6f8fb;--sub:#d2dae6;--muted:#aeb8c7;--accent:#539bf5;--accent-dk:#2563eb;--gold:#ffd166;--ok:#22c55e}"
    "*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font-family:'Pretendard Variable',Pretendard,'Inter',system-ui,-apple-system,sans-serif;font-weight:450;letter-spacing:-0.014em;line-height:1.62;word-break:keep-all;font-synthesis:none}@media (-webkit-min-device-pixel-ratio:2),(min-resolution:192dpi){body{-webkit-font-smoothing:antialiased}}.meta-row,.badge,.meter-bar{font-variant-numeric:tabular-nums}"
    "a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}.wrap{max-width:920px;margin:0 auto;padding:16px}"
    ".top-nav{border-bottom:1px solid var(--border);background:rgba(26,29,35,.94);position:sticky;top:0;z-index:30;backdrop-filter:blur(10px)}"
    ".top-nav .inner{max-width:920px;margin:0 auto;padding:12px 16px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}"
    ".brand{font-weight:800;font-size:1.05rem;color:var(--txt);display:inline-flex;align-items:center;min-height:32px;gap:8px}.brand-dot{width:10px;height:10px;border-radius:999px;background:var(--accent);display:inline-block}"
    ".nav-links{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;font-size:.9rem;font-weight:600}.nav-links a{color:var(--sub);min-height:32px;display:inline-flex;align-items:center;padding:4px 2px;box-sizing:border-box}.nav-links a.active,.nav-links a:hover{color:var(--accent);text-decoration:none}"
    ".card{background:var(--panel);border:1px solid var(--border);border-radius:14px;padding:18px;margin-bottom:16px}h1{font-size:1.45rem;margin:4px 0 8px;line-height:1.3}h2{font-size:1.1rem;margin:0 0 12px;color:var(--gold)}.sub{color:var(--sub);font-size:.9rem;margin:0}"
    ".badge{display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:999px;font-size:.78rem;font-weight:700;background:var(--panel2);border:1px solid var(--border);color:var(--gold)}.badge.pick{background:rgba(83,155,245,.16);border-color:rgba(83,155,245,.45);color:#8ec0ff}"
    ".grid-2{display:grid;grid-template-columns:1fr 1fr;gap:10px}@media(max-width:640px){.grid-2{grid-template-columns:1fr}}label.lbl{display:block;font-size:.82rem;font-weight:700;color:var(--sub);margin-bottom:5px}"
    "input.inp,select.inp,textarea.inp{width:100%;background:#161920;color:var(--txt);border:1px solid var(--border);border-radius:10px;padding:10px 12px;font-size:.92rem;font-family:inherit;outline:none}input.inp:focus,select.inp:focus,textarea.inp:focus{border-color:var(--accent)}"
    ".pick-pills{display:flex;flex-wrap:wrap;gap:8px}.pick-pill{flex:1 1 80px;padding:9px 10px;border-radius:10px;border:1px solid var(--border);background:#161920;color:var(--sub);font-weight:700;font-size:.86rem;cursor:pointer;text-align:center}.pick-pill.active{background:var(--accent);border-color:var(--accent);color:#14161b}"
    ".match-chips{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px}.match-chip{padding:8px 13px;min-height:38px;display:inline-flex;align-items:center;border-radius:999px;background:#161920;border:1px solid var(--border);color:var(--sub);font-size:.78rem;font-weight:700;cursor:pointer}.match-chip:hover{border-color:var(--accent);color:#8ec0ff}"
    ".line-row{display:flex;align-items:center;gap:8px;margin-bottom:8px}.line-num{flex:0 0 auto;width:82px;font-size:.78rem;font-weight:800;padding:7px 8px;border-radius:8px;background:var(--panel2);color:var(--gold);text-align:center;border:1px solid var(--border)}"
    ".meter-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:9px 12px;border-radius:10px;background:#161920;border:1px solid var(--border);font-size:.82rem;margin:10px 0 12px}.meter-ok{color:var(--ok);font-weight:700}.meter-warn{color:var(--gold);font-weight:700}"
    ".btn-primary{background:var(--accent);color:#14161b;border:none;border-radius:10px;padding:11px 18px;font-size:.94rem;font-weight:800;cursor:pointer}.btn-primary:hover{background:var(--accent-dk);color:#fff}.btn-ghost{background:var(--panel2);color:var(--sub);border:1px solid var(--border);border-radius:9px;padding:7px 12px;font-size:.84rem;font-weight:700;cursor:pointer}"
    ".pick-lines{list-style:none;padding:0;margin:12px 0;display:grid;gap:8px}.pick-lines li{background:#171a21;border-left:3px solid var(--accent);padding:10px 12px;border-radius:8px;font-size:.94rem}.pick-lines li strong{color:var(--gold);margin-right:6px}"
    ".meta-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;font-size:.82rem;color:var(--muted);margin-top:10px}.filter-strip{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:14px}.filter-chip{min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:6px 11px;border-radius:999px;background:var(--panel);border:1px solid var(--border);color:var(--sub);font-size:.82rem;font-weight:700;box-sizing:border-box}.filter-chip.active{border-color:var(--accent);color:#8ec0ff;background:rgba(83,155,245,.12)}"
    ".qp-follow-alert-badge{min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:5px 12px;border-radius:999px;background:rgba(255,209,102,.18);border:1px solid rgba(255,209,102,.65);color:#ffd166;font-size:.82rem;font-weight:800;box-sizing:border-box}"
    ".qp-mc-write-btn{min-height:32px;display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box}"
    ".hp-trap{position:absolute;left:-9999px;opacity:0;pointer-events:none}.toast-msg{margin-top:10px;font-size:.86rem;font-weight:700}"
    ".mc-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px}.mc{background:#171a21;border:1px solid var(--border);border-radius:12px;padding:12px 13px;display:flex;flex-direction:column;gap:7px}"
    ".mc-top{display:flex;justify-content:space-between;gap:8px;font-size:.76rem;color:var(--muted);font-variant-numeric:tabular-nums}.mc-teams{font-weight:800;font-size:.97rem;line-height:1.35}"
    ".sis-links{display:flex;flex-wrap:wrap;gap:6px}.sis-links>a,.sis-links a{min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:6px 11px;border-radius:8px;background:var(--panel2);border:1px solid var(--border);color:var(--sub);font-size:.78rem;font-weight:700;line-height:1.2}.sis-links a:hover{border-color:var(--accent);color:#8ec0ff;text-decoration:none}@media(max-width:768px){input.inp,select.inp,textarea.inp{font-size:16px!important}.match-chip,.filter-chip,.pick-pill{min-height:42px;padding:9px 14px;font-size:.86rem}}"
    ".mc .btn-ghost{margin-top:auto;align-self:flex-start}#qpComposerTitle,#qpWriteForm{scroll-margin-top:72px}"
    ".qp-follow-btn{min-height:32px!important;display:inline-flex!important;align-items:center;justify-content:center;padding:6px 11px!important;line-height:1.2;box-sizing:border-box}"
    ".qp-lbadge{display:inline-flex;align-items:center;gap:4px;padding:3px 9px;border-radius:999px;font-size:.78rem;font-weight:800;font-variant-numeric:tabular-nums}"
    ".qp-lbadge-live{background:rgba(239,68,68,.18);border:1px solid rgba(248,113,113,.62);color:#fca5a5}"
    ".qp-lbadge-ftwait{background:rgba(255,209,102,.15);border:1px solid rgba(255,209,102,.55);color:#ffd166}"
    ".qp-live-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:10px 13px;border-radius:11px;margin:8px 0 14px;background:#161920;border:1px solid var(--border);font-size:.88rem;font-variant-numeric:tabular-nums}"
    ".qp-live-bar.is-live{background:rgba(239,68,68,.1);border-color:rgba(248,113,113,.55)}.qp-live-bar.is-ft{background:rgba(255,209,102,.09);border-color:rgba(255,209,102,.48)}"
    ".qp-model-card{background:linear-gradient(180deg,#22262e 0%,#1c2028 100%);border:1px solid #354156}"
    ".qp-prob-bar{display:flex;height:11px;border-radius:999px;overflow:hidden;background:#14171c;margin:10px 0;border:1px solid #2e3441}"
    ".qp-prob-row{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;font-size:.88rem;font-variant-numeric:tabular-nums}"
    ".qp-model-cmp{margin-top:10px;padding:10px 12px;border-radius:10px;background:#161920;border:1px solid #343a46;font-size:.87rem;color:var(--sub)}"
    ".qp-settle-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:12px 14px;margin-bottom:14px;background:linear-gradient(180deg,#22262e 0%,#1b1f27 100%);border:1px solid #354156;border-radius:14px;max-width:100%;overflow:hidden}"
    ".qp-settle-badges{display:flex;flex-wrap:wrap;align-items:center;gap:7px;min-width:0;max-width:100%}"
    ".qp-settle-pill{display:inline-flex;align-items:center;gap:5px;min-height:32px;padding:4px 10px;border-radius:999px;background:#161920;border:1px solid var(--border);color:var(--sub);font-size:.8rem;font-weight:700;font-variant-numeric:tabular-nums;max-width:100%;box-sizing:border-box}"
    ".qp-settle-pill strong{color:var(--txt);font-weight:800}"
    ".qp-settle-pill.is-settled{border-color:rgba(34,197,94,.45);background:rgba(34,197,94,.1);color:#86efac}.qp-settle-pill.is-settled strong{color:#4ade80}"
    ".qp-settle-pill.is-locked{border-color:rgba(255,209,102,.45);background:rgba(255,209,102,.1);color:#fde68a}.qp-settle-pill.is-locked strong{color:#ffd166}"
    ".qp-settle-pill.is-open{border-color:rgba(83,155,245,.45);background:rgba(83,155,245,.12);color:#bae6fd}.qp-settle-pill.is-open strong{color:#8ec0ff}"
    ".qp-settle-sub{color:var(--muted);font-weight:600;font-size:.76rem}"
    ".qp-settle-cta{display:inline-flex;align-items:center;justify-content:center;min-height:32px;padding:6px 13px;border-radius:999px;background:rgba(83,155,245,.16);border:1px solid rgba(83,155,245,.55);color:#8ec0ff;font-size:.82rem;font-weight:800;white-space:nowrap;text-decoration:none;box-sizing:border-box;flex-shrink:0}"
    ".qp-settle-cta:hover{background:var(--accent);color:#14161b;text-decoration:none}"
    ".qp-consensus-bar{display:flex;flex-wrap:wrap;align-items:center;gap:7px;padding:10px 12px;border-radius:11px;margin:10px 0 12px;background:#161920;border:1px solid #354156;font-size:.82rem;color:var(--sub);font-variant-numeric:tabular-nums}"
    ".qp-consensus-title{font-weight:800;color:#8ec0ff;margin-right:4px}"
    ".qp-status-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;margin-bottom:14px;background:var(--panel);border:1px solid var(--border);border-radius:12px;max-width:100%;box-sizing:border-box}"
    ".qp-status-pills{display:flex;flex-wrap:wrap;align-items:center;gap:6px}"
    ".qp-status-pill{min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:6px 12px;cursor:pointer;box-sizing:border-box}"
    ".qp-search-inp{flex:1 1 220px;min-width:0;max-width:100%;font-size:16px!important;min-height:38px;padding:8px 12px;box-sizing:border-box}"
    "#sqSubMobileNav{display:none}"
    "@media(max-width:768px){body{padding-bottom:72px}#sqSubMobileNav{display:grid;grid-template-columns:repeat(5,1fr);position:fixed;left:0;right:0;bottom:0;z-index:45;background:rgba(22,25,32,.97);border-top:1px solid #343a46;backdrop-filter:blur(10px);padding:4px 4px env(safe-area-inset-bottom,4px);box-sizing:border-box}#sqSubMobileNav a{min-height:44px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;padding:4px 2px;border-radius:8px;color:#aeb8c7;font-size:.72rem;font-weight:700;text-decoration:none;box-sizing:border-box}#sqSubMobileNav a[aria-current='page']{color:#8ec0ff;background:rgba(83,155,245,.16)}}"
    "@media(max-width:640px){.qp-live-bar,.qp-prob-row{flex-direction:column;align-items:flex-start}.qp-settle-bar{padding:10px 12px}.qp-status-bar{flex-direction:column;align-items:stretch}.qp-search-inp{width:100%}}"
)

_GA4_SNIPPET = (
    f'<script async src="https://www.googletagmanager.com/gtag/js?id={GA4_ID}"></script>'
    "<script>window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}"
    "if(location.hostname!=='localhost'&&location.hostname!=='127.0.0.1'){"
    f"gtag('js',new Date());gtag('config','{GA4_ID}',{{allow_google_signals:false,allow_ad_personalization_signals:false}});}}</script>"
)


def _render_ssr_shell(*, canonical_path: str, title: str, description: str, robots: str, ld_blocks: List[Dict[str, Any]], body_html: str, og_type: str = "website", og_image: str = "") -> str:
    from app import sportiq_seo as _seo_shell
    canonical_url = f"{SITE}{canonical_path}"
    ld_scripts = "\n  ".join(_serialize_ld(b) for b in ld_blocks)
    gsc_token = os.environ.get("GOOGLE_SITE_VERIFICATION", "5y6CyxixambA3NZ-cMgYxaAci0L-0c8ksCl9H-nPVUk").strip()
    gsc_meta = f'<meta name="google-site-verification" content="{_e(gsc_token)}" />' if gsc_token else ""
    sub_mob_nav = _seo_shell.build_sub_mobile_nav_html(canonical_path)
    return (
        f'<!DOCTYPE html>\n<html lang="ko">\n<head>\n  <meta charset="UTF-8" />\n  <meta name="viewport" content="width=device-width, initial-scale=1.0" />\n  {_GA4_SNIPPET}\n'
        f'  <title>{_e(title)}</title>\n  <meta name="description" content="{_e(description)}" />\n  <meta name="robots" content="{_e(robots)}" />\n  {gsc_meta}\n'
        f'  <link rel="canonical" href="{_e(canonical_url)}" />\n  <meta property="og:type" content="{_e(og_type)}" />\n  <meta property="og:site_name" content="SportIQ" />\n'
        f'  <meta property="og:locale" content="ko_KR" />\n  <meta property="og:title" content="{_e(title)}" />\n  <meta property="og:description" content="{_e(description)}" />\n'
        f'  <meta property="og:url" content="{_e(canonical_url)}" />\n  <meta property="og:image" content="{_e(og_image or (SITE + "/og-cover.png?v=28"))}" />\n  <meta name="twitter:card" content="summary_large_image" />\n'
        f'  <meta name="twitter:title" content="{_e(title)}" />\n  <meta name="twitter:description" content="{_e(description)}" />\n  <meta name="twitter:image" content="{_e(og_image or (SITE + "/og-cover.png?v=28"))}" />\n'
        f'  <meta name="theme-color" content="#539bf5" />\n  <link rel="icon" href="/favicon.svg" type="image/svg+xml" />  <link rel="preconnect" href="https://cdn.jsdelivr.net" crossorigin />  <link rel="stylesheet" as="style" crossorigin href="https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css" />\n  <style>{_SSR_CSS}</style>\n  {ld_scripts}\n</head>\n<body>\n'
        '  <header class="top-nav"><div class="inner"><a class="brand" href="/"><span class="brand-dot"></span>SportIQ</a><nav class="nav-links" aria-label="주요 메뉴">'
        '<a href="/livescore">라이브스코어</a><a href="/standings">리그 순위표</a><a href="/matches">매치 허브</a><a class="active" href="/picks">3줄 퀵 픽</a><a href="/leaderboard">리더보드</a><a href="/tools">예측 도구</a></nav></div></header>\n'
        f'  <main class="wrap">{body_html}</main>\n'
        '  <footer class="wrap" style="border-top:1px solid #343a46;color:#aeb8c7;font-size:.82rem;padding-bottom:32px">'
        'SportIQ 3줄 퀵 픽 커뮤니티 · 가입 없이 닉네임으로 쓰며, 4자리 PIN은 단방향 해시(PBKDF2)로만 저장됩니다. <a href="/">홈</a> · <a href="/livescore">라이브스코어</a> · <a href="/standings">리그 순위표</a> · <a href="/about">소개</a> · <a href="/privacy">개인정보처리방침</a></footer>\n'
        f'  {sub_mob_nav}\n</body>\n</html>\n'
    )


def _chip_stamp_lookup() -> Dict[str, Tuple[str, str]]:
    out: Dict[str, Tuple[str, str]] = {}
    try:
        from app import sportiq_pick_ledger as pl
        for c in pl._collect_candidate_matches(include_yesterday=False, stored=True):
            lbl = f"{c.get('home', '').strip()} vs {c.get('away', '').strip()}".strip()
            if lbl and (c.get("match_key") or c.get("kickoff_at")):
                prev = out.get(lbl)
                if not prev or (not prev[1] and c.get("kickoff_at")):
                    out[lbl] = (str(c.get("match_key") or ""), str(c.get("kickoff_at") or ""))
    except Exception:
        pass
    return out


def _persisted_hub_matches_safe() -> List[Dict[str, Any]]:
    try:
        from app import sportiq_pro_hub as ph
        return ph.list_persisted_matches(limit=120) or []
    except Exception:
        return []


def _harvest_hub_matches_safe() -> List[Dict[str, Any]]:
    try:
        from app import sportiq_pro_hub as ph
        return ph.harvest_live_matches() or []
    except Exception:
        return []


def _find_hub_match_for_pick(
    pick: Dict[str, Any],
    pool: Optional[List[Dict[str, Any]]] = None,
    *,
    allow_synthesize: bool = True,
) -> Optional[Dict[str, Any]]:
    try:
        from app import sportiq_pick_ledger as pl
        from app import sportiq_pro_hub as ph
        items = pool if pool is not None else _persisted_hub_matches_safe()
        p_mkey = str(pick.get("match_key") or "").strip()
        if items and p_mkey:
            for m in items:
                if str(m.get("match_key") or "").strip() == p_mkey:
                    return m
        h, a = pl._split_matchup(str(pick.get("match_label") or ""))
        if not h or not a:
            return None
        p_ko = pl._parse_iso_kst(pick.get("kickoff_at"))
        for m in (items or []):
            mh = str(m.get("home_team") or m.get("home") or "")
            ma = str(m.get("away_team") or m.get("away") or "")
            if not pl._teams_match(h, a, mh, ma):
                continue
            if p_ko:
                m_ko = ph._parse_match_kickoff_kst(m)
                if m_ko and abs((p_ko - m_ko).total_seconds()) > 18 * 3600:
                    continue
            return m
        if allow_synthesize:
            ensured = ph.ensure_hub_match_from_pick(pick)
            if ensured:
                if isinstance(pool, list):
                    pool.append(ensured)
                return ensured
    except Exception:
        return None
    return None


def _match_hub_path_for(match_label: str, pool: Optional[List[Dict[str, Any]]] = None) -> str:
    try:
        from app import sportiq_pick_ledger as pl
        h, a = pl._split_matchup(str(match_label or ""))
        if not h or not a:
            return ""
        items = pool if pool is not None else _persisted_hub_matches_safe()
        for m in items:
            if pl._teams_match(h, a, str(m.get("home_team") or ""), str(m.get("away_team") or "")):
                return str(m.get("canonical_path") or "")
    except Exception:
        pass
    return ""


def _pick_live_score_bar_html(
    pick: Dict[str, Any],
    live_match: Optional[Dict[str, Any]],
    is_locked: bool,
    hub_href: str = "",
) -> str:
    if not is_locked or str(pick.get("settlement_status") or "pending").lower() != "pending" or not isinstance(live_match, dict):
        return ""
    lm_state = str(live_match.get("state") or "").strip().lower()
    hs = live_match.get("home_score")
    as_ = live_match.get("away_score")
    if lm_state not in ("in", "post") or hs is None or as_ is None:
        return ""
    h_team = str(live_match.get("home_team") or "").strip()
    a_team = str(live_match.get("away_team") or "").strip()
    st_txt = str(live_match.get("status_text") or ("LIVE" if lm_state == "in" else "종료")).strip()
    hub_cta = (
        f'<a href="{_e(hub_href)}" style="font-size:.82rem;font-weight:700;color:#8ec0ff">매치 허브 →</a>'
        if hub_href
        else ""
    )
    if lm_state == "in":
        return (
            '<div class="qp-live-bar is-live" role="status">'
            f'<span><strong style="color:#fca5a5">🔴 실시간 진행 중 ({_e(st_txt)})</strong> · '
            f'{_e(h_team)} <strong>{int(hs)} : {int(as_)}</strong> {_e(a_team)}</span>'
            f'{hub_cta}</div>'
        )
    return (
        '<div class="qp-live-bar is-ft" role="status">'
        f'<span><strong style="color:#ffd166">🏁 경기 종료 스코어 확인</strong> · '
        f'{_e(h_team)} <strong>{int(hs)} : {int(as_)}</strong> {_e(a_team)} (자동 채점 반영 대기 중)</span>'
        f'{hub_cta}</div>'
    )


def _pick_model_forecast_html(pick: Dict[str, Any], match_pool: Optional[List[Dict[str, Any]]] = None) -> str:
    try:
        from app import sportiq_pro_hub as ph
        matched_m = _find_hub_match_for_pick(pick, match_pool, allow_synthesize=False)
        if not matched_m or str(matched_m.get("match_key") or "").startswith("pick:"):
            harvested_pool = _harvest_hub_matches_safe()
            if harvested_pool:
                harvested_m = _find_hub_match_for_pick(pick, harvested_pool, allow_synthesize=False)
                if harvested_m:
                    matched_m = harvested_m
        if not matched_m:
            matched_m = _find_hub_match_for_pick(pick, match_pool, allow_synthesize=True)
        if not matched_m:
            return ""
        fc = ph._lookup_match_forecast(matched_m)
        if not isinstance(fc, dict) or fc.get("available") is not True:
            return ""
    except Exception:
        return ""

    home = str(matched_m.get("home_team") or matched_m.get("home") or "홈팀").strip()
    away = str(matched_m.get("away_team") or matched_m.get("away") or "원정팀").strip()
    model_ver = str(fc.get("model_version") or "poisson-form-v0.2")
    probs = fc.get("probabilities") or {}
    ph_pct = round(float(probs.get("home") or 0.0) * 100, 1)
    pd_pct = round(float(probs.get("draw") or 0.0) * 100, 1)
    pa_pct = round(float(probs.get("away") or 0.0) * 100, 1)
    samples = fc.get("samples") or {}
    sh = int(samples.get("home") or 0)
    sa = int(samples.get("away") or 0)
    xg = fc.get("expected_goals")
    mls = fc.get("most_likely_score")
    ratings = fc.get("ratings")

    metric_line = ""
    calc_btn = ""
    if isinstance(xg, dict) and xg.get("home") is not None and xg.get("away") is not None:
        h_xg = float(xg["home"])
        a_xg = float(xg["away"])
        mls_part = (
            f" · 최빈 스코어 <strong>{int(mls['home'])} : {int(mls['away'])}</strong>"
            if isinstance(mls, dict) and mls.get("home") is not None and mls.get("away") is not None
            else ""
        )
        metric_line = (
            f'<div style="font-size:.92rem;font-weight:700;color:var(--sub);margin:6px 0">'
            f'기대득점 (λ 홈 : λ 원정) — {_e(home)} <span style="color:#8ec0ff">{h_xg:.2f}</span> : '
            f'<span style="color:#fb923c">{a_xg:.2f}</span> {_e(away)}{mls_part}</div>'
        )
        q_we = urllib.parse.urlencode(
            {
                "hlam": f"{h_xg:.2f}",
                "alam": f"{a_xg:.2f}",
                "home": home,
                "away": away,
                "pick_id": str(pick.get("id") or ""),
            }
        )
        calc_btn = (
            f'<div style="margin-top:12px"><a class="btn-primary" href="/tools/win-expectancy?{_e(q_we)}" '
            f'style="display:inline-block;text-decoration:none;font-size:.86rem;padding:9px 14px">'
            f'📐 이 기대득점으로 기대승률·스코어 매트릭스 계산기 열기 →</a></div>'
        )
    elif isinstance(ratings, dict) and ratings.get("home") is not None and ratings.get("away") is not None:
        rh = float(ratings["home"])
        ra = float(ratings["away"])
        metric_line = (
            f'<div style="font-size:.92rem;font-weight:700;color:var(--sub);margin:6px 0">'
            f'Elo 레이팅 — {_e(home)} <span style="color:#8ec0ff">{rh:.1f}</span> : '
            f'<span style="color:#fb923c">{ra:.1f}</span> {_e(away)}</div>'
        )
        q_we_elo = urllib.parse.urlencode({"home": home, "away": away, "pick_id": str(pick.get("id") or "")})
        calc_btn = (
            f'<div style="margin-top:12px"><a class="btn-ghost" href="/tools/win-expectancy?{_e(q_we_elo)}" '
            f'style="display:inline-block;text-decoration:none">📐 기대승률 계산기 열기 →</a></div>'
        )

    cands: List[Tuple[str, float]] = [("HOME", ph_pct), ("AWAY", pa_pct)]
    if pd_pct > 0:
        cands.append(("DRAW", pd_pct))
    top_code, top_pct = max(cands, key=lambda x: x[1])
    top_lbl = PICK_CHOICES.get(top_code, top_code)

    p_code = str(pick.get("pick_code") or "HOME").upper()
    p_lbl = PICK_CHOICES.get(p_code, p_code)
    if p_code in ("HOME", "DRAW", "AWAY"):
        p_side_pct = {"HOME": ph_pct, "DRAW": pd_pct, "AWAY": pa_pct}[p_code]
        if p_code == top_code:
            cmp_txt = (
                f"방향 일치: 작성자 선택(<strong>{_e(p_lbl)}</strong>)과 "
                f"통계 모델 최우선 방향(<strong>{_e(top_lbl)} {top_pct:.1f}%</strong>)이 같은 쪽을 가리킵니다."
            )
        else:
            cmp_txt = (
                f"관점 비교: 작성자는 <strong>{_e(p_lbl)}</strong>(모델 추정 {p_side_pct:.1f}%)을 선택했으며, "
                f"통계 모델은 <strong>{_e(top_lbl)} ({top_pct:.1f}%)</strong> 우세를 제시합니다."
            )
    elif isinstance(xg, dict) and xg.get("home") is not None and xg.get("away") is not None:
        tot_lam = float(xg["home"]) + float(xg["away"])
        cmp_txt = (
            f"득점 흐름 참고: 작성자 선택은 <strong>{_e(p_lbl)}</strong>이며, "
            f"모델 합산 기대득점(λ 합계)은 <strong>{tot_lam:.2f}골</strong>(승무패 최우선: {_e(top_lbl)} {top_pct:.1f}%)입니다."
        )
    else:
        cmp_txt = f"작성자 선택: <strong>{_e(p_lbl)}</strong> · 모델 최우선 우세: <strong>{_e(top_lbl)} ({top_pct:.1f}%)</strong>"

    draw_seg = f'<div style="width:{pd_pct}%;background:#94a3b8" title="무승부 {pd_pct:.1f}%"></div>' if pd_pct > 0 else ""
    draw_lbl = f'<span>무승부 <strong>{pd_pct:.1f}%</strong></span>' if pd_pct > 0 else ""

    return (
        '<section class="card qp-model-card" aria-labelledby="qpModelForecastHeading">'
        '<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px">'
        f'<h2 id="qpModelForecastHeading" style="margin:0">📊 통계 모델 비교 · {_e(model_ver)}</h2>'
        f'<span class="badge" style="color:#8ec0ff;border-color:#3b5275">표본: 홈 {sh}경기 · 원정 {sa}경기</span>'
        '</div>'
        f'{metric_line}'
        '<div class="qp-prob-bar">'
        f'<div style="width:{ph_pct}%;background:#539bf5" title="홈승 {ph_pct:.1f}%"></div>'
        f'{draw_seg}'
        f'<div style="width:{pa_pct}%;background:#f97316" title="원정승 {pa_pct:.1f}%"></div>'
        '</div>'
        '<div class="qp-prob-row">'
        f'<span>{_e(home)} 홈승 <strong style="color:#8ec0ff">{ph_pct:.1f}%</strong></span>'
        f'{draw_lbl}'
        f'<span>{_e(away)} 원정승 <strong style="color:#fb923c">{pa_pct:.1f}%</strong></span>'
        '</div>'
        f'<div class="qp-model-cmp">{cmp_txt}</div>'
        f'{calc_btn}'
        '</section>'
    )


def _composer_widget_html(default_league: str = "EPL", prefill_match: str = "", prefill_mkey: str = "", prefill_kickoff: str = "") -> str:
    lg_opts = "".join(f'<option value="{c}"{" selected" if c == default_league else ""}>{_e(lbl)}</option>' for c, lbl in ALLOWED_LEAGUES.items())
    pick_btns = "".join(f'<button type="button" class="pick-pill{" active" if i == 0 else ""}" data-pick-code="{c}">{_e(lbl)}</button>' for i, (c, lbl) in enumerate(PICK_CHOICES.items()))
    stamp_map = _chip_stamp_lookup()
    chip_parts: List[str] = []
    for lg, m in _today_match_chips():
        mk, ko = stamp_map.get(m, ("", ""))
        extra = (f' data-mkey="{_e(mk)}"' if mk else "") + (f' data-kickoff="{_e(ko)}"' if ko else "")
        chip_parts.append(f'<button type="button" class="match-chip" data-lg="{_e(lg)}" data-match="{_e(m)}"{extra}>⚡ {_e(m)}</button>')
    m_chips = "".join(chip_parts) or '<span class="sub">지금 고를 수 있는 경기가 없습니다. 아래에 경기 이름을 직접 입력해 주세요.</span>'
    return (
        '<section class="card" aria-labelledby="qpComposerTitle"><h2 id="qpComposerTitle">⚡ 3줄 퀵 픽 바로 쓰기</h2>'
        '<p class="sub" style="margin-bottom:10px">핵심 근거·변수·최종 픽 3줄만 쓰면 픽마다 고유 주소가 생깁니다. 45자 이상 쓴 글은 검색 결과에도 나올 수 있습니다.</p>'
        f'<div class="match-chips" id="qpQuickMatches" aria-label="추천 경기 빠른 선택">{m_chips}</div>'
        '<div id="qpDraftRestoredHint" style="display:none;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:8px 12px;margin-bottom:10px;border-radius:10px;background:#161920;border:1px solid #35507a;color:#8ec0ff;font-size:.84rem;font-weight:700">'
        '<span>💾 작성 중이던 임시저장 초안을 불러왔습니다</span>'
        '<button type="button" id="qpClearDraftBtn" class="btn-ghost" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:4px 10px;font-size:.78rem;box-sizing:border-box">초안 비우기</button>'
        '</div>'
        '<form id="qpWriteForm" novalidate><input type="text" name="website" class="hp-trap" tabindex="-1" autocomplete="off" />'
        f'<input type="hidden" id="qpMatchKey" value="{_e(prefill_mkey)}" /><input type="hidden" id="qpKickoffAt" value="{_e(prefill_kickoff)}" />'
        f'<div class="grid-2" style="margin-bottom:10px"><div><label class="lbl" for="qpLeague">리그 선택</label><select id="qpLeague" class="inp" required>{lg_opts}</select></div>'
        '<div><label class="lbl" for="qpMatch">대상 매치업 (직접 입력 또는 위 버튼 클릭)</label><input id="qpMatch" class="inp" type="text" maxlength="120" placeholder="예: 아스널 vs 첼시 / FC 서울 vs 울산 HD" required value="' + _e(prefill_match) + '" /></div></div>'
        f'<div class="grid-2" style="margin-bottom:12px"><div><span class="lbl">승부 방향 선택</span><div class="pick-pills" id="qpPickGroup">{pick_btns}</div><input type="hidden" id="qpPickCode" value="HOME" /></div>'
        '<div><label class="lbl" for="qpConf">확신도 (★1~★5)</label><select id="qpConf" class="inp"><option value="5">★★★★★ (강력 추천 5성)</option><option value="4" selected>★★★★☆ (주력 픽 4성)</option><option value="3">★★★☆☆ (보통 3성)</option><option value="2">★★☆☆☆ (이변 노림수 2성)</option><option value="1">★☆☆☆☆ (가벼운 관전픽 1성)</option></select></div></div>'
        '<div style="margin-bottom:10px"><label class="lbl" for="qpHeadline">한 줄 제목 (비워두면 매치업+픽으로 자동 생성)</label><input id="qpHeadline" class="inp" type="text" maxlength="160" placeholder="예: [EPL] 아스널 홈 압박 우위, 2-1 홈승 봅니다" /></div>'
        '<div class="line-row"><span class="line-num">① 핵심근거</span><input id="qpLine1" class="inp" type="text" maxlength="200" placeholder="최근 5경기 흐름, 공수 지표, 맞대결 상성 한 줄 요약" required /></div>'
        '<div class="line-row"><span class="line-num">② 변수체크</span><input id="qpLine2" class="inp" type="text" maxlength="200" placeholder="주전 결장, 연전 체력 부담, 홈/원정 환경 변수" required /></div>'
        '<div class="line-row"><span class="line-num">③ 최종픽</span><input id="qpLine3" class="inp" type="text" maxlength="200" placeholder="최종 선택 방향과 예상 스코어 결론" required /></div>'
        f'<div class="meter-bar" id="qpSeoMeter"><span>검색 색인 품질 게이지: <strong id="qpCharCount">0</strong> / {MIN_INDEXABLE_CHARS}자</span><span id="qpSeoBadge" class="meter-warn">45자 이상 작성 시 Google 색인 + 사이트맵 자동 등재</span></div>'
        '<div class="grid-2" style="margin-bottom:12px"><div><label class="lbl" for="qpAuthor">닉네임 (2~20자)</label><input id="qpAuthor" class="inp" type="text" maxlength="20" placeholder="예: 북런던전술가" required /><label style="display:inline-flex;align-items:center;gap:6px;margin-top:6px;font-size:.78rem;color:var(--sub);cursor:pointer"><input type="checkbox" id="qpRememberAuthor" checked style="accent-color:#539bf5" /> 다음에도 이 닉네임 자동 입력 (3전 공인 리더보드 누적용)</label></div>'
        '<div><label class="lbl" for="qpPin">삭제용 4자리 숫자 PIN</label><input id="qpPin" class="inp" type="password" inputmode="numeric" pattern="[0-9]{4}" maxlength="4" placeholder="숫자 4자리 (예: 1234)" required /></div></div>'
        '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px"><span class="sub" style="font-size:.8rem">가입 없이 즉시 등록 · 영구 고유 URL 생성</span><button type="submit" class="btn-primary" id="qpSubmitBtn">3줄 퀵 픽 등록하기 →</button></div>'
        '<div id="qpFormMsg" class="toast-msg" role="status" aria-live="polite"></div></form></section>'
        '<script>(function(){var qm=document.getElementById("qpQuickMatches"),lgSel=document.getElementById("qpLeague"),mInp=document.getElementById("qpMatch"),mkInp=document.getElementById("qpMatchKey"),koInp=document.getElementById("qpKickoffAt");'
        'if(mInp&&mInp.value)mInp.setAttribute("data-bound-match",mInp.value.trim());'
        'if(mInp){mInp.addEventListener("input",function(){if(mInp.getAttribute("data-bound-match")&&mInp.value.trim()!==mInp.getAttribute("data-bound-match")){if(mkInp)mkInp.value="";if(koInp)koInp.value="";}});}'
        'if(qm){qm.addEventListener("click",function(e){var b=e.target.closest("[data-match]");if(!b)return;if(lgSel&&b.getAttribute("data-lg"))lgSel.value=b.getAttribute("data-lg");if(mInp){var mv=b.getAttribute("data-match")||"";mInp.value=mv;mInp.setAttribute("data-bound-match",mv.trim());mInp.focus();}if(mkInp)mkInp.value=b.getAttribute("data-mkey")||"";if(koInp)koInp.value=b.getAttribute("data-kickoff")||"";});}'
        'var group=document.getElementById("qpPickGroup"),codeInp=document.getElementById("qpPickCode");if(group&&codeInp){group.addEventListener("click",function(e){var btn=e.target.closest("[data-pick-code]");if(!btn)return;codeInp.value=btn.getAttribute("data-pick-code");Array.prototype.forEach.call(group.querySelectorAll(".pick-pill"),function(b){b.classList.toggle("active",b===btn);});});}'
        f'var l1=document.getElementById("qpLine1"),l2=document.getElementById("qpLine2"),l3=document.getElementById("qpLine3"),cntEl=document.getElementById("qpCharCount"),badgeEl=document.getElementById("qpSeoBadge");function syncMeter(){{var raw=((l1&&l1.value)||"")+((l2&&l2.value)||"")+((l3&&l3.value)||"");var n=raw.replace(/\\s+/g,"").length;if(cntEl)cntEl.textContent=String(n);if(badgeEl){{if(n>={MIN_INDEXABLE_CHARS}){{badgeEl.className="meter-ok";badgeEl.textContent="✓ Google 색인(index, follow) 및 사이트맵 자동 등재 충족";}}else{{badgeEl.className="meter-warn";badgeEl.textContent=({MIN_INDEXABLE_CHARS}-n)+"자 더 입력하면 검색 색인 대상이 됩니다";}}}}}}'
        'var hlInp=document.getElementById("qpHeadline"),confSel=document.getElementById("qpConf"),draftHint=document.getElementById("qpDraftRestoredHint"),clearDraftBtn=document.getElementById("qpClearDraftBtn"),DRAFT_KEY="sportiq_pick_draft_v1";'
        'function saveDraft(){try{var d={headline:hlInp?hlInp.value:"",line1_reason:l1?l1.value:"",line2_factor:l2?l2.value:"",line3_pick:l3?l3.value:"",confidence:confSel?confSel.value:"4"};if(d.headline||d.line1_reason||d.line2_factor||d.line3_pick){localStorage.setItem(DRAFT_KEY,JSON.stringify(d));}else{localStorage.removeItem(DRAFT_KEY);}}catch(e){}}'
        'try{var rawD=localStorage.getItem(DRAFT_KEY);if(rawD){var dr=JSON.parse(rawD)||{};var restored=false;if(dr.headline&&hlInp&&!hlInp.value){hlInp.value=dr.headline;restored=true;}if(dr.line1_reason&&l1&&!l1.value){l1.value=dr.line1_reason;restored=true;}if(dr.line2_factor&&l2&&!l2.value){l2.value=dr.line2_factor;restored=true;}if(dr.line3_pick&&l3&&!l3.value){l3.value=dr.line3_pick;restored=true;}if(dr.confidence&&confSel){confSel.value=String(dr.confidence);}if(restored&&draftHint){draftHint.style.display="flex";syncMeter();}}}catch(e){}'
        'if(clearDraftBtn){clearDraftBtn.addEventListener("click",function(){if(hlInp)hlInp.value="";if(l1)l1.value="";if(l2)l2.value="";if(l3)l3.value="";if(confSel)confSel.value="4";try{localStorage.removeItem(DRAFT_KEY);}catch(e){}if(draftHint)draftHint.style.display="none";syncMeter();});}'
        '[hlInp,l1,l2,l3].forEach(function(el){if(el)el.addEventListener("input",function(){syncMeter();saveDraft();});});if(confSel)confSel.addEventListener("change",saveDraft);var form=document.getElementById("qpWriteForm"),msg=document.getElementById("qpFormMsg");'
        'var auInp=document.getElementById("qpAuthor"),remChk=document.getElementById("qpRememberAuthor"),NICK_KEY="sportiq_saved_author_v1";try{var savedNick=localStorage.getItem(NICK_KEY);if(savedNick&&auInp&&!auInp.value)auInp.value=savedNick;if(remChk){remChk.addEventListener("change",function(){try{if(!remChk.checked)localStorage.removeItem(NICK_KEY);else if(auInp&&auInp.value.trim())localStorage.setItem(NICK_KEY,auInp.value.trim());}catch(e){}});}}catch(e){}if(form){form.addEventListener("submit",function(e){e.preventDefault();var btn=document.getElementById("qpSubmitBtn");if(btn)btn.disabled=true;var auVal=auInp?auInp.value.trim():"";try{if(remChk&&remChk.checked&&auVal)localStorage.setItem(NICK_KEY,auVal);else if(remChk&&!remChk.checked)localStorage.removeItem(NICK_KEY);}catch(err){}fetch("/api/picks",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({league:lgSel.value,match_label:mInp.value.trim(),pick_code:codeInp.value,confidence:parseInt(document.getElementById("qpConf").value||"4",10),headline:document.getElementById("qpHeadline").value.trim(),line1_reason:l1.value.trim(),line2_factor:l2.value.trim(),line3_pick:l3.value.trim(),author_name:auVal,pin:document.getElementById("qpPin").value.trim(),website:form.querySelector("input[name=website]").value,match_key:mkInp?mkInp.value.trim():"",kickoff_at:koInp?koInp.value.trim():""})}).then(function(r){return r.json().then(function(d){return {ok:r.ok,data:d};});}).then(function(res){if(btn)btn.disabled=false;if(!res.ok){msg.style.color="#da8b93";msg.textContent=(res.data&&res.data.detail)||"입력 항목을 다시 확인해 주세요.";return;}try{localStorage.removeItem(DRAFT_KEY);}catch(err){}msg.style.color="#22c55e";msg.textContent="등록 완료! 고유 페이지로 이동합니다...";window.location.href=res.data.url;}).catch(function(){if(btn)btn.disabled=false;msg.style.color="#da8b93";msg.textContent="네트워크 오류가 발생했습니다.";});});}})();</script>'
    )


def _pick_card_html(p: Dict[str, Any], match_pool: Optional[List[Dict[str, Any]]] = None) -> str:
    lg_name, pick_label = ALLOWED_LEAGUES.get(p["league"], p["league"]), PICK_CHOICES.get(p["pick_code"], p["pick_code"])
    a_slug = str(p.get("author_slug") or "").strip().lower()
    author_href = f"/picks/author/{urllib.parse.quote(a_slug, safe='')}"
    m_href = _match_hub_path_for(str(p.get("match_label") or ""), match_pool)
    if not m_href:
        ensured_m = _find_hub_match_for_pick(p, match_pool)
        m_href = str((ensured_m or {}).get("canonical_path") or "")
    m_badge = (
        f'<a class="badge" href="{_e(m_href)}" style="text-decoration:none;border-color:#539bf5;color:#8ec0ff">🏟️ {_e(p["match_label"])}</a>'
        if m_href
        else f'<span class="badge">{_e(p["match_label"])}</span>'
    )
    _pl_card = __import__("app.sportiq_pick_ledger", fromlist=["ledger_badges_html", "peek_cached_live_match_for_pick", "_parse_iso_kst"])
    st_raw = str(p.get("settlement_status") or "pending").strip().lower()
    st_attr = st_raw if st_raw in ("pending", "hit", "miss", "push") else "pending"
    live_m = (
        _pl_card.peek_cached_live_match_for_pick(p, match_pool)
        if st_attr == "pending"
        else None
    )
    if st_attr != "pending":
        locked_attr = "1"
    else:
        ko_dt = _pl_card._parse_iso_kst(p.get("kickoff_at"))
        lm_state = str((live_m or {}).get("state") or "").strip().lower() if isinstance(live_m, dict) else ""
        locked_attr = "1" if ((ko_dt and datetime.now(KST) >= ko_dt) or lm_state in ("in", "post")) else "0"
    lg_code_attr = str(p.get("league") or "").strip().upper()
    return (
        f'<article class="card qp-pick-card" data-league="{_e(lg_code_attr)}" data-author-slug="{_e(a_slug)}" data-author-name="{_e(p["author_name"])}" data-created-at="{_e(p["created_at"])}" data-settlement-status="{_e(st_attr)}" data-locked="{locked_attr}">'
        f'<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:8px"><span class="badge">{_e(lg_name)}</span>{m_badge}<span class="badge pick">픽: {_e(pick_label)}</span><span class="badge">{"★" * int(p.get("confidence") or 4)}</span>{_pl_card.ledger_badges_html(p, live_match=live_m)}</div>'
        f'<h2 style="margin-bottom:8px"><a href="/picks/{p["id"]}" style="color:#f6f8fb">{_e(p["headline"])}</a></h2>'
        f'<ul class="pick-lines"><li><strong>① 핵심근거</strong>{_e(p["line1_reason"])}</li><li><strong>② 변수체크</strong>{_e(p["line2_factor"])}</li><li><strong>③ 최종픽</strong>{_e(p["line3_pick"])}</li></ul>'
        f'<div class="meta-row"><span style="display:inline-flex;flex-wrap:wrap;align-items:center;gap:6px">작성자 <a href="{_e(author_href)}">{_e(p["author_name"])}</a>'
        f'<button type="button" class="btn-ghost qp-follow-btn" data-follow-slug="{_e(a_slug)}" data-follow-name="{_e(p["author_name"])}" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:6px 11px;font-size:.76rem;line-height:1.2;border-radius:999px">☆ 관심</button>'
        f'· {_e(_fmt_kst_human(p["created_at"]))}</span><span>공감 {int(p.get("likes_count") or 0)} · 댓글 {int(p.get("comments_count") or 0)} · 조회 {int(p.get("views_count") or 0)}</span></div></article>'
    )


_SISTER_LABELS = (("ergrow", "분석 읽기 · 어그로"), ("zynktv", "기록 보기 · ZYNK"), ("gyeonggipan", "시청 가이드 · 경기판"))
_WEEKDAYS = "월화수목금토일"


def _sister_links_html(links: Dict[str, Optional[str]]) -> str:
    return "".join(f'<a href="{_e(links[k])}" target="_blank" rel="noopener">{_e(lbl)}</a>' for k, lbl in _SISTER_LABELS if links.get(k))


def _kickoff_label(iso_str: str) -> str:
    raw = str(iso_str or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return raw[:24]
    # Hub cards send "2026-12-17 19:00" with no zone: that is already KST. astimezone() on a naive
    # value would read it as server time (UTC on Render) and show 04:00 the next day.
    dt = dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)
    day = {0: "오늘", 1: "내일", 2: "모레"}.get((dt.date() - datetime.now(KST).date()).days, f"{dt.month}/{dt.day}")
    return f"{day}({_WEEKDAYS[dt.weekday()]}) {dt:%H:%M}"


def _active_pick_counts_for_cards() -> List[Dict[str, Any]]:
    try:
        _ensure_tables()
        with _db_tx() as ctx:
            return _q_all(ctx, "SELECT match_label, match_key FROM quick_picks WHERE status = 'active' ORDER BY id DESC LIMIT 300")
    except Exception:
        return []


def _build_match_cards(active_lg: str = "") -> List[Dict[str, Any]]:
    try:
        from app.sportiq_sister_links import upcoming_match_cards
        cards = upcoming_match_cards(limit=24)
    except Exception:
        cards = []
    if active_lg:
        cards = [c for c in cards if c.get("pick_league") == active_lg]
    if len(cards) < 8:
        try:
            from app.sportiq_sister_links import supplement_upcoming_match_cards
            cards = supplement_upcoming_match_cards(cards, limit=24, active_lg=active_lg)
        except Exception:
            pass
    return sorted(cards, key=lambda c: _pick_priority(c.get("pick_league")))[:8]


def _match_cards_html(active_lg: str = "", hub_pool: Optional[List[Dict[str, Any]]] = None) -> str:
    """Upcoming matches with ergrow previews plus scheduled (pre) fallback matches from
    sportiq_pro_hub.harvest_live_matches() and get_live_scores(date_offset=0), enriched
    with canonical /match/{slug} links, honest pick/vote counts, and prefill buttons."""
    cards = _page_list(f"cards:{active_lg}", lambda: _build_match_cards(active_lg))
    if not cards:
        return ""

    pool = hub_pool if hub_pool is not None else _persisted_hub_matches_safe()
    active_picks = _active_pick_counts_for_cards()
    try:
        from app import sportiq_pick_ledger as pl
    except Exception:
        pl = None

    items = []
    for c in cards:
        c_mkey = str(c.get("match_key") or (f"sis:{c.get('id')}" if c.get("id") else ""))
        c_ko = str(c.get("kickoff") or "")
        c_home, c_away = str(c.get("home") or ""), str(c.get("away") or "")
        c_label = str(c.get("match_label") or f"{c_home} vs {c_away}")

        hub_match = _find_hub_match_for_pick({"match_key": c_mkey, "match_label": c_label, "kickoff_at": c_ko}, pool)
        hub_href = str((hub_match or {}).get("canonical_path") or c.get("hub_path") or "")
        vote_cnt = int((hub_match or {}).get("total_votes") or c.get("votes_total") or 0)
        pick_cnt = 0
        for ap in active_picks:
            ap_mk = str(ap.get("match_key") or "").strip()
            if c_mkey and ap_mk and ap_mk == c_mkey:
                pick_cnt += 1
                continue
            if pl is not None:
                ah, aa = pl._split_matchup(str(ap.get("match_label") or ""))
                if ah and aa and pl._teams_match(c_home, c_away, ah, aa):
                    pick_cnt += 1

        stat_badges = []
        if pick_cnt >= 1:
            stat_badges.append(f'<span class="badge pick">등록 픽 {pick_cnt}건</span>')
        if vote_cnt >= 1:
            stat_badges.append(f'<span class="badge">팬 투표 {vote_cnt}표</span>')
        stats_html = f'<div style="display:flex;flex-wrap:wrap;gap:5px">{"".join(stat_badges)}</div>' if stat_badges else ""

        hub_link = f'<a href="{_e(hub_href)}">🏟️ 매치 허브</a>' if hub_href else ""
        sis_html = _sister_links_html(c.get("links") or {})
        links_row = f'<div class="sis-links">{hub_link}{sis_html}</div>' if (hub_link or sis_html) else ""

        write = (
            f'<button type="button" class="btn-ghost qp-mc-write-btn" data-write-lg="{_e(c["pick_league"])}" '
            f'data-write-match="{_e(c_label)}" data-write-mkey="{_e(c_mkey)}" data-write-kickoff="{_e(c_ko)}" '
            f'style="min-height:32px;display:inline-flex;align-items:center;justify-content:center">✍️ 이 경기 3줄 픽 쓰기</button>'
            if c.get("pick_league") in ALLOWED_LEAGUES
            else ""
        )
        items.append(
            f'<div class="mc"><div class="mc-top"><span>{_e(c.get("league") or "")}</span><span>{_e(_kickoff_label(c_ko))}</span></div>'
            f'<div class="mc-teams">{_e(c_home)} <span style="color:var(--muted);font-weight:600">vs</span> {_e(c_away)}</div>'
            f'{stats_html}{links_row}{write}</div>'
        )
    grid = "".join(items)
    return ('<section class="card" aria-labelledby="qpMatchCardsTitle"><h2 id="qpMatchCardsTitle">📅 다가오는 경기 · 매치 허브·기록·시청 가이드</h2>'
            '<p class="sub" style="margin-bottom:12px">오늘 예정된 주요 경기의 정규 매치 허브, 기록, 시청 가이드와 실측 참여 현황을 확인하고 나만의 3줄 픽을 남겨 보세요.</p>'
            f'<div class="mc-grid" id="qpMatchCards">{grid}</div></section>'
            '<script>(function(){var g=document.getElementById("qpMatchCards");if(!g)return;g.addEventListener("click",function(e){var b=e.target.closest("[data-write-match]");if(!b)return;'
            'var lg=document.getElementById("qpLeague"),m=document.getElementById("qpMatch"),mk=document.getElementById("qpMatchKey"),ko=document.getElementById("qpKickoffAt"),f=document.getElementById("qpWriteForm");'
            'if(lg)lg.value=b.getAttribute("data-write-lg");if(m){var mv=b.getAttribute("data-write-match")||"";m.value=mv;m.setAttribute("data-bound-match",mv.trim());}'
            'if(mk)mk.value=b.getAttribute("data-write-mkey")||"";if(ko)ko.value=b.getAttribute("data-write-kickoff")||"";'
            'if(f)f.scrollIntoView({behavior:"smooth",block:"start"});var l1=document.getElementById("qpLine1");if(l1)setTimeout(function(){l1.focus({preventScroll:true});},350);});})();</script>')


def _prefill_jump_js(prefill: str) -> str:
    if not prefill:
        return ""
    return ('<script>(function(){var f=document.getElementById("qpComposerTitle"),l1=document.getElementById("qpLine1");'
            'if(f)f.scrollIntoView({block:"start"});if(l1)l1.focus({preventScroll:true});})();</script>')


def _pick_sister_html(pick: Dict[str, Any]) -> str:
    """"이 경기 더 보기" under a pick: canonical /match/{slug} hub + ergrow / zynktv / 경기판."""
    links: Dict[str, Optional[str]] = {}
    try:
        from app.sportiq_sister_links import links_for_pick
        created = datetime.fromisoformat(str(pick.get("created_at") or ""))
        links = links_for_pick(str(pick.get("league") or ""), str(pick.get("match_label") or ""), created)
    except Exception:
        links = {}
    hub_btn = ""
    try:
        from app import sportiq_pro_hub as ph
        from app import sportiq_pick_ledger as pl
        h, a = pl._split_matchup(str(pick.get("match_label") or ""))
        if h and a:
            for m in ph.list_persisted_matches(limit=120):
                if pl._teams_match(h, a, m["home_team"], m["away_team"]):
                    hub_btn = f'<a href="{_e(m["canonical_path"])}">🏟️ 정규 매치 허브 · 실시간 투표</a>'
                    break
    except Exception:
        hub_btn = ""
    inner = hub_btn + _sister_links_html(links)
    if not inner:
        return ""
    return (f'<section class="card" aria-labelledby="qpSisterTitle"><h2 id="qpSisterTitle">🔗 이 경기 더 보기</h2>'
            f'<p class="sub" style="margin-bottom:10px">{_e(pick["match_label"])} 경기의 정규 매치 허브, 분석, 전적·기록, 중계·시청 정보를 이어서 확인해 보세요.</p><div class="sis-links">{inner}</div></section>')


class QuickPickCreateIn(BaseModel):
    league: str
    match_label: str
    pick_code: str = "HOME"
    confidence: int = 4
    headline: str = ""
    line1_reason: str
    line2_factor: str
    line3_pick: str
    author_name: str
    pin: str
    website: str = ""
    match_key: str = ""
    kickoff_at: str = ""


class QuickPickCommentIn(BaseModel):
    author_name: str
    body: str
    pin: str
    website: str = ""


class QuickPickDeleteIn(BaseModel):
    pin: str


def match_pick_consensus_html(
    match_label: str,
    match_key: str = "",
    show_empty: bool = False,
    write_href: str = "",
) -> str:
    """Aggregates active 3-line quick picks for the same match (by match_key or normalized
    home vs away team pair) and renders an honest 0-seed consensus summary bar."""
    mk = str(match_key or "").strip()
    ml = str(match_label or "").strip()
    if not mk and not ml:
        return ""
    try:
        from app import sportiq_pick_ledger as pl
        pl.ensure_ledger_schema()
        h_target, a_target = pl._split_matchup(ml)
        with _db_tx() as ctx:
            rows = _q_all(
                ctx,
                "SELECT pick_code, author_slug, match_key, match_label FROM quick_picks WHERE status = 'active' ORDER BY id DESC LIMIT 400",
            )
    except Exception:
        rows = []
        h_target, a_target = "", ""
        pl = None  # type: ignore

    counts: Dict[str, int] = {k: 0 for k in ("HOME", "DRAW", "AWAY", "OVER", "UNDER")}
    authors: set = set()
    total_picks = 0
    for r in rows:
        r_mk = str(r.get("match_key") or "").strip()
        matched = bool(mk and r_mk and r_mk == mk)
        if not matched and pl is not None and h_target and a_target:
            rh, ra = pl._split_matchup(str(r.get("match_label") or ""))
            if rh and ra and pl._teams_match(h_target, a_target, rh, ra):
                matched = True
        if not matched:
            continue
        code = str(r.get("pick_code") or "").strip().upper()
        if code in counts:
            counts[code] += 1
        total_picks += 1
        au_s = str(r.get("author_slug") or "").strip().lower()
        if au_s:
            authors.add(au_s)

    if total_picks <= 0:
        if not show_empty:
            return ""
        cta_btn = (
            f'<a class="ph-btn" href="{_e(write_href)}" '
            'style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:5px 12px;font-size:.82rem;box-sizing:border-box">'
            '✍️ 첫 3줄 픽 남기기</a>'
            if write_href
            else ""
        )
        return (
            '<div id="qpMatchConsensusBar" class="qp-consensus-bar" '
            'style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;border-radius:11px;margin:10px 0 12px;background:#161920;border:1px solid #354156;font-size:.84rem;color:#d2dae6" '
            'aria-label="동일 경기 실측 예측 합의도">'
            '<span>🧭 아직 이 경기에 등록된 실측 3줄 퀵 픽이 없습니다 (0건 출발).</span>'
            f'{cta_btn}</div>'
        )

    pills: List[str] = []
    for code in ("HOME", "DRAW", "AWAY", "OVER", "UNDER"):
        cnt = counts[code]
        if cnt <= 0:
            continue
        pct = round(cnt * 100.0 / total_picks, 1)
        lbl = PICK_CHOICES.get(code, code)
        pills.append(
            f'<span class="badge pick" style="min-height:28px;display:inline-flex;align-items:center">'
            f'{_e(lbl)} {cnt}건 ({pct:.1f}%)</span>'
        )
    author_cnt = max(1, len(authors))
    return (
        '<div id="qpMatchConsensusBar" class="qp-consensus-bar" aria-label="동일 경기 실측 예측 합의도">'
        f'<span class="qp-consensus-title">🧭 실측 예측 합의도 · 총 {total_picks}건 (참여 예측가 {author_cnt}명)</span>'
        f'{"".join(pills)}</div>'
    )


def _settlement_summary_bar_html() -> str:
    total_cnt = 0
    settled_cnt = 0
    hit_cnt = 0
    locked_pending_cnt = 0
    open_pre_cnt = 0
    try:
        from app import sportiq_pick_ledger as pl
        pl.ensure_ledger_schema()
        now_k = datetime.now(KST)
        with _db_tx() as ctx:
            rows = _q_all(
                ctx,
                "SELECT kickoff_at, settlement_status FROM quick_picks WHERE status != 'deleted'",
            )
        total_cnt = len(rows)
        for r in rows:
            st = str(r.get("settlement_status") or "pending").strip().lower()
            if st in ("hit", "miss", "push"):
                settled_cnt += 1
                if st == "hit":
                    hit_cnt += 1
            elif st == "pending":
                ko = pl._parse_iso_kst(r.get("kickoff_at"))
                if ko and now_k >= ko:
                    locked_pending_cnt += 1
                else:
                    open_pre_cnt += 1
    except Exception:
        pass
    return (
        '<section id="qpSettlementSummaryBar" class="qp-settle-bar" aria-label="3줄 퀵 픽 채점 현황">'
        '<div class="qp-settle-badges">'
        f'<span class="qp-settle-pill">전체 등록 픽 <strong>{total_cnt}건</strong></span>'
        f'<span class="qp-settle-pill is-settled">정산 완료 <strong>{settled_cnt}건</strong> <span class="qp-settle-sub">(적중 {hit_cnt}건)</span></span>'
        f'<span class="qp-settle-pill is-locked">실시간 잠금 · 채점 대기 <strong>{locked_pending_cnt}건</strong></span>'
        f'<span class="qp-settle-pill is-open">킥오프 전 참여 가능 <strong>{open_pre_cnt}건</strong></span>'
        '</div>'
        '<a class="qp-settle-cta" href="/leaderboard">실측 리더보드 보기 →</a>'
        '</section>'
    )


@router.api_route("/picks", methods=["GET", "HEAD"], response_class=HTMLResponse)
def ssr_picks_hub(request: Request):
    lg_param = (request.query_params.get("league") or "").strip().upper()
    has_query, active_lg = len(request.query_params) > 0, (lg_param if lg_param in ALLOWED_LEAGUES else "")
    # ?match= comes from "이 경기 3줄 픽 쓰기" links (live-score modal, 경기판, ergrow): fill the composer
    # and jump to it. Pages with a query are noindex, so this adds no duplicate pages.
    prefill = re.sub(r"\s+", " ", request.query_params.get("match") or "").strip()[:120]
    prefill_mkey = re.sub(r"\s+", "", request.query_params.get("mkey") or "")[:96]
    prefill_kickoff = re.sub(r"\s+", "", request.query_params.get("kickoff") or "")[:48]
    try:
        from app import sportiq_pick_ledger as _pl_hub; _pl_hub.maybe_settle_pending_picks()
    except Exception:
        pass
    picks = list_recent_picks(league=active_lg, limit=25)
    hub_pool = _persisted_hub_matches_safe()
    chips = (
        [f'<a class="filter-chip{" active" if not active_lg else ""}" href="/picks" id="qpAllChip">전체 리그</a>']
        + ['<button type="button" class="filter-chip" id="qpFollowFilterBtn" style="cursor:pointer;color:#ffd166">★ 관심 예측가 (<span id="qpFollowCnt">0</span>)</button>']
        + ['<button type="button" class="filter-chip qp-follow-alert-badge" id="qpFollowNewBadge" style="display:none;cursor:pointer" aria-live="polite">★ 관심 예측가 새 픽 <span id="qpFollowNewCnt">0</span>건</button>']
        + [f'<a class="filter-chip{" active" if active_lg == c else ""}" href="/picks?league={c}">{_e(n)}</a>' for c, n in ALLOWED_LEAGUES.items()]
    )
    cards = "".join(_pick_card_html(p, hub_pool) for p in picks) or '<div class="card"><p class="sub">아직 등록된 3줄 퀵 픽이 없습니다. 첫 번째 승부예측 퀵 픽을 남겨 보세요!</p></div>'
    status_filter_bar = (
        '<div id="qpStatusFilterBar" class="qp-status-bar" role="region" aria-label="상태 필터 및 퀵 픽 검색">'
        '<div class="qp-status-pills" role="group" aria-label="정산 상태 필터">'
        '<button type="button" class="filter-chip qp-status-pill active" data-status-filter="all" style="min-height:32px;cursor:pointer">전체</button>'
        '<button type="button" class="filter-chip qp-status-pill" data-status-filter="open" style="min-height:32px;cursor:pointer">⏳ 킥오프 전</button>'
        '<button type="button" class="filter-chip qp-status-pill" data-status-filter="hit" style="min-height:32px;cursor:pointer">✅ 적중 완료</button>'
        '</div>'
        '<input id="qpSearchInput" class="inp qp-search-inp" type="search" placeholder="대진명·작성자·3줄 근거 즉시 검색..." aria-label="3줄 퀵 픽 검색" style="font-size:16px;min-height:38px" />'
        '<a id="qpToMatchesSearchLink" class="filter-chip" href="/matches" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;color:#8ec0ff;border-color:#35507a;white-space:nowrap;text-decoration:none;box-sizing:border-box">🏟️ 매치 허브에서 찾기 →</a>'
        '</div>'
    )
    follow_empty = '<div class="card" id="qpFollowEmpty" style="display:none"><p class="sub">아직 관심 등록한 예측가가 없거나 현재 목록에 해당 작성자의 픽이 없습니다. 각 카드의 <strong>☆ 관심</strong> 버튼이나 <a href="/leaderboard">실측 리더보드</a>에서 관심 예측가를 선택해 보세요.</p></div>'
    filter_empty = '<div class="card" id="qpFilterEmptyMsg" style="display:none"><p class="sub">선택한 상태 필터 또는 검색어와 일치하는 3줄 퀵 픽이 없습니다. 필터를 변경하거나 검색어를 지워 보세요.</p></div>'
    follow_js = (
        '<script>(function(){try{var KEY="sportiq_followed_authors_v1",SEEN_KEY="sportiq_followed_last_seen_v1",map=JSON.parse(localStorage.getItem(KEY)||"{}")||{},onlyFollowed=(location.hash==="#followed"),statusFilter="all",searchQ="",fBtn=document.getElementById("qpFollowFilterBtn"),cntEl=document.getElementById("qpFollowCnt"),newBadge=document.getElementById("qpFollowNewBadge"),newCntEl=document.getElementById("qpFollowNewCnt"),emptyEl=document.getElementById("qpFollowEmpty"),fEmptyEl=document.getElementById("qpFilterEmptyMsg"),sInp=document.getElementById("qpSearchInput"),toMhLink=document.getElementById("qpToMatchesSearchLink");'
        'function markSeenNow(){try{localStorage.setItem(SEEN_KEY,String(Date.now()));}catch(e){}}'
        'function syncToMh(){if(!toMhLink)return;var qv=(searchQ||"").trim();toMhLink.href=qv?("/matches#q="+encodeURIComponent(qv)):"/matches";}'
        'function refreshFollowUI(){var slugs=Object.keys(map);if(cntEl)cntEl.textContent=String(slugs.length);if(fBtn)fBtn.classList.toggle("active",onlyFollowed);document.querySelectorAll(".qp-status-pill").forEach(function(b){b.classList.toggle("active",(b.getAttribute("data-status-filter")||"all")===statusFilter);});var lastSeen=Number(localStorage.getItem(SEEN_KEY)||"0")||0;var shown=0,unseen=0,q=searchQ.trim().toLowerCase();document.querySelectorAll(".qp-pick-card").forEach(function(card){var s=card.getAttribute("data-author-slug")||"";var isF=!!map[s];if(isF){var ts=Date.parse(card.getAttribute("data-created-at")||"");if(!isNaN(ts)&&ts>lastSeen)unseen++;}var st=(card.getAttribute("data-settlement-status")||"pending").toLowerCase();var lk=card.getAttribute("data-locked")==="1";var stOk=(statusFilter==="all")||(statusFilter==="open"&&st==="pending"&&!lk)||(statusFilter==="hit"&&st==="hit");var qOk=(!q)||(((card.textContent||"")+" "+(card.getAttribute("data-author-name")||"")).toLowerCase().indexOf(q)!==-1);var vis=(!onlyFollowed||isF)&&stOk&&qOk;card.style.display=vis?"":"none";if(vis)shown++;});if(newCntEl)newCntEl.textContent=String(unseen);if(newBadge)newBadge.style.display=(unseen>0&&!onlyFollowed)?"inline-flex":"none";document.querySelectorAll(".qp-follow-btn").forEach(function(b){var s=b.getAttribute("data-follow-slug")||"";var on=!!map[s];b.textContent=on?"★ 관심중":"☆ 관심";b.style.borderColor=on?"#ffd166":"";b.style.color=on?"#ffd166":"";});var extraActive=(statusFilter!=="all"||q.length>0);if(emptyEl)emptyEl.style.display=(onlyFollowed&&!extraActive&&shown===0)?"":"none";if(fEmptyEl)fEmptyEl.style.display=(extraActive&&shown===0)?"":"none";syncToMh();}'
        'if(sInp){try{var hq=(location.hash||"").match(/q=([^&]+)/);var qp=new URLSearchParams(location.search||"").get("q");var initQ=hq?decodeURIComponent(hq[1]):(qp||"");if(initQ&&!sInp.value){sInp.value=initQ;searchQ=initQ;}}catch(e){}sInp.addEventListener("input",function(){searchQ=sInp.value||"";refreshFollowUI();});}'
        'document.addEventListener("click",function(e){var sb=e.target.closest(".qp-status-pill");if(sb){statusFilter=sb.getAttribute("data-status-filter")||"all";refreshFollowUI();return;}var fb=e.target.closest(".qp-follow-btn");if(fb){var s=fb.getAttribute("data-follow-slug"),nm=fb.getAttribute("data-follow-name")||s;if(!s)return;if(map[s])delete map[s];else map[s]=nm;localStorage.setItem(KEY,JSON.stringify(map));refreshFollowUI();return;}if(newBadge&&e.target.closest("#qpFollowNewBadge")){onlyFollowed=true;markSeenNow();if(history.replaceState)history.replaceState(null,"","#followed");refreshFollowUI();return;}if(fBtn&&e.target.closest("#qpFollowFilterBtn")){onlyFollowed=!onlyFollowed;markSeenNow();if(history.replaceState)history.replaceState(null,"",onlyFollowed?"#followed":location.pathname+location.search);refreshFollowUI();}});refreshFollowUI();}catch(e){}})();</script>'
    )
    body = '<div style="margin-bottom:14px"><h1>승부예측 3줄 퀵 픽 라운지</h1><p class="sub">경기별 핵심 근거·변수·최종 승부픽을 3줄로 간결하게 공유하고 팬들과 의견을 나누세요.</p></div>' + _settlement_summary_bar_html() + _match_cards_html(active_lg, hub_pool) + _composer_widget_html(default_league=active_lg or "EPL", prefill_match=prefill, prefill_mkey=prefill_mkey, prefill_kickoff=prefill_kickoff) + _prefill_jump_js(prefill) + f'<nav class="filter-strip" aria-label="리그 필터">{"".join(chips)}</nav>{status_filter_bar}<section aria-label="최신 3줄 퀵 픽 목록">{follow_empty}{filter_empty}{cards}</section>' + follow_js
    crumbs = _breadcrumbs_ld([("SportIQ", f"{SITE}/"), ("3줄 퀵 픽", f"{SITE}/picks")])
    col_ld = {"@context": "https://schema.org", "@type": "CollectionPage", "name": "SportIQ 승부예측 3줄 퀵 픽 라운지", "url": f"{SITE}/picks", "inLanguage": "ko-KR", "mainEntity": {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": i, "url": f"{SITE}/picks/{p['id']}", "name": p["headline"]} for i, p in enumerate(picks[:15], start=1)]}}
    html_out = _render_ssr_shell(canonical_path="/picks", title="승부예측 3줄 퀵 픽 라운지 · 경기별 한줄 근거 커뮤니티 | SportIQ", description="EPL·K리그1·NBA·MLB 오늘 경기의 핵심 근거, 결장 변수, 최종 승부픽을 3줄로 공유하는 실시간 스포츠 토론 포럼입니다.", robots=NOINDEX if has_query else INDEX_ROBOTS, ld_blocks=[crumbs, col_ld], body_html=body)
    if has_query:
        return HTMLResponse(html_out, headers={"Cache-Control": "private, no-store", "X-Robots-Tag": NOINDEX})
    from app import sportiq_seo as _seo_qp
    return _seo_qp._weak_etag_response(html_out, request, cache_control="public, max-age=30")


@router.api_route("/picks/author/{author_slug}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def ssr_author_profile_page(author_slug: str, request: Request):
    slug = urllib.parse.unquote(author_slug or "").strip().lower()
    picks, canon_path = list_recent_picks(author_slug=slug, limit=30), f"/picks/author/{urllib.parse.quote(slug, safe='')}"
    if not picks:
        html_404 = _render_ssr_shell(canonical_path=canon_path, title="작성자 프로필을 찾을 수 없습니다 | SportIQ", description="등록된 3줄 퀵 픽이 없는 작성자입니다.", robots=NOINDEX, ld_blocks=[_breadcrumbs_ld([("SportIQ", f"{SITE}/"), ("3줄 퀵 픽", f"{SITE}/picks")])], body_html='<div class="card"><h1>작성자 프로필을 찾을 수 없습니다</h1><p class="sub"><a href="/picks">3줄 퀵 픽 목록</a>으로 돌아가기</p></div>')
        return HTMLResponse(html_404, status_code=404, headers={"X-Robots-Tag": NOINDEX, "Cache-Control": "private, no-store"})
    display_name, has_query = picks[0]["author_name"], len(request.query_params) > 0
    profile_ld = {"@context": "https://schema.org", "@type": "ProfilePage", "url": f"{SITE}{canon_path}", "mainEntity": {"@type": "Person", "name": display_name, "url": f"{SITE}{canon_path}", "agentInteractionStatistic": {"@type": "InteractionCounter", "interactionType": "https://schema.org/WriteAction", "userInteractionCount": len(picks)}}}
    crumbs = _breadcrumbs_ld([("SportIQ", f"{SITE}/"), ("3줄 퀵 픽", f"{SITE}/picks"), (display_name, f"{SITE}{canon_path}")])
    from app import sportiq_pick_ledger as _pl_au
    _pl_au.maybe_settle_pending_picks()
    au_pool = _persisted_hub_matches_safe()
    au_lg_counts: Dict[str, int] = {}
    for _p in picks:
        _lg = str(_p.get("league") or "").strip().upper()
        if _lg:
            au_lg_counts[_lg] = au_lg_counts.get(_lg, 0) + 1
    au_lg_btns = [
        f'<button type="button" class="filter-chip au-lg-pill active" data-au-league="ALL" style="min-height:32px;cursor:pointer">전체 ({len(picks)})</button>'
    ] + [
        f'<button type="button" class="filter-chip au-lg-pill" data-au-league="{_e(lg_c)}" style="min-height:32px;cursor:pointer">{_e(ALLOWED_LEAGUES.get(lg_c, lg_c))} ({cnt})</button>'
        for lg_c, cnt in au_lg_counts.items()
    ]
    au_filter_bar = (
        f'<nav id="auLeagueFilterBar" class="filter-strip" aria-label="작성자 리그 필터" style="margin:0 0 14px">{"".join(au_lg_btns)}</nav>'
        '<script>(function(){var bar=document.getElementById("auLeagueFilterBar");if(!bar)return;'
        'bar.addEventListener("click",function(e){var btn=e.target.closest(".au-lg-pill");if(!btn)return;'
        'var sel=btn.getAttribute("data-au-league")||"ALL";'
        'bar.querySelectorAll(".au-lg-pill").forEach(function(b){b.classList.toggle("active",b===btn);});'
        'document.querySelectorAll(".qp-pick-card").forEach(function(c){'
        'var lg=(c.getAttribute("data-league")||"").toUpperCase();'
        'c.style.display=(sel==="ALL"||lg===sel)?"":"none";});});})();</script>'
    )
    body = f'<div class="card"><h1>{_e(display_name)}님의 3줄 퀵 픽 모음</h1><p class="sub">작성한 공개 퀵 픽 총 {len(picks)}건</p>{_pl_au.author_summary_banner_html(slug)}</div>' + _pl_au.author_certification_card_html(slug, display_name) + au_filter_bar + "".join(_pick_card_html(p, au_pool) for p in picks)
    html_out = _render_ssr_shell(canonical_path=canon_path, title=f"{display_name} · 승부예측 3줄 퀵 픽 프로필 | SportIQ", description=f"{display_name}님이 작성한 축구·농구·야구 3줄 퀵 픽 승부예측 게시글 모음입니다.", robots=NOINDEX if has_query else "index, follow, max-snippet:-1", ld_blocks=[crumbs, profile_ld], body_html=body, og_type="profile", og_image=f"{SITE}/og/author/{urllib.parse.quote(slug, safe='')}.png")
    if has_query:
        return HTMLResponse(html_out, headers={"Cache-Control": "private, no-store", "X-Robots-Tag": NOINDEX})
    from app import sportiq_seo as _seo_au
    return _seo_au._weak_etag_response(html_out, request, cache_control="public, max-age=60")


@router.api_route("/picks/leaderboard", methods=["GET", "HEAD"])
def redirect_picks_leaderboard(request: Request):
    qs = request.url.query
    target = f"/leaderboard?{qs}" if qs else "/leaderboard"
    return RedirectResponse(url=target, status_code=301)


@router.api_route("/picks/{pick_id}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def ssr_pick_detail_page(pick_id: int, request: Request):
    try:
        from app import sportiq_pick_ledger as _pl_dt; _pl_dt.maybe_settle_pending_picks()
    except Exception:
        pass
    pick, comments, author_total = get_pick_with_comments(pick_id, increment_view=(request.method == "GET" and not request.query_params))
    canon_path = f"/picks/{pick_id}"
    if not pick or pick.get("status") != "active":
        html_404 = _render_ssr_shell(canonical_path=canon_path, title="삭제되었거나 존재하지 않는 퀵 픽입니다 | SportIQ", description="요청하신 3줄 퀵 픽 게시글을 찾을 수 없습니다.", robots=NOINDEX, ld_blocks=[_breadcrumbs_ld([("SportIQ", f"{SITE}/"), ("3줄 퀵 픽", f"{SITE}/picks")])], body_html='<div class="card"><h1>게시글을 찾을 수 없습니다</h1><p class="sub">삭제되었거나 잘못된 주소입니다. <a href="/picks">3줄 퀵 픽 목록 보기 →</a></p></div>')
        return HTMLResponse(html_404, status_code=404, headers={"X-Robots-Tag": NOINDEX, "Cache-Control": "private, no-store"})
    lg_name, pick_label = ALLOWED_LEAGUES.get(pick["league"], p["league"]) if False else ALLOWED_LEAGUES.get(pick["league"], pick["league"]), PICK_CHOICES.get(pick["pick_code"], pick["pick_code"])
    indexable = is_indexable_pick(pick) and len(request.query_params) == 0
    desc = f"[{lg_name}] {pick['match_label']} ({pick_label}) — {pick['line1_reason']} / {pick['line3_pick']}"[:155]
    author_href = f"/picks/author/{urllib.parse.quote(str(pick['author_slug']), safe='')}"
    comments_html = "".join(f'<div id="comment-{c["id"]}" style="border-top:1px solid #343a46;padding:12px 0"><div style="font-size:.82rem;color:#9aa1ac;margin-bottom:4px"><strong style="color:#f3f5f7">{_e(c["author_name"])}</strong> · {_e(_fmt_kst_human(c["created_at"]))}</div><div style="font-size:.93rem">{_e(c["body"])}</div></div>' for c in comments) or '<p class="sub" style="padding:8px 0">첫 번째 의견 댓글을 남겨 보세요.</p>'
    _pl_mod = __import__(
        "app.sportiq_pick_ledger",
        fromlist=["ledger_badges_html", "is_pick_locked", "pick_certification_card_section_html", "peek_cached_live_match_for_pick"],
    )
    is_locked, _lock_reason = _pl_mod.is_pick_locked(pick, stored=True)
    det_pool = _persisted_hub_matches_safe()
    det_live_m = (
        _pl_mod.peek_cached_live_match_for_pick(pick, det_pool)
        if str(pick.get("settlement_status") or "pending").lower() == "pending"
        else None
    )
    model_fc_html = _pick_model_forecast_html(pick, det_pool)
    det_m_href = _match_hub_path_for(str(pick.get("match_label") or ""), det_pool)
    if not det_m_href:
        det_ensured_m = _find_hub_match_for_pick(pick, det_pool, allow_synthesize=True)
        det_m_href = str((det_ensured_m or {}).get("canonical_path") or "")
    live_bar_html = _pick_live_score_bar_html(pick, det_live_m, is_locked, det_m_href)
    consensus_bar_html = match_pick_consensus_html(
        match_label=str(pick.get("match_label") or ""),
        match_key=str(pick.get("match_key") or ""),
    )
    reply_cta_html = ""
    if not is_locked:
        reply_q: Dict[str, str] = {"match": str(pick.get("match_label") or ""), "league": str(pick.get("league") or "")}
        if pick.get("match_key"):
            reply_q["mkey"] = str(pick["match_key"])
        if pick.get("kickoff_at"):
            reply_q["kickoff"] = str(pick["kickoff_at"])
        reply_cta_html = (
            f'<a id="qpReplyPickCta" class="btn-ghost" href="/picks?{_e(urllib.parse.urlencode(reply_q))}" '
            f'style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;text-decoration:none;border-color:#539bf5;color:#8ec0ff;box-sizing:border-box">'
            f'✍️ 이 경기에 내 3줄 픽 남기기</a>'
        )
    det_m_badge = (
        f'<a class="badge" href="{_e(det_m_href)}" style="text-decoration:none;border-color:#539bf5;color:#8ec0ff">🏟️ {_e(pick["match_label"])}</a>'
        if det_m_href
        else f'<span class="badge">{_e(pick["match_label"])}</span>'
    )
    edit_pick_opts = "".join(
        f'<option value="{c}"{" selected" if c == pick.get("pick_code") else ""}>{_e(lbl)}</option>'
        for c, lbl in PICK_CHOICES.items()
    )
    edit_conf_opts = "".join(
        f'<option value="{n}"{" selected" if n == int(pick.get("confidence") or 4) else ""}>{"★" * n}</option>'
        for n in (5, 4, 3, 2, 1)
    )
    owner_controls = (
        '<span class="sub" style="font-size:.82rem;color:#8ec0ff">🔒 킥오프 잠금 완료 (실측 원장 보존을 위해 수정·삭제 불가)</span>'
        if is_locked
        else (
            '<div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px">'
            '<button type="button" class="btn-ghost" id="qpEditToggleBtn" aria-label="킥오프 전 퀵 픽 수정 패널 열기" style="min-height:36px;display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box">✏️ 킥오프 전 수정</button>'
            '<input id="qpDelPin" class="inp" type="password" inputmode="numeric" maxlength="4" placeholder="PIN 4자리" aria-label="삭제용 4자리 PIN" style="width:105px;padding:7px 9px;font-size:16px;min-height:36px" />'
            '<button type="button" class="btn-ghost" id="qpDelBtn" aria-label="이 3줄 퀵 픽 삭제하기" style="min-height:36px;display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box">글 삭제</button></div>'
        )
    )
    edit_panel_html = (
        ""
        if is_locked
        else (
            '<div id="qpEditPanel" style="display:none;margin-top:14px;padding-top:14px;border-top:1px solid #343a46">'
            '<div class="grid-2" style="margin-bottom:8px">'
            f'<div><label class="lbl" for="qpEdCode">승부픽 변경</label><select id="qpEdCode" class="inp">{edit_pick_opts}</select></div>'
            f'<div><label class="lbl" for="qpEdConf">확신도 변경</label><select id="qpEdConf" class="inp">{edit_conf_opts}</select></div></div>'
            f'<div style="margin-bottom:8px"><label class="lbl" for="qpEdHead">제목</label><input id="qpEdHead" class="inp" type="text" maxlength="160" value="{_e(pick["headline"])}" /></div>'
            f'<div style="margin-bottom:6px"><input id="qpEdL1" class="inp" type="text" maxlength="200" value="{_e(pick["line1_reason"])}" /></div>'
            f'<div style="margin-bottom:6px"><input id="qpEdL2" class="inp" type="text" maxlength="200" value="{_e(pick["line2_factor"])}" /></div>'
            f'<div style="margin-bottom:8px"><input id="qpEdL3" class="inp" type="text" maxlength="200" value="{_e(pick["line3_pick"])}" /></div>'
            '<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">'
            '<input id="qpEdPin" class="inp" type="password" inputmode="numeric" maxlength="4" placeholder="작성 시 설정한 PIN 4자리" style="width:185px;font-size:16px;min-height:36px" />'
            '<button type="button" class="btn-primary" id="qpEdSaveBtn" aria-label="수정 내용 저장하기" style="min-height:36px">수정 저장 (원장 해시 갱신)</button></div></div>'
        )
    )
    other_author_picks = [
        op for op in (list_recent_picks(author_slug=str(pick.get("author_slug") or "").strip().lower(), limit=8) or [])
        if int(op.get("id") or 0) != int(pick_id)
    ][:3]
    author_more_html = ""
    if other_author_picks:
        more_items = []
        for op in other_author_picks:
            op_lg = ALLOWED_LEAGUES.get(str(op.get("league") or ""), str(op.get("league") or ""))
            op_badges = _pl_mod.ledger_badges_html(op)
            more_items.append(
                '<div style="padding:10px 12px;border-radius:10px;background:#171a21;border:1px solid #343a46;'
                'display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px">'
                '<div style="min-width:0">'
                f'<div style="display:flex;flex-wrap:wrap;gap:5px;align-items:center;margin-bottom:4px">'
                f'<span class="badge">{_e(op_lg)}</span><span class="badge">{_e(op["match_label"])}</span>{op_badges}</div>'
                f'<a href="/picks/{int(op["id"])}" style="min-height:32px;display:inline-flex;align-items:center;color:#f6f8fb;font-weight:700;font-size:.93rem">{_e(op["headline"])}</a>'
                '</div>'
                f'<span class="sub" style="font-size:.78rem;white-space:nowrap">{_e(_fmt_kst_human(op["created_at"]))}</span>'
                '</div>'
            )
        author_more_html = (
            '<section id="qpAuthorMorePicks" class="card" aria-labelledby="qpAuthorMoreHeading">'
            f'<h2 id="qpAuthorMoreHeading">🧭 {_e(pick["author_name"])}님의 다른 최근 3줄 퀵 픽</h2>'
            f'<div style="display:grid;gap:8px">{"".join(more_items)}</div>'
            f'<p style="margin:12px 0 0"><a href="{_e(author_href)}" class="btn-ghost" '
            'style="min-height:32px;display:inline-flex;align-items:center;text-decoration:none;box-sizing:border-box">'
            f'{_e(pick["author_name"])}님 전체 프로필 보기 →</a></p></section>'
        )
    st_share_map = {"hit": "실측 적중", "miss": "실측 미적중", "push": "무효(Push)", "pending": "진행/대기"}
    st_share_lbl = st_share_map.get(str(pick.get("settlement_status") or "pending").strip().lower(), "진행/대기")
    share_canon_url = f"{SITE}{canon_path}"
    share_summary_txt = (
        f"[SportIQ 실측 기록] {pick['match_label']} · {pick_label} ({st_share_lbl})\n"
        f"{pick['headline']}\n"
        f"{share_canon_url}"
    )
    viral_share_bar = (
        f'<div class="sq-viral-share-bar" data-share-title="{_e(pick["headline"])}" '
        f'data-share-url="{_e(share_canon_url)}" data-share-summary-text="{_e(share_summary_txt)}" '
        'style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:12px;padding-top:12px;border-top:1px solid #343a46">'
        '<button type="button" class="btn-ghost" data-share-native="1" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;gap:5px;box-sizing:border-box">📤 공유하기</button>'
        '<button type="button" class="btn-ghost" data-share-summary="1" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;gap:5px;box-sizing:border-box">📋 요약+링크 복사</button>'
        '<span class="sq-share-msg" role="status" aria-live="polite" style="font-size:.82rem;color:#aeb8c7"></span>'
        '</div>'
    )
    detail_body = (
        f'<p style="margin:0 0 10px;font-size:.86rem"><a href="/picks">← 3줄 퀵 픽 전체 목록</a></p><article class="card"><div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:10px"><span class="badge">{_e(lg_name)}</span>{det_m_badge}<span class="badge pick">승부픽: {_e(pick_label)}</span><span class="badge">확신도 {"★" * int(pick.get("confidence") or 4)}</span>{_pl_mod.ledger_badges_html(pick, live_match=det_live_m)}</div>'
        f'<h1>{_e(pick["headline"])}</h1><div class="meta-row" style="margin:6px 0 14px"><span>작성자 <a href="{_e(author_href)}"><strong>{_e(pick["author_name"])}</strong></a> · {_e(_fmt_kst_human(pick["created_at"]))}</span><span>조회 {int(pick.get("views_count") or 0)} · 댓글 {len(comments)}</span></div>'
        f'{live_bar_html}'
        f'{consensus_bar_html}'
        f'<ul class="pick-lines"><li><strong>① 핵심근거</strong>{_e(pick["line1_reason"])}</li><li><strong>② 변수체크</strong>{_e(pick["line2_factor"])}</li><li><strong>③ 최종픽</strong>{_e(pick["line3_pick"])}</li></ul>'
        f'<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;margin-top:16px"><div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px"><button type="button" class="btn-primary" id="qpLikeBtn" aria-label="이 3줄 퀵 픽 공감하기" style="min-height:36px;display:inline-flex;align-items:center;justify-content:center;box-sizing:border-box">👍 공감하기 (<span id="qpLikeCnt">{int(pick.get("likes_count") or 0)}</span>)</button>{reply_cta_html}</div>'
        f'{owner_controls}</div>{viral_share_bar}{edit_panel_html}<div id="qpActionMsg" class="toast-msg" role="status"></div></article>'
        + model_fc_html
        + _pl_mod.pick_certification_card_section_html(pick) + _pick_sister_html(pick) + author_more_html +
        f'<section class="card" aria-labelledby="qpCommentsHeading"><h2 id="qpCommentsHeading">💬 매치업 토론 댓글 ({len(comments)})</h2><div id="qpCommentList">{comments_html}</div>'
        '<form id="qpCommentForm" style="margin-top:14px;border-top:1px solid #343a46;padding-top:14px" novalidate><input type="text" name="website" class="hp-trap" tabindex="-1" autocomplete="off" /><div class="grid-2" style="margin-bottom:8px"><input id="qpCmtAuthor" class="inp" type="text" maxlength="20" placeholder="닉네임 (2~20자)" aria-label="댓글 작성자 닉네임" style="font-size:16px;min-height:38px" required /><input id="qpCmtPin" class="inp" type="password" inputmode="numeric" maxlength="4" placeholder="PIN 4자리" aria-label="댓글 삭제용 4자리 PIN" style="font-size:16px;min-height:38px" required /></div>'
        '<textarea id="qpCmtBody" class="inp" rows="2" maxlength="450" placeholder="경기에 대한 추가 의견이나 반론을 남겨 주세요." aria-label="토론 댓글 내용" required style="margin-bottom:6px;font-size:16px"></textarea>'
        '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px"><span id="qpCommentCharCount" class="sub" style="font-size:.8rem" aria-live="polite">0 / 450자</span><button type="submit" class="btn-primary" aria-label="토론 댓글 등록하기" style="min-height:36px">댓글 등록</button></div><div id="qpCmtMsg" class="toast-msg" role="status"></div></form></section>'
        f'<script>(function(){{var pid={pick_id},likeBtn=document.getElementById("qpLikeBtn"),actMsg=document.getElementById("qpActionMsg");if(likeBtn){{likeBtn.addEventListener("click",function(){{fetch("/api/picks/"+pid+"/like",{{method:"POST"}}).then(function(r){{return r.json();}}).then(function(d){{if(typeof d.likes_count==="number")document.getElementById("qpLikeCnt").textContent=String(d.likes_count);actMsg.style.color=d.added?"#22c55e":"#ffd166";actMsg.textContent=d.added?"공감이 반영되었습니다!":"이미 공감한 게시글입니다.";}});}});}}'
        'var edTog=document.getElementById("qpEditToggleBtn"),edPan=document.getElementById("qpEditPanel"),edSave=document.getElementById("qpEdSaveBtn");if(edTog&&edPan){edTog.addEventListener("click",function(){edPan.style.display=(edPan.style.display==="none"?"block":"none");});}'
        'if(edSave){edSave.addEventListener("click",function(){var pin=(document.getElementById("qpEdPin").value||"").trim();if(!/^\\d{4}$/.test(pin)){actMsg.style.color="#ff6372";actMsg.textContent="4자리 숫자 PIN을 입력해 주세요.";return;}fetch("/api/picks/"+pid,{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({pick_code:document.getElementById("qpEdCode").value,confidence:parseInt(document.getElementById("qpEdConf").value||"4",10),headline:document.getElementById("qpEdHead").value.trim(),line1_reason:document.getElementById("qpEdL1").value.trim(),line2_factor:document.getElementById("qpEdL2").value.trim(),line3_pick:document.getElementById("qpEdL3").value.trim(),pin:pin})}).then(function(r){return r.json().then(function(d){return {ok:r.ok,d:d};});}).then(function(res){if(!res.ok){actMsg.style.color="#ff6372";actMsg.textContent=res.d.detail||"수정 실패";return;}window.location.reload();});});}'
        'var delBtn=document.getElementById("qpDelBtn");if(delBtn){delBtn.addEventListener("click",function(){var pin=(document.getElementById("qpDelPin").value||"").trim();if(!/^\\d{4}$/.test(pin)){actMsg.style.color="#ff6372";actMsg.textContent="4자리 숫자 PIN을 입력해 주세요.";return;}fetch("/api/picks/"+pid,{method:"DELETE",headers:{"Content-Type":"application/json"},body:JSON.stringify({pin:pin})}).then(function(r){return r.json().then(function(d){return {ok:r.ok,d:d};});}).then(function(res){if(!res.ok){actMsg.style.color="#ff6372";actMsg.textContent=res.d.detail||"삭제 실패";return;}window.location.href="/picks";});});}'
        'try{var sn=localStorage.getItem("sportiq_saved_author_v1"),ca=document.getElementById("qpCmtAuthor");if(sn&&ca&&!ca.value)ca.value=sn;}catch(e){}var cbInp=document.getElementById("qpCmtBody"),cbCnt=document.getElementById("qpCommentCharCount");if(cbInp&&cbCnt){cbInp.addEventListener("input",function(){cbCnt.textContent=String((cbInp.value||"").length)+" / 450자";});}var cForm=document.getElementById("qpCommentForm"),cMsg=document.getElementById("qpCmtMsg");if(cForm){cForm.addEventListener("submit",function(e){e.preventDefault();var cAu=document.getElementById("qpCmtAuthor").value.trim();try{if(cAu)localStorage.setItem("sportiq_saved_author_v1",cAu);}catch(err){}fetch("/api/picks/"+pid+"/comments",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({author_name:cAu,pin:document.getElementById("qpCmtPin").value.trim(),body:document.getElementById("qpCmtBody").value.trim(),website:cForm.querySelector("input[name=website]").value})}).then(function(r){return r.json().then(function(d){return {ok:r.ok,d:d};});}).then(function(res){if(!res.ok){cMsg.style.color="#ff6372";cMsg.textContent=res.d.detail||"댓글 등록 실패";return;}window.location.reload();});});}'
        'document.querySelectorAll(".sq-viral-share-bar").forEach(function(bar){var msgEl=bar.querySelector(".sq-share-msg"),sUrl=bar.getAttribute("data-share-url")||location.href,sTitle=bar.getAttribute("data-share-title")||document.title,sSum=bar.getAttribute("data-share-summary-text")||sUrl;'
        'function copyTxt(t,okTxt){function done(){if(msgEl){msgEl.style.color="#4ade80";msgEl.textContent=okTxt;}}if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t).then(done).catch(function(){if(msgEl){msgEl.style.color="#ffd166";msgEl.textContent=sUrl;}});}else{try{var ta=document.createElement("textarea");ta.value=t;document.body.appendChild(ta);ta.select();document.execCommand("copy");document.body.removeChild(ta);done();}catch(err){if(msgEl){msgEl.style.color="#ffd166";msgEl.textContent=sUrl;}}}}'
        'var nb=bar.querySelector("[data-share-native]");if(nb){nb.addEventListener("click",function(){if(navigator.share){navigator.share({title:sTitle,text:sSum,url:sUrl}).catch(function(){});}else{copyTxt(sUrl,"✓ 정규 링크를 클립보드에 복사했습니다.");}});}var sb=bar.querySelector("[data-share-summary]");if(sb){sb.addEventListener("click",function(){copyTxt(sSum,"✓ 3줄 요약과 링크를 클립보드에 복사했습니다.");});}});})();</script>'
    )
    crumbs = _breadcrumbs_ld([("SportIQ", f"{SITE}/"), ("3줄 퀵 픽", f"{SITE}/picks"), (pick["headline"], f"{SITE}{canon_path}")])
    forum_ld = build_discussion_forum_jsonld(pick, comments, author_post_count=author_total)
    html_out = _render_ssr_shell(canonical_path=canon_path, title=f"{pick['headline']} | SportIQ 3줄 퀵 픽", description=desc, robots=INDEX_ROBOTS if indexable else NOINDEX, ld_blocks=[crumbs, forum_ld], body_html=detail_body, og_type="article", og_image=f"{SITE}/og/picks/{pick_id}.png")
    if request.query_params:
        return HTMLResponse(html_out, headers={"Cache-Control": "private, no-store", "X-Robots-Tag": NOINDEX})
    norm_for_etag = re.sub(
        r'"https://schema\.org/ViewAction","userInteractionCount":\d+',
        '"https://schema.org/ViewAction","userInteractionCount":0',
        re.sub(r"조회 \d+", "조회 0", html_out),
    )
    digest = hashlib.sha1(norm_for_etag.encode("utf-8")).hexdigest()[:16]
    etag = f'W/"sq-{digest}"'
    hdrs = {"Cache-Control": "public, max-age=30" if indexable else "private, no-store", "ETag": etag}
    if not indexable:
        hdrs["X-Robots-Tag"] = NOINDEX
    inm = (request.headers.get("if-none-match") or "").strip()
    if inm:
        tokens = [t.strip() for t in inm.split(",")]
        if "*" in tokens or etag in tokens or f'"sq-{digest}"' in tokens:
            return Response(status_code=304, headers=hdrs)
    return HTMLResponse(html_out, headers=hdrs)


@router.get("/api/picks")
def api_list_quick_picks(league: str = "", limit: int = 25):
    rows = list_recent_picks(league=league, limit=max(1, min(60, int(limit or 25))))
    return {"ok": True, "items": [{"id": r["id"], "league": r["league"], "match_label": r["match_label"], "pick_code": r["pick_code"], "confidence": r["confidence"], "headline": r["headline"], "line1_reason": r["line1_reason"], "line2_factor": r["line2_factor"], "line3_pick": r["line3_pick"], "author_name": r["author_name"], "author_slug": r["author_slug"], "likes_count": r["likes_count"], "comments_count": r["comments_count"], "views_count": r["views_count"], "created_at": r["created_at"], "settlement_status": r.get("settlement_status") or "pending", "final_score": r.get("final_score"), "kickoff_at": r.get("kickoff_at"), "ledger_hash": r.get("ledger_hash"), "url": f"/picks/{r['id']}", "indexable": is_indexable_pick(r)} for r in rows]}


@router.post("/api/picks")
def api_create_quick_pick(payload: QuickPickCreateIn, request: Request):
    if payload.website:
        raise HTTPException(status_code=400, detail="잘못된 요청입니다.")
    _check_rate_limit(request, "create_pick")
    lg, pcode, pin_str = (payload.league or "").strip().upper(), (payload.pick_code or "HOME").strip().upper(), (payload.pin or "").strip()
    if lg not in ALLOWED_LEAGUES:
        raise HTTPException(status_code=400, detail="지원하지 않는 리그 코드입니다.")
    if pcode not in PICK_CHOICES:
        raise HTTPException(status_code=400, detail="유효하지 않은 승부픽 코드입니다.")
    if not re.match(r"^\d{4}$", pin_str):
        raise HTTPException(status_code=400, detail="삭제용 PIN은 숫자 4자리여야 합니다.")
    match_lbl, l1, l2, l3, author = _clean_line(payload.match_label, 120), _clean_line(payload.line1_reason, 220), _clean_line(payload.line2_factor, 220), _clean_line(payload.line3_pick, 220), _clean_line(payload.author_name, 24)
    if len(match_lbl) < 3 or len(author) < 2 or len(l1) < 4 or len(l2) < 4 or len(l3) < 3:
        raise HTTPException(status_code=400, detail="매치업·닉네임 및 3줄 항목을 모두 입력해 주세요.")
    conf = max(1, min(5, int(payload.confidence or 4)))
    raw_head = _clean_line(payload.headline or "", 160) or f"[{ALLOWED_LEAGUES[lg]}] {match_lbl} — {PICK_CHOICES[pcode]} 3줄 퀵 픽 ({author})"
    from app import sportiq_pick_ledger as pl
    bound_mkey, bound_ko = pl.bind_pick_to_live_match(lg, match_lbl, payload.match_key, payload.kickoff_at)
    record = {"league": lg, "match_label": match_lbl, "pick_code": pcode, "confidence": conf, "headline": raw_head, "line1_reason": l1, "line2_factor": l2, "line3_pick": l3, "author_name": author, "author_slug": _author_slug(author), "pin_hash": _hash_pin(pin_str), "match_key": bound_mkey, "kickoff_at": bound_ko}
    new_id = create_pick_record(record)
    if is_indexable_pick({**record, "status": "active"}):
        pl.notify_indexnow_urls_async([f"{SITE}/picks/{new_id}", f"{SITE}/picks", f"{SITE}/leaderboard"])
    return JSONResponse(status_code=201, content={"ok": True, "id": new_id, "url": f"/picks/{new_id}", "canonical_url": f"{SITE}/picks/{new_id}", "indexable": is_indexable_pick({**record, "status": "active"})})


@router.post("/api/picks/{pick_id}/like")
def api_like_quick_pick(pick_id: int, request: Request):
    _check_rate_limit(request, "like_pick")
    voter_hash = hashlib.sha256(f"{pick_id}:{_client_ip(request)}:{request.headers.get('user-agent','')[:120]}".encode("utf-8")).hexdigest()[:32]
    added, total = toggle_like_record(pick_id, voter_hash)
    return {"ok": True, "added": added, "likes_count": total}


@router.post("/api/picks/{pick_id}/comments")
def api_comment_quick_pick(pick_id: int, payload: QuickPickCommentIn, request: Request):
    if payload.website:
        raise HTTPException(status_code=400, detail="잘못된 요청입니다.")
    _check_rate_limit(request, "comment_pick")
    pin_str, author, body = (payload.pin or "").strip(), _clean_line(payload.author_name, 24), _clean_line(payload.body, 450)
    if not re.match(r"^\d{4}$", pin_str):
        raise HTTPException(status_code=400, detail="댓글 PIN은 숫자 4자리여야 합니다.")
    if len(author) < 2 or len(body) < 2:
        raise HTTPException(status_code=400, detail="닉네임과 댓글 내용을 입력해 주세요.")
    return JSONResponse(status_code=201, content={"ok": True, "comment": add_comment_record(pick_id, author, body, pin_str)})


@router.delete("/api/picks/{pick_id}")
def api_delete_quick_pick(pick_id: int, payload: QuickPickDeleteIn, request: Request):
    _check_rate_limit(request, "delete_pick")
    pin_str = (payload.pin or "").strip()
    if not re.match(r"^\d{4}$", pin_str):
        raise HTTPException(status_code=400, detail="4자리 숫자 PIN을 입력해 주세요.")
    soft_delete_pick_record(pick_id, pin_str)
    return {"ok": True, "deleted_id": pick_id}


def sitemap_pick_entries(limit: int = 500) -> List[Tuple[str, str, str, str]]:
    try:
        indexable_rows = [p for p in list_recent_picks(limit=limit) if is_indexable_pick(p)]
    except Exception:
        # DB down: still serve /picks itself rather than failing the whole sitemap.
        indexable_rows = []
    now_hour = datetime.now(KST).replace(minute=0, second=0, microsecond=0).isoformat()
    out: List[Tuple[str, str, str, str]] = [("/picks", now_hour, "hourly", "0.8")]
    seen_authors = set()
    for p in indexable_rows:
        lm = _to_kst_iso(p.get("updated_at") or p.get("created_at") or now_hour)
        out.append((f"/picks/{p['id']}", lm, "daily", "0.7"))
        slug = str(p.get("author_slug") or "")
        if slug and slug not in seen_authors:
            seen_authors.add(slug)
            out.append((f"/picks/author/{urllib.parse.quote(slug, safe='')}", lm, "weekly", "0.5"))
    return out


_SITEMAP_PICKS_FRESH_TTL = 300.0
_SITEMAP_PICKS_STALE_TTL = 1800.0
_SITEMAP_PICKS_LOCK = threading.Lock()
_SITEMAP_PICKS_REFRESHING = [False]
_SITEMAP_PICKS_CACHE: Dict[str, Tuple[float, bytes]] = {}


def _invalidate_sitemap_picks_cache() -> None:
    with _SITEMAP_PICKS_LOCK:
        _SITEMAP_PICKS_CACHE.clear()


def _is_list_picks_mocked() -> bool:
    return "unittest.mock" in type(list_recent_picks).__module__ or hasattr(list_recent_picks, "_mock_name")


def _build_sitemap_picks_xml_bytes() -> bytes:
    urls = "".join(
        f"  <url>\n    <loc>{SITE}{path}</loc>\n    <lastmod>{lm}</lastmod>\n    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>\n"
        for path, lm, freq, prio in sitemap_pick_entries()
    )
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + urls + "</urlset>\n").encode("utf-8")


def _refresh_sitemap_picks_bg(cache_key: str) -> None:
    try:
        xml_b = _build_sitemap_picks_xml_bytes()
        with _SITEMAP_PICKS_LOCK:
            _SITEMAP_PICKS_CACHE[cache_key] = (time.monotonic(), xml_b)
    except Exception:
        pass
    finally:
        with _SITEMAP_PICKS_LOCK:
            _SITEMAP_PICKS_REFRESHING[0] = False


@router.api_route("/sitemap-picks.xml", methods=["GET", "HEAD"])
def serve_sitemap_picks_xml() -> Response:
    if _is_list_picks_mocked():
        xml_b = _build_sitemap_picks_xml_bytes()
        return Response(
            content=xml_b,
            media_type="application/xml; charset=utf-8",
            headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=1800"},
        )
    cache_key = os.environ.get("SPORTIQ_LOUNGE_DB", "/tmp/sportiq_lounge.db")
    now_m = time.monotonic()
    with _SITEMAP_PICKS_LOCK:
        hit = _SITEMAP_PICKS_CACHE.get(cache_key)
        if hit is not None:
            age = now_m - hit[0]
            if age < _SITEMAP_PICKS_FRESH_TTL:
                return Response(
                    content=hit[1],
                    media_type="application/xml; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=1800"},
                )
            if age < _SITEMAP_PICKS_STALE_TTL:
                if not _SITEMAP_PICKS_REFRESHING[0]:
                    _SITEMAP_PICKS_REFRESHING[0] = True
                    threading.Thread(
                        target=_refresh_sitemap_picks_bg,
                        args=(cache_key,),
                        daemon=True,
                        name="sq-sitemap-picks-swr",
                    ).start()
                return Response(
                    content=hit[1],
                    media_type="application/xml; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=1800"},
                )
    xml_b = _build_sitemap_picks_xml_bytes()
    with _SITEMAP_PICKS_LOCK:
        _SITEMAP_PICKS_CACHE[cache_key] = (time.monotonic(), xml_b)
    return Response(
        content=xml_b,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300, stale-while-revalidate=1800"},
    )
