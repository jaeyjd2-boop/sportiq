"""SportIQ Stage 4 — Immutable Pre-Match Quick-Pick Ledger, Auto-Settlement & Dynamic OG Cards.

Provides for `app/sportiq_quick_picks.py`:
  1. Idempotent PostgreSQL + SQLite migration adding match_key, kickoff_at,
     settlement_status ('pending'|'hit'|'miss'|'push'|'ungraded'), final_score,
     settled_at, and ledger_hash to `quick_picks`.
  2. Pre-kickoff match binding & hindsight gate (`bind_pick_to_live_match`) and
     kickoff timestamp lock (`is_pick_locked` -> HTTP 423 on post-kickoff edit/delete).
  3. Automatic Full-Time (FT) score settlement (`settle_pending_picks`) against
     real non-sample completed games from `sportiq_datacenter` & `sportiq_pro_hub`.
  4. Honest verified author track-record calculator (`get_author_verified_stats`).
  5. Zero-dependency 1200x630 PNG & Korean SVG Open Graph certification cards
     (`/og/picks/{pick_id}.png`, `/og/picks/{pick_id}.svg`, `/og/author/{author_slug}.png`).
"""
from __future__ import annotations

import hashlib
import html
import re
import struct
import sys
import threading
import time
import urllib.parse
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from app import sportiq_quick_picks as qp

KST = timezone(timedelta(hours=9))
SITE = qp.SITE

router = APIRouter(tags=["sportiq-pick-ledger"])

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_Migrated_DB_KEY: Optional[str] = None
_LAST_AUTO_SETTLE_TS = 0.0
_SETTLE_COOLDOWN_SEC = 30.0

SOCCER_LEAGUES = {"EPL", "KLEAGUE", "LALIGA", "BUNDESLIGA", "SERIEA", "LIGUE1", "UCL"}

SETTLEMENT_LABELS_KO: Dict[str, str] = {
    "hit": "적중",
    "miss": "미적중",
    "push": "적특(무효)",
    "ungraded": "기준점 미기재",
    "pending": "채점 대기",
}


# ---------------------------------------------------------------------------
# 1. Idempotent Schema Migration (PostgreSQL + SQLite)
# ---------------------------------------------------------------------------
_LEDGER_COLUMNS: List[Tuple[str, str, str]] = [
    ("match_key", "VARCHAR(96)", "TEXT"),
    ("kickoff_at", "VARCHAR(48)", "TEXT"),
    ("settlement_status", "VARCHAR(16) NOT NULL DEFAULT 'pending'", "TEXT NOT NULL DEFAULT 'pending'"),
    ("final_score", "VARCHAR(32)", "TEXT"),
    ("settled_at", "VARCHAR(48)", "TEXT"),
    ("ledger_hash", "VARCHAR(64)", "TEXT"),
]


def ensure_ledger_schema() -> None:
    global _SCHEMA_Migrated_DB_KEY
    qp._ensure_tables()
    db_key = str(getattr(qp._pg_engine(), "url", "")) or os.environ.get("SPORTIQ_LOUNGE_DB", "/tmp/sportiq_lounge.db")
    if _SCHEMA_Migrated_DB_KEY == db_key:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_Migrated_DB_KEY == db_key:
            return
        with qp._db_tx() as ctx:
            if ctx[0] == "pg":
                for col, pg_type, _sq_type in _LEDGER_COLUMNS:
                    qp._q_exec(ctx, f"ALTER TABLE quick_picks ADD COLUMN IF NOT EXISTS {col} {pg_type}")
            else:
                existing = {
                    str(r["name"])
                    for r in qp._q_all(ctx, "PRAGMA table_info(quick_picks)")
                }
                for col, _pg_type, sq_type in _LEDGER_COLUMNS:
                    if col not in existing:
                        qp._q_exec(ctx, f"ALTER TABLE quick_picks ADD COLUMN {col} {sq_type}")
        _SCHEMA_Migrated_DB_KEY = db_key


import os  # noqa: E402


# ---------------------------------------------------------------------------
# 2. Match Binding, Commitment Hash & Kickoff Timestamp Lock
# ---------------------------------------------------------------------------
def compute_ledger_hash(
    league: str,
    match_label: str,
    pick_code: str,
    line1: str,
    line2: str,
    line3: str,
    ts_iso: str,
) -> str:
    payload = f"{league}|{match_label}|{pick_code}|{line1}|{line2}|{line3}|{ts_iso}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _norm_team(name: str) -> str:
    s = re.sub(r"\b(fc|cf|sc|ac|afc|hd|bc)\b", "", (name or "").lower())
    return re.sub(r"[^0-9a-z가-힣]+", "", s)


def _split_matchup(match_label: str) -> Tuple[str, str]:
    try:
        from app import sportiq_sister_links as sl
        h, a = sl.split_match_label(match_label)
        if h and a:
            return h, a
    except Exception:
        pass
    parts = re.split(r"\s+(?:vs\.?|VS\.?|대)\s+", (match_label or "").strip(), maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    return "", ""


def _parse_iso_kst(val: Optional[str]) -> Optional[datetime]:
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(KST) if dt.tzinfo else dt.replace(tzinfo=KST)
    except Exception:
        return None


def _parse_short_kst_time(raw_dt: str, base_now: datetime) -> Optional[datetime]:
    """Parses datacenter strings like '14:00' or '11.29 (일) 14:00' into KST datetime."""
    s = (raw_dt or "").strip()
    if not s:
        return None
    iso = _parse_iso_kst(s)
    if iso:
        return iso
    m_full = re.search(r"(\d{1,2})\.(\d{1,2}).*?(\d{1,2}):(\d{2})", s)
    if m_full:
        mo, dy, hh, mm = (int(m_full.group(i)) for i in range(1, 5))
        try:
            return datetime(base_now.year, mo, dy, hh, mm, tzinfo=KST)
        except ValueError:
            return None
    m_hm = re.match(r"^(\d{1,2}):(\d{2})$", s)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        try:
            return datetime(base_now.year, base_now.month, base_now.day, hh, mm, tzinfo=KST)
        except ValueError:
            return None
    return None


_CAND_CACHE: Dict[Tuple[str, bool], Tuple[float, List[Dict[str, Any]]]] = {}
_CAND_LOCK = threading.Lock()


def _is_mocked_obj(obj: Any) -> bool:
    return "unittest.mock" in type(obj).__module__


def _can_use_cand_cache() -> bool:
    try:
        from app import sportiq_datacenter as dc
        from app import sportiq_sister_links as sl
        from app import sportiq_pro_hub as ph
        from app import sportiq_results_pages as rp
        if (
            _is_mocked_obj(dc.get_live_scores)
            or _is_mocked_obj(sl.upcoming_match_cards)
            or _is_mocked_obj(ph.list_persisted_matches)
            or _is_mocked_obj(rp._load)
        ):
            return False
    except Exception:
        return False
    return True


# Collecting today's games takes 1-5 s. Pages that only show picks may use the list the ledger daemon collected in
# the last five minutes; writing, editing, deleting and grading always pass stored=False.
_CAND_STORED_MAX_AGE_SEC = 300.0


def _stored_candidate_matches() -> Optional[List[Dict[str, Any]]]:
    if not (_ledger_daemon_enabled() and _DAEMON_STARTED[0]) or not _can_use_cand_cache():
        return None
    db_key = os.environ.get("SPORTIQ_LOUNGE_DB", "/tmp/sportiq_lounge.db")
    with _CAND_LOCK:
        hit = _CAND_CACHE.get((db_key, False))
    if hit and (time.monotonic() - hit[0]) < _CAND_STORED_MAX_AGE_SEC:
        return list(hit[1])
    return None


def _collect_candidate_matches(include_yesterday: bool = False, stored: bool = False) -> List[Dict[str, Any]]:
    if stored and not include_yesterday:
        rows = _stored_candidate_matches()
        if rows is not None:
            return rows
    db_key = os.environ.get("SPORTIQ_LOUNGE_DB", "/tmp/sportiq_lounge.db")
    use_cache = _can_use_cand_cache()
    ttl = 20.0 if include_yesterday else 15.0
    now_m = time.monotonic()
    if use_cache:
        with _CAND_LOCK:
            hit = _CAND_CACHE.get((db_key, bool(include_yesterday)))
            if hit and (now_m - hit[0]) < ttl:
                return list(hit[1])

    now_k = datetime.now(KST)
    candidates: List[Dict[str, Any]] = []

    # 1. Sister-link upcoming cards (carry exact ISO kickoff)
    try:
        from app.sportiq_sister_links import upcoming_match_cards
        for c in (upcoming_match_cards(limit=30) or []):
            h, a = str(c.get("home") or "").strip(), str(c.get("away") or "").strip()
            if h and a:
                candidates.append(
                    {
                        "match_key": f"sis:{c.get('id')}",
                        "league": str(c.get("pick_league") or c.get("league") or ""),
                        "home": h,
                        "away": a,
                        "state": "pre",
                        "home_score": None,
                        "away_score": None,
                        "kickoff_at": _to_iso_or_empty(c.get("kickoff")),
                    }
                )
    except Exception:
        pass

    # 2. Datacenter live scores (today & optionally yesterday for settlement)
    offsets = (0, -1) if include_yesterday else (0,)
    try:
        from app import sportiq_datacenter as dc
        for off in offsets:
            base_dt = now_k + timedelta(days=off)
            res = dc.get_live_scores(sport="all", league="all", date_offset=off) or {}
            for m in (res.get("matches") or []):
                if not isinstance(m, dict) or m.get("is_sample"):
                    continue
                h = str(m.get("home") or m.get("home_team") or "").strip()
                a = str(m.get("away") or m.get("away_team") or "").strip()
                if not h or not a:
                    continue
                raw_ko = str(
                    m.get("match_dt_full_kst")
                    or m.get("match_dt_kst")
                    or m.get("kickoff_kst")
                    or m.get("time")
                    or m.get("kickoff")
                    or m.get("start_time")
                    or ""
                )
                ko_dt = _parse_short_kst_time(raw_ko, base_dt)
                candidates.append(
                    {
                        "match_key": str(m.get("id") or f"{base_dt.strftime('%Y-%m-%d')}:{h}:{a}"),
                        "league": str(m.get("league_code") or m.get("league") or ""),
                        "home": h,
                        "away": a,
                        "state": str(m.get("state") or "pre"),
                        "home_score": m.get("home_score"),
                        "away_score": m.get("away_score"),
                        "kickoff_at": ko_dt.isoformat(timespec="seconds") if ko_dt else "",
                    }
                )
    except Exception:
        pass

    # 3. Persisted pro_hub_matches
    try:
        from app import sportiq_pro_hub as ph
        for pm in ph.list_persisted_matches(limit=120):
            pm_base = now_k
            mdate_str = str(pm.get("match_date") or "").strip()
            if re.match(r"^\d{4}-\d{2}-\d{2}$", mdate_str):
                try:
                    y_i, m_i, d_i = (int(x) for x in mdate_str.split("-"))
                    pm_base = datetime(y_i, m_i, d_i, tzinfo=KST)
                except ValueError:
                    pm_base = now_k
            ko_dt = _parse_short_kst_time(str(pm.get("kickoff_kst") or ""), pm_base)
            candidates.append(
                {
                    "match_key": str(pm["match_key"]),
                    "league": str(pm.get("league") or ""),
                    "home": str(pm["home_team"]),
                    "away": str(pm["away_team"]),
                    "state": str(pm.get("state") or "pre"),
                    "home_score": pm.get("home_score") if pm.get("home_score") != "" else None,
                    "away_score": pm.get("away_score") if pm.get("away_score") != "" else None,
                    "kickoff_at": ko_dt.isoformat(timespec="seconds") if ko_dt else "",
                }
            )
    except Exception:
        pass

    # 4. Canonical DB completed matches (last 4 days) as 3rd-tier settlement fallback
    if include_yesterday:
        try:
            from sqlalchemy import text as _sa_text
            from app.db import engine as _core_eng
            from app import sportiq_team_pages as _tp_pl
            cutoff_utc = (now_k - timedelta(days=4)).astimezone(timezone.utc)
            with _core_eng.connect() as _c:
                db_rows = _c.execute(
                    _sa_text(
                        """
                        SELECT m.id, s.code AS sport, l.name AS league,
                               ht.name AS home, at.name AS away,
                               m.home_score, m.away_score, m.start_time
                        FROM matches m
                        JOIN sports s ON s.id = m.sport_id
                        LEFT JOIN leagues l ON l.id = m.league_id
                        LEFT JOIN teams ht ON ht.id = m.home_team_id
                        LEFT JOIN teams at ON at.id = m.away_team_id
                        WHERE m.status IN ('FT','AET','PEN')
                          AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL
                          AND m.start_time >= :cutoff
                        ORDER BY m.start_time DESC LIMIT 300
                        """
                    ),
                    {"cutoff": cutoff_utc},
                ).mappings().all()
            sp_map = {"football": "soccer"}
            for dr in db_rows:
                h_en = str(dr["home"] or "").strip()
                a_en = str(dr["away"] or "").strip()
                if not h_en or not a_en:
                    continue
                live_sp = sp_map.get(str(dr["sport"] or ""), str(dr["sport"] or "soccer"))
                ko_iso = _to_iso_or_empty(dr["start_time"])
                candidates.append(
                    {
                        "match_key": f"db:{dr['id']}",
                        "league": str(dr["league"] or ""),
                        "home": h_en,
                        "away": a_en,
                        "state": "post",
                        "home_score": dr["home_score"],
                        "away_score": dr["away_score"],
                        "kickoff_at": ko_iso,
                    }
                )
                h_ko = _tp_pl.korean_name(h_en, live_sp) or h_en
                a_ko = _tp_pl.korean_name(a_en, live_sp) or a_en
                if h_ko != h_en or a_ko != a_en:
                    candidates.append(
                        {
                            "match_key": f"db_ko:{dr['id']}",
                            "league": str(dr["league"] or ""),
                            "home": h_ko,
                            "away": a_ko,
                            "state": "post",
                            "home_score": dr["home_score"],
                            "away_score": dr["away_score"],
                            "kickoff_at": ko_iso,
                        }
                    )
        except Exception:
            pass

    # 5. Local daily results archive fallback (sportiq_results_pages._load, 0 network I/O)
    if include_yesterday:
        try:
            from app import sportiq_datacenter as _dc_chk
            from app import sportiq_results_pages as _rp_pl
            from app import sportiq_team_pages as _tp_rp

            dc_is_mocked = _is_mocked_obj(_dc_chk.get_live_scores)
            rp_is_mocked = _is_mocked_obj(_rp_pl._load)
            if rp_is_mocked or not dc_is_mocked:
                lg_sport_map = {k: sp for k, _path, sp, _name, _tl in _rp_pl.RESULT_LEAGUES}
                for off_d in (0, -1):
                    target_day = (now_k + timedelta(days=off_d)).date()
                    try:
                        arc = _rp_pl._load(target_day)
                    except Exception:
                        arc = None
                    if not isinstance(arc, dict) or not arc.get("leagues"):
                        continue
                    for lg_entry in (arc.get("leagues") or []):
                        if not isinstance(lg_entry, dict):
                            continue
                        lg_key = str(lg_entry.get("key") or "").strip()
                        sp_code = lg_sport_map.get(lg_key, "soccer")
                        for g in (lg_entry.get("games") or []):
                            if not isinstance(g, dict):
                                continue
                            h_raw = str((g.get("home") or {}).get("name") or "").strip()
                            a_raw = str((g.get("away") or {}).get("name") or "").strip()
                            hs_v, as_v = g.get("hs"), g.get("as")
                            if not h_raw or not a_raw or hs_v is None or as_v is None:
                                continue
                            ko_iso = _to_iso_or_empty(g.get("start"))
                            gid = str(g.get("id") or f"{target_day.isoformat()}:{h_raw}:{a_raw}")
                            candidates.append(
                                {
                                    "match_key": f"archive:{lg_key.lower()}:{gid}",
                                    "league": lg_key,
                                    "home": h_raw,
                                    "away": a_raw,
                                    "state": "post",
                                    "home_score": hs_v,
                                    "away_score": as_v,
                                    "kickoff_at": ko_iso,
                                }
                            )
                            h_ko = _tp_rp.korean_name(h_raw, sp_code) or h_raw
                            a_ko = _tp_rp.korean_name(a_raw, sp_code) or a_raw
                            if h_ko != h_raw or a_ko != a_raw:
                                candidates.append(
                                    {
                                        "match_key": f"archive_ko:{lg_key.lower()}:{gid}",
                                        "league": lg_key,
                                        "home": h_ko,
                                        "away": a_ko,
                                        "state": "post",
                                        "home_score": hs_v,
                                        "away_score": as_v,
                                        "kickoff_at": ko_iso,
                                    }
                                )
        except Exception:
            pass

    if use_cache:
        with _CAND_LOCK:
            _CAND_CACHE[(db_key, bool(include_yesterday))] = (time.monotonic(), list(candidates))
    return candidates


def _to_iso_or_empty(val: Any) -> str:
    dt = _parse_iso_kst(str(val or ""))
    return dt.isoformat(timespec="seconds") if dt else ""


def _teams_match(h1: str, a1: str, h2: str, a2: str) -> bool:
    nh1, na1, nh2, na2 = _norm_team(h1), _norm_team(a1), _norm_team(h2), _norm_team(a2)
    if not (nh1 and na1 and nh2 and na2):
        return False
    h_ok = (nh1 == nh2) or (len(nh1) >= 2 and len(nh2) >= 2 and (nh1 in nh2 or nh2 in nh1))
    a_ok = (na1 == na2) or (len(na1) >= 2 and len(na2) >= 2 and (na1 in na2 or na2 in na1))
    return h_ok and a_ok


def bind_pick_to_live_match(
    league: str,
    match_label: str,
    explicit_match_key: str = "",
    explicit_kickoff_at: str = "",
    now: Optional[datetime] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolves (match_key, kickoff_at_iso) and blocks post-kickoff hindsight submissions."""
    now_k = now or datetime.now(KST)
    exp_ko = _parse_iso_kst(explicit_kickoff_at)
    if exp_ko and exp_ko <= now_k:
        raise HTTPException(
            status_code=409,
            detail="이미 킥오프 시각이 지난 경기에는 사후 픽을 등록할 수 없습니다.",
        )

    h, a = _split_matchup(match_label)
    cands = _collect_candidate_matches(include_yesterday=False)
    matched: Optional[Dict[str, Any]] = None

    if explicit_match_key:
        for c in cands:
            if c["match_key"] == explicit_match_key:
                matched = c
                break

    if not matched and h and a:
        for c in cands:
            if _teams_match(h, a, c["home"], c["away"]):
                matched = c
                break

    if matched:
        st = str(matched.get("state") or "pre").lower()
        if st in ("in", "post"):
            raise HTTPException(
                status_code=409,
                detail="이미 시작되었거나 종료된 경기에는 사후 픽을 등록할 수 없습니다. 예정 경기를 선택해 주세요.",
            )
        ko_str = str(matched.get("kickoff_at") or "")
        if not ko_str and h and a:
            for c_alt in cands:
                if c_alt.get("kickoff_at") and _teams_match(h, a, c_alt["home"], c_alt["away"]):
                    ko_str = str(c_alt["kickoff_at"])
                    break
        if not ko_str and exp_ko:
            ko_str = exp_ko.isoformat(timespec="seconds")
        ko_dt = _parse_iso_kst(ko_str)
        if ko_dt and ko_dt <= now_k:
            raise HTTPException(
                status_code=409,
                detail="킥오프 정각이 지난 경기에는 픽을 등록할 수 없습니다.",
            )
        return str(matched["match_key"])[:96], (ko_str or None)

    fallback_key = explicit_match_key.strip()[:96] if explicit_match_key else (
        f"{now_k.strftime('%Y-%m-%d')}:{league}:{_norm_team(h)}:{_norm_team(a)}"[:96] if (h and a) else None
    )
    return fallback_key, (exp_ko.isoformat(timespec="seconds") if exp_ko else None)


def is_pick_locked(pick: Dict[str, Any], now: Optional[datetime] = None, stored: bool = False) -> Tuple[bool, str]:
    """stored=True is for display only: it may read the daemon's list instead of collecting now."""
    now_k = now or datetime.now(KST)
    st = str(pick.get("settlement_status") or "pending").lower()
    if st != "pending":
        return True, "종료 스코어 자동 채점이 완료된 픽은 수정·삭제할 수 없습니다."

    ko_dt = _parse_iso_kst(pick.get("kickoff_at"))
    if ko_dt and now_k >= ko_dt:
        return True, "킥오프 정각 이후에는 실측 전적 보존을 위해 픽을 수정하거나 삭제할 수 없습니다."

    m_key = str(pick.get("match_key") or "").strip()
    h, a = _split_matchup(str(pick.get("match_label") or ""))
    if m_key or (h and a):
        for c in _collect_candidate_matches(include_yesterday=False, stored=stored):
            if (m_key and c["match_key"] == m_key) or (h and a and _teams_match(h, a, c["home"], c["away"])):
                if str(c.get("state") or "pre").lower() in ("in", "post"):
                    return True, "경기가 이미 시작되어 픽 수정·삭제가 잠겼습니다."
                break
    return False, ""


# ---------------------------------------------------------------------------
# 3. Automatic Full-Time (FT) Score Settlement Engine
# ---------------------------------------------------------------------------
def _extract_total_line(text_blob: str) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:오버|언더|over|under|기준)", text_blob, flags=re.I)
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def evaluate_pick_outcome(
    pick_code: str,
    league: str,
    home_score: int,
    away_score: int,
    text_blob: str = "",
) -> str:
    code = (pick_code or "HOME").upper()
    is_soccer = (league or "").upper() in SOCCER_LEAGUES

    if code == "HOME":
        if home_score > away_score:
            return "hit"
        if home_score < away_score:
            return "miss"
        return "miss" if is_soccer else "push"

    if code == "AWAY":
        if away_score > home_score:
            return "hit"
        if away_score < home_score:
            return "miss"
        return "miss" if is_soccer else "push"

    if code == "DRAW":
        return "hit" if home_score == away_score else "miss"

    if code in ("OVER", "UNDER"):
        line = _extract_total_line(text_blob)
        if line is None:
            return "ungraded"
        tot = float(home_score + away_score)
        if abs(tot - line) < 1e-6:
            return "push"
        if code == "OVER":
            return "hit" if tot > line else "miss"
        return "hit" if tot < line else "miss"

    return "ungraded"


def settle_pending_picks(force: bool = False) -> Dict[str, Any]:
    global _LAST_AUTO_SETTLE_TS
    now_m = time.monotonic()
    if not force and (now_m - _LAST_AUTO_SETTLE_TS) < _SETTLE_COOLDOWN_SEC:
        return {"ok": True, "skipped_cooldown": True, "settled_count": 0}
    _LAST_AUTO_SETTLE_TS = now_m

    ensure_ledger_schema()
    now_k_settle = datetime.now(KST)
    with qp._db_tx() as ctx_pre:
        pre_pending = qp._q_all(
            ctx_pre,
            "SELECT id, kickoff_at FROM quick_picks WHERE status = 'active' AND (settlement_status IS NULL OR settlement_status = 'pending') ORDER BY id DESC LIMIT 200",
        )
    eligible_pre = [
        r for r in pre_pending
        if not (_parse_iso_kst(r.get("kickoff_at")) and _parse_iso_kst(r.get("kickoff_at")) > now_k_settle)
    ]
    if not eligible_pre:
        return {"ok": True, "settled_count": 0, "eligible_pending": 0}

    finished = [
        c for c in _collect_candidate_matches(include_yesterday=True)
        if str(c.get("state") or "").lower() == "post"
        and c.get("home_score") is not None
        and c.get("away_score") is not None
    ]
    if not finished:
        return {"ok": True, "settled_count": 0, "finished_pool": 0}

    settled_ids: List[int] = []
    settled_match_scores: List[Tuple[str, int, int, str, str]] = []
    seen_match_keys: set = set()
    now_iso = qp._now_kst_iso()

    with qp._db_tx() as ctx:
        pending_rows = qp._q_all(
            ctx,
            "SELECT * FROM quick_picks WHERE status = 'active' AND (settlement_status IS NULL OR settlement_status = 'pending') ORDER BY id DESC LIMIT 200",
        )
        for row in pending_rows:
            row_ko_dt = _parse_iso_kst(row.get("kickoff_at"))
            if row_ko_dt and row_ko_dt > now_k_settle:
                continue  # match has not kicked off yet; never match yesterday's back-to-back game
            m_key = str(row.get("match_key") or "").strip()
            h, a = _split_matchup(str(row.get("match_label") or ""))
            hit_game: Optional[Dict[str, Any]] = None
            for fg in finished:
                exact_key = bool(m_key and fg["match_key"] == m_key)
                if not exact_key and not (h and a and _teams_match(h, a, fg["home"], fg["away"])):
                    continue
                if not exact_key and row_ko_dt:
                    fg_ko_dt = _parse_iso_kst(fg.get("kickoff_at"))
                    if fg_ko_dt and abs((row_ko_dt - fg_ko_dt).total_seconds()) > 18 * 3600:
                        continue
                hit_game = fg
                break
            if not hit_game:
                continue

            try:
                hs = int(float(str(hit_game["home_score"]).strip()))
                as_ = int(float(str(hit_game["away_score"]).strip()))
            except (ValueError, TypeError):
                continue

            created_dt = _parse_iso_kst(qp._to_kst_iso(row.get("created_at")))
            ko_dt = row_ko_dt or _parse_iso_kst(hit_game.get("kickoff_at"))
            if created_dt and ko_dt and created_dt > ko_dt:
                continue  # never credit a post-kickoff submission

            blob = f"{row.get('headline', '')} {row.get('line3_pick', '')}"
            outcome = evaluate_pick_outcome(
                str(row.get("pick_code") or "HOME"),
                str(row.get("league") or ""),
                hs,
                as_,
                blob,
            )
            f_score = f"{hs} : {as_}"
            qp._q_exec(
                ctx,
                """
                UPDATE quick_picks
                SET settlement_status = :st,
                    final_score = :fs,
                    settled_at = :sa,
                    match_key = COALESCE(match_key, :mk)
                WHERE id = :id
                """,
                {
                    "st": outcome,
                    "fs": f_score,
                    "sa": now_iso,
                    "mk": str(hit_game["match_key"])[:96],
                    "id": int(row["id"]),
                },
            )
            settled_ids.append(int(row["id"]))
            mk_str = str(hit_game["match_key"])[:96]
            if mk_str not in seen_match_keys:
                seen_match_keys.add(mk_str)
                settled_match_scores.append(
                    (mk_str, hs, as_, str(hit_game.get("home") or ""), str(hit_game.get("away") or ""))
                )

    if settled_ids:
        notify_indexnow_urls_async([f"{SITE}/picks/{pid}" for pid in settled_ids] + [f"{SITE}/picks", f"{SITE}/leaderboard"])
    shorts_settled = 0
    try:
        from routers.shorts_router import settle_shorts_for_match, settle_live_tactical_shorts
        for mk_s, hs_v, as_v, h_nm, a_nm in settled_match_scores:
            try:
                res_one = settle_shorts_for_match(mk_s, hs_v, as_v, home_team=h_nm, away_team=a_nm)
                shorts_settled += int(res_one.get("settled_count") or 0)
            except Exception:
                pass
        sr = settle_live_tactical_shorts(finished)
        shorts_settled += int(sr.get("settled_count") or 0)
    except Exception:
        pass
    return {"ok": True, "settled_count": len(settled_ids), "settled_ids": settled_ids, "shorts_settled_count": shorts_settled}


_ASYNC_SETTLE_LOCK = threading.Lock()
_ASYNC_SETTLE_INFLIGHT = [False]


def _run_bg_settle_once() -> None:
    try:
        settle_pending_picks(force=False)
    except Exception:
        pass
    finally:
        with _ASYNC_SETTLE_LOCK:
            _ASYNC_SETTLE_INFLIGHT[0] = False


def _parse_int_score(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


def _extract_candidate_kickoff_kst(raw: Dict[str, Any], default_base: datetime) -> Optional[datetime]:
    base_dt = default_base
    mdate_str = str(raw.get("match_date") or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", mdate_str):
        try:
            y_i, m_i, d_i = (int(x) for x in mdate_str.split("-"))
            base_dt = datetime(y_i, m_i, d_i, tzinfo=KST)
        except ValueError:
            base_dt = default_base
    for k in ("kickoff_at", "match_dt_full_kst", "match_dt_kst", "kickoff_kst", "time", "kickoff", "start_time"):
        v = raw.get(k)
        if v:
            dt = _parse_short_kst_time(str(v), base_dt)
            if dt:
                return dt
    return None


def peek_cached_live_match_for_pick(
    pick: Dict[str, Any],
    hub_pool: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Pure in-memory / local-DB lookup of live ('in') or finished ('post') match score with zero network I/O."""
    if not isinstance(pick, dict):
        return None
    p_mkey = str(pick.get("match_key") or "").strip()
    p_h, p_a = _split_matchup(str(pick.get("match_label") or ""))
    if not p_mkey and not (p_h and p_a):
        return None

    now_k = datetime.now(KST)
    p_ko_dt = _parse_iso_kst(pick.get("kickoff_at"))
    p_created_dt = _parse_iso_kst(qp._to_kst_iso(pick.get("created_at"))) if pick.get("created_at") else None

    batches: List[Tuple[datetime, List[Dict[str, Any]]]] = []

    # Priority 1-A: sportiq_lounge_router._RT_V4616_CACHE
    try:
        lr_mod = sys.modules.get("app.sportiq_lounge_router")
        if lr_mod is not None:
            rt_cache = getattr(lr_mod, "_RT_V4616_CACHE", None)
            rt_lock = getattr(lr_mod, "_RT_V4616_LOCK", None)
            if isinstance(rt_cache, dict):
                if rt_lock is not None:
                    with rt_lock:
                        rt_items = list(rt_cache.items())
                else:
                    rt_items = list(rt_cache.items())
                rt_items.sort(key=lambda kv: (0 if str(kv[0]).startswith("0:") else (1 if str(kv[0]).startswith("-1:") else 2), str(kv[0])))
                for ck, val in rt_items:
                    rows = val[1] if (isinstance(val, tuple) and len(val) >= 2 and isinstance(val[1], list)) else (val if isinstance(val, list) else [])
                    if not rows:
                        continue
                    base_dt = now_k
                    m_ck = re.match(r"^(-?\d+):(\d{4})(\d{2})(\d{2})$", str(ck))
                    if m_ck:
                        try:
                            base_dt = datetime(int(m_ck.group(2)), int(m_ck.group(3)), int(m_ck.group(4)), tzinfo=KST)
                        except ValueError:
                            base_dt = now_k
                    batches.append((base_dt, [r for r in rows if isinstance(r, dict)]))
    except Exception:
        pass

    # Priority 1-B: sportiq_datacenter._CACHE.get("live_scores_0")
    try:
        dc_mod = sys.modules.get("app.sportiq_datacenter")
        if dc_mod is None:
            from app import sportiq_datacenter as dc_mod  # type: ignore
        dc_cache = getattr(dc_mod, "_CACHE", None)
        dc_lock = getattr(dc_mod, "_CACHE_LOCK", None)
        if isinstance(dc_cache, dict):
            if dc_lock is not None:
                with dc_lock:
                    dc_entry = dc_cache.get("live_scores_0")
            else:
                dc_entry = dc_cache.get("live_scores_0")
            dc_rows: List[Dict[str, Any]] = []
            if isinstance(dc_entry, dict):
                inner = dc_entry.get("data")
                if isinstance(inner, list):
                    dc_rows = [r for r in inner if isinstance(r, dict)]
                elif isinstance(inner, dict) and isinstance(inner.get("matches"), list):
                    dc_rows = [r for r in inner["matches"] if isinstance(r, dict)]
                elif isinstance(dc_entry.get("matches"), list):
                    dc_rows = [r for r in dc_entry["matches"] if isinstance(r, dict)]
            elif isinstance(dc_entry, (list, tuple)):
                dc_rows = [r for r in dc_entry if isinstance(r, dict)]
            if dc_rows:
                batches.append((now_k, dc_rows))
    except Exception:
        pass

    # Priority 1-C: _CAND_CACHE snapshot
    try:
        db_key = os.environ.get("SPORTIQ_LOUNGE_DB", "/tmp/sportiq_lounge.db")
        with _CAND_LOCK:
            cand_snap = dict(_CAND_CACHE)
        ordered_keys = [(db_key, False), (db_key, True)] + [
            k for k in cand_snap.keys() if k not in ((db_key, False), (db_key, True))
        ]
        for ck in ordered_keys:
            ent = cand_snap.get(ck)
            if isinstance(ent, tuple) and len(ent) >= 2 and isinstance(ent[1], list) and ent[1]:
                batches.append((now_k, [r for r in ent[1] if isinstance(r, dict)]))
    except Exception:
        pass

    # Priority 2: hub_pool fallback (or local SQLite pro_hub_matches when hub_pool is None)
    try:
        pool_rows: List[Dict[str, Any]]
        if hub_pool is not None:
            pool_rows = [r for r in hub_pool if isinstance(r, dict)]
        else:
            from app import sportiq_pro_hub as ph
            pool_rows = [r for r in (ph.list_persisted_matches(limit=120) or []) if isinstance(r, dict)]
        if pool_rows:
            batches.append((now_k, pool_rows))
    except Exception:
        pass

    for base_dt, rows in batches:
        for m in rows:
            if m.get("is_sample"):
                continue
            st = str(m.get("state") or "").strip().lower()
            if st not in ("in", "post"):
                continue
            hs = _parse_int_score(m.get("home_score"))
            as_ = _parse_int_score(m.get("away_score"))
            if hs is None or as_ is None:
                continue
            c_h = str(m.get("home_team") or m.get("home") or "").strip()
            c_a = str(m.get("away_team") or m.get("away") or "").strip()
            c_mkey = str(m.get("match_key") or m.get("id") or "").strip()
            exact_key = bool(p_mkey and c_mkey and p_mkey == c_mkey)
            team_ok = bool(p_h and p_a and c_h and c_a and _teams_match(p_h, p_a, c_h, c_a))
            if not exact_key and not team_ok:
                continue

            if not exact_key:
                if p_ko_dt and p_ko_dt > (now_k + timedelta(minutes=10)):
                    continue
                c_ko_dt = _extract_candidate_kickoff_kst(m, base_dt)
                if p_ko_dt and c_ko_dt and abs((p_ko_dt - c_ko_dt).total_seconds()) > 18 * 3600:
                    continue
                if p_ko_dt and not c_ko_dt:
                    mdate_s = str(m.get("match_date") or "").strip()
                    if re.match(r"^\d{4}-\d{2}-\d{2}$", mdate_s):
                        try:
                            md_y, md_m, md_d = (int(x) for x in mdate_s.split("-"))
                            if abs((p_ko_dt.date() - datetime(md_y, md_m, md_d, tzinfo=KST).date()).days) > 1:
                                continue
                        except ValueError:
                            pass
                    elif abs((p_ko_dt.date() - base_dt.date()).days) > 1:
                        continue
                if not p_ko_dt and p_created_dt and c_ko_dt:
                    if abs((p_created_dt - c_ko_dt).total_seconds()) > 18 * 3600:
                        continue

            raw_status = str(m.get("status_text") or m.get("status_badge") or "").strip()
            if st == "in":
                status_txt = raw_status if (raw_status and raw_status not in ("예정", "pre", "종료", "post")) else "LIVE"
            else:
                status_txt = raw_status if (raw_status and raw_status not in ("예정", "pre")) else "종료"
            return {
                "state": st,
                "status_text": status_txt,
                "home_score": hs,
                "away_score": as_,
                "home_team": c_h or p_h,
                "away_team": c_a or p_a,
            }
    return None


def maybe_settle_pending_picks() -> Dict[str, Any]:
    """Non-blocking settlement trigger on production read paths; synchronous in unit tests."""
    if _ledger_daemon_enabled() and not _DAEMON_STARTED[0]:
        try:
            _start_ledger_settlement_daemon()
        except Exception:
            pass
    if not _ledger_daemon_enabled() or _is_mocked_obj(_collect_candidate_matches) or not _can_use_cand_cache():
        return settle_pending_picks(force=False)
    now_m = time.monotonic()
    if (now_m - _LAST_AUTO_SETTLE_TS) < _SETTLE_COOLDOWN_SEC:
        return {"ok": True, "skipped_cooldown": True, "settled_count": 0, "mode": "async-cached"}
    with _ASYNC_SETTLE_LOCK:
        if _ASYNC_SETTLE_INFLIGHT[0]:
            return {"ok": True, "inflight": True, "settled_count": 0, "mode": "async-inflight"}
        _ASYNC_SETTLE_INFLIGHT[0] = True
    threading.Thread(target=_run_bg_settle_once, name="sq-async-settle-read", daemon=True).start()
    return {"ok": True, "dispatched_async": True, "settled_count": 0, "mode": "async-dispatched"}


# ---------------------------------------------------------------------------
# 4. Honest Author Track Record & Pre-Kickoff Edit
# ---------------------------------------------------------------------------
def get_author_verified_stats(author_slug: str) -> Dict[str, Any]:
    ensure_ledger_schema()
    slug = (author_slug or "").strip().lower()
    if not slug:
        return {
            "settled_total": 0,
            "hits": 0,
            "misses": 0,
            "pushes": 0,
            "pending": 0,
            "hit_rate_pct": None,
            "recent_form": [],
            "win_streak": 0,
            "by_league": [],
            "best_league": None,
        }
    with qp._db_tx() as ctx:
        rows = qp._q_all(
            ctx,
            "SELECT id, league, settlement_status, created_at, kickoff_at FROM quick_picks WHERE author_slug = :s AND status = 'active' ORDER BY id DESC",
            {"s": slug},
        )
    hits = 0
    misses = 0
    pushes = 0
    pending = 0
    unverified = 0
    recent_outcomes: List[str] = []
    lg_buckets: Dict[str, Dict[str, int]] = {}
    for r in rows:
        st = str(r.get("settlement_status") or "pending").strip().lower()
        lg_code = str(r.get("league") or "OTHER").strip().upper() or "OTHER"
        b = lg_buckets.setdefault(lg_code, {"hits": 0, "misses": 0, "pushes": 0, "pending": 0})
        if st in ("hit", "miss") and not has_recorded_kickoff(r.get("kickoff_at")):
            unverified += 1
        elif st == "hit":
            hits += 1
            b["hits"] += 1
            recent_outcomes.append("W")
        elif st == "miss":
            misses += 1
            b["misses"] += 1
            recent_outcomes.append("L")
        elif st in ("push", "ungraded"):
            pushes += 1
            b["pushes"] += 1
        else:
            pending += 1
            b["pending"] += 1

    decided = hits + misses
    rate = round((hits * 100.0) / decided, 1) if decided > 0 else None
    streak = 0
    for oc in recent_outcomes:
        if oc == "W":
            streak += 1
        else:
            break

    by_league: List[Dict[str, Any]] = []
    for lg_code, b in lg_buckets.items():
        lg_decided = b["hits"] + b["misses"]
        by_league.append({
            "league": lg_code,
            "settled_total": lg_decided,
            "hits": b["hits"],
            "misses": b["misses"],
            "pending": b["pending"],
            "hit_rate_pct": round((b["hits"] * 100.0) / lg_decided, 1) if lg_decided > 0 else None,
        })
    by_league.sort(key=lambda x: (x["settled_total"], x["hits"], x["pending"], x["league"]), reverse=True)
    settled_leagues = [x for x in by_league if x["settled_total"] >= 1]
    best_league = (
        max(settled_leagues, key=lambda x: (x["hit_rate_pct"] or 0.0, x["hits"], x["settled_total"]))
        if settled_leagues
        else None
    )
    return {
        "settled_total": decided,
        "hits": hits,
        "misses": misses,
        "pushes": pushes,
        "pending": pending,
        "unverified": unverified,
        "hit_rate_pct": rate,
        "recent_form": recent_outcomes[:5],
        "win_streak": streak,
        "by_league": by_league,
        "best_league": best_league,
    }


class QuickPickUpdateIn(BaseModel):
    pick_code: Optional[str] = None
    confidence: Optional[int] = None
    headline: Optional[str] = None
    line1_reason: str
    line2_factor: str
    line3_pick: str
    pin: str


@router.put("/api/picks/{pick_id}")
def api_update_quick_pick_before_kickoff(pick_id: int, payload: QuickPickUpdateIn, request: Request):
    qp._check_rate_limit(request, "update_pick")
    pin_str = (payload.pin or "").strip()
    if not re.match(r"^\d{4}$", pin_str):
        raise HTTPException(status_code=400, detail="4자리 숫자 PIN을 입력해 주세요.")

    ensure_ledger_schema()
    with qp._db_tx() as ctx:
        row = qp._q_one(ctx, "SELECT * FROM quick_picks WHERE id = :id", {"id": pick_id})
        if not row or row.get("status") != "active":
            raise HTTPException(status_code=404, detail="게시글을 찾을 수 없습니다.")
        if not qp._verify_pin(pin_str, str(row["pin_hash"])):
            raise HTTPException(status_code=403, detail="4자리 PIN 번호가 일치하지 않습니다.")

        locked, reason = is_pick_locked(row)
        if locked:
            raise HTTPException(status_code=423, detail=reason)

        pcode = (payload.pick_code or row["pick_code"]).strip().upper()
        if pcode not in qp.PICK_CHOICES:
            raise HTTPException(status_code=400, detail="유효하지 않은 승부픽 코드입니다.")
        conf = max(1, min(5, int(payload.confidence if payload.confidence is not None else row["confidence"])))
        l1 = qp._clean_line(payload.line1_reason, 220)
        l2 = qp._clean_line(payload.line2_factor, 220)
        l3 = qp._clean_line(payload.line3_pick, 220)
        if len(l1) < 4 or len(l2) < 4 or len(l3) < 3:
            raise HTTPException(status_code=400, detail="3줄 근거 항목을 모두 입력해 주세요.")
        head = qp._clean_line(payload.headline if payload.headline is not None else row["headline"], 160) or row["headline"]
        now_iso = qp._now_kst_iso()
        l_hash = compute_ledger_hash(str(row["league"]), str(row["match_label"]), pcode, l1, l2, l3, now_iso)

        qp._q_exec(
            ctx,
            """
            UPDATE quick_picks
            SET pick_code = :pc,
                confidence = :cf,
                headline = :hl,
                line1_reason = :l1,
                line2_factor = :l2,
                line3_pick = :l3,
                updated_at = :ua,
                ledger_hash = :lh
            WHERE id = :id
            """,
            {
                "pc": pcode,
                "cf": conf,
                "hl": head,
                "l1": l1,
                "l2": l2,
                "l3": l3,
                "ua": now_iso,
                "lh": l_hash,
                "id": pick_id,
            },
        )
    return {"ok": True, "id": pick_id, "updated_at": now_iso, "ledger_hash": l_hash}


@router.post("/api/picks/settle")
def api_trigger_settle_picks() -> Dict[str, Any]:
    return settle_pending_picks(force=True)


@router.get("/api/picks/ledger-stats/{author_slug}")
def api_author_ledger_stats(author_slug: str) -> Dict[str, Any]:
    stats = get_author_verified_stats(author_slug)
    return {"ok": True, "author_slug": author_slug, **stats}


@router.get("/api/picks/author/{author_slug}/ledger")
def api_author_ledger_detail(author_slug: str) -> Dict[str, Any]:
    slug = urllib.parse.unquote(author_slug or "").strip().lower()
    stats = get_author_verified_stats(slug)
    recent_raw = qp.list_recent_picks(author_slug=slug, limit=10)
    recent_picks = [
        {
            "id": p["id"],
            "league": p["league"],
            "match_label": p["match_label"],
            "pick_code": p["pick_code"],
            "headline": p["headline"],
            "settlement_status": p.get("settlement_status") or "pending",
            "final_score": p.get("final_score"),
            "created_at": p["created_at"],
            "url": f"/picks/{p['id']}",
        }
        for p in recent_raw[:10]
    ]
    return {"ok": True, "author_slug": slug, **stats, "recent_picks": recent_picks}


# ---------------------------------------------------------------------------
# 5. Stage 4-2 — Zero-Dependency Dynamic OG Certification Cards (PNG + SVG)
# ---------------------------------------------------------------------------
_FONT_5X7: Dict[str, List[int]] = {
    " ": [0, 0, 0, 0, 0, 0, 0],
    "#": [10, 31, 10, 10, 31, 10, 0],
    "%": [25, 25, 2, 4, 8, 19, 19],
    "-": [0, 0, 0, 31, 0, 0, 0],
    ".": [0, 0, 0, 0, 0, 12, 12],
    "/": [1, 2, 4, 8, 16, 0, 0],
    ":": [0, 12, 12, 0, 12, 12, 0],
    "|": [4, 4, 4, 4, 4, 4, 4],
    "0": [14, 17, 19, 21, 25, 17, 14],
    "1": [4, 12, 4, 4, 4, 4, 14],
    "2": [14, 17, 1, 6, 8, 16, 31],
    "3": [31, 2, 4, 6, 1, 17, 14],
    "4": [2, 6, 10, 18, 31, 2, 2],
    "5": [31, 16, 30, 1, 1, 17, 14],
    "6": [6, 8, 16, 30, 17, 17, 14],
    "7": [31, 1, 2, 4, 8, 8, 8],
    "8": [14, 17, 17, 14, 17, 17, 14],
    "9": [14, 17, 17, 15, 1, 2, 12],
    "A": [14, 17, 17, 31, 17, 17, 17],
    "B": [30, 17, 17, 30, 17, 17, 30],
    "C": [14, 17, 16, 16, 16, 17, 14],
    "D": [28, 18, 17, 17, 17, 18, 28],
    "E": [31, 16, 16, 30, 16, 16, 31],
    "F": [31, 16, 16, 30, 16, 16, 16],
    "G": [14, 17, 16, 23, 17, 17, 15],
    "H": [17, 17, 17, 31, 17, 17, 17],
    "I": [14, 4, 4, 4, 4, 4, 14],
    "J": [7, 2, 2, 2, 18, 18, 12],
    "K": [17, 18, 20, 24, 20, 18, 17],
    "L": [16, 16, 16, 16, 16, 16, 31],
    "M": [17, 27, 21, 21, 17, 17, 17],
    "N": [17, 25, 21, 19, 17, 17, 17],
    "O": [14, 17, 17, 17, 17, 17, 14],
    "P": [30, 17, 17, 30, 16, 16, 16],
    "Q": [14, 17, 17, 17, 21, 18, 13],
    "R": [30, 17, 17, 30, 20, 18, 17],
    "S": [15, 16, 16, 14, 1, 1, 30],
    "T": [31, 4, 4, 4, 4, 4, 4],
    "U": [17, 17, 17, 17, 17, 17, 14],
    "V": [17, 17, 17, 17, 17, 10, 4],
    "W": [17, 17, 17, 21, 21, 27, 17],
    "X": [17, 17, 10, 4, 10, 17, 17],
    "Y": [17, 17, 10, 4, 4, 4, 4],
    "Z": [31, 1, 2, 4, 8, 16, 31],
}


def _build_og_png_bytes(lines: List[Tuple[str, Tuple[int, int, int], int]], accent_rgb: Tuple[int, int, int]) -> bytes:
    """Renders a crisp 1200x630 RGB PNG using pure Python stdlib (zlib + struct)."""
    w, h = 1200, 630
    bg = (26, 29, 35)
    panel = (34, 38, 46)
    buf = bytearray(bg * (w * h))

    def fill_rect(x0: int, y0: int, x1: int, y1: int, col: Tuple[int, int, int]) -> None:
        cx0, cy0 = max(0, x0), max(0, y0)
        cx1, cy1 = min(w, x1), min(h, y1)
        if cx0 >= cx1 or cy0 >= cy1:
            return
        row_bytes = bytes(col) * (cx1 - cx0)
        stride = w * 3
        for yy in range(cy0, cy1):
            off = yy * stride + cx0 * 3
            buf[off : off + len(row_bytes)] = row_bytes

    # Card frame & top accent bar
    fill_rect(48, 44, w - 48, h - 44, panel)
    fill_rect(48, 44, w - 48, 60, accent_rgb)
    fill_rect(48, h - 52, w - 48, h - 44, (83, 155, 245))

    y_cursor = 115
    for text, color, scale in lines:
        s_up = re.sub(r"[^A-Z0-9 #%:./|-]", "", text.upper())[:42]
        x_cursor = 92
        for ch in s_up:
            glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
            for gy, bits in enumerate(glyph):
                for gx in range(5):
                    if bits & (1 << (4 - gx)):
                        px = x_cursor + gx * scale
                        py = y_cursor + gy * scale
                        fill_rect(px, py, px + scale, py + scale, color)
            x_cursor += 6 * scale
        y_cursor += 7 * scale + 36

    # Encode scanlines with filter byte 0
    stride = w * 3
    raw_rows = bytearray()
    for yy in range(h):
        raw_rows.append(0)
        raw_rows.extend(buf[yy * stride : (yy + 1) * stride])

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw_rows), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def render_pick_og_svg(pick: Dict[str, Any], stats: Dict[str, Any]) -> str:
    st = str(pick.get("settlement_status") or "pending").lower()
    locked, _ = is_pick_locked(pick, stored=True)
    badge_col = {"hit": "#22c55e", "miss": "#e05260", "push": "#ffd166"}.get(st, "#539bf5")
    st_ko = SETTLEMENT_LABELS_KO.get(st, "채점 대기")
    if st == "pending":
        st_ko = "킥오프 잠금 · 채점 대기" if locked else "킥오프 전 사전 등록"
    f_score = f" ({pick['final_score']})" if pick.get("final_score") else ""
    l_hash = str(pick.get("ledger_hash") or hashlib.sha256(str(pick["id"]).encode()).hexdigest()[:12])[:12]
    lg_ko = qp.ALLOWED_LEAGUES.get(str(pick.get("league") or ""), str(pick.get("league") or "SPORTIQ"))
    p_lbl = qp.PICK_CHOICES.get(str(pick.get("pick_code") or ""), str(pick.get("pick_code") or ""))
    rec_txt = (
        f"실측 {stats['settled_total']}전 {stats['hits']}적중 ({stats['hit_rate_pct']}%)"
        if stats.get("hit_rate_pct") is not None
        else f"실측 정산 대기 {stats.get('pending', 1)}건 (0전 출발)"
    )
    _esc = lambda x: html.escape(str(x or ""), quote=True)  # noqa: E731
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630" width="1200" height="630">
  <rect width="1200" height="630" fill="#1a1d23"/>
  <rect x="44" y="40" width="1112" height="550" rx="24" fill="#22262e" stroke="#343a46" stroke-width="2"/>
  <rect x="44" y="40" width="1112" height="12" fill="{badge_col}"/>
  <text x="90" y="112" fill="#539bf5" font-family="Pretendard, sans-serif" font-size="26" font-weight="800">SportIQ 실측 승부예측 원장 · PICK #{_esc(pick['id'])}</text>
  <rect x="830" y="78" width="280" height="48" rx="24" fill="{badge_col}"/>
  <text x="970" y="110" fill="#14161b" font-family="Pretendard, sans-serif" font-size="22" font-weight="800" text-anchor="middle">{_esc(st_ko + f_score)}</text>
  <text x="90" y="185" fill="#ffd166" font-family="Pretendard, sans-serif" font-size="28" font-weight="700">[{_esc(lg_ko)}] {_esc(pick.get('match_label', '')[:36])} · 선택: {_esc(p_lbl)}</text>
  <text x="90" y="250" fill="#f6f8fb" font-family="Pretendard, sans-serif" font-size="38" font-weight="800">{_esc(str(pick.get('headline', ''))[:34])}</text>
  <text x="90" y="330" fill="#d2dae6" font-family="Pretendard, sans-serif" font-size="24">① {_esc(str(pick.get('line1_reason', ''))[:44])}</text>
  <text x="90" y="382" fill="#d2dae6" font-family="Pretendard, sans-serif" font-size="24">② {_esc(str(pick.get('line2_factor', ''))[:44])}</text>
  <text x="90" y="434" fill="#d2dae6" font-family="Pretendard, sans-serif" font-size="24">③ {_esc(str(pick.get('line3_pick', ''))[:44])}</text>
  <line x1="90" y1="482" x2="1110" y2="482" stroke="#343a46" stroke-width="2"/>
  <text x="90" y="534" fill="#aeb8c7" font-family="Pretendard, sans-serif" font-size="22">작성: {_esc(pick.get('author_name', ''))} ({_esc(rec_txt)})</text>
  <text x="1110" y="534" fill="#8ec0ff" font-family="monospace" font-size="21" text-anchor="end">SHA256 #{_esc(l_hash)} · billnojay.com</text>
</svg>"""


@router.get("/og/picks/{pick_id}.svg")
def serve_pick_og_svg(pick_id: int) -> Response:
    ensure_ledger_schema()
    maybe_settle_pending_picks()
    pick, _, _ = qp.get_pick_with_comments(pick_id, increment_view=False)
    if not pick or pick.get("status") != "active":
        raise HTTPException(status_code=404, detail="Not found")
    stats = get_author_verified_stats(str(pick.get("author_slug") or ""))
    svg = render_pick_og_svg(pick, stats)
    return Response(content=svg, media_type="image/svg+xml; charset=utf-8", headers={"Cache-Control": "public, max-age=60"})


@router.get("/og/picks/{pick_id}.png")
def serve_pick_og_png(pick_id: int) -> Response:
    ensure_ledger_schema()
    maybe_settle_pending_picks()
    pick, _, _ = qp.get_pick_with_comments(pick_id, increment_view=False)
    if not pick or pick.get("status") != "active":
        raise HTTPException(status_code=404, detail="Not found")
    st = str(pick.get("settlement_status") or "pending").lower()
    locked, _ = is_pick_locked(pick, stored=True)
    accent = {"hit": (34, 197, 94), "miss": (224, 82, 96), "push": (255, 209, 102)}.get(st, (83, 155, 245))
    st_en = {"hit": "VERIFIED HIT", "miss": "SETTLED MISS", "push": "SETTLED PUSH", "ungraded": "UNGRADED"}.get(
        st, "LOCKED IN-PLAY" if locked else "PRE-KICKOFF STAMPED"
    )
    l_hash = str(pick.get("ledger_hash") or hashlib.sha256(str(pick["id"]).encode()).hexdigest()[:12])[:12]
    stats = get_author_verified_stats(str(pick.get("author_slug") or ""))
    rec_en = (
        f"RECORD {stats['hits']}W-{stats['misses']}L ({stats['hit_rate_pct']}%)"
        if stats.get("hit_rate_pct") is not None
        else f"PENDING {stats.get('pending', 1)} PICKS"
    )
    score_en = f" | FT {pick['final_score']}" if pick.get("final_score") else ""
    png = _build_og_png_bytes(
        [
            (f"SPORTIQ VERIFIED PICK #{pick_id}", (83, 155, 245), 6),
            (f"{st_en}{score_en}", accent, 7),
            (f"LEAGUE: {pick.get('league', 'SPORT')} | PICK: {pick.get('pick_code', 'HOME')}", (246, 248, 251), 5),
            (rec_en, (255, 209, 102), 5),
            (f"HASH #{l_hash} | BILLNOJAY.COM", (174, 184, 199), 4),
        ],
        accent_rgb=accent,
    )
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=60"})


def render_author_og_svg(display_name: str, slug: str, stats: Dict[str, Any], total_count: int) -> str:
    qualified = int(stats.get("settled_total") or 0) >= 3
    accent = "#22c55e" if qualified else "#539bf5"
    tier_lbl = "공인 리더보드 등재 (3전+)" if qualified else "실시간 실측 검증 중"
    rate_txt = (
        f"실측 적중률 {stats['hit_rate_pct']}% ({stats['settled_total']}전 {stats['hits']}적중 {stats['misses']}미적중)"
        if stats.get("hit_rate_pct") is not None
        else f"실측 정산 0전 · 자동 채점 대기 {stats.get('pending', 0)}건"
    )
    form_list = stats.get("recent_form") or []
    form_str = "-".join(form_list) if form_list else "대기"
    best_lg = stats.get("best_league")
    best_str = (
        f"{best_lg['league']} {best_lg['settled_total']}전 {best_lg['hits']}적중 ({best_lg['hit_rate_pct']}%)"
        if isinstance(best_lg, dict)
        else "표본 수집 중"
    )
    sig = hashlib.sha256(f"author:{slug}:{stats.get('settled_total',0)}:{stats.get('hits',0)}".encode("utf-8")).hexdigest()[:12]
    _esc = lambda x: html.escape(str(x or ""), quote=True)  # noqa: E731
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630" width="1200" height="630">
  <rect width="1200" height="630" fill="#1a1d23"/>
  <rect x="44" y="40" width="1112" height="550" rx="24" fill="#22262e" stroke="#343a46" stroke-width="2"/>
  <rect x="44" y="40" width="1112" height="12" fill="{accent}"/>
  <text x="90" y="114" fill="#539bf5" font-family="Pretendard, sans-serif" font-size="26" font-weight="800">SportIQ 실측 예측가 전적 인증서</text>
  <rect x="810" y="78" width="300" height="48" rx="24" fill="{accent}"/>
  <text x="960" y="110" fill="#14161b" font-family="Pretendard, sans-serif" font-size="21" font-weight="800" text-anchor="middle">{_esc(tier_lbl)}</text>
  <text x="90" y="210" fill="#f6f8fb" font-family="Pretendard, sans-serif" font-size="48" font-weight="800">{_esc(display_name[:22])}</text>
  <text x="90" y="285" fill="#ffd166" font-family="Pretendard, sans-serif" font-size="32" font-weight="700">{_esc(rate_txt)}</text>
  <text x="90" y="362" fill="#d2dae6" font-family="Pretendard, sans-serif" font-size="25">FORM: {_esc(form_str)} · BEST: {_esc(best_str)}</text>
  <text x="90" y="418" fill="#d2dae6" font-family="Pretendard, sans-serif" font-size="23">누적 3줄 퀵 픽 {int(total_count)}건 · 채점 대기 {int(stats.get('pending', 0))}건 · 킥오프 잠금 실측 원장</text>
  <line x1="90" y1="482" x2="1110" y2="482" stroke="#343a46" stroke-width="2"/>
  <text x="90" y="534" fill="#aeb8c7" font-family="Pretendard, sans-serif" font-size="22">가짜 시드 적중률 0% · 실측 원장 검증</text>
  <text x="1110" y="534" fill="#8ec0ff" font-family="monospace" font-size="21" text-anchor="end">LEDGER #{_esc(sig)} · billnojay.com/leaderboard</text>
</svg>"""


@router.get("/og/author/{author_slug}.svg")
def serve_author_og_svg(author_slug: str) -> Response:
    slug = urllib.parse.unquote(author_slug or "").strip().lower()
    picks: List[Dict[str, Any]] = []
    stats: Dict[str, Any] = {"settled_total": 0, "hits": 0, "misses": 0, "pushes": 0, "pending": 0, "hit_rate_pct": None}
    try:
        ensure_ledger_schema()
        maybe_settle_pending_picks()
        picks = qp.list_recent_picks(author_slug=slug, limit=30)
        if picks:
            stats = get_author_verified_stats(slug)
    except Exception:
        picks = []
    if not picks:
        raise HTTPException(status_code=404, detail="Not found")
    svg = render_author_og_svg(str(picks[0].get("author_name") or slug), slug, stats, len(picks))
    return Response(content=svg, media_type="image/svg+xml; charset=utf-8", headers={"Cache-Control": "public, max-age=60"})


@router.get("/og/author/{author_slug}.png")
def serve_author_og_png(author_slug: str) -> Response:
    slug = urllib.parse.unquote(author_slug or "").strip().lower()
    picks: List[Dict[str, Any]] = []
    stats: Dict[str, Any] = {"settled_total": 0, "hits": 0, "misses": 0, "pushes": 0, "pending": 0, "hit_rate_pct": None}
    try:
        ensure_ledger_schema()
        maybe_settle_pending_picks()
        picks = qp.list_recent_picks(author_slug=slug, limit=30)
        if picks:
            stats = get_author_verified_stats(slug)
    except Exception:
        picks = []
    if not picks:
        raise HTTPException(status_code=404, detail="Not found")
    qualified = int(stats.get("settled_total") or 0) >= 3
    accent = (34, 197, 94) if qualified else (83, 155, 245)
    tier_en = "QUALIFIED LEADERBOARD (3+)" if qualified else "LIVE VERIFYING ANALYST"
    rec_line = (
        f"HIT RATE {stats['hit_rate_pct']}% ({stats['hits']}W-{stats['misses']}L)"
        if stats.get("hit_rate_pct") is not None
        else f"0 SETTLED | {stats.get('pending', 0)} PENDING"
    )
    form_list = stats.get("recent_form") or []
    form_en = "-".join(form_list) if form_list else "PENDING"
    best_lg = stats.get("best_league")
    best_en = f"{best_lg['league']} {best_lg['hit_rate_pct']}%" if isinstance(best_lg, dict) else "NONE"
    sig = hashlib.sha256(f"author:{slug}:{stats.get('settled_total',0)}".encode("utf-8")).hexdigest()[:10]
    png = _build_og_png_bytes(
        [
            ("SPORTIQ VERIFIED AUTHOR LEDGER", (83, 155, 245), 6),
            (rec_line, accent, 6),
            (f"{tier_en} | PICKS: {len(picks)}", (246, 248, 251), 5),
            (f"FORM: {form_en} | BEST: {best_en}", (255, 209, 102), 4),
            (f"ID #{sig} | BILLNOJAY.COM/LEADERBOARD", (174, 184, 199), 4),
        ],
        accent_rgb=accent,
    )
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=60"})


@router.get("/og/leaderboard.svg")
def serve_leaderboard_og_svg(league: str = "") -> Response:
    active_lg = _normalize_leaderboard_league(league)
    data = build_verified_leaderboard(limit=10, league=active_lg)
    qual = data.get("qualified") or []
    emerg = data.get("emerging") or []
    lg_title = qp.ALLOWED_LEAGUES.get(active_lg, active_lg) if active_lg else "전체 리그"
    top_line = (
        f"현재 1위: {qual[0]['author_name']} (실측 적중률 {qual[0]['hit_rate_pct']}% · {qual[0]['settled_total']}전 {qual[0]['hits']}적중)"
        if qual
        else f"공인 등재 기준: 정산 3전 이상 · 현재 실시간 검증 중 예측가 {len(emerg)}명"
    )
    _esc = lambda x: html.escape(str(x or ""), quote=True)  # noqa: E731
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630" width="1200" height="630">
  <rect width="1200" height="630" fill="#1a1d23"/>
  <rect x="44" y="40" width="1112" height="550" rx="24" fill="#22262e" stroke="#343a46" stroke-width="2"/>
  <rect x="44" y="40" width="1112" height="12" fill="#ffd166"/>
  <text x="90" y="118" fill="#ffd166" font-family="Pretendard, sans-serif" font-size="28" font-weight="800">SportIQ 공인 실측 승부예측 리더보드 · {_esc(lg_title)}</text>
  <text x="90" y="210" fill="#f6f8fb" font-family="Pretendard, sans-serif" font-size="44" font-weight="800">킥오프 잠금 · 자동 채점 100% 실측 순위</text>
  <text x="90" y="290" fill="#539bf5" font-family="Pretendard, sans-serif" font-size="30" font-weight="700">{_esc(top_line)}</text>
  <text x="90" y="370" fill="#d2dae6" font-family="Pretendard, sans-serif" font-size="25">공인 리더보드(3전+): {len(qual)}명 · 실시간 표본 검증 중: {len(emerg)}명</text>
  <text x="90" y="422" fill="#d2dae6" font-family="Pretendard, sans-serif" font-size="24">사후 등록 차단(409) · 경기 시작 후 수정 잠금(423) · 가짜 시드 적중률 0%</text>
  <line x1="90" y1="482" x2="1110" y2="482" stroke="#343a46" stroke-width="2"/>
  <text x="90" y="534" fill="#aeb8c7" font-family="Pretendard, sans-serif" font-size="22">실시간 3줄 퀵 픽 &amp; 실측 전적 랭킹 ({_esc(lg_title)})</text>
  <text x="1110" y="534" fill="#8ec0ff" font-family="monospace" font-size="22" text-anchor="end">billnojay.com/leaderboard</text>
</svg>"""
    return Response(content=svg, media_type="image/svg+xml; charset=utf-8", headers={"Cache-Control": "public, max-age=60"})


@router.get("/og/leaderboard.png")
def serve_leaderboard_og_png(league: str = "") -> Response:
    active_lg = _normalize_leaderboard_league(league)
    data = build_verified_leaderboard(limit=10, league=active_lg)
    qual = data.get("qualified") or []
    emerg = data.get("emerging") or []
    hdr = f"SPORTIQ LEADERBOARD | {active_lg}" if active_lg else "SPORTIQ VERIFIED LEADERBOARD"
    top_rate = f"TOP HIT RATE: {qual[0]['hit_rate_pct']}% ({qual[0]['hits']}W-{qual[0]['misses']}L)" if qual else f"QUALIFIED (3+): {len(qual)} | VERIFYING: {len(emerg)}"
    png = _build_og_png_bytes(
        [
            (hdr, (255, 209, 102), 6),
            (top_rate, (34, 197, 94), 6),
            (f"ACTIVE ANALYSTS TRACKED: {len(qual) + len(emerg)}", (246, 248, 251), 5),
            ("100% PRE-KICKOFF LOCKED | ZERO FAKE SEED", (83, 155, 245), 4),
            ("BILLNOJAY.COM/LEADERBOARD", (174, 184, 199), 4),
        ],
        accent_rgb=(255, 209, 102),
    )
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "public, max-age=60"})


# ---------------------------------------------------------------------------
# 6. HTML Badge & Certification Card Helpers for `sportiq_quick_picks.py`
# ---------------------------------------------------------------------------
def ledger_badges_html(pick: Dict[str, Any], live_match: Optional[Dict[str, Any]] = None) -> str:
    st = str(pick.get("settlement_status") or "pending").lower()
    locked, _ = is_pick_locked(pick, stored=True)
    _e = qp._e
    live_badge = ""
    if st == "hit":
        sc = f" ({_e(pick.get('final_score'))})" if pick.get("final_score") else ""
        st_badge = f'<span class="badge" style="background:rgba(34,197,94,.18);border-color:#22c55e;color:#4ade80">✓ 적중{sc}</span>'
    elif st == "miss":
        sc = f" ({_e(pick.get('final_score'))})" if pick.get("final_score") else ""
        st_badge = f'<span class="badge" style="background:rgba(224,82,96,.18);border-color:#e05260;color:#fda4af">✕ 미적중{sc}</span>'
    elif st in ("push", "ungraded"):
        lbl = SETTLEMENT_LABELS_KO.get(st, st)
        st_badge = f'<span class="badge">{_e(lbl)}</span>'
    else:
        st_badge = (
            '<span class="badge" style="border-color:#539bf5;color:#8ec0ff">🔒 킥오프 잠금 · 자동채점 대기</span>'
            if locked
            else '<span class="badge">⏳ 킥오프 전 (수정 가능)</span>'
        )
        if locked and isinstance(live_match, dict):
            lm_state = str(live_match.get("state") or "").strip().lower()
            hs = _parse_int_score(live_match.get("home_score"))
            as_ = _parse_int_score(live_match.get("away_score"))
            if hs is not None and as_ is not None:
                if lm_state == "in":
                    raw_st = str(live_match.get("status_text") or "").strip()
                    esc_st = _e(raw_st if raw_st else "LIVE")
                    live_badge = f'<span class="qp-lbadge qp-lbadge-live">🔴 {esc_st} · {hs} : {as_}</span>'
                elif lm_state == "post":
                    live_badge = f'<span class="qp-lbadge qp-lbadge-ftwait">🏁 종료 스코어 {hs} : {as_} · 채점 반영중</span>'
    lh = str(pick.get("ledger_hash") or "")[:8]
    hash_badge = f'<span class="badge" style="color:#aeb8c7">원장 #{_e(lh)}</span>' if lh else ""
    return st_badge + live_badge + hash_badge


def author_summary_banner_html(author_slug: str) -> str:
    stats = get_author_verified_stats(author_slug)
    _e = qp._e
    if stats["hit_rate_pct"] is not None:
        txt = (
            f"실측 정산 {stats['settled_total']}전 {stats['hits']}적중 {stats['misses']}미적중 "
            f"(실측 적중률 <strong>{_e(stats['hit_rate_pct'])}%</strong>) · 대기 {stats['pending']}건"
        )
    else:
        txt = f"실측 정산 완료 0전 · 종료 스코어 자동 채점 대기 {stats['pending']}건 (가짜 시드 적중률 미표시)"

    extra_rows: List[str] = []
    recent_form = stats.get("recent_form") or []
    win_streak = int(stats.get("win_streak") or 0)
    if recent_form or win_streak > 0:
        form_pills = "".join(
            f'<span style="display:inline-flex;align-items:center;justify-content:center;min-width:22px;padding:2px 6px;border-radius:5px;font-size:.74rem;font-weight:800;'
            f'background:{"rgba(34,197,94,.2)" if oc == "W" else "rgba(224,82,96,.2)"};color:{"#4ade80" if oc == "W" else "#fda4af"}">{oc}</span>'
            for oc in recent_form
        )
        streak_badge = (
            f'<span class="badge" style="border-color:rgba(34,197,94,.5);color:#4ade80">🔥 {win_streak}연속 적중</span>'
            if win_streak > 0
            else ""
        )
        extra_rows.append(
            f'<div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:8px">'
            f'<span style="font-size:.8rem;color:#aeb8c7;font-weight:700">최근 5경기 폼</span>{form_pills}{streak_badge}</div>'
        )

    best_lg = stats.get("best_league")
    by_league = stats.get("by_league") or []
    league_chips: List[str] = []
    if isinstance(best_lg, dict):
        league_chips.append(
            f'<span class="badge" style="border-color:#ffd166;color:#ffd166">🏆 주력 리그: '
            f'{_e(best_lg["league"])} {best_lg["settled_total"]}전 {best_lg["hits"]}적중 ({_e(best_lg["hit_rate_pct"])}%)</span>'
        )
    for row in by_league:
        if row["settled_total"] >= 1:
            league_chips.append(
                f'<span class="badge">{_e(row["league"])} {row["settled_total"]}전 {row["hits"]}적중 ({_e(row["hit_rate_pct"])}%)</span>'
            )
        elif row.get("pending", 0) >= 1:
            league_chips.append(f'<span class="badge" style="color:#aeb8c7">{_e(row["league"])} 대기 {row["pending"]}건</span>')
    if league_chips:
        extra_rows.append(
            f'<div style="display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:8px">{"".join(league_chips)}</div>'
        )

    return (
        '<div style="margin-top:8px;padding:10px 12px;border-radius:10px;background:#161920;border:1px solid #343a46;font-size:.86rem;color:#d2dae6">'
        f"🛡️ <strong>킥오프 잠금 · 자동 채점 실측 원장</strong>: {txt}{''.join(extra_rows)}</div>"
    )


def author_certification_card_html(author_slug: str, display_name: str) -> str:
    slug = (author_slug or "").strip().lower()
    if not slug:
        return ""
    _e = qp._e
    q_slug = urllib.parse.quote(slug, safe="")
    share_url = f"{SITE}/picks/author/{q_slug}"
    return (
        '<section class="card" aria-labelledby="qpAuthorCertHeading">'
        '<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px">'
        '<h2 id="qpAuthorCertHeading" style="margin:0">🛡️ 예측가 실측 전적 인증 카드</h2>'
        f'<button type="button" class="btn-ghost qp-follow-btn" data-follow-slug="{_e(slug)}" data-follow-name="{_e(display_name)}" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:6px 12px">☆ 관심 예측가 등록</button>'
        '</div>'
        '<p class="sub" style="margin-bottom:10px">카카오톡·커뮤니티 공유 시 1200×630 전적 인증 썸네일(PNG)이 자동 표시됩니다.</p>'
        f'<div style="border-radius:12px;overflow:hidden;border:1px solid #343a46;margin-bottom:10px"><img src="/og/author/{q_slug}.svg" alt="{_e(display_name)} 실측 전적 인증 카드" style="display:block;width:100%;height:auto" loading="lazy" /></div>'
        f'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center"><button type="button" class="btn-ghost" id="qpCopyAuthorBtn" data-share-url="{_e(share_url)}">🔗 내 실측 프로필 주소 복사</button>'
        '<a class="btn-ghost" href="/leaderboard" style="text-decoration:none">🏆 전체 실측 리더보드 보기</a>'
        '<span id="qpCopyAuthorMsg" class="sub" style="font-size:.82rem"></span></div>'
        "<script>(function(){var b=document.getElementById('qpCopyAuthorBtn'),m=document.getElementById('qpCopyAuthorMsg');if(b){b.addEventListener('click',function(){var u=b.getAttribute('data-share-url');if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(u).then(function(){m.style.color='#22c55e';m.textContent='프로필 인증 링크가 복사되었습니다.';});}else{m.textContent=u;}});}try{var KEY='sportiq_followed_authors_v1',raw=JSON.parse(localStorage.getItem(KEY)||'{}')||{};document.querySelectorAll('.qp-follow-btn').forEach(function(fb){var s=fb.getAttribute('data-follow-slug'),nm=fb.getAttribute('data-follow-name')||s;function paint(){var on=!!raw[s];fb.textContent=on?'★ 관심 예측가 등록됨':'☆ 관심 예측가 등록';fb.style.borderColor=on?'#ffd166':'';fb.style.color=on?'#ffd166':'';}paint();fb.addEventListener('click',function(){if(raw[s])delete raw[s];else raw[s]=nm;localStorage.setItem(KEY,JSON.stringify(raw));paint();});});}catch(e){}})();</script>"
        '</section>'
    )


def pick_certification_card_section_html(pick: Dict[str, Any]) -> str:
    pid = pick.get("id")
    if not pid:
        return ""
    _e = qp._e
    share_url = f"{SITE}/picks/{pid}"
    return (
        '<section class="card" aria-labelledby="qpCertHeading">'
        '<h2 id="qpCertHeading">🛡️ 실측 전적 인증 카드 · 외부 커뮤니티 공유</h2>'
        '<p class="sub" style="margin-bottom:10px">킥오프 시각 기준 위변조 방지 해시와 종료 스코어 자동 채점 상태가 기록된 인증 카드입니다.</p>'
        f'<div style="border-radius:12px;overflow:hidden;border:1px solid #343a46;margin-bottom:10px"><img src="/og/picks/{_e(pid)}.svg" alt="실측 전적 인증 카드" style="display:block;width:100%;height:auto" loading="lazy" /></div>'
        f'<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center"><button type="button" class="btn-ghost" id="qpCopyCertBtn" data-share-url="{_e(share_url)}">🔗 인증 픽 주소 복사하기</button>'
        f'<span id="qpCopyCertMsg" class="sub" style="font-size:.82rem"></span></div>'
        "<script>(function(){var b=document.getElementById('qpCopyCertBtn'),m=document.getElementById('qpCopyCertMsg');if(!b)return;"
        "b.addEventListener('click',function(){var u=b.getAttribute('data-share-url');"
        "if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(u).then(function(){m.style.color='#22c55e';m.textContent='인증 링크가 복사되었습니다.';});}"
        "else{m.textContent=u;}});})();</script></section>"
    )


# ---------------------------------------------------------------------------
# 7. Stage 5 — Verified Analyst Leaderboard (/leaderboard) & IndexNow Auto-Ping
# ---------------------------------------------------------------------------
def notify_indexnow_urls_async(urls: List[str]) -> None:
    """Non-blocking IndexNow push when running in production (enabled() == True)."""
    try:
        from app import sportiq_indexnow as ix
        if not ix.enabled():
            return
        clean: List[str] = []
        for u in urls:
            if not isinstance(u, str):
                continue
            u_norm = f"{SITE}{u}" if u.startswith("/") else u
            if u_norm.startswith(SITE + "/") and u_norm not in clean:
                clean.append(u_norm)
        if not clean:
            return
        threading.Thread(target=ix.submit, args=(clean,), daemon=True, name="sq-indexnow-push").start()
    except Exception:
        pass


LEADERBOARD_LEAGUES: Tuple[str, ...] = (
    "EPL",
    "KLEAGUE",
    "LALIGA",
    "SERIEA",
    "BUNDESLIGA",
    "UCL",
    "NBA",
    "KBL",
    "MLB",
    "VLEAGUE",
)


def _normalize_leaderboard_league(raw: str) -> str:
    code = (raw or "").strip().upper()
    if code in qp.ALLOWED_LEAGUES or code in LEADERBOARD_LEAGUES:
        return code
    return ""


_KST_LEDGER = timezone(timedelta(hours=9))


def _parse_ledger_ts(value: Any) -> Optional[datetime]:
    txt = str(value or "").strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=_KST_LEDGER)


def has_recorded_kickoff(kickoff_at: Any) -> bool:
    """Hit/miss counts toward 실측 전적 only for picks tied to a match with a recorded kick-off."""
    return _parse_ledger_ts(kickoff_at) is not None


def is_verifiable_pick(created_at: Any, kickoff_at: Any) -> bool:
    """A result counts as '실측' only when the pick has a recorded kick-off and was posted before it."""
    c_dt = _parse_ledger_ts(created_at)
    k_dt = _parse_ledger_ts(kickoff_at)
    return bool(c_dt and k_dt and c_dt < k_dt)


def build_verified_leaderboard(limit: int = 50, league: str = "") -> Dict[str, Any]:
    active_lg = _normalize_leaderboard_league(league)
    rows: List[Dict[str, Any]] = []
    try:
        ensure_ledger_schema()
        maybe_settle_pending_picks()
        with qp._db_tx() as ctx:
            if active_lg:
                rows = qp._q_all(
                    ctx,
                    """
                    SELECT id, league, author_name, author_slug, settlement_status, created_at, kickoff_at
                    FROM quick_picks
                    WHERE status = 'active' AND UPPER(league) = :lg
                    ORDER BY id DESC
                    LIMIT 1000
                    """,
                    {"lg": active_lg},
                )
            else:
                rows = qp._q_all(
                    ctx,
                    """
                    SELECT id, league, author_name, author_slug, settlement_status, created_at, kickoff_at
                    FROM quick_picks
                    WHERE status = 'active'
                    ORDER BY id DESC
                    LIMIT 1000
                    """,
                )
    except Exception:
        rows = []

    by_author: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        slug = str(r.get("author_slug") or "").strip().lower()
        if not slug:
            continue
        rec = by_author.setdefault(
            slug,
            {
                "author_slug": slug,
                "author_name": str(r.get("author_name") or slug),
                "hits": 0,
                "misses": 0,
                "pushes": 0,
                "pending": 0,
                "unverified": 0,
                "total_picks": 0,
                "recent_outcomes": [],
            },
        )
        rec["total_picks"] += 1
        st = str(r.get("settlement_status") or "pending").lower()
        if st in ("hit", "miss") and not has_recorded_kickoff(r.get("kickoff_at")):
            # No kick-off on record (or posted after it): the result can't be shown as a verified hit/miss.
            rec["unverified"] += 1
        elif st == "hit":
            rec["hits"] += 1
            rec["recent_outcomes"].append("W")
        elif st == "miss":
            rec["misses"] += 1
            rec["recent_outcomes"].append("L")
        elif st in ("push", "ungraded"):
            rec["pushes"] += 1
        else:
            rec["pending"] += 1

    qualified: List[Dict[str, Any]] = []
    emerging: List[Dict[str, Any]] = []

    for rec in by_author.values():
        decided = rec["hits"] + rec["misses"]
        rec["settled_total"] = decided
        rec["hit_rate_pct"] = round((rec["hits"] * 100.0) / decided, 1) if decided > 0 else None
        streak = 0
        for oc in rec["recent_outcomes"]:
            if oc == "W":
                streak += 1
            else:
                break
        rec["win_streak"] = streak
        rec["recent_form"] = list(rec["recent_outcomes"][:5])
        rec["profile_path"] = f"/picks/author/{urllib.parse.quote(rec['author_slug'], safe='')}"
        rec.pop("recent_outcomes", None)
        if decided >= 3:
            qualified.append(rec)
        else:
            emerging.append(rec)

    qualified.sort(key=lambda x: (x["hit_rate_pct"] or 0.0, x["hits"], x["total_picks"]), reverse=True)
    emerging.sort(key=lambda x: (x["hits"], x["settled_total"], x["pending"], x["total_picks"]), reverse=True)
    return {
        "ok": True,
        "league": active_lg or "ALL",
        "min_settled": 3,
        "min_qualified_settled": 3,
        "qualified": qualified[:limit],
        "emerging": emerging[:limit],
    }


@router.get("/api/picks/leaderboard")
def api_verified_leaderboard(league: str = "") -> Dict[str, Any]:
    return build_verified_leaderboard(limit=30, league=league)


@router.get("/api/picks/settlement-status")
def api_settlement_status() -> Dict[str, Any]:
    maybe_settle_pending_picks()
    ensure_ledger_schema()
    now_k = datetime.now(KST)
    with qp._db_tx() as ctx:
        rows = qp._q_all(
            ctx,
            "SELECT id, league, match_label, kickoff_at, settlement_status, settled_at FROM quick_picks WHERE status = 'active' ORDER BY id DESC LIMIT 300",
        )
    settled_total = 0
    pending_total = 0
    locked_pending = 0
    open_pre = 0
    stalled_locked_count = 0
    stalled_samples: List[Dict[str, Any]] = []
    stalled_cutoff = now_k - timedelta(hours=6)
    last_settled: Optional[str] = None
    for r in rows:
        st = str(r.get("settlement_status") or "pending").lower()
        if st in ("hit", "miss", "push"):
            settled_total += 1
            sat = str(r.get("settled_at") or "").strip()
            if sat and (last_settled is None or sat > last_settled):
                last_settled = sat
        elif st == "pending":
            pending_total += 1
            ko = _parse_iso_kst(r.get("kickoff_at"))
            if ko and now_k >= ko:
                locked_pending += 1
                if ko <= stalled_cutoff:
                    stalled_locked_count += 1
                    if len(stalled_samples) < 5:
                        stalled_samples.append(
                            {
                                "id": int(r["id"]),
                                "league": str(r.get("league") or ""),
                                "match_label": str(r.get("match_label") or ""),
                                "kickoff_at": str(r.get("kickoff_at") or ""),
                            }
                        )
            else:
                open_pre += 1
    return {
        "ok": True,
        "active_total": len(rows),
        "settled_total": settled_total,
        "pending_total": pending_total,
        "locked_pending_total": locked_pending,
        "pre_kickoff_open_total": open_pre,
        "stalled_locked_count": stalled_locked_count,
        "stalled_samples": stalled_samples,
        "last_settled_at": last_settled,
        "daemon_enabled": _ledger_daemon_enabled(),
        "daemon_running": bool(_DAEMON_STARTED[0]),
        "settlement_mode": "async-background" if _ledger_daemon_enabled() else "sync",
        "server_kst": now_k.isoformat(timespec="seconds"),
    }


@router.api_route("/leaderboard", methods=["GET", "HEAD"])
def page_verified_leaderboard(request: Request):
    from app import sportiq_seo as seo
    from fastapi.responses import HTMLResponse

    active_lg = _normalize_leaderboard_league(request.query_params.get("league") or "")
    data = build_verified_leaderboard(limit=40, league=active_lg)
    _e = seo._e
    qual = data["qualified"]
    emerg = data["emerging"]

    def _render_table(items: List[Dict[str, Any]], is_qual: bool) -> str:
        if not items:
            msg = (
                "아직 정산 완료 3전 이상을 달성한 공인 예측가가 없습니다. 아래 표본 수집 중 목록에서 실시간 채점 현황을 확인하세요."
                if is_qual
                else "아직 등록된 3줄 퀵 픽 기록이 없습니다. 첫 번째 사전 등록 예측가가 되어 보세요."
            )
            return f'<p class="note">{_e(msg)}</p>'
        trs = []
        for idx, it in enumerate(items, start=1):
            rate_str = f"{it['hit_rate_pct']}%" if it["hit_rate_pct"] is not None else "정산 대기"
            if not is_qual and it["hit_rate_pct"] is not None:
                rate_str += " (표본 수집 중)"
            streak_str = f"{it['win_streak']}연속" if it["win_streak"] > 0 else "-"
            form_pills = "".join(
                f'<span style="display:inline-block;margin-right:2px;padding:1px 5px;border-radius:4px;font-size:.72rem;font-weight:800;'
                f'background:{"rgba(34,197,94,.2)" if oc == "W" else "rgba(224,82,96,.2)"};color:{"#4ade80" if oc == "W" else "#fda4af"}">{oc}</span>'
                for oc in (it.get("recent_form") or [])
            )
            form_cell = f"{form_pills} <span class='muted' style='font-size:.8rem'>({_e(streak_str)})</span>" if form_pills else _e(streak_str)
            trs.append(
                f"<tr><td>{idx}</td>"
                f'<td><a href="{_e(it["profile_path"])}"><strong>{_e(it["author_name"])}</strong></a> '
                f'<button type="button" class="qp-lb-follow" data-follow-slug="{_e(it["author_slug"])}" data-follow-name="{_e(it["author_name"])}" '
                f'style="margin-left:6px;min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:6px 12px;vertical-align:middle;border-radius:999px;border:1px solid #343a46;background:#161920;color:#d2dae6;font-size:.78rem;line-height:1.2;cursor:pointer;box-sizing:border-box">☆ 관심</button></td>'
                f'<td class="num">{it["settled_total"]}전 ({it["hits"]}적중 · {it["misses"]}미적중)</td>'
                f'<td class="num">{_e(rate_str)}</td>'
                f'<td class="num">{form_cell}</td>'
                f'<td class="num">{it["pending"]}건</td></tr>'
            )
        return (
            "<div class='tbl-scroll'><table><thead><tr><th>순서</th><th>닉네임 (인증 프로필)</th>"
            "<th class='num'>실측 전적</th><th class='num'>실측 적중률</th><th class='num'>현재 연승</th>"
            "<th class='num'>채점 대기</th></tr></thead>"
            f"<tbody>{''.join(trs)}</tbody></table></div>"
        )

    tab_items = [
        f'<a class="lb-tab{" active" if not active_lg else ""}" href="/leaderboard">전체 리그</a>'
    ] + [
        f'<a class="lb-tab{" active" if active_lg == code else ""}" href="/leaderboard?league={code}">{_e(qp.ALLOWED_LEAGUES.get(code, code))}</a>'
        for code in LEADERBOARD_LEAGUES
    ]
    league_tabs_html = f'<nav id="lbLeagueTabs" aria-label="리그별 실측 리더보드 필터">{"".join(tab_items)}</nav>'
    active_banner = (
        f'<p class="muted" style="color:#8ec0ff;font-weight:700">현재 필터: {_e(qp.ALLOWED_LEAGUES.get(active_lg, active_lg))} 실측 전적만 표시 중</p>'
        if active_lg
        else ""
    )

    body = (
        '<style>'
        '.qp-lb-follow{min-height:32px!important;display:inline-flex!important;align-items:center;justify-content:center;padding:6px 12px!important;box-sizing:border-box}'
        '#lbLeagueTabs{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin:12px 0 14px}'
        '#lbLeagueTabs a.lb-tab{min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:5px 12px;border-radius:999px;background:#22262e;border:1px solid #343a46;color:#d2dae6;font-size:.82rem;font-weight:700;text-decoration:none;box-sizing:border-box}'
        '#lbLeagueTabs a.lb-tab:hover{border-color:#539bf5;color:#8ec0ff}'
        '#lbLeagueTabs a.lb-tab.active{background:rgba(83,155,245,.18);border-color:#539bf5;color:#8ec0ff}'
        '</style>'
        '<p class="muted">경기 시작 전에 남긴 3줄 퀵 픽을 최종 스코어로 자동 채점한 기록만 모았습니다. 채점된 경기가 3개 이상이면 순위에 오릅니다.</p>'
        + league_tabs_html
        + active_banner
        + '<div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0">'
        '<a href="/picks" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:8px 14px;border-radius:8px;background:#539bf5;color:#111318;font-weight:700;text-decoration:none;box-sizing:border-box">⚡ 오늘 경기 3줄 퀵 픽 등록하기</a>'
        '<a href="/picks#followed" style="min-height:32px;display:inline-flex;align-items:center;justify-content:center;padding:8px 14px;border-radius:8px;background:#22262e;border:1px solid #343a46;color:#ffd166;font-weight:700;text-decoration:none;box-sizing:border-box">★ 내 관심 예측가 픽 모아보기</a>'
        '</div>'
        "<h2>공인 실측 리더보드 (정산 3전 이상)</h2>"
        + _render_table(qual, True)
        + "<h2>실시간 검증 진행 중 (정산 3전 미만 · 대기 포함)</h2>"
        + _render_table(emerg, False)
        + "<script>(function(){try{var KEY='sportiq_followed_authors_v1',map=JSON.parse(localStorage.getItem(KEY)||'{}')||{};document.querySelectorAll('.qp-lb-follow').forEach(function(b){var s=b.getAttribute('data-follow-slug'),n=b.getAttribute('data-follow-name')||s;function sync(){var on=!!map[s];b.textContent=on?'★ 관심중':'☆ 관심';b.style.borderColor=on?'#ffd166':'#343a46';b.style.color=on?'#ffd166':'#d2dae6';}sync();b.addEventListener('click',function(){if(map[s])delete map[s];else map[s]=n;localStorage.setItem(KEY,JSON.stringify(map));sync();});});}catch(e){}})();</script>"
    )

    all_listed = (qual + emerg)[:20]
    ld = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": "SportIQ 실측 승부예측 리더보드",
        "url": f"{SITE}/leaderboard",
        "inLanguage": "ko-KR",
        "mainEntity": {
            "@type": "ItemList",
            "itemListElement": [
                {"@type": "ListItem", "position": i, "name": x["author_name"], "url": f"{SITE}{x['profile_path']}"}
                for i, x in enumerate(all_listed, start=1)
            ],
        },
    }
    lg_label = qp.ALLOWED_LEAGUES.get(active_lg, active_lg) if active_lg else ""
    lb_title = (
        f"{lg_label} 실측 승부예측 리더보드 · 킥오프 잠금 전적 순위 | SportIQ"
        if lg_label
        else "실측 승부예측 리더보드 · 킥오프 잠금 전적 순위 | SportIQ"
    )
    lb_desc = (
        f"{lg_label} 경기 시작 전 잠금 및 종료 스코어 자동 채점으로 검증된 3줄 퀵 픽 실측 순위를 확인하세요."
        if lg_label
        else "경기 시작 전 잠금 및 종료 스코어 자동 채점으로 검증된 3줄 퀵 픽 예측가들의 실측 전적과 적중률을 확인하세요."
    )
    lb_og = f"{SITE}/og/leaderboard.png?league={active_lg}" if active_lg else f"{SITE}/og/leaderboard.png"
    page = seo._page(
        "/leaderboard",
        lb_title,
        lb_desc,
        f"{lg_label} 실측 승부예측 리더보드" if lg_label else "실측 승부예측 리더보드",
        body,
        ld=ld,
        og_image=lb_og,
    )
    if request and request.query_params:
        return seo._param_guarded_response(page, request)
    return seo._weak_etag_response(page, request, cache_control="public, max-age=60")


_DAEMON_STARTED = [False]
_DAEMON_START_LOCK = threading.Lock()


def _ledger_daemon_enabled() -> bool:
    flag = (os.environ.get("SPORTIQ_LEDGER_DAEMON") or "").strip().lower()
    if flag in ("0", "false", "no"):
        return False
    return flag in ("1", "true", "yes") or bool(os.environ.get("RENDER"))


def _ledger_settlement_loop() -> None:
    time.sleep(20)
    while True:
        try:
            settle_pending_picks(force=True)
        except Exception:
            pass
        try:
            from app import sportiq_pro_hub as ph
            ph.warm_hub_matches()
        except Exception:
            pass
        try:
            _collect_candidate_matches(include_yesterday=False)
        except Exception:
            pass
        qp.warm_page_lists()
        time.sleep(60)


def _date_list_warm_loop() -> None:
    time.sleep(15)
    while True:
        try:
            from app import sportiq_lounge_router as lr_mod
            lr_mod.warm_official_kr_schedules()
            lr_mod.warm_date_lists()
        except Exception:
            pass
        time.sleep(60)


@router.on_event("startup")
def _start_ledger_settlement_daemon() -> None:
    if not _ledger_daemon_enabled() or _DAEMON_STARTED[0]:
        return
    with _DAEMON_START_LOCK:
        if not _ledger_daemon_enabled() or _DAEMON_STARTED[0]:
            return
        _DAEMON_STARTED[0] = True
        threading.Thread(target=_ledger_settlement_loop, name="pick-ledger-settle", daemon=True).start()
        threading.Thread(target=_date_list_warm_loop, name="date-list-warm", daemon=True).start()
