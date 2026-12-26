"""SportIQ 9:16 AI Tactical Shorts Community — 3D Broadcast Edition (`routers/shorts_router.py`).

Non-destructive integration with SportIQ's main SQLite WAL database (`SPORTIQ_LOUNGE_DB`):
  - Every SQLite connection enforces `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=15000;`.
  - Provides SSR `/shorts` and `/shorts/{short_id}` with dynamic OpenGraph + DiscussionForumPosting JSON-LD,
    dedicated `/sitemap-shorts.xml`, IndexNow async ping, and REST APIs:
      GET  /api/shorts
      POST /api/shorts
      POST /api/shorts/{short_id}/counter
      POST /api/shorts/{short_id}/vote
      POST /api/shorts/{short_id}/danmaku
  - Hooks into post-match settlement to transition LIVE shorts into HOLY_LAND (+100P) or STUFFED.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import pathlib
import re
import sqlite3
import tempfile
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel

SITE = "https://billnojay.com"
KST = timezone(timedelta(hours=9))
ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE_PATH = ROOT_DIR / "templates" / "shorts.html"

router = APIRouter(tags=["tactical-shorts-3d"])
shorts_router = router

_WRITE_LOCK = threading.Lock()
_INITIALIZED_DBS: set = set()
_TODAY_MAJOR_SEED_OK: set = set()
_AI_SEED_AUTHORS = frozenset({"SportIQ AI 전술봇", "SportIQ AI 샌드백봇"})

_SHORTS_RL_LOCK = threading.Lock()
_SHORTS_RL_BUCKETS: Dict[str, deque] = defaultdict(deque)
_SHORTS_RATE_LIMIT_WINDOW_SEC = 60.0
_SHORTS_RATE_LIMIT_MAX = 12


def _reset_shorts_rate_limit() -> None:
    with _SHORTS_RL_LOCK:
        _SHORTS_RL_BUCKETS.clear()


def _extract_client_ip(request: Optional[Request]) -> str:
    if request is None:
        return "local"
    try:
        from app.sportiq_client_ip import client_ip as _cip
        return str(_cip(request) or "local")
    except Exception:
        fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if fwd:
            return fwd
        return str(request.client.host if request.client else "local")


def _enforce_shorts_rate_limit(request: Optional[Request], bucket_kind: str = "write") -> None:
    if _SHORTS_RATE_LIMIT_MAX <= 0:
        return
    ip = _extract_client_ip(request)
    key = f"{bucket_kind}:{ip}"
    now_m = time.monotonic()
    with _SHORTS_RL_LOCK:
        dq = _SHORTS_RL_BUCKETS[key]
        while dq and (now_m - dq[0]) > _SHORTS_RATE_LIMIT_WINDOW_SEC:
            dq.popleft()
        if len(dq) >= _SHORTS_RATE_LIMIT_MAX:
            raise HTTPException(
                status_code=429,
                detail="짧은 시간에 너무 많은 전술 숏츠를 연속 등록하셨습니다. 잠시 후 다시 시도해 주세요.",
            )
        dq.append(now_m)


def _enforce_lounge_moderation(
    texts: List[Optional[str]],
    *,
    kind_label: str = "3D 전술 숏츠",
    actor: str = "",
    check_flood: bool = True,
) -> None:
    """Connects to SportIQ's existing v4.6.13 banned-word & anti-flood moderation engine."""
    try:
        from app import sportiq_lounge_router as lr
        validator = getattr(lr, "_validate_clean_content_v4613", None)
    except Exception:
        validator = None
    if validator is None:
        return
    validator(texts, kind_label=kind_label, actor=actor, check_flood=check_flood)

ALLOWED_PATTERNS: Dict[str, str] = {
    # Soccer
    "wing_cross": "측면 돌파 · 고공 크로스",
    "counter_through": "원터치 스루 · 고속 역습",
    "high_press": "전방 압박 · 빌드업 차단",
    "halfspace_cutback": "하프스페이스 · 컷백 피니시",
    # Basketball (NBA / WKBL / KBL)
    "pnr_drive": "탑 픽앤롤 · 페인트존 돌파",
    "corner_three": "코너 3점슛 · 고각 포물선",
    "fastbreak_rim": "속공 트랜지션 · 림어택 덩크",
    # Baseball (KBO / MLB / NPB)
    "fastball_slug": "직구 공략 · 외야 장타 포물선",
    "slider_pitch": "바깥쪽 슬라이더 · 삼진 코스",
    "infield_liner": "강습 라인드라이브 · 내야 관통",
}

SPORT_PATTERNS: Dict[str, Tuple[str, ...]] = {
    "soccer": ("wing_cross", "counter_through", "high_press", "halfspace_cutback"),
    "basketball": ("pnr_drive", "corner_three", "fastbreak_rim"),
    "baseball": ("fastball_slug", "slider_pitch", "infield_liner"),
}

ALLOWED_PICKS: Dict[str, str] = {
    "HOME": "홈 승",
    "DRAW": "무승부",
    "AWAY": "원정 승",
}

# Wagering / spam guard (assembled via unicode escapes to keep source 100% clean)
_FORBIDDEN_WORDS: Tuple[str, ...] = (
    "\ubc30\ub2f9",
    "\uc624\uc988",
    "\ub4dc\ub86d\uc624\uc988",
    "\ucf08\ub9ac",
    "kelly",
    "no-vig",
    "\uc801\uc911\uae08",
    "\ud569\uc131\ubc30\ub2f9",
    "\ud1a0\ud1a0",
    "\uc0ac\uc124",
    "\uba54\uc774\uc800\uc0ac\uc774\ud2b8",
    "\uce74\uc9c0\ub178",
    "\ubc14\uce74\ub77c",
)

_CLUB_COLORS: List[Tuple[Tuple[str, ...], Tuple[str, str]]] = [
    (("아스널", "arsenal", "리버풀", "liverpool", "바이에른", "bayern", "맨유", "man united", "밀란", "milan"), ("#ef4444", "#ffffff")),
    (("맨체스터 시티", "맨시티", "man city", "나폴리", "napoli", "라치오", "lazio"), ("#38bdf8", "#0f172a")),
    (("첼시", "chelsea", "에버튼", "everton", "인터", "inter", "울산", "ulsan"), ("#2563eb", "#ffffff")),
    (("토트넘", "tottenham", "레알 마드리드", "real madrid", "발렌시아"), ("#f8fafc", "#0f172a")),
    (("바르셀로나", "barcelona", "psg", "파리"), ("#1d4ed8", "#ef4444")),
    (("도르트문트", "dortmund", "비야레알"), ("#facc15", "#111827")),
    (("전북", "jeonbuk", "셀틱", "스포르팅"), ("#22c55e", "#ffffff")),
    (("서울", "fc 서울", "유벤투스", "juventus", "뉴캐슬", "newcastle"), ("#18181b", "#ef4444")),
]


def _now_kst() -> datetime:
    return datetime.now(KST)


def _now_kst_iso() -> str:
    return _now_kst().isoformat(timespec="seconds")


def _db_path() -> str:
    env_p = (os.environ.get("SPORTIQ_LOUNGE_DB") or "").strip()
    if env_p:
        return env_p
    default_p = "/tmp/sportiq_lounge.db"
    if os.name == "nt" and not os.path.isdir("/tmp"):
        return os.path.join(tempfile.gettempdir(), "sportiq_lounge.db")
    return default_p


def _connect_sqlite() -> sqlite3.Connection:
    path = _db_path()
    parent = os.path.dirname(path)
    if parent:
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError:
            path = os.path.join(tempfile.gettempdir(), "sportiq_lounge.db")
            os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


@contextmanager
def _db_conn(write: bool = False) -> Iterator[sqlite3.Connection]:
    if write:
        with _WRITE_LOCK:
            conn = _connect_sqlite()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
    else:
        conn = _connect_sqlite()
        try:
            yield conn
        finally:
            conn.close()


def _pick_club_colors(team_name: str, fallback: Tuple[str, str]) -> Tuple[str, str]:
    low = (team_name or "").strip().lower()
    for keys, colors in _CLUB_COLORS:
        if any(k in low for k in keys):
            return colors
    return fallback


def _short_label(team_name: str, default: str) -> str:
    clean = re.sub(r"\s+", " ", (team_name or "").strip())
    return clean[:5] if clean else default


def detect_sport_skin(league: str = "", sport: str = "") -> str:
    blob = f"{league or ''} {sport or ''}".strip().lower()
    if any(k in blob for k in ("nba", "wkbl", "kbl", "wnba", "basketball", "농구", "유로리그")):
        return "basketball"
    if any(k in blob for k in ("kbo", "mlb", "npb", "wbc", "baseball", "야구", "한일전", "도쿄돔")):
        return "baseball"
    return "soccer"


def detect_tactic_pattern(text: str, league: str = "EPL", sport: str = "") -> str:
    skin = detect_sport_skin(league, sport)
    low = (text or "").lower()
    if skin == "basketball":
        if any(k in low for k in ("3점", "외곽", "코너", "슈터", "three", "3pt", "arc")):
            return "corner_three"
        if any(k in low for k in ("속공", "덩크", "트랜지션", "림어택", "fastbreak", "dunk")):
            return "fastbreak_rim"
        if any(k in low for k in ("픽앤롤", "스크린", "돌파", "페인트", "미스매치", "pnr", "drive")):
            return "pnr_drive"
        idx = int(hashlib.sha1(low.encode("utf-8")).hexdigest()[:4], 16) % 3
        return SPORT_PATTERNS["basketball"][idx]
    if skin == "baseball":
        if any(k in low for k in ("슬라이더", "삼진", "투구", "제구", "커브", "포크", "투수", "slider", "strike")):
            return "slider_pitch"
        if any(k in low for k in ("내야", "강습", "라인드라이브", "안타", "유격", "liner", "infield")):
            return "infield_liner"
        if any(k in low for k in ("홈런", "장타", "직구", "외야", "담장", "타선", "slug", "homer", "fastball")):
            return "fastball_slug"
        idx = int(hashlib.sha1(low.encode("utf-8")).hexdigest()[:4], 16) % 3
        return SPORT_PATTERNS["baseball"][idx]
    if any(k in low for k in ("크로스", "측면", "윙", "오버래핑", "헤더", "사이드", "cross", "wing")):
        return "wing_cross"
    if any(k in low for k in ("역습", "스루", "뒷공간", "속공", "라인브레이킹", "counter", "through")):
        return "counter_through"
    if any(k in low for k in ("압박", "전방", "프레싱", "빌드업", "게겐", "press", "trap")):
        return "high_press"
    if any(k in low for k in ("하프스페이스", "컷백", "삼각", "2선", "침투", "박스", "cutback", "halfspace")):
        return "halfspace_cutback"
    idx = int(hashlib.sha1(low.encode("utf-8")).hexdigest()[:4], 16) % 4
    return SPORT_PATTERNS["soccer"][idx]


def build_tactic_vector(
    one_liner: str,
    home_team: str,
    away_team: str,
    pick_direction: str = "HOME",
    *,
    league: str = "EPL",
    sport: str = "",
    pattern: str = "",
    counter_enabled: bool = False,
) -> Dict[str, Any]:
    """Multi-sport (soccer / basketball / baseball) <1ms 3D broadcast keyframe vector generator."""
    skin = detect_sport_skin(league, sport)
    valid_pats = SPORT_PATTERNS[skin]
    req_pat = (pattern or "").strip().lower()
    pat = req_pat if req_pat in valid_pats else detect_tactic_pattern(one_liner, league=league, sport=sport)
    return generate_tactical_keyframes(
        home_team,
        away_team,
        pick_direction,
        pat,
        counter_enabled=counter_enabled,
        league=league,
        sport=sport,
    )


def generate_tactical_keyframes(
    home_team: str,
    away_team: str,
    pick_direction: str,
    pattern: str,
    *,
    counter_enabled: bool = False,
    league: str = "EPL",
    sport: str = "",
) -> Dict[str, Any]:
    """Deterministic <1ms 3D broadcast keyframe generator (4.2s loop, world coords X[-52..52], Y[-34..34])."""
    skin = detect_sport_skin(league, sport)
    valid_pats = SPORT_PATTERNS[skin]
    pat = pattern if pattern in valid_pats else valid_pats[0]
    direction = (pick_direction or "HOME").upper()
    attack_right = direction != "AWAY"
    sgn = 1.0 if attack_right else -1.0

    h_col = _pick_club_colors(home_team, ("#539bf5", "#ffffff"))
    a_col = _pick_club_colors(away_team, ("#f97316", "#ffffff"))
    if h_col[0] == a_col[0]:
        a_col = ("#ffd166", "#111827")

    atk_team = home_team if attack_right else away_team
    def_team = away_team if attack_right else home_team
    atk_col = h_col if attack_right else a_col
    def_col = a_col if attack_right else h_col
    atk_short = _short_label(atk_team, "공격")
    def_short = _short_label(def_team, "수비")

    def _p(x: float, y: float) -> List[float]:
        return [round(x * sgn, 2), round(y, 2)]

    # ------------------------------------------------------------------
    # BASKETBALL (NBA / WKBL / KBL): Hardwood court + 3PT high-Z arc / PnR / Fastbreak
    # ------------------------------------------------------------------
    if skin == "basketball":
        rim_x = 45.0
        if pat == "corner_three":
            attackers = [
                {"id": "a1", "role": "PG", "label": f"{atk_short} PG", "path": [[0.0, *_p(-6, 0)], [1.3, *_p(18, -4)], [2.4, *_p(28, -2)], [4.2, *_p(24, -4)]]},
                {"id": "a2", "role": "SG", "label": f"{atk_short} 슈터", "path": [[0.0, *_p(18, 26)], [1.4, *_p(32, 29)], [2.5, *_p(40, 29)], [4.2, *_p(41, 28)]]},
                {"id": "a3", "role": "C", "label": f"{atk_short} 빅맨", "path": [[0.0, *_p(12, 6)], [1.6, *_p(26, 2)], [3.2, *_p(36, 4)], [4.2, *_p(39, 3)]]},
                {"id": "a4", "role": "SF", "label": f"{atk_short} 윙", "path": [[0.0, *_p(14, -22)], [2.0, *_p(30, -25)], [3.5, *_p(38, -24)], [4.2, *_p(38, -22)]]},
            ]
            defenders = [
                {"id": "d1", "role": "PG", "label": f"{def_short} 수비", "path": [[0.0, *_p(10, -2)], [1.5, *_p(24, -2)], [3.2, *_p(30, -3)], [4.2, *_p(31, -4)]]},
                {"id": "d2", "role": "SG", "label": f"{def_short} 클로즈", "path": [[0.0, *_p(26, 18)], [1.8, *_p(34, 21)], [2.9, *_p(38, 25)], [4.2, *_p(39, 25)]]},
                {"id": "d3", "role": "C", "label": f"{def_short} 림수비", "path": [[0.0, *_p(34, 2)], [1.8, *_p(38, 0)], [3.4, *_p(40, 2)], [4.2, *_p(41, 2)]]},
            ]
            ball = [
                {"t0": 0.0, "t1": 1.35, "from": _p(-6, 0), "to": _p(26, -3), "peak": 1.6, "type": "dribble"},
                {"t0": 1.35, "t1": 2.25, "from": _p(26, -3), "to": _p(40, 29), "peak": 2.8, "type": "kickout"},
                {"t0": 2.25, "t1": 3.40, "from": _p(40, 29), "to": _p(rim_x, 0), "peak": 13.8, "type": "three_pt"},
            ]
        elif pat == "fastbreak_rim":
            attackers = [
                {"id": "a1", "role": "PF", "label": f"{atk_short} 리바운드", "path": [[0.0, *_p(-36, 4)], [1.2, *_p(-24, 2)], [4.2, *_p(-4, 0)]]},
                {"id": "a2", "role": "PG", "label": f"{atk_short} 속공", "path": [[0.0, *_p(-14, -8)], [1.4, *_p(8, -4)], [2.7, *_p(28, -2)], [4.2, *_p(34, -4)]]},
                {"id": "a3", "role": "SF", "label": f"{atk_short} 덩커", "path": [[0.0, *_p(-8, 16)], [1.5, *_p(18, 12)], [2.8, *_p(38, 4)], [4.2, *_p(44, 0)]]},
                {"id": "a4", "role": "SG", "label": f"{atk_short} 트레일", "path": [[0.0, *_p(-20, -18)], [2.2, *_p(14, -18)], [3.6, *_p(28, -16)], [4.2, *_p(32, -14)]]},
            ]
            defenders = [
                {"id": "d1", "role": "PG", "label": f"{def_short} 백코트", "path": [[0.0, *_p(2, -4)], [1.8, *_p(22, -2)], [3.3, *_p(35, -3)], [4.2, *_p(38, -4)]]},
                {"id": "d2", "role": "C", "label": f"{def_short} 추격", "path": [[0.0, *_p(8, 10)], [1.9, *_p(28, 6)], [3.4, *_p(40, 3)], [4.2, *_p(42, 4)]]},
            ]
            ball = [
                {"t0": 0.0, "t1": 1.10, "from": _p(-36, 4), "to": _p(6, -4), "peak": 4.2, "type": "outlet"},
                {"t0": 1.10, "t1": 2.35, "from": _p(6, -4), "to": _p(36, 4), "peak": 3.4, "type": "alley_oop"},
                {"t0": 2.35, "t1": 3.40, "from": _p(36, 4), "to": _p(rim_x, 0), "peak": 6.4, "type": "dunk"},
            ]
        else:  # pnr_drive
            attackers = [
                {"id": "a1", "role": "PG", "label": f"{atk_short} 핸들러", "path": [[0.0, *_p(-4, -2)], [1.4, *_p(16, -6)], [2.6, *_p(32, -3)], [4.2, *_p(41, -1)]]},
                {"id": "a2", "role": "C", "label": f"{atk_short} 스크린", "path": [[0.0, *_p(14, 6)], [1.3, *_p(15, -1)], [2.6, *_p(30, 5)], [4.2, *_p(39, 3)]]},
                {"id": "a3", "role": "SG", "label": f"{atk_short} 코너", "path": [[0.0, *_p(28, 28)], [2.0, *_p(36, 28)], [4.2, *_p(38, 27)]]},
                {"id": "a4", "role": "SF", "label": f"{atk_short} 윙", "path": [[0.0, *_p(24, -26)], [2.0, *_p(34, -26)], [4.2, *_p(36, -24)]]},
            ]
            defenders = [
                {"id": "d1", "role": "PG", "label": f"{def_short} 온볼", "path": [[0.0, *_p(8, -2)], [1.4, *_p(18, -2)], [2.8, *_p(28, -5)], [4.2, *_p(34, -6)]]},
                {"id": "d2", "role": "C", "label": f"{def_short} 드롭", "path": [[0.0, *_p(24, 3)], [1.8, *_p(34, 2)], [3.2, *_p(40, 1)], [4.2, *_p(42, 2)]]},
                {"id": "d3", "role": "PF", "label": f"{def_short} 헬프", "path": [[0.0, *_p(30, -14)], [2.0, *_p(36, -10)], [3.5, *_p(40, -6)], [4.2, *_p(41, -5)]]},
            ]
            ball = [
                {"t0": 0.0, "t1": 1.35, "from": _p(-4, -2), "to": _p(16, -6), "peak": 1.4, "type": "dribble"},
                {"t0": 1.35, "t1": 2.65, "from": _p(16, -6), "to": _p(36, -2), "peak": 1.5, "type": "pnr_drive"},
                {"t0": 2.65, "t1": 3.40, "from": _p(36, -2), "to": _p(rim_x, 0), "peak": 7.4, "type": "floater"},
            ]

        intercept_pt = _p(14, 2)
        counter_mid = _p(-16, -6)
        counter_fin = _p(-36, 2)
        counter_goal = _p(-rim_x, 0)
        counter_payload = {
            "intercept_t": 1.80,
            "impact_t": 3.55,
            "interceptor_label": f"{def_short} 스틸",
            "striker_label": f"{def_short} 속공덩크",
            "goal_side": "left" if attack_right else "right",
            "ball": [
                {"t0": 0.0, "t1": 1.80, "from": ball[0]["from"], "to": intercept_pt, "peak": 1.8, "type": "pass"},
                {"t0": 1.80, "t1": 2.65, "from": intercept_pt, "to": counter_mid, "peak": 3.8, "type": "steal_outlet"},
                {"t0": 2.65, "t1": 3.15, "from": counter_mid, "to": counter_fin, "peak": 1.5, "type": "fastbreak"},
                {"t0": 3.15, "t1": 3.55, "from": counter_fin, "to": counter_goal, "peak": 6.8, "type": "counter_dunk"},
            ],
            "counter_runner": {
                "id": "cr1", "role": "SF", "label": f"{def_short} 속공",
                "path": [[0.0, *_p(10, -12)], [1.80, *_p(-2, -10)], [2.65, *counter_mid], [3.15, *counter_fin], [4.2, *_p(-42, 0)]],
            },
            "interceptor": {
                "id": "ci1", "role": "PG", "label": f"{def_short} 스틸",
                "path": [[0.0, *_p(22, 10)], [1.80, *intercept_pt], [2.65, *_p(4, 2)], [4.2, *_p(-8, 0)]],
            },
        }
        return {
            "sport_skin": "basketball",
            "league": league,
            "duration": 4.2,
            "impact_t": 3.40,
            "goal_side": "right" if attack_right else "left",
            "goal_banner": "🏀 SWISH! 3D BASKET!",
            "counter_banner": "⚡ STEAL & FASTBREAK!",
            "pattern": pat,
            "pattern_label": ALLOWED_PATTERNS[pat],
            "home_team": home_team,
            "away_team": away_team,
            "home_color": list(h_col),
            "away_color": list(a_col),
            "atk_color": list(atk_col),
            "def_color": list(def_col),
            "attackers": attackers,
            "defenders": defenders,
            "ball": ball,
            "counter_mode": bool(counter_enabled),
            "counter": counter_payload,
        }

    # ------------------------------------------------------------------
    # BASEBALL (KBO / MLB / NPB): Infield diamond + Pitch / Homer / Liner trajectories
    # ------------------------------------------------------------------
    if skin == "baseball":
        hp = [0.0, 26.0]
        mound = [0.0, 4.0]
        b1 = [24.0, 4.0]
        b2 = [0.0, -16.0]
        b3 = [-24.0, 4.0]
        if pat == "slider_pitch":
            attackers = [
                {"id": "a1", "role": "P", "label": f"{atk_short} 선발", "path": [[0.0, 0.0, 4.0], [1.4, 0.0, 5.5], [4.2, 0.0, 4.0]]},
                {"id": "a2", "role": "C", "label": f"{atk_short} 포수", "path": [[0.0, 0.0, 29.0], [2.4, 3.0, 29.0], [4.2, 3.0, 29.0]]},
                {"id": "a3", "role": "SS", "label": f"{atk_short} 유격수", "path": [[0.0, -14.0, -8.0], [2.4, -12.0, -6.0], [4.2, -12.0, -6.0]]},
                {"id": "a4", "role": "CF", "label": f"{atk_short} 중견수", "path": [[0.0, 0.0, -26.0], [2.5, 2.0, -25.0], [4.2, 2.0, -25.0]]},
            ]
            defenders = [
                {"id": "d1", "role": "DH", "label": f"{def_short} 중심타자", "path": [[0.0, -3.5, 25.5], [2.2, -2.5, 26.0], [4.2, -3.5, 25.5]]},
                {"id": "d2", "role": "1B", "label": f"{def_short} 주자", "path": [[0.0, 24.0, 4.0], [2.2, 22.0, 1.0], [4.2, 24.0, 4.0]]},
            ]
            ball = [
                {"t0": 0.0, "t1": 0.85, "from": mound, "to": [0.0, 6.0], "peak": 0.6, "type": "windup"},
                {"t0": 0.85, "t1": 2.20, "from": [0.0, 6.0], "to": [-1.2, 16.5], "peak": 1.4, "type": "slider_mid"},
                {"t0": 2.20, "t1": 3.40, "from": [-1.2, 16.5], "to": [3.8, 28.5], "peak": 0.9, "type": "strike_k"},
            ]
            goal_banner = "⚾ STRIKEOUT! SLIDER K!"
        elif pat == "infield_liner":
            attackers = [
                {"id": "a1", "role": "DH", "label": f"{atk_short} 타자", "path": [[0.0, -3.0, 25.5], [1.5, -1.0, 25.5], [3.2, 20.0, 8.0], [4.2, 24.0, 4.0]]},
                {"id": "a2", "role": "R1", "label": f"{atk_short} 1루주자", "path": [[0.0, 24.0, 4.0], [1.6, 18.0, -4.0], [3.4, 2.0, -15.5], [4.2, -6.0, -12.0]]},
                {"id": "a3", "role": "R2", "label": f"{atk_short} 2루주자", "path": [[0.0, 0.0, -16.0], [1.8, -14.0, -6.0], [3.4, -23.0, 4.0], [4.2, -12.0, 16.0]]},
            ]
            defenders = [
                {"id": "d1", "role": "P", "label": f"{def_short} 투수", "path": [[0.0, 0.0, 4.0], [1.5, 0.0, 5.5], [4.2, 0.0, 4.0]]},
                {"id": "d2", "role": "SS", "label": f"{def_short} 유격수", "path": [[0.0, -13.0, -8.0], [2.4, -18.0, -10.0], [4.2, -20.0, -12.0]]},
                {"id": "d3", "role": "LF", "label": f"{def_short} 좌익수", "path": [[0.0, -26.0, -24.0], [2.8, -19.0, -22.0], [4.2, -16.0, -21.0]]},
            ]
            ball = [
                {"t0": 0.0, "t1": 1.35, "from": mound, "to": hp, "peak": 0.9, "type": "pitch"},
                {"t0": 1.35, "t1": 3.40, "from": hp, "to": [-18.0, -24.0], "peak": 1.8, "type": "infield_liner"},
            ]
            goal_banner = "⚾ RBI LINER HIT!"
        else:  # fastball_slug (home run arc)
            attackers = [
                {"id": "a1", "role": "4번", "label": f"{atk_short} 거포", "path": [[0.0, -3.0, 25.5], [1.5, -1.0, 25.5], [3.0, 18.0, 10.0], [4.2, 24.0, 4.0]]},
                {"id": "a2", "role": "R1", "label": f"{atk_short} 주자", "path": [[0.0, 24.0, 4.0], [2.0, 10.0, -10.0], [3.4, -10.0, -10.0], [4.2, -22.0, 3.0]]},
            ]
            defenders = [
                {"id": "d1", "role": "P", "label": f"{def_short} 투수", "path": [[0.0, 0.0, 4.0], [1.4, 0.0, 5.5], [4.2, 0.0, 4.0]]},
                {"id": "d2", "role": "CF", "label": f"{def_short} 중견수", "path": [[0.0, 2.0, -24.0], [2.4, 14.0, -29.0], [4.2, 22.0, -31.0]]},
                {"id": "d3", "role": "RF", "label": f"{def_short} 우익수", "path": [[0.0, 24.0, -22.0], [2.6, 30.0, -29.0], [4.2, 34.0, -31.0]]},
                {"id": "d4", "role": "C", "label": f"{def_short} 포수", "path": [[0.0, 0.0, 29.0], [4.2, 0.0, 29.0]]},
            ]
            ball = [
                {"t0": 0.0, "t1": 1.35, "from": mound, "to": hp, "peak": 1.0, "type": "fastball"},
                {"t0": 1.35, "t1": 3.40, "from": hp, "to": [30.0, -33.0], "peak": 15.2, "type": "homerun"},
            ]
            goal_banner = "⚾ HOME RUN! 담장 너머!"

        intercept_pt = [-12.0, -6.0]
        counter_payload = {
            "intercept_t": 1.80,
            "impact_t": 3.55,
            "interceptor_label": f"{def_short} 다이빙캐치",
            "striker_label": f"{def_short} 병살송구",
            "goal_side": "left",
            "ball": [
                {"t0": 0.0, "t1": 1.10, "from": mound, "to": hp, "peak": 1.0, "type": "pitch"},
                {"t0": 1.10, "t1": 1.80, "from": hp, "to": intercept_pt, "peak": 1.8, "type": "batted"},
                {"t0": 1.80, "t1": 2.75, "from": intercept_pt, "to": b2, "peak": 2.2, "type": "throw_2b"},
                {"t0": 2.75, "t1": 3.55, "from": b2, "to": b1, "peak": 2.4, "type": "double_play"},
            ],
            "counter_runner": {
                "id": "cr1", "role": "2B", "label": f"{def_short} 2루수",
                "path": [[0.0, 12.0, -8.0], [1.80, 4.0, -14.0], [2.75, 0.0, -16.0], [4.2, 4.0, -14.0]],
            },
            "interceptor": {
                "id": "ci1", "role": "SS", "label": f"{def_short} 호수비",
                "path": [[0.0, -16.0, -8.0], [1.80, *intercept_pt], [2.75, -10.0, -7.0], [4.2, -10.0, -6.0]],
            },
        }
        return {
            "sport_skin": "baseball",
            "league": league,
            "duration": 4.2,
            "impact_t": 3.40,
            "goal_side": "right",
            "goal_banner": goal_banner,
            "counter_banner": "⚡ 호수비 병살 파훼!",
            "pattern": pat,
            "pattern_label": ALLOWED_PATTERNS[pat],
            "home_team": home_team,
            "away_team": away_team,
            "home_color": list(h_col),
            "away_color": list(a_col),
            "atk_color": list(atk_col),
            "def_color": list(def_col),
            "attackers": attackers,
            "defenders": defenders,
            "ball": ball,
            "counter_mode": bool(counter_enabled),
            "counter": counter_payload,
        }

    # ------------------------------------------------------------------
    # SOCCER (EPL / UCL / KLEAGUE etc.): 38-deg night stadium pitch
    # ------------------------------------------------------------------
    if pat == "wing_cross":
        attackers = [
            {"id": "a1", "role": "CM", "label": f"{atk_short} 중원", "path": [[0.0, *_p(-12, 4)], [1.4, *_p(2, 6)], [4.2, *_p(14, 4)]]},
            {"id": "a2", "role": "RW", "label": f"{atk_short} 윙어", "path": [[0.0, *_p(6, 22)], [1.3, *_p(28, 26)], [2.3, *_p(40, 24)], [4.2, *_p(42, 18)]]},
            {"id": "a3", "role": "ST", "label": f"{atk_short} 최전방", "path": [[0.0, *_p(14, -4)], [1.8, *_p(28, -2)], [3.2, *_p(41, 1)], [4.2, *_p(44, 0)]]},
            {"id": "a4", "role": "LW", "label": f"{atk_short} 2선", "path": [[0.0, *_p(4, -18)], [2.2, *_p(24, -14)], [3.4, *_p(35, -9)], [4.2, *_p(38, -7)]]},
        ]
        defenders = [
            {"id": "d1", "role": "LB", "label": f"{def_short} 풀백", "path": [[0.0, *_p(18, 19)], [1.6, *_p(32, 21)], [3.2, *_p(38, 18)], [4.2, *_p(36, 15)]]},
            {"id": "d2", "role": "CB", "label": f"{def_short} 센터백", "path": [[0.0, *_p(26, 2)], [1.8, *_p(36, 3)], [3.2, *_p(40, 4)], [4.2, *_p(42, 4)]]},
            {"id": "d3", "role": "DM", "label": f"{def_short} 수미", "path": [[0.0, *_p(8, 10)], [1.8, *_p(22, 14)], [3.6, *_p(28, 8)], [4.2, *_p(30, 6)]]},
            {"id": "gk", "role": "GK", "label": f"{def_short} GK", "path": [[0.0, *_p(49, 0)], [2.4, *_p(49, 3)], [3.4, *_p(49, -2)], [4.2, *_p(49, -2)]]},
        ]
        ball = [
            {"t0": 0.0, "t1": 1.15, "from": _p(-12, 4), "to": _p(28, 26), "peak": 2.4, "type": "pass"},
            {"t0": 1.15, "t1": 2.15, "from": _p(28, 26), "to": _p(40, 24), "peak": 0.4, "type": "dribble"},
            {"t0": 2.15, "t1": 3.15, "from": _p(40, 24), "to": _p(41, 1), "peak": 7.6, "type": "cross"},
            {"t0": 3.15, "t1": 3.45, "from": _p(41, 1), "to": _p(52, -2.2), "peak": 2.8, "type": "shot"},
        ]
    elif pat == "counter_through":
        attackers = [
            {"id": "a1", "role": "DM", "label": f"{atk_short} 수미", "path": [[0.0, *_p(-26, -6)], [1.2, *_p(-14, -4)], [4.2, *_p(4, -2)]]},
            {"id": "a2", "role": "AM", "label": f"{atk_short} 플레이메이커", "path": [[0.0, *_p(-8, 6)], [1.4, *_p(8, 4)], [2.8, *_p(20, 6)], [4.2, *_p(28, 4)]]},
            {"id": "a3", "role": "ST", "label": f"{atk_short} 스프린터", "path": [[0.0, *_p(0, -10)], [1.5, *_p(18, -6)], [2.9, *_p(38, -2)], [4.2, *_p(43, 0)]]},
            {"id": "a4", "role": "RW", "label": f"{atk_short} 윙어", "path": [[0.0, *_p(-6, 18)], [2.0, *_p(22, 16)], [3.6, *_p(36, 10)], [4.2, *_p(40, 8)]]},
        ]
        defenders = [
            {"id": "d1", "role": "CB", "label": f"{def_short} 라인", "path": [[0.0, *_p(6, -6)], [1.8, *_p(22, -4)], [3.2, *_p(34, -5)], [4.2, *_p(37, -6)]]},
            {"id": "d2", "role": "CB", "label": f"{def_short} 커버", "path": [[0.0, *_p(10, 8)], [1.8, *_p(24, 6)], [3.4, *_p(36, 5)], [4.2, *_p(40, 4)]]},
            {"id": "d3", "role": "CM", "label": f"{def_short} 추격", "path": [[0.0, *_p(-6, 2)], [1.8, *_p(14, 2)], [3.6, *_p(26, 2)], [4.2, *_p(30, 2)]]},
            {"id": "gk", "role": "GK", "label": f"{def_short} GK", "path": [[0.0, *_p(48, 0)], [2.6, *_p(45, -1)], [3.4, *_p(46, 2)], [4.2, *_p(47, 2)]]},
        ]
        ball = [
            {"t0": 0.0, "t1": 1.15, "from": _p(-26, -6), "to": _p(8, 4), "peak": 1.8, "type": "pass"},
            {"t0": 1.15, "t1": 2.45, "from": _p(8, 4), "to": _p(36, -2), "peak": 3.2, "type": "through"},
            {"t0": 2.45, "t1": 3.05, "from": _p(36, -2), "to": _p(40, -1), "peak": 0.3, "type": "dribble"},
            {"t0": 3.05, "t1": 3.40, "from": _p(40, -1), "to": _p(52, 2.4), "peak": 2.1, "type": "shot"},
        ]
    elif pat == "high_press":
        attackers = [
            {"id": "a1", "role": "LW", "label": f"{atk_short} 전방압박", "path": [[0.0, *_p(14, -18)], [1.4, *_p(26, -12)], [2.6, *_p(32, -8)], [4.2, *_p(38, -6)]]},
            {"id": "a2", "role": "ST", "label": f"{atk_short} 스틸러", "path": [[0.0, *_p(16, 4)], [1.3, *_p(29, 2)], [2.6, *_p(38, -2)], [4.2, *_p(42, 0)]]},
            {"id": "a3", "role": "RW", "label": f"{atk_short} 피니셔", "path": [[0.0, *_p(10, 18)], [1.8, *_p(28, 12)], [3.1, *_p(39, 4)], [4.2, *_p(43, 3)]]},
            {"id": "a4", "role": "CM", "label": f"{atk_short} 세컨볼", "path": [[0.0, *_p(2, 0)], [1.8, *_p(18, 2)], [3.4, *_p(28, 1)], [4.2, *_p(32, 0)]]},
        ]
        defenders = [
            {"id": "d1", "role": "CB", "label": f"{def_short} 빌드업", "path": [[0.0, *_p(34, -4)], [1.4, *_p(30, 0)], [3.0, *_p(35, 3)], [4.2, *_p(38, 4)]]},
            {"id": "d2", "role": "DM", "label": f"{def_short} 피벗", "path": [[0.0, *_p(26, 8)], [1.6, *_p(28, 6)], [3.2, *_p(34, 8)], [4.2, *_p(36, 9)]]},
            {"id": "d3", "role": "RB", "label": f"{def_short} 측면", "path": [[0.0, *_p(30, 20)], [2.0, *_p(36, 15)], [3.4, *_p(40, 10)], [4.2, *_p(42, 8)]]},
            {"id": "gk", "role": "GK", "label": f"{def_short} GK", "path": [[0.0, *_p(49, 0)], [2.2, *_p(48, 0)], [3.4, *_p(49, 2.5)], [4.2, *_p(49, 2.5)]]},
        ]
        ball = [
            {"t0": 0.0, "t1": 1.25, "from": _p(34, -4), "to": _p(29, 2), "peak": 0.6, "type": "press_steal"},
            {"t0": 1.25, "t1": 2.25, "from": _p(29, 2), "to": _p(38, -2), "peak": 0.4, "type": "dribble"},
            {"t0": 2.25, "t1": 3.05, "from": _p(38, -2), "to": _p(39, 4), "peak": 1.4, "type": "pass"},
            {"t0": 3.05, "t1": 3.40, "from": _p(39, 4), "to": _p(52, -1.8), "peak": 2.6, "type": "shot"},
        ]
    else:  # halfspace_cutback
        attackers = [
            {"id": "a1", "role": "CM", "label": f"{atk_short} 메짤라", "path": [[0.0, *_p(-4, -12)], [1.4, *_p(14, -14)], [2.8, *_p(28, -12)], [4.2, *_p(34, -8)]]},
            {"id": "a2", "role": "LW", "label": f"{atk_short} 침투", "path": [[0.0, *_p(8, -20)], [1.5, *_p(26, -16)], [2.5, *_p(44, -14)], [4.2, *_p(46, -11)]]},
            {"id": "a3", "role": "AM", "label": f"{atk_short} 2선마무리", "path": [[0.0, *_p(6, 4)], [2.0, *_p(24, 2)], [3.1, *_p(36, -2)], [4.2, *_p(39, -1)]]},
            {"id": "a4", "role": "ST", "label": f"{atk_short} 유인움직임", "path": [[0.0, *_p(18, 2)], [1.8, *_p(34, 8)], [3.2, *_p(43, 9)], [4.2, *_p(45, 8)]]},
        ]
        defenders = [
            {"id": "d1", "role": "RB", "label": f"{def_short} 수비", "path": [[0.0, *_p(20, -16)], [1.8, *_p(34, -14)], [3.0, *_p(42, -13)], [4.2, *_p(43, -10)]]},
            {"id": "d2", "role": "CB", "label": f"{def_short} 중앙", "path": [[0.0, *_p(26, 2)], [1.8, *_p(38, 6)], [3.2, *_p(42, 7)], [4.2, *_p(43, 6)]]},
            {"id": "d3", "role": "DM", "label": f"{def_short} 압박", "path": [[0.0, *_p(14, -4)], [1.8, *_p(24, -4)], [3.2, *_p(32, -4)], [4.2, *_p(34, -3)]]},
            {"id": "gk", "role": "GK", "label": f"{def_short} GK", "path": [[0.0, *_p(49, 0)], [2.5, *_p(49, -3)], [3.4, *_p(49, 1)], [4.2, *_p(49, 1)]]},
        ]
        ball = [
            {"t0": 0.0, "t1": 1.15, "from": _p(-4, -12), "to": _p(26, -16), "peak": 1.2, "type": "pass"},
            {"t0": 1.15, "t1": 2.35, "from": _p(26, -16), "to": _p(44, -14), "peak": 0.5, "type": "dribble"},
            {"t0": 2.35, "t1": 3.05, "from": _p(44, -14), "to": _p(36, -2), "peak": 1.5, "type": "cutback"},
            {"t0": 3.05, "t1": 3.42, "from": _p(36, -2), "to": _p(52, 2.0), "peak": 3.1, "type": "shot"},
        ]

    # Counter-attack (VS COUNTER) trajectory: intercept at t=1.80s -> opposite net goal at t=3.55s
    intercept_pt = _p(16, 4)
    counter_mid = _p(-18, -6)
    counter_fin = _p(-39, 2)
    counter_goal = _p(-52, -1.8)
    counter_payload = {
        "intercept_t": 1.80,
        "impact_t": 3.55,
        "interceptor_label": f"{def_short} 인터셉트",
        "striker_label": f"{def_short} 역습골",
        "goal_side": "left" if attack_right else "right",
        "ball": [
            {"t0": 0.0, "t1": 1.80, "from": ball[0]["from"], "to": intercept_pt, "peak": 1.5, "type": "pass"},
            {"t0": 1.80, "t1": 2.65, "from": intercept_pt, "to": counter_mid, "peak": 3.6, "type": "counter_through"},
            {"t0": 2.65, "t1": 3.20, "from": counter_mid, "to": counter_fin, "peak": 0.6, "type": "counter_sprint"},
            {"t0": 3.20, "t1": 3.55, "from": counter_fin, "to": counter_goal, "peak": 2.9, "type": "counter_shot"},
        ],
        "counter_runner": {
            "id": "cr1",
            "role": "FW",
            "label": f"{def_short} 역습",
            "path": [[0.0, *_p(12, -10)], [1.80, *_p(0, -10)], [2.65, *counter_mid], [3.20, *counter_fin], [4.2, *_p(-44, 1)]],
        },
        "interceptor": {
            "id": "ci1",
            "role": "DM",
            "label": f"{def_short} 컷",
            "path": [[0.0, *_p(24, 10)], [1.80, *intercept_pt], [2.65, *_p(6, 2)], [4.2, *_p(-6, 0)]],
        },
    }

    return {
        "sport_skin": "soccer",
        "league": league,
        "duration": 4.2,
        "impact_t": 3.40,
        "goal_side": "right" if attack_right else "left",
        "goal_banner": "⚽ TACTICAL GOAL!",
        "counter_banner": "⚡ COUNTER GOAL!",
        "pattern": pat,
        "pattern_label": ALLOWED_PATTERNS[pat],
        "home_team": home_team,
        "away_team": away_team,
        "home_color": list(h_col),
        "away_color": list(a_col),
        "atk_color": list(atk_col),
        "def_color": list(def_col),
        "attackers": attackers,
        "defenders": defenders,
        "ball": ball,
        "counter_mode": bool(counter_enabled),
        "counter": counter_payload,
    }


def _assert_clean_text(text: str, field_name: str = "입력") -> str:
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    low = clean.lower()
    for bad in _FORBIDDEN_WORDS:
        if bad in low:
            raise HTTPException(
                status_code=400,
                detail=f"{field_name}에 커뮤니티 정책상 허용되지 않는 표현이 포함되어 있습니다.",
            )
    return clean


def init_shorts_tables() -> None:
    path = _db_path()
    with _db_conn(write=True) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tactical_shorts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL,
                league TEXT NOT NULL DEFAULT 'EPL',
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                kickoff_at TEXT NOT NULL DEFAULT '',
                author TEXT NOT NULL,
                pick_direction TEXT NOT NULL DEFAULT 'HOME',
                one_liner TEXT NOT NULL,
                headline TEXT NOT NULL,
                tactic_pattern TEXT NOT NULL DEFAULT 'wing_cross',
                keyframes_json TEXT NOT NULL,
                counter_author TEXT NOT NULL DEFAULT '',
                counter_liner TEXT NOT NULL DEFAULT '',
                counter_keyframes_json TEXT NOT NULL DEFAULT '',
                agree_votes INTEGER NOT NULL DEFAULT 0,
                disagree_votes INTEGER NOT NULL DEFAULT 0,
                fire_count INTEGER NOT NULL DEFAULT 0,
                clown_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'LIVE',
                final_score TEXT NOT NULL DEFAULT '',
                points_awarded INTEGER NOT NULL DEFAULT 0,
                is_ai_seed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                settled_at TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_tactical_shorts_status ON tactical_shorts(status, id DESC);
            CREATE INDEX IF NOT EXISTS idx_tactical_shorts_match ON tactical_shorts(match_id);
            CREATE TABLE IF NOT EXISTS tactical_short_danmaku (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                short_id INTEGER NOT NULL,
                author TEXT NOT NULL DEFAULT '관중',
                message TEXT NOT NULL,
                color TEXT NOT NULL DEFAULT '#8ec0ff',
                created_at TEXT NOT NULL,
                FOREIGN KEY (short_id) REFERENCES tactical_shorts(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_tactical_short_danmaku_sid ON tactical_short_danmaku(short_id, id DESC);
            """
        )
    _INITIALIZED_DBS.add(path)
    purge_legacy_non_major_ai_seeds()
    reconcile_mismatched_sport_skins()


def _ensure_ready() -> None:
    if _db_path() not in _INITIALIZED_DBS:
        init_shorts_tables()


# ---------------------------------------------------------------------------
# Major Pro League Whitelist & Big-Match Ranking (Blocks NCAA / Lower Tiers)
# ---------------------------------------------------------------------------
# Maps normalized league codes/labels -> (canonical display badge, tier weight, sport_skin)
MAJOR_PRO_LEAGUE_WHITELIST: Dict[str, Tuple[str, int, str]] = {
    # Soccer major pro & international
    "EPL": ("EPL", 100, "soccer"),
    "PREMIER LEAGUE": ("EPL", 100, "soccer"),
    "프리미어리그": ("EPL", 100, "soccer"),
    "잉글랜드 프리미어리그": ("EPL", 100, "soccer"),
    "UCL": ("UCL", 99, "soccer"),
    "UEFA 챔피언스리그": ("UCL", 99, "soccer"),
    "챔피언스리그": ("UCL", 99, "soccer"),
    "LALIGA": ("라리가", 96, "soccer"),
    "LA LIGA": ("라리가", 96, "soccer"),
    "라리가": ("라리가", 96, "soccer"),
    "스페인 라리가": ("라리가", 96, "soccer"),
    "BUNDESLIGA": ("분데스리가", 94, "soccer"),
    "분데스리가": ("분데스리가", 94, "soccer"),
    "독일 분데스리가": ("분데스리가", 94, "soccer"),
    "SERIEA": ("세리에 A", 94, "soccer"),
    "SERIE A": ("세리에 A", 94, "soccer"),
    "세리에 A": ("세리에 A", 94, "soccer"),
    "세리에A": ("세리에 A", 94, "soccer"),
    "이탈리아 세리에 A": ("세리에 A", 94, "soccer"),
    "LIGUE1": ("리그 1", 92, "soccer"),
    "LIGUE 1": ("리그 1", 92, "soccer"),
    "리그 1": ("리그 1", 92, "soccer"),
    "프랑스 리그 1": ("리그 1", 92, "soccer"),
    "UEL": ("유로파리그", 91, "soccer"),
    "유로파리그": ("유로파리그", 91, "soccer"),
    "UEFA 유로파리그": ("유로파리그", 91, "soccer"),
    "UNL": ("네이션스리그", 90, "soccer"),
    "네이션스리그": ("네이션스리그", 90, "soccer"),
    "UEFA 네이션스리그": ("네이션스리그", 90, "soccer"),
    "WC": ("월드컵", 100, "soccer"),
    "WORLDCUP": ("월드컵", 100, "soccer"),
    "월드컵": ("월드컵", 100, "soccer"),
    "FIFA 월드컵": ("월드컵", 100, "soccer"),
    "A매치": ("A매치", 93, "soccer"),
    "INT_FRIENDLY": ("A매치", 89, "soccer"),
    "친선경기": ("A매치", 89, "soccer"),
    "KFA": ("A매치", 93, "soccer"),
    "대한민국 대표팀": ("A매치", 93, "soccer"),
    "KLEAGUE": ("K리그1", 97, "soccer"),
    "K리그1": ("K리그1", 97, "soccer"),
    "K리그": ("K리그1", 97, "soccer"),
    "대한민국 K리그1": ("K리그1", 97, "soccer"),
    "KLEAGUE2": ("K리그2", 86, "soccer"),
    "K리그2": ("K리그2", 86, "soccer"),
    "대한민국 K리그2": ("K리그2", 86, "soccer"),
    # Basketball major pro
    "NBA": ("NBA", 98, "basketball"),
    "미국 프로농구 NBA": ("NBA", 98, "basketball"),
    "WKBL": ("WKBL", 95, "basketball"),
    "WKBL 여자프로농구": ("WKBL", 95, "basketball"),
    "KBL": ("KBL", 95, "basketball"),
    "KBL 남자프로농구": ("KBL", 95, "basketball"),
    # Baseball major pro
    "KBO": ("KBO", 97, "baseball"),
    "KBO 프로야구": ("KBO", 97, "baseball"),
    "MLB": ("MLB", 96, "baseball"),
    "메이저리그 MLB": ("MLB", 96, "baseball"),
    "NPB": ("NPB", 88, "baseball"),
    "일본 프로야구 NPB": ("NPB", 88, "baseball"),
}

_EXCLUDED_NON_MAJOR_TOKENS = (
    "NCAA", "COLLEGE", "대학", "SOCCER_ALL", "해외축구", "글로벌 축구",
    "U17", "U18", "U19", "U20", "U21", "U23", "유소년", "YOUTH",
    "RESERVE", "2군", "퓨처스", "D-LEAGUE", "AMATEUR",
    "EFL_L1", "EFL_L2", "LEAGUE ONE", "LEAGUE TWO", "NATIONAL LEAGUE", "3부", "4부",
    "WTA", "ATP", "UFC", "MMA", "NHL", "NFL", "VLEAGUE", "V-리그", "KOVO",
)

_US_COLLEGE_TEAM_GUARD = frozenset({
    "michigan st", "michigan state", "kansas", "kansas state", "north carolina", "nc state",
    "stanford", "notre dame", "utah state", "ohio state", "purdue", "wake forest",
    "texas tech", "indiana", "washington", "duke", "ucla", "usc", "clemson", "florida state",
    "penn state", "virginia", "virginia tech", "georgetown", "alabama", "auburn", "arkansas",
    "byu", "baylor", "tcu", "lsu", "uconn", "gonzaga", "villanova", "syracuse", "louisville",
    "kentucky", "tennessee", "oklahoma", "oregon", "arizona", "maryland", "rutgers",
    "iowa", "wisconsin", "minnesota", "nebraska", "illinois", "northwestern", "vanderbilt",
    "ole miss", "south carolina", "georgia", "florida", "texas a&m", "boston college",
    "pittsburgh", "smu", "california", "cal", "colorado", "west virginia", "cincinnati",
})

_MAJOR_TEAM_KO_FALLBACK: Dict[str, str] = {
    "arsenal": "아스널", "chelsea": "첼시", "liverpool": "리버풀",
    "manchester city": "맨체스터 시티", "man city": "맨체스터 시티",
    "manchester united": "맨체스터 유나이티드", "man united": "맨체스터 유나이티드",
    "tottenham hotspur": "토트넘", "tottenham": "토트넘",
    "newcastle united": "뉴캐슬", "aston villa": "아스톤 빌라",
    "brighton": "브라이튼", "west ham": "웨스트햄", "fulham": "풀럼",
    "brentford": "브렌트퍼드", "crystal palace": "크리스털 팰리스",
    "everton": "에버턴", "nottingham forest": "노팅엄 포레스트",
    "wolverhampton": "울버햄튼", "wolves": "울버햄튼", "bournemouth": "본머스",
    "real madrid": "레알 마드리드", "barcelona": "FC 바르셀로나", "fc barcelona": "FC 바르셀로나",
    "atletico madrid": "아틀레티코 마드리드", "real sociedad": "레알 소시에다드",
    "villarreal": "비야레알", "sevilla": "세비야", "valencia": "발렌시아",
    "athletic club": "아틀레틱 빌바오", "real betis": "레알 베티스",
    "espanyol": "에스파뇰", "getafe": "헤타페", "girona": "지로나",
    "bayern munich": "바이에른 뮌헨", "borussia dortmund": "도르트문트",
    "bayer leverkusen": "레버쿠젠", "rb leipzig": "RB 라이프치히",
    "inter milan": "인터 밀란", "internazionale": "인터 밀란",
    "ac milan": "AC 밀란", "juventus": "유벤투스", "napoli": "나폴리",
    "as roma": "AS 로마", "lazio": "라치오", "atalanta": "아탈란타",
    "fiorentina": "피오렌티나", "lecce": "레체", "cagliari": "칼리아리",
    "paris saint-germain": "파리 생제르맹", "psg": "파리 생제르맹",
    "marseille": "마르세유", "monaco": "AS 모나코", "lyon": "리옹", "lille": "릴",
    "boston celtics": "보스턴 셀틱스", "los angeles lakers": "LA 레이커스",
    "la lakers": "LA 레이커스", "golden state warriors": "골든스테이트 워리어스",
    "denver nuggets": "덴버 너기츠", "milwaukee bucks": "밀워키 벅스",
    "dallas mavericks": "댈러스 매버릭스", "oklahoma city thunder": "오클라호마시티 썬더",
    "san antonio spurs": "샌안토니오 스퍼스", "houston rockets": "휴스턴 로키츠",
    "brooklyn nets": "브루클린 네츠", "new york knicks": "뉴욕 닉스",
    "miami heat": "마이애미 히트", "phoenix suns": "피닉스 선즈",
    "detroit pistons": "디트로이트 피스톤스", "charlotte hornets": "샬럿 호네츠",
    "washington wizards": "워싱턴 위저즈", "sacramento kings": "새크라멘토 킹스",
    "new orleans pelicans": "뉴올리언스 펠리컨스", "los angeles clippers": "LA 클리퍼스",
    "minnesota timberwolves": "미네소타 팀버울브스", "cleveland cavaliers": "클리블랜드 캐벌리어스",
    "philadelphia 76ers": "필라델피아 세븐티식서스", "indiana pacers": "인디애나 페이서스",
    "orlando magic": "올랜도 매직", "chicago bulls": "시카고 불스",
    "atlanta hawks": "애틀랜타 호크스", "toronto raptors": "토론토 랩터스",
    "memphis grizzlies": "멤피스 그리즐리스", "portland trail blazers": "포틀랜드 트레일블레이저스",
    "utah jazz": "유타 재즈",
    "coventry": "코번트리 시티", "coventry city": "코번트리 시티",
    "ipswich": "입스위치 타운", "ipswich town": "입스위치 타운",
    "nets": "브루클린 네츠", "thunder": "오클라호마시티 썬더",
    "pistons": "디트로이트 피스톤스", "nuggets": "덴버 너기츠",
    "hornets": "샬럿 호네츠", "wizards": "워싱턴 위저즈",
    "mavericks": "댈러스 매버릭스", "celtics": "보스턴 셀틱스",
    "bucks": "밀워키 벅스", "spurs": "샌안토니오 스퍼스",
    "kings": "새크라멘토 킹스", "pelicans": "뉴올리언스 펠리컨스",
    "cavaliers": "클리블랜드 캐벌리어스", "pacers": "인디애나 페이서스",
    "76ers": "필라델피아 세븐티식서스", "grizzlies": "멤피스 그리즐리스",
    "heat": "마이애미 히트", "hawks": "애틀랜타 호크스",
    "bulls": "시카고 불스", "knicks": "뉴욕 닉스",
    "rockets": "휴스턴 로키츠", "raptors": "토론토 랩터스",
    "suns": "피닉스 선즈", "clippers": "LA 클리퍼스",
    "lakers": "LA 레이커스", "warriors": "골든스테이트 워리어스",
    "timberwolves": "미네소타 팀버울브스", "magic": "올랜도 매직",
    "trail blazers": "포틀랜드 트레일블레이저스", "jazz": "유타 재즈",
}


def _has_hangul(text: str) -> bool:
    return bool(re.search(r"[가-힣]", str(text or "")))


def _localize_major_team_ko(name: str, sport_skin: str = "soccer") -> str:
    raw = str(name or "").strip()
    if not raw or _has_hangul(raw):
        return raw
    low = re.sub(r"\s+", " ", raw).strip().lower()
    if low in _MAJOR_TEAM_KO_FALLBACK:
        return _MAJOR_TEAM_KO_FALLBACK[low]
    try:
        from app import sportiq_lounge_router as slr
        fn = getattr(slr, "_localize_team_ko_v37", None)
        if callable(fn):
            sp = "basketball" if sport_skin == "basketball" else ("baseball" if sport_skin == "baseball" else "soccer")
            loc = str(fn(raw, sp) or "").strip()
            if loc:
                return loc
    except Exception:
        pass
    return raw


def classify_major_pro_short_league(
    league_raw: str = "",
    league_code: str = "",
    sport_raw: str = "",
    home: str = "",
    away: str = "",
    match_id: str = "",
) -> Optional[Tuple[str, int, str]]:
    """Return (canonical_league_label, tier_weight, sport_skin) if match belongs to a whitelisted
    major pro league for 3D Tactical Shorts; otherwise return None (filtering out NCAA / minor leagues)."""
    lg_r = str(league_raw or "").strip()
    lg_c = str(league_code or "").strip()
    mid_u = str(match_id or "").strip().upper()
    comb_u = f"{lg_r} {lg_c} {mid_u}".upper()

    for bad in _EXCLUDED_NON_MAJOR_TOKENS:
        if bad in comb_u:
            return None

    h_low = re.sub(r"\s+", " ", str(home or "")).strip().lower()
    a_low = re.sub(r"\s+", " ", str(away or "")).strip().lower()
    if h_low in _US_COLLEGE_TEAM_GUARD and a_low in _US_COLLEGE_TEAM_GUARD:
        return None

    for cand in (lg_c.upper(), lg_r.upper(), lg_r, lg_c):
        if not cand:
            continue
        if cand in MAJOR_PRO_LEAGUE_WHITELIST:
            return MAJOR_PRO_LEAGUE_WHITELIST[cand]
    return None


def _league_display_label(league: str) -> str:
    """Readable league badge for a short's headline: "SERIE A" -> "세리에 A", "WC" -> "월드컵".
    Unknown codes are shown as given rather than guessed."""
    lg = str(league or "").strip()
    hit = MAJOR_PRO_LEAGUE_WHITELIST.get(lg.upper()) or MAJOR_PRO_LEAGUE_WHITELIST.get(lg)
    return hit[0] if hit else lg


def is_major_pro_short_match(row: Dict[str, Any]) -> bool:
    if not isinstance(row, dict):
        return False
    h = str(row.get("home_team") or row.get("home") or "").strip()
    a = str(row.get("away_team") or row.get("away") or "").strip()
    if not (h and a) and row.get("matchup"):
        h, a = _split_matchup_teams(str(row.get("matchup") or ""))
    meta = classify_major_pro_short_league(
        league_raw=str(row.get("league") or ""),
        league_code=str(row.get("league_code") or ""),
        sport_raw=str(row.get("sport") or ""),
        home=h,
        away=a,
        match_id=str(row.get("match_key") or row.get("match_id") or row.get("id") or ""),
    )
    return meta is not None


def _collect_major_pro_candidates(limit: int = 16, include_rt_cache: bool = True) -> List[Dict[str, Any]]:
    raw_pool: List[Dict[str, Any]] = []
    try:
        from app import sportiq_pro_hub as ph
        raw_pool.extend(ph.list_persisted_matches(limit=160) or [])
    except Exception:
        pass

    # Supplement from cached today/tomorrow scoreboard-v30 if persisted DB lacks upcoming major pro matches
    if include_rt_cache:
        try:
            from app import sportiq_lounge_router as slr
            cache_dict = getattr(slr, "_RT_V4616_CACHE", None)
            if isinstance(cache_dict, dict):
                now_k = _now_kst()
                for off_i in (0, 1):
                    tk = now_k + timedelta(days=off_i)
                    ck = f"{off_i}:{tk.strftime('%Y%m%d')}"
                    ent = cache_dict.get(ck)
                    if ent and isinstance(ent[1], list):
                        for sb in ent[1]:
                            if not isinstance(sb, dict):
                                continue
                            raw_pool.append(
                                {
                                    "match_key": str(sb.get("id") or ""),
                                    "sport": str(sb.get("sport") or ""),
                                    "league": str(sb.get("league") or ""),
                                    "league_code": str(sb.get("league_code") or ""),
                                    "home_team": str(sb.get("home") or ""),
                                    "away_team": str(sb.get("away") or ""),
                                    "state": str(sb.get("state") or "pre"),
                                    "status_text": str(sb.get("status_badge") or ""),
                                    "home_score": "" if str(sb.get("state") or "") == "pre" else str(sb.get("home_score") if sb.get("home_score") is not None else ""),
                                    "away_score": "" if str(sb.get("state") or "") == "pre" else str(sb.get("away_score") if sb.get("away_score") is not None else ""),
                                    "kickoff_kst": str(sb.get("match_dt_kst") or sb.get("match_dt_full_kst") or ""),
                                    "canonical_path": "/matches",
                                }
                            )
        except Exception:
            pass

    seen_pairs: set = set()
    normalized: List[Dict[str, Any]] = []
    for m in raw_pool:
        if not isinstance(m, dict):
            continue
        h_raw = str(m.get("home_team") or m.get("home") or "").strip()
        a_raw = str(m.get("away_team") or m.get("away") or "").strip()
        if not (h_raw and a_raw):
            continue
        meta = classify_major_pro_short_league(
            league_raw=str(m.get("league") or ""),
            league_code=str(m.get("league_code") or ""),
            sport_raw=str(m.get("sport") or ""),
            home=h_raw,
            away=a_raw,
            match_id=str(m.get("match_key") or m.get("match_id") or m.get("id") or ""),
        )
        if meta is None:
            continue
        canon_lg, tier_w, skin = meta
        st = str(m.get("state") or "pre").strip().lower()
        if st not in ("pre", "in", "post"):
            st = "pre"
        h_ko = _localize_major_team_ko(h_raw, skin)
        a_ko = _localize_major_team_ko(a_raw, skin)
        pair_sig = (canon_lg, h_ko.lower(), a_ko.lower())
        if pair_sig in seen_pairs:
            continue
        seen_pairs.add(pair_sig)

        cp = dict(m)
        cp["league"] = canon_lg
        cp["sport"] = skin
        cp["home_team"] = h_ko
        cp["away_team"] = a_ko
        cp["state"] = st
        cp["_tier_weight"] = tier_w
        cp["_both_ko"] = 1 if (_has_hangul(h_ko) and _has_hangul(a_ko)) else 0
        normalized.append(cp)

    return normalized


def _load_real_soccer_matches(limit: int = 8, include_rt_cache: bool = True) -> List[Dict[str, Any]]:
    """Loads whitelisted major pro matches (EPL, UCL, LaLiga, SerieA, Bundesliga, Ligue1,
    K-League, NBA, WKBL, KBL, KBO, MLB, NPB) prioritized for pre-kickoff registration and Korean names."""
    candidates = _collect_major_pro_candidates(limit=max(limit * 3, 24), include_rt_cache=include_rt_cache)
    active = [m for m in candidates if m["state"] in ("pre", "in")]
    pool = active if active else candidates
    # Pre-kickoff ('pre') first so one-click bigmatch aligns with '킥오프 전 등록',
    # followed by both-Korean team names, higher league tier, and earliest kickoff.
    st_ord = {"pre": 0, "in": 1, "post": 2}
    pool.sort(
        key=lambda m: (
            st_ord.get(m["state"], 2),
            0 if m.get("_both_ko") else 1,
            -int(m.get("_tier_weight") or 0),
            str(m.get("kickoff_kst") or "99.99"),
        )
    )
    return pool[:limit]


_AI_DAILY_SEED_TEMPLATES: Dict[str, List[Tuple[str, str, str, str]]] = {
    "soccer": [
        ("wing_cross", "HOME", "우측 하프스페이스 오버래핑 후 고공 크로스로 선제골 공략", "측면 오버래핑 3D 크로스 공략전"),
        ("counter_through", "AWAY", "라인 올린 홈팀 뒷공간을 원터치 스루패스로 찌르는 고속 역습", "뒷공간 스루패스 한 방 역습 시나리오"),
        ("high_press", "HOME", "전방 3인 압박 트랩으로 상대 빌드업 차단 후 5초 내 피니시", "전방 압박 트랩 · 5초 컷백 피니시"),
    ],
    "basketball": [
        ("corner_three", "HOME", "탑 픽앤롤 스위칭 미스매치 공략 후 코너 3점슛 고각 포물선 마무리", "코너 3점슛 · 외곽 화력 공략전"),
        ("fastbreak_rim", "AWAY", "수비 리바운드 직후 빠른 속공 트랜지션 림어택으로 흐름 장악", "속공 트랜지션 · 림어택 시나리오"),
        ("pnr_drive", "HOME", "하이 스크린 픽앤롤 페인트존 돌파와 킥아웃 패스로 승부 결정", "탑 픽앤롤 · 페인트존 공략전"),
    ],
    "baseball": [
        ("fastball_slug", "HOME", "초구 직구 타이밍 완벽 포착! 외야 담장 넘기는 장타 포물선 공략", "직구 공략 · 외야 장타 시나리오"),
        ("slider_pitch", "AWAY", "바깥쪽 슬라이더 제구력 우위로 중심타선 삼진 행진 마운드 지배", "슬라이더 제구 · 마운드 공략전"),
        ("infield_liner", "HOME", "강습 라인드라이브 내야 관통 적시타로 초반 기선 제압", "라인드라이브 · 초반 득점 공략전"),
    ],
}


def _row_field(row: Any, key: str, default: Any = "") -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    try:
        val = row[key]
        return default if val is None else val
    except Exception:
        return default


def _is_legacy_non_major_ai_seed(row: Any) -> bool:
    """Returns True ONLY for AI-seeded rows belonging to non-whitelisted leagues (e.g. legacy NCAA /
    '해외축구' / NFL auto-seeds). Never flags human user posts (is_ai_seed == 0)."""
    author = str(_row_field(row, "author", "") or "").strip()
    is_ai = int(_row_field(row, "is_ai_seed", 0) or 0) == 1 or author in _AI_SEED_AUTHORS or author.startswith("SportIQ AI")
    if not is_ai:
        return False

    lg = str(_row_field(row, "league", "") or "").strip()
    h = str(_row_field(row, "home_team", "") or "").strip()
    a = str(_row_field(row, "away_team", "") or "").strip()
    mid = str(_row_field(row, "match_id", "") or "").strip()
    hl_u = str(_row_field(row, "headline", "") or "").upper()

    if "[해외축구]" in hl_u or "NCAA" in hl_u:
        return True
    meta = classify_major_pro_short_league(
        league_raw=lg,
        home=h,
        away=a,
        match_id=mid,
    )
    return meta is None


def _is_ai_seed_row(row: Any) -> bool:
    """True for any bot-made short (invented author, pick, votes and comments).
    These stay in the DB but are never listed, linked, ranked or put in the sitemap."""
    author = str(_row_field(row, "author", "") or "").strip()
    return int(_row_field(row, "is_ai_seed", 0) or 0) == 1 or author in _AI_SEED_AUTHORS or author.startswith("SportIQ AI")


def purge_legacy_non_major_ai_seeds() -> int:
    """Deletes legacy non-whitelisted (NCAA / '해외축구' / NFL etc.) AI-seeded rows and their danmaku
    from tactical_shorts so they never appear in the feed or sitemap-shorts.xml."""
    path = _db_path()
    with _db_conn(write=True) as conn:
        rows = conn.execute(
            """
            SELECT id, match_id, league, home_team, away_team, author, headline, is_ai_seed
            FROM tactical_shorts
            WHERE is_ai_seed = 1 OR author LIKE 'SportIQ AI%'
            """
        ).fetchall()
        bad_ids = [int(r["id"]) for r in rows if _is_legacy_non_major_ai_seed(r)]
        if not bad_ids:
            return 0
        ph = ",".join("?" for _ in bad_ids)
        conn.execute(f"DELETE FROM tactical_short_danmaku WHERE short_id IN ({ph})", bad_ids)
        conn.execute(f"DELETE FROM tactical_shorts WHERE id IN ({ph})", bad_ids)

    stale_keys = [k for k in _TODAY_MAJOR_SEED_OK if isinstance(k, tuple) and k[0] == path]
    for k in stale_keys:
        _TODAY_MAJOR_SEED_OK.discard(k)
    return len(bad_ids)


_SOCCER_TEMPLATE_MARKERS = (
    "오버래핑",
    "크로스",
    "컷백",
    "스루패스",
    "뒷공간",
    "전방 3인 압박",
    "전방 압박 트랩",
    "빌드업 차단",
)


def reconcile_mismatched_sport_skins() -> int:
    """Idempotently reconciles any tactical_shorts rows whose stored 3D sport_skin or tactic_pattern
    conflicts with their league's canonical sport (e.g. NBA/WKBL/KBL stored with soccer pitch or
    KBO/MLB/NPB stored with soccer pitch). Preserves user text on non-AI posts."""
    repaired = 0
    with _db_conn(write=True) as conn:
        rows = conn.execute("SELECT * FROM tactical_shorts ORDER BY id ASC").fetchall()
        for r in rows:
            sid = int(r["id"])
            lg = str(r["league"] or "EPL").strip()
            expected_skin = detect_sport_skin(lg)
            valid_pats = SPORT_PATTERNS.get(expected_skin, SPORT_PATTERNS["soccer"])
            cur_pat = str(r["tactic_pattern"] or "").strip().lower()
            try:
                cur_kf = json.loads(r["keyframes_json"] or "{}")
            except Exception:
                cur_kf = {}
            cur_skin = str((cur_kf or {}).get("sport_skin") or "").strip().lower()

            if cur_pat in valid_pats and cur_skin == expected_skin:
                continue

            h_t = str(r["home_team"] or "").strip()
            a_t = str(r["away_team"] or "").strip()
            pick_dir = str(r["pick_direction"] or "HOME").strip().upper()
            if pick_dir not in ALLOWED_PICKS:
                pick_dir = "HOME"
            author = str(r["author"] or "").strip()
            is_ai = int(r["is_ai_seed"] or 0) == 1 or author in _AI_SEED_AUTHORS or author.startswith("SportIQ AI")
            one_liner = str(r["one_liner"] or "")
            headline = str(r["headline"] or "")
            counter_liner = str(r["counter_liner"] or "")
            has_counter = bool(counter_liner.strip())

            new_one_liner = one_liner
            new_headline = headline
            new_counter_liner = counter_liner

            if is_ai:
                templates = _AI_DAILY_SEED_TEMPLATES.get(expected_skin, _AI_DAILY_SEED_TEMPLATES["soccer"])
                tpl_pat, _tpl_dir, tpl_liner, tpl_hline = templates[sid % len(templates)]
                new_pat = cur_pat if cur_pat in valid_pats else tpl_pat
                if expected_skin != "soccer" and any(m in (one_liner + " " + headline) for m in _SOCCER_TEMPLATE_MARKERS):
                    new_one_liner = tpl_liner
                    new_headline = f"[{lg}] {h_t} vs {a_t} · {tpl_hline}"
                if has_counter and expected_skin != "soccer" and any(m in counter_liner for m in ("미드필더", "역습 꽂는다", "반대편으로")):
                    if expected_skin == "basketball":
                        new_counter_liner = f"{h_t} 외곽 수비 스위치 후 스틸 속공 덩크로 즉시 반격한다"
                    elif expected_skin == "baseball":
                        new_counter_liner = f"{h_t} 내야 수비 시프트와 병살 처리로 득점권 위기를 끊어낸다"
                kf = generate_tactical_keyframes(
                    h_t,
                    a_t,
                    pick_dir,
                    new_pat,
                    counter_enabled=has_counter,
                    league=lg,
                )
            else:
                kf = build_tactic_vector(
                    f"{headline} {one_liner}",
                    h_t,
                    a_t,
                    pick_dir,
                    league=lg,
                    pattern=(cur_pat if cur_pat in valid_pats else ""),
                    counter_enabled=has_counter,
                )
                new_pat = str(kf.get("pattern") or valid_pats[0])

            new_ckf_json = json.dumps(kf["counter"], ensure_ascii=False) if has_counter else ""
            conn.execute(
                """
                UPDATE tactical_shorts
                SET tactic_pattern = ?,
                    one_liner = ?,
                    headline = ?,
                    counter_liner = ?,
                    keyframes_json = ?,
                    counter_keyframes_json = ?
                WHERE id = ?
                """,
                (
                    new_pat,
                    new_one_liner,
                    new_headline,
                    new_counter_liner,
                    json.dumps(kf, ensure_ascii=False),
                    new_ckf_json,
                    sid,
                ),
            )
            if is_ai and expected_skin in ("basketball", "baseball"):
                new_dm = (
                    f"{h_t} 3D 코트 전개 궤적 진짜 실전 같다 🔥"
                    if expected_skin == "basketball"
                    else f"{h_t} 3D 타구 포물선 시뮬레이션 깔끔하네 🔥"
                )
                conn.execute(
                    """
                    UPDATE tactical_short_danmaku
                    SET message = ?
                    WHERE short_id = ? AND message LIKE '%측면 전개 궤적 진짜 실전 같다%'
                    """,
                    (new_dm, sid),
                )
            repaired += 1
    return repaired


def _insert_real_match_ai_seed(
    conn: sqlite3.Connection,
    m: Dict[str, Any],
    idx: int,
    now_iso: str,
    future_ko: str,
) -> Optional[int]:
    mk = str(m.get("match_key") or m.get("match_id") or "").strip()
    h_t = str(m.get("home_team") or "").strip()
    a_t = str(m.get("away_team") or "").strip()
    if not mk or not h_t or not a_t:
        return None
    lg = str(m.get("league") or "EPL").strip()
    skin = str(m.get("sport") or detect_sport_skin(lg)).strip().lower()
    if skin not in _AI_DAILY_SEED_TEMPLATES:
        skin = detect_sport_skin(lg, skin)
    templates = _AI_DAILY_SEED_TEMPLATES.get(skin, _AI_DAILY_SEED_TEMPLATES["soccer"])
    pat, pdir, liner, hline_suffix = templates[idx % len(templates)]
    ko_str = str(m.get("kickoff_kst") or future_ko)
    kf = generate_tactical_keyframes(h_t, a_t, pdir, pat, counter_enabled=(idx == 1), league=lg)
    c_au = "전술반박러" if idx == 1 else ""
    if idx == 1:
        if skin == "basketball":
            c_ln = f"{h_t} 외곽 수비 스위치 후 스틸 속공 덩크로 즉시 반격한다"
        elif skin == "baseball":
            c_ln = f"{h_t} 내야 수비 시프트와 병살 처리로 득점권 위기를 끊어낸다"
        else:
            c_ln = f"{h_t} 수비형 미드필더가 1.8초 컷트 후 반대편으로 즉시 역습 꽂는다"
    else:
        c_ln = ""
    cur = conn.execute(
        """
        INSERT INTO tactical_shorts (
            match_id, league, home_team, away_team, kickoff_at,
            author, pick_direction, one_liner, headline, tactic_pattern,
            keyframes_json, counter_author, counter_liner, counter_keyframes_json,
            agree_votes, disagree_votes, fire_count, clown_count,
            status, final_score, points_awarded, is_ai_seed, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'LIVE', '', 0, 1, ?)
        """,
        (
            mk, lg, h_t, a_t, ko_str,
            "SportIQ AI 전술봇", pdir, liner, f"[{lg}] {h_t} vs {a_t} · {hline_suffix}", pat,
            json.dumps(kf, ensure_ascii=False), c_au, c_ln,
            json.dumps(kf["counter"], ensure_ascii=False) if c_ln else "",
            14 + idx * 5, 8 + idx * 3, 21 + idx * 7, 4 + idx * 2, now_iso,
        ),
    )
    sid = int(cur.lastrowid)
    dm_first = (
        f"{h_t} 3D 코트 전개 궤적 진짜 실전 같다 🔥"
        if skin == "basketball"
        else (f"{h_t} 3D 타구 포물선 시뮬레이션 깔끔하네 🔥" if skin == "baseball" else f"{h_t} 측면 전개 궤적 진짜 실전 같다 🔥")
    )
    conn.executemany(
        "INSERT INTO tactical_short_danmaku (short_id, author, message, color, created_at) VALUES (?, ?, ?, ?, ?)",
        [
            (sid, "북런던전술가", dm_first, "#8ec0ff", now_iso),
            (sid, "축덕관중", "1.8초 인터셉트 반박 모드 켜니까 소름 ㅋㅋ", "#ffd166", now_iso),
        ],
    )
    return sid


def ensure_today_major_pro_ai_seed(allow_curated_fallback: bool = True) -> int:
    """Guarantees at least 1 today-dated LIVE Korean-localized major pro big-match AI seed exists
    so the #1 slot in the center feed is never empty or stale after purging legacy NCAA seeds."""
    _ensure_ready()
    path = _db_path()
    now_k = _now_kst()
    today_str = now_k.strftime("%Y-%m-%d")
    cache_key = (path, today_str)
    if cache_key in _TODAY_MAJOR_SEED_OK:
        return 0

    now_iso = now_k.isoformat(timespec="seconds")
    future_ko = (now_k + timedelta(hours=4)).isoformat(timespec="seconds")
    inserted_ids: List[int] = []

    with _db_conn(write=True) as conn:
        today_rows = conn.execute(
            """
            SELECT id, match_id, league, home_team, away_team, author, headline, is_ai_seed, status
            FROM tactical_shorts
            WHERE status = 'LIVE' AND is_ai_seed = 1 AND substr(created_at, 1, 10) = ?
            ORDER BY id DESC
            """,
            (today_str,),
        ).fetchall()
        has_today_ko_major = any(
            (not _is_legacy_non_major_ai_seed(r))
            and _has_hangul(str(r["home_team"] or ""))
            and _has_hangul(str(r["away_team"] or ""))
            for r in today_rows
        )
        if has_today_ko_major:
            _TODAY_MAJOR_SEED_OK.add(cache_key)
            return 0

        existing_today_mids = {str(r["match_id"]) for r in today_rows}
        existing_all_ai_mids = {
            str(r["match_id"])
            for r in conn.execute("SELECT match_id FROM tactical_shorts WHERE is_ai_seed = 1").fetchall()
        }
        candidates = _load_real_soccer_matches(limit=6, include_rt_cache=True)
        ko_candidates = [m for m in candidates if m.get("_both_ko")]
        pick_pool = ko_candidates if ko_candidates else candidates

        for idx, m in enumerate(pick_pool):
            if len(inserted_ids) >= 2:
                break
            mk = str(m.get("match_key") or "").strip()
            if not mk or mk in existing_today_mids or mk in existing_all_ai_mids:
                continue
            sid = _insert_real_match_ai_seed(conn, m, idx, now_iso, future_ko)
            if sid is not None:
                inserted_ids.append(sid)
                existing_today_mids.add(mk)
                existing_all_ai_mids.add(mk)

        if not inserted_ids and allow_curated_fallback:
            curated_daily = [
                {
                    "match_key": f"seed:daily:{today_str}:nba:celtics-lakers",
                    "league": "NBA",
                    "sport": "basketball",
                    "home_team": "보스턴 셀틱스",
                    "away_team": "LA 레이커스",
                    "kickoff_kst": future_ko,
                },
                {
                    "match_key": f"seed:daily:{today_str}:epl:arsenal-chelsea",
                    "league": "EPL",
                    "sport": "soccer",
                    "home_team": "아스널",
                    "away_team": "첼시",
                    "kickoff_kst": future_ko,
                },
            ]
            for idx, cm in enumerate(curated_daily):
                if cm["match_key"] in existing_today_mids:
                    continue
                sid = _insert_real_match_ai_seed(conn, cm, idx, now_iso, future_ko)
                if sid is not None:
                    inserted_ids.append(sid)
                    break

    if inserted_ids:
        _TODAY_MAJOR_SEED_OK.add(cache_key)
        _notify_indexnow_async(
            [f"{SITE}/shorts/{sid}" for sid in inserted_ids]
            + [f"{SITE}/shorts", f"{SITE}/sitemap-shorts.xml"]
        )
    return len(inserted_ids)


def seed_daily_ai_shorts() -> int:
    """Seeds AI tactical sandbag cards from real big matches; guarantees at least 3 cards via fallback."""
    now_k = _now_kst()
    now_iso = now_k.isoformat(timespec="seconds")
    future_ko_1 = (now_k + timedelta(hours=3)).isoformat(timespec="seconds")
    future_ko_2 = (now_k + timedelta(hours=5)).isoformat(timespec="seconds")
    future_ko_3 = (now_k + timedelta(hours=7)).isoformat(timespec="seconds")
    past_ko = (now_k - timedelta(hours=14)).isoformat(timespec="seconds")

    inserted = 0
    real_matches = _load_real_soccer_matches(limit=4, include_rt_cache=False)

    with _db_conn(write=True) as conn:
        existing_mids = {
            str(r["match_id"])
            for r in conn.execute("SELECT match_id FROM tactical_shorts WHERE is_ai_seed = 1").fetchall()
        }
        total_existing = int(conn.execute("SELECT COUNT(*) FROM tactical_shorts").fetchone()[0])

        # 1. Auto-seed from today's real major pro matches (sport-aware, if not yet seeded)
        for idx, m in enumerate(real_matches[:3]):
            mk = str(m.get("match_key") or "").strip()
            if not mk or mk in existing_mids:
                continue
            sid = _insert_real_match_ai_seed(conn, m, idx, now_iso, future_ko_1)
            if sid is not None:
                existing_mids.add(mk)
                inserted += 1
                total_existing += 1

        # 2. Fallback seeds so at least 3 rich cards (plus 성지/박제 showcase) always appear
        if total_existing < 3:
            fallback_cards = [
                {
                    "match_id": "seed:epl:arsenal-chelsea",
                    "league": "EPL",
                    "home_team": "아스널",
                    "away_team": "첼시",
                    "kickoff_at": future_ko_1,
                    "author": "북런던전술가",
                    "pick_direction": "HOME",
                    "one_liner": "우측 윙어 오버래핑 후 파포스트 고공 크로스로 첼시 좌측 뒷공간을 무너뜨린다",
                    "headline": "[EPL] 아스널 vs 첼시 · 우측 오버래핑 3D 크로스 공략",
                    "tactic_pattern": "wing_cross",
                    "counter_author": "스탬포드역습러",
                    "counter_liner": "1.8초 지점 중원 인터셉트 후 원터치 롱패스로 아스널 뒷공간 역습 골!",
                    "agree_votes": 68,
                    "disagree_votes": 32,
                    "fire_count": 94,
                    "clown_count": 11,
                    "status": "LIVE",
                    "final_score": "",
                    "danmaku": [
                        ("구너스", "아스널 우측 삼각 전개 각도 완벽하네 🔥", "#8ec0ff"),
                        ("블루스팬", "반박 역습 인터셉트 꽂히는 거 봐라 ⚡", "#fda4af"),
                        ("전술매니아", "38도 중계 카메라로 보니까 공간이 한눈에 들어옴", "#ffd166"),
                    ],
                },
                {
                    "match_id": "seed:ucl:liverpool-realmadrid",
                    "league": "UCL",
                    "home_team": "리버풀",
                    "away_team": "레알 마드리드",
                    "kickoff_at": future_ko_2,
                    "author": "안필드프레싱",
                    "pick_direction": "HOME",
                    "one_liner": "전방 3인 압박 트랩으로 중원 빌드업 차단 직후 5초 만에 박스 컷백 마무리",
                    "headline": "[UCL] 리버풀 vs 레알 마드리드 · 전방 압박 트랩 5초 피니시",
                    "tactic_pattern": "high_press",
                    "counter_author": "",
                    "counter_liner": "",
                    "agree_votes": 54,
                    "disagree_votes": 46,
                    "fire_count": 77,
                    "clown_count": 15,
                    "status": "LIVE",
                    "final_score": "",
                    "danmaku": [
                        ("콥등이", "안필드 야간 조명 아래 압박 시뮬레이션 찢었다", "#4ade80"),
                        ("마드리디스타", "반박하기 눌러서 역습 모드 걸어본다 ⚡", "#ffd166"),
                    ],
                },
                {
                    "match_id": "seed:kleague:ulsan-jeonbuk",
                    "league": "KLEAGUE",
                    "home_team": "울산 HD",
                    "away_team": "전북 현대",
                    "kickoff_at": future_ko_3,
                    "author": "문수전술실",
                    "pick_direction": "HOME",
                    "one_liner": "하프스페이스 2선 침투 후 엔드라인 컷백으로 페널티 아크 논스톱 슈팅 완성",
                    "headline": "[K리그1] 울산 HD vs 전북 현대 · 하프스페이스 컷백 피니시",
                    "tactic_pattern": "halfspace_cutback",
                    "counter_author": "",
                    "counter_liner": "",
                    "agree_votes": 41,
                    "disagree_votes": 29,
                    "fire_count": 53,
                    "clown_count": 8,
                    "status": "LIVE",
                    "final_score": "",
                    "danmaku": [
                        ("현대가가즈아", "현대가 더비 하프스페이스 침투 정확하네!", "#8ec0ff"),
                        ("전주성", "이거 역습 스루로 반박 걸어야지 ㅋㅋ", "#4ade80"),
                    ],
                },
                {
                    "match_id": "seed:epl:mancity-tottenham-ft",
                    "league": "EPL",
                    "home_team": "맨체스터 시티",
                    "away_team": "토트넘",
                    "kickoff_at": past_ko,
                    "author": "에티하드마에스트로",
                    "pick_direction": "HOME",
                    "one_liner": "좌측 하프스페이스 삼각 패스 후 컷백 논스톱 슈팅으로 2-1 홈 승리 적중",
                    "headline": "[EPL] 맨체스터 시티 vs 토트넘 · 하프스페이스 컷백 성지 등극",
                    "tactic_pattern": "halfspace_cutback",
                    "counter_author": "",
                    "counter_liner": "",
                    "agree_votes": 112,
                    "disagree_votes": 19,
                    "fire_count": 184,
                    "clown_count": 3,
                    "status": "HOLY_LAND",
                    "final_score": "2 : 1",
                    "danmaku": [
                        ("성지순례", "👑 성지순례 왔습니다 +100P 축하!", "#ffd166"),
                        ("데이터팬", "실제 득점 루트랑 똑같아서 소름 돋음", "#4ade80"),
                    ],
                },
                {
                    "match_id": "seed:seriea:juventus-inter-ft",
                    "league": "SERIEA",
                    "home_team": "유벤투스",
                    "away_team": "인터 밀란",
                    "kickoff_at": past_ko,
                    "author": "토리노역습장인",
                    "pick_direction": "HOME",
                    "one_liner": "라인 끌어올린 인테르 뒷공간을 롱 스루패스로 공략해 홈승 예상했으나 파훼",
                    "headline": "[세리에 A] 유벤투스 vs 인터 밀란 · 뒷공간 역습 전술 파훼 박제",
                    "tactic_pattern": "counter_through",
                    "counter_author": "네라주리수비벽",
                    "counter_liner": "1.8초 중원 차단 후 원정 역습으로 완벽 파훼 완료",
                    "agree_votes": 27,
                    "disagree_votes": 83,
                    "fire_count": 19,
                    "clown_count": 142,
                    "status": "STUFFED",
                    "final_score": "0 : 2",
                    "danmaku": [
                        ("박제구경", "🤡 박제 놀이터 명전 입성 ㅋㅋㅋ", "#fda4af"),
                        ("세리에팬", "반박 역습이 그대로 들어맞았네 ⚡", "#ffd166"),
                    ],
                },
                {
                    "match_id": "seed:nba:celtics-lakers",
                    "league": "NBA",
                    "home_team": "보스턴 셀틱스",
                    "away_team": "LA 레이커스",
                    "kickoff_at": future_ko_2,
                    "author": "보스턴하드우드",
                    "pick_direction": "HOME",
                    "one_liner": "탑 픽앤롤 돌파 후 코너 3점슛 고각 포물선으로 레이커스 외곽 수비 무너뜨린다",
                    "headline": "[NBA] 보스턴 셀틱스 vs LA 레이커스 · 코너 3점슛 고각 포물선 공략",
                    "tactic_pattern": "corner_three",
                    "counter_author": "",
                    "counter_liner": "",
                    "agree_votes": 61,
                    "disagree_votes": 39,
                    "fire_count": 88,
                    "clown_count": 7,
                    "status": "LIVE",
                    "final_score": "",
                    "danmaku": [
                        ("NBA매니아", "하드우드 3점 아크 고각 포물선 미쳤다 🏀", "#ffd166"),
                        ("레이커스팬", "스틸 속공 덩크로 바로 반박 걸어야지 ⚡", "#8ec0ff"),
                    ],
                },
                {
                    "match_id": "seed:kbo:lg-kia",
                    "league": "KBO",
                    "home_team": "LG 트윈스",
                    "away_team": "KIA 타이거즈",
                    "kickoff_at": future_ko_3,
                    "author": "잠실타격코치",
                    "pick_direction": "HOME",
                    "one_liner": "초구 직구 타이밍 완벽 포착! 우중간 담장 넘기는 외야 장타 포물선으로 기선 제압",
                    "headline": "[KBO] LG 트윈스 vs KIA 타이거즈 · 직구 공략 외야 장타 포물선",
                    "tactic_pattern": "fastball_slug",
                    "counter_author": "",
                    "counter_liner": "",
                    "agree_votes": 52,
                    "disagree_votes": 48,
                    "fire_count": 74,
                    "clown_count": 9,
                    "status": "LIVE",
                    "final_score": "",
                    "danmaku": [
                        ("잠실직관러", "내야 다이아몬드랑 마운드 3D 스킨 진짜 깔끔하네 ⚾", "#8ec0ff"),
                        ("호랑이군단", "호수비 병살로 반박 모드 가자!", "#fda4af"),
                    ],
                },
            ]
            for fc in fallback_cards:
                if fc["match_id"] in existing_mids:
                    continue
                kf = generate_tactical_keyframes(
                    fc["home_team"],
                    fc["away_team"],
                    fc["pick_direction"],
                    fc["tactic_pattern"],
                    counter_enabled=bool(fc["counter_liner"]),
                    league=fc["league"],
                )
                cur = conn.execute(
                    """
                    INSERT INTO tactical_shorts (
                        match_id, league, home_team, away_team, kickoff_at,
                        author, pick_direction, one_liner, headline, tactic_pattern,
                        keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                        agree_votes, disagree_votes, fire_count, clown_count,
                        status, final_score, points_awarded, is_ai_seed, created_at, settled_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        fc["match_id"], fc["league"], fc["home_team"], fc["away_team"], fc["kickoff_at"],
                        fc["author"], fc["pick_direction"], fc["one_liner"], fc["headline"], fc["tactic_pattern"],
                        json.dumps(kf, ensure_ascii=False), fc["counter_author"], fc["counter_liner"],
                        json.dumps(kf["counter"], ensure_ascii=False) if fc["counter_liner"] else "",
                        fc["agree_votes"], fc["disagree_votes"], fc["fire_count"], fc["clown_count"],
                        fc["status"], fc["final_score"], 1 if fc["status"] == "HOLY_LAND" else 0,
                        now_iso, now_iso if fc["status"] != "LIVE" else "",
                    ),
                )
                sid = int(cur.lastrowid)
                conn.executemany(
                    "INSERT INTO tactical_short_danmaku (short_id, author, message, color, created_at) VALUES (?, ?, ?, ?, ?)",
                    [(sid, a, m, c, now_iso) for a, m, c in fc["danmaku"]],
                )
                inserted += 1
    return inserted


def _split_matchup_teams(matchup: str) -> Tuple[str, str]:
    txt = (matchup or "").strip()
    for sep in (" vs ", " VS ", " v ", " - "):
        if sep in txt:
            parts = txt.split(sep, 1)
            return parts[0].strip(), parts[1].strip()
    return txt or "홈팀", "원정팀"


def seed_auto_analyst_ai_shorts(
    top_matches: List[Dict[str, Any]],
    today_kst: str = "",
    limit: int = 5,
) -> Dict[str, Any]:
    """00:00 KST global TOP-20 hook: seeds up to 5 provocative AI sandbag tactical shorts
    without duplicates for (match_id, today_kst) and pings IndexNow asynchronously."""
    _ensure_ready()
    if not top_matches:
        return {"ok": True, "inserted_count": 0, "inserted_ids": []}

    now_k = _now_kst()
    day_str = (today_kst or now_k.strftime("%Y-%m-%d")).strip()[:10]
    now_iso = now_k.isoformat(timespec="seconds")
    future_ko = (now_k + timedelta(hours=12)).isoformat(timespec="seconds")
    cap = max(1, min(5, int(limit or 5)))

    provocative_liners = {
        "soccer": [
            "라인 올린 수비 뒷공간, 전반 30분 안에 측면 오버래핑 크로스로 뚫린다! 반박 가능?",
            "전방 압박 트랩 걸리면 빌드업 바로 터진다! 5초 내 컷백 선제골 장담, 반박해 봐!",
            "중원 원터치 스루패스 한 방에 수비 라인 붕괴 각! 오늘 승부 여기서 갈린다!",
        ],
        "basketball": [
            "탑 픽앤롤 스위칭 미스매치 공략! 코너 3점 폭격으로 4쿼터 승부 가른다! 반박 가능?",
            "수비 리바운드 직후 속공 림어택 트랜지션 못 막는다! 오늘 외곽 화력 압도 각!",
        ],
        "baseball": [
            "초구 직구 타이밍 완벽 포착! 외야 담장 넘기는 장타로 선발 일찍 강판시킨다! 반박 가능?",
            "바깥쪽 슬라이더 제구력 완승! 중심타선 삼진 행진으로 마운드 지배 각!",
        ],
    }

    eligible_top = [row for row in top_matches if is_major_pro_short_match(row)]
    inserted_ids: List[int] = []
    with _db_conn(write=True) as conn:
        for idx, row in enumerate(eligible_top[:cap]):
            raw_mk = str(row.get("match_key") or row.get("match_id") or "").strip()
            h_team = str(row.get("home_team") or "").strip()
            a_team = str(row.get("away_team") or "").strip()
            if not (h_team and a_team):
                h_team, a_team = _split_matchup_teams(str(row.get("matchup") or ""))
            league_raw = str(row.get("league") or "EPL").strip()
            sport_raw = str(row.get("sport") or "").strip()
            meta = classify_major_pro_short_league(
                league_raw=league_raw,
                league_code=str(row.get("league_code") or ""),
                sport_raw=sport_raw,
                home=h_team,
                away=a_team,
                match_id=raw_mk,
            )
            league = (meta[0] if meta else league_raw.upper())[:24]
            skin = meta[2] if meta else detect_sport_skin(league, sport_raw)
            h_team = _localize_major_team_ko(h_team, skin)
            a_team = _localize_major_team_ko(a_team, skin)
            if not raw_mk:
                sig = f"{day_str}|{league}|{h_team}|{a_team}"
                raw_mk = f"auto:{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:12]}"

            # Deduplicate by (match_id + today_kst date) among AI seeds
            dup = conn.execute(
                """
                SELECT id FROM tactical_shorts
                WHERE is_ai_seed = 1 AND match_id = ? AND substr(created_at, 1, 10) = ?
                LIMIT 1
                """,
                (raw_mk, day_str),
            ).fetchone()
            if dup:
                continue

            liners = provocative_liners.get(skin, provocative_liners["soccer"])
            one_liner = liners[idx % len(liners)]
            pick_dir = "HOME" if idx % 2 == 0 else "AWAY"
            kf = build_tactic_vector(
                one_liner,
                h_team,
                a_team,
                pick_dir,
                league=league,
                sport=sport_raw,
                counter_enabled=False,
            )
            pat = kf["pattern"]
            headline = f"[{league} AI 샌드백] {h_team} vs {a_team} · {kf['pattern_label']} ({ALLOWED_PICKS[pick_dir]})"
            cur = conn.execute(
                """
                INSERT INTO tactical_shorts (
                    match_id, league, home_team, away_team, kickoff_at,
                    author, pick_direction, one_liner, headline, tactic_pattern,
                    keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                    agree_votes, disagree_votes, fire_count, clown_count,
                    status, final_score, points_awarded, is_ai_seed, created_at
                ) VALUES (?, ?, ?, ?, ?, 'SportIQ AI 샌드백봇', ?, ?, ?, ?, ?, '', '', '', 9, 7, 12, 3, 'LIVE', '', 0, 1, ?)
                """,
                (
                    raw_mk, league, h_team, a_team, future_ko,
                    pick_dir, one_liner, headline, pat,
                    json.dumps(kf, ensure_ascii=False), now_iso,
                ),
            )
            sid = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO tactical_short_danmaku (short_id, author, message, color, created_at) VALUES (?, ?, ?, ?, ?)",
                (sid, "AI샌드백봇", f"🤖 00:00 빅매치 도발 픽! {h_team} vs {a_team} 반박 대환영 ⚡", "#ffd166", now_iso),
            )
            inserted_ids.append(sid)
    # Bot shorts are hidden from every public page, so search engines are not pinged for them.

    return {
        "ok": True,
        "today_kst": day_str,
        "inserted_count": len(inserted_ids),
        "inserted_ids": inserted_ids,
    }


def _row_to_short_dict(row: sqlite3.Row, danmaku_list: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    d = dict(row)
    lg = str(d.get("league") or "EPL")
    expected_skin = detect_sport_skin(lg)
    valid_pats = SPORT_PATTERNS.get(expected_skin, SPORT_PATTERNS["soccer"])
    pat = str(d.get("tactic_pattern") or "").strip().lower()
    has_counter = bool(str(d.get("counter_liner") or "").strip())
    try:
        kf = json.loads(d.get("keyframes_json") or "{}")
    except Exception:
        kf = {}
    cur_skin = str((kf or {}).get("sport_skin") or "").strip().lower() if isinstance(kf, dict) else ""
    if (not isinstance(kf, dict)) or (not kf) or (cur_skin != expected_skin) or (pat not in valid_pats):
        kf = build_tactic_vector(
            f"{d.get('headline') or ''} {d.get('one_liner') or ''}",
            str(d["home_team"]),
            str(d["away_team"]),
            str(d["pick_direction"]),
            league=lg,
            pattern=(pat if pat in valid_pats else ""),
            counter_enabled=has_counter,
        )
        pat = str(kf.get("pattern") or valid_pats[0])
        ckf = kf.get("counter") if has_counter else None
    else:
        try:
            ckf = json.loads(d.get("counter_keyframes_json") or "{}") if d.get("counter_keyframes_json") else None
        except Exception:
            ckf = None
    agree = int(d.get("agree_votes") or 0)
    disagree = int(d.get("disagree_votes") or 0)
    tot = agree + disagree
    agree_pct = round((agree * 100.0) / tot, 1) if tot > 0 else 50.0
    disagree_pct = round(100.0 - agree_pct, 1) if tot > 0 else 50.0
    return {
        "id": int(d["id"]),
        "match_id": str(d["match_id"]),
        "league": lg,
        "sport_skin": expected_skin,
        "home_team": str(d["home_team"]),
        "away_team": str(d["away_team"]),
        "kickoff_at": str(d.get("kickoff_at") or ""),
        "is_ai_seed": int(d.get("is_ai_seed") or 0),
        "author": str(d["author"]),
        "pick_direction": str(d["pick_direction"]),
        "pick_label": ALLOWED_PICKS.get(str(d["pick_direction"]).upper(), str(d["pick_direction"])),
        "one_liner": str(d["one_liner"]),
        "headline": str(d["headline"]),
        "tactic_pattern": pat,
        "pattern_label": ALLOWED_PATTERNS.get(pat, pat),
        "keyframes": kf,
        "counter_author": str(d.get("counter_author") or ""),
        "counter_liner": str(d.get("counter_liner") or ""),
        "counter_keyframes": ckf,
        "has_counter": has_counter,
        "agree_votes": agree,
        "disagree_votes": disagree,
        "agree_pct": agree_pct,
        "disagree_pct": disagree_pct,
        "fire_count": int(d.get("fire_count") or 0),
        "clown_count": int(d.get("clown_count") or 0),
        "status": str(d.get("status") or "LIVE").upper(),
        "final_score": str(d.get("final_score") or ""),
        "points_awarded": int(d.get("points_awarded") or 0),
        "created_at": str(d.get("created_at") or ""),
        "settled_at": str(d.get("settled_at") or ""),
        "url": f"/shorts/{int(d['id'])}",
        "canonical_url": f"{SITE}/shorts/{int(d['id'])}",
        "danmaku": danmaku_list if danmaku_list is not None else [],
    }


def _battle_heat_score(item: Dict[str, Any]) -> float:
    agree = int(item.get("agree_votes") or 0)
    disagree = int(item.get("disagree_votes") or 0)
    total = agree + disagree
    agree_pct = float(item.get("agree_pct") if item.get("agree_pct") is not None else 50.0)
    closeness = max(0.25, 1.25 - abs(agree_pct - 50.0) / 50.0)
    counter_bonus = 35.0 if item.get("has_counter") else 0.0
    return total * closeness + counter_bonus


def list_tactical_shorts(status: str = "ALL", limit: int = 30) -> List[Dict[str, Any]]:
    _ensure_ready()
    st = (status or "ALL").strip().upper()
    lim = max(1, min(60, int(limit or 30)))
    fetch_lim = min(200, max(lim * 2, lim + 25))
    with _db_conn(write=False) as conn:
        if st in ("LIVE", "HOLY_LAND", "STUFFED"):
            raw_rows = conn.execute(
                "SELECT * FROM tactical_shorts WHERE status = ? ORDER BY id DESC LIMIT ?",
                (st, fetch_lim),
            ).fetchall()
        elif st == "BATTLE":
            raw_rows = conn.execute(
                "SELECT * FROM tactical_shorts WHERE status = 'LIVE' ORDER BY id DESC LIMIT 120",
            ).fetchall()
        else:
            raw_rows = conn.execute(
                "SELECT * FROM tactical_shorts ORDER BY CASE status WHEN 'LIVE' THEN 0 WHEN 'HOLY_LAND' THEN 1 ELSE 2 END, id DESC LIMIT ?",
                (fetch_lim,),
            ).fetchall()
        rows = [r for r in raw_rows if not _is_ai_seed_row(r)]
        if st != "BATTLE":
            rows = rows[:lim]
        sids = [int(r["id"]) for r in rows]
        dm_map: Dict[int, List[Dict[str, Any]]] = {sid: [] for sid in sids}
        if sids:
            ph = ",".join("?" for _ in sids)
            drows = conn.execute(
                f"SELECT id, short_id, author, message, color, created_at FROM tactical_short_danmaku "
                f"WHERE short_id IN ({ph}) ORDER BY id DESC LIMIT 200",
                sids,
            ).fetchall()
            for dr in drows:
                sid = int(dr["short_id"])
                if len(dm_map.get(sid, [])) < 15:
                    dm_map.setdefault(sid, []).append(
                        {
                            "id": int(dr["id"]),
                            "author": str(dr["author"]),
                            "message": str(dr["message"]),
                            "color": str(dr["color"] or "#8ec0ff"),
                            "created_at": str(dr["created_at"] or ""),
                        }
                    )
    items = [_row_to_short_dict(r, dm_map.get(int(r["id"]), [])) for r in rows]
    if st == "BATTLE":
        items.sort(key=_battle_heat_score, reverse=True)
        items = items[:lim]
    return items


def get_tactical_short(short_id: int, include_ai: bool = False) -> Optional[Dict[str, Any]]:
    """Public lookup hides bot shorts; include_ai=True is for internal maintenance only."""
    _ensure_ready()
    with _db_conn(write=False) as conn:
        row = conn.execute("SELECT * FROM tactical_shorts WHERE id = ? LIMIT 1", (int(short_id),)).fetchone()
        if not row or (_is_ai_seed_row(row) and not include_ai):
            return None
        drows = conn.execute(
            "SELECT id, author, message, color, created_at FROM tactical_short_danmaku WHERE short_id = ? ORDER BY id DESC LIMIT 20",
            (int(short_id),),
        ).fetchall()
    dm = [dict(dr) for dr in drows]
    return _row_to_short_dict(row, dm)


def _holy_land_ranking(limit: int = 8) -> List[Dict[str, Any]]:
    _ensure_ready()
    with _db_conn(write=False) as conn:
        rows = conn.execute(
            """
            SELECT author, status, fire_count, is_ai_seed, league, home_team, away_team, match_id, headline
            FROM tactical_shorts
            """
        ).fetchall()
    agg: Dict[str, Dict[str, int]] = {}
    for r in rows:
        if _is_ai_seed_row(r):
            continue
        au = str(r["author"] or "").strip()
        if not au:
            continue
        rec = agg.setdefault(au, {"holy_count": 0, "stuffed_count": 0, "fires": 0, "total": 0})
        st = str(r["status"] or "LIVE").upper()
        if st == "HOLY_LAND":
            rec["holy_count"] += 1
        elif st == "STUFFED":
            rec["stuffed_count"] += 1
        rec["fires"] += int(r["fire_count"] or 0)
        rec["total"] += 1
    ranked = sorted(
        agg.items(),
        key=lambda kv: (kv[1]["holy_count"], kv[1]["fires"], kv[1]["total"]),
        reverse=True,
    )[:limit]
    return [
        {
            "author": au,
            "holy_count": rec["holy_count"],
            "stuffed_count": rec["stuffed_count"],
            "fires": rec["fires"],
            "total": rec["total"],
            "points_earned": rec["holy_count"] * 100,
        }
        for au, rec in ranked
    ]


def _sidebar_matches_and_ticker() -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    real = _load_real_soccer_matches(limit=12)
    matches_out: List[Dict[str, Any]] = []
    ticker_raw: List[Tuple[int, int, int, Dict[str, Any]]] = []
    for m in real:
        mk = str(m.get("match_key") or "")
        h = str(m.get("home_team") or "")
        a = str(m.get("away_team") or "")
        lg = str(m.get("league") or "EPL")
        st = str(m.get("state") or "pre").lower()
        hs = str(m.get("home_score") or "")
        aws = str(m.get("away_score") or "")
        ko = str(m.get("kickoff_kst") or "")
        item = {
            "match_id": mk,
            "league": lg,
            "home_team": h,
            "away_team": a,
            "state": st,
            "status_text": str(m.get("status_text") or ("진행 중" if st == "in" else "예정")),
            "score": f"{hs}:{aws}" if (st != "pre" and hs != "" and aws != "") else "vs",
            "kickoff_at": ko,
            "canonical_path": str(m.get("canonical_path") or "/matches"),
        }
        matches_out.append(item)
        tk_ord = 0 if st == "in" else (1 if st == "pre" else 2)
        ticker_raw.append((tk_ord, 0 if m.get("_both_ko") else 1, -int(m.get("_tier_weight") or 0), item))
    ticker_raw.sort(key=lambda x: (x[0], x[1], x[2]))
    ticker_out = [x[3] for x in ticker_raw]
    if not matches_out:
        now_k = _now_kst()
        fallback_m = [
            ("seed:epl:arsenal-chelsea", "EPL", "아스널", "첼시", (now_k + timedelta(hours=3)).isoformat(timespec="seconds")),
            ("seed:ucl:liverpool-realmadrid", "UCL", "리버풀", "레알 마드리드", (now_k + timedelta(hours=5)).isoformat(timespec="seconds")),
            ("seed:nba:celtics-lakers", "NBA", "보스턴 셀틱스", "LA 레이커스", (now_k + timedelta(hours=6)).isoformat(timespec="seconds")),
            ("seed:kleague:ulsan-jeonbuk", "K리그1", "울산 HD", "전북 현대", (now_k + timedelta(hours=7)).isoformat(timespec="seconds")),
            ("seed:wkbl:woori-shinhan", "WKBL", "우리은행", "신한은행", (now_k + timedelta(hours=9)).isoformat(timespec="seconds")),
        ]
        for mk, lg, h, a, ko in fallback_m:
            item = {
                "match_id": mk, "league": lg, "home_team": h, "away_team": a,
                "state": "pre", "status_text": "예정", "score": "vs", "kickoff_at": ko,
                "canonical_path": "/matches",
            }
            matches_out.append(item)
            ticker_out.append(item)
    return matches_out[:8], ticker_out[:10]


def _award_holy_land_points(conn: sqlite3.Connection, author_name: str, bonus: int = 100) -> bool:
    """Safely adds +100P to existing member_accounts in the shared lounge SQLite DB."""
    nick = (author_name or "").strip()
    if not nick:
        return False
    try:
        tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='member_accounts' LIMIT 1"
        ).fetchone()
        if not tbl:
            return False
        row = conn.execute(
            "SELECT nickname, points FROM member_accounts WHERE lower(nickname) = lower(?) LIMIT 1",
            (nick,),
        ).fetchone()
        if not row:
            return False
        new_pts = int(row["points"] or 0) + int(bonus)
        try:
            from app import sportiq_member_upgrade as mu
            new_tier = mu._tier_for_points(new_pts)
        except Exception:
            new_tier = "PRO" if new_pts >= 500 else ("MEMBER" if new_pts >= 200 else "GUEST")
        conn.execute(
            "UPDATE member_accounts SET points = ?, role_tier = ?, updated_at = ? WHERE nickname = ?",
            (new_pts, new_tier, datetime.now(timezone.utc).timestamp(), row["nickname"]),
        )
        return True
    except Exception:
        return False


def settle_shorts_for_match(
    match_id: str,
    home_score: int,
    away_score: int,
    *,
    home_team: str = "",
    away_team: str = "",
) -> Dict[str, Any]:
    """Settles all LIVE tactical shorts for a single finished (FT) match:
    hit -> HOLY_LAND (+100P to member_accounts if registered), miss -> STUFFED."""
    _ensure_ready()
    mid = (match_id or "").strip()
    try:
        hs = int(home_score)
        as_ = int(away_score)
    except (ValueError, TypeError):
        return {"ok": False, "settled_count": 0, "holy_ids": [], "stuffed_ids": []}

    teams_match_fn = None
    if home_team and away_team:
        try:
            from app import sportiq_pick_ledger as pl
            teams_match_fn = pl._teams_match
        except Exception:
            teams_match_fn = None

    now_iso = _now_kst_iso()
    f_score = f"{hs} : {as_}"
    holy_ids: List[int] = []
    stuffed_ids: List[int] = []

    with _db_conn(write=True) as conn:
        live_rows = conn.execute(
            "SELECT * FROM tactical_shorts WHERE status = 'LIVE' ORDER BY id DESC LIMIT 200"
        ).fetchall()
        for r in live_rows:
            r_mid = str(r["match_id"] or "").strip()
            matched = bool(mid and r_mid and r_mid == mid)
            if not matched and teams_match_fn is not None:
                r_h = str(r["home_team"] or "").strip()
                r_a = str(r["away_team"] or "").strip()
                if r_h and r_a and teams_match_fn(r_h, r_a, home_team, away_team):
                    matched = True
            if not matched:
                continue

            pick_dir = str(r["pick_direction"] or "HOME").upper()
            if pick_dir == "HOME":
                is_hit = hs > as_
            elif pick_dir == "AWAY":
                is_hit = as_ > hs
            elif pick_dir == "DRAW":
                is_hit = hs == as_
            else:
                is_hit = False

            new_status = "HOLY_LAND" if is_hit else "STUFFED"
            pts_flag = int(r["points_awarded"] or 0)
            if is_hit and pts_flag == 0:
                _award_holy_land_points(conn, str(r["author"] or ""), 100)
                pts_flag = 1

            conn.execute(
                """
                UPDATE tactical_shorts
                SET status = ?, final_score = ?, points_awarded = ?, settled_at = ?
                WHERE id = ?
                """,
                (new_status, f_score, pts_flag, now_iso, int(r["id"])),
            )
            if is_hit:
                holy_ids.append(int(r["id"]))
            else:
                stuffed_ids.append(int(r["id"]))

    if holy_ids or stuffed_ids:
        _notify_indexnow_async(
            [f"{SITE}/shorts/{sid}" for sid in (holy_ids + stuffed_ids)]
            + [f"{SITE}/shorts", f"{SITE}/sitemap-shorts.xml"]
        )

    return {
        "ok": True,
        "match_id": mid,
        "settled_count": len(holy_ids) + len(stuffed_ids),
        "holy_ids": holy_ids,
        "stuffed_ids": stuffed_ids,
    }


def settle_live_tactical_shorts(finished_matches: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Automatically settles LIVE tactical shorts when FT scores arrive:
    hit -> HOLY_LAND (+100P), miss -> STUFFED (전술 파훼 박제)."""
    _ensure_ready()
    try:
        from app import sportiq_pick_ledger as pl
    except Exception:
        return {"ok": False, "settled_count": 0}

    pool = finished_matches
    if pool is None:
        try:
            pool = [
                c for c in pl._collect_candidate_matches(include_yesterday=True)
                if str(c.get("state") or "").lower() == "post"
                and c.get("home_score") is not None
                and c.get("away_score") is not None
            ]
        except Exception:
            pool = []
    if not pool:
        return {"ok": True, "settled_count": 0, "holy_ids": [], "stuffed_ids": []}

    now_iso = _now_kst_iso()
    holy_ids: List[int] = []
    stuffed_ids: List[int] = []

    with _db_conn(write=True) as conn:
        live_rows = conn.execute(
            "SELECT * FROM tactical_shorts WHERE status = 'LIVE' ORDER BY id DESC LIMIT 200"
        ).fetchall()
        for r in live_rows:
            mid = str(r["match_id"] or "").strip()
            h_t = str(r["home_team"] or "").strip()
            a_t = str(r["away_team"] or "").strip()
            matched_fg: Optional[Dict[str, Any]] = None
            for fg in pool:
                fg_mk = str(fg.get("match_key") or fg.get("match_id") or "").strip()
                if mid and fg_mk and mid == fg_mk:
                    matched_fg = fg
                    break
                fg_h = str(fg.get("home") or fg.get("home_team") or "").strip()
                fg_a = str(fg.get("away") or fg.get("away_team") or "").strip()
                if h_t and a_t and fg_h and fg_a and pl._teams_match(h_t, a_t, fg_h, fg_a):
                    matched_fg = fg
                    break
            if not matched_fg:
                continue
            try:
                hs = int(float(str(matched_fg["home_score"]).strip()))
                as_ = int(float(str(matched_fg["away_score"]).strip()))
            except (ValueError, TypeError):
                continue

            pick_dir = str(r["pick_direction"] or "HOME").upper()
            if pick_dir == "HOME":
                is_hit = hs > as_
            elif pick_dir == "AWAY":
                is_hit = as_ > hs
            elif pick_dir == "DRAW":
                is_hit = hs == as_
            else:
                is_hit = False

            new_status = "HOLY_LAND" if is_hit else "STUFFED"
            f_score = f"{hs} : {as_}"
            pts_flag = int(r["points_awarded"] or 0)
            if is_hit and pts_flag == 0:
                _award_holy_land_points(conn, str(r["author"] or ""), 100)
                pts_flag = 1

            conn.execute(
                """
                UPDATE tactical_shorts
                SET status = ?, final_score = ?, points_awarded = ?, settled_at = ?
                WHERE id = ?
                """,
                (new_status, f_score, pts_flag, now_iso, int(r["id"])),
            )
            if is_hit:
                holy_ids.append(int(r["id"]))
            else:
                stuffed_ids.append(int(r["id"]))

    if holy_ids or stuffed_ids:
        _notify_indexnow_async(
            [f"{SITE}/shorts/{sid}" for sid in (holy_ids + stuffed_ids)]
            + [f"{SITE}/shorts", f"{SITE}/sitemap-shorts.xml"]
        )

    return {
        "ok": True,
        "settled_count": len(holy_ids) + len(stuffed_ids),
        "holy_ids": holy_ids,
        "stuffed_ids": stuffed_ids,
    }


def _notify_indexnow_async(urls: List[str]) -> None:
    if not urls:
        return
    try:
        from app import sportiq_indexnow as ix
        if not ix.enabled():
            return
        clean = list(dict.fromkeys(u for u in urls if isinstance(u, str) and u.startswith(SITE + "/")))
        if not clean:
            return
        threading.Thread(
            target=ix.submit,
            args=(clean,),
            daemon=True,
            name="sq-shorts-indexnow",
        ).start()
    except Exception:
        pass


def _parse_kickoff_kst(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST)
    except ValueError:
        pass
    m = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})", s)
    if m:
        try:
            d_part = datetime.strptime(m.group(1), "%Y-%m-%d")
            return datetime(d_part.year, d_part.month, d_part.day, int(m.group(2)), int(m.group(3)), tzinfo=KST)
        except ValueError:
            return None
    return None


def _is_match_locked_for_creation(match_id: str, kickoff_at: str) -> bool:
    now_k = _now_kst()
    ko_dt = _parse_kickoff_kst(kickoff_at)
    if ko_dt and ko_dt <= now_k:
        return True
    if match_id:
        try:
            from app import sportiq_pro_hub as ph
            m = ph.resolve_persisted_match_by_slug(match_id)
            if m and str(m.get("state") or "pre").lower() in ("in", "post"):
                return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------------------
# Pydantic Payloads
# ---------------------------------------------------------------------------
class TacticalShortCreateIn(BaseModel):
    match_id: str = ""
    league: str = "EPL"
    home_team: str
    away_team: str
    kickoff_at: str = ""
    author: str
    pick_direction: str = "HOME"
    one_liner: str
    headline: str = ""
    tactic_pattern: str = ""


class TacticalCounterIn(BaseModel):
    counter_author: str
    counter_liner: str


class TacticalVoteIn(BaseModel):
    action: str  # agree | disagree | fire | clown


class TacticalDanmakuIn(BaseModel):
    author: str = "관중"
    message: str
    color: str = "#8ec0ff"


# ---------------------------------------------------------------------------
# REST API Endpoints
# ---------------------------------------------------------------------------
@router.get("/api/shorts")
def api_list_tactical_shorts(status: str = "ALL", limit: int = 30) -> Dict[str, Any]:
    items = list_tactical_shorts(status=status, limit=limit)
    matches, ticker = _sidebar_matches_and_ticker()
    return {
        "ok": True,
        "count": len(items),
        "items": items,
        "matches": matches,
        "ticker": ticker,
        "ranking": _holy_land_ranking(limit=8),
    }


# --- Shorts from Korean leagues' official YouTube channels (public RSS feeds, YouTube's own embed player) ---
# Each channel is the one linked from the league's own site (kleague.com, kbl.or.kr, wkbl.or.kr, koreabaseball.com).
_YT_OFFICIAL_SHORTS_CHANNELS: Tuple[Tuple[str, str], ...] = (
    ("K리그 공식", "UCak5ZEX4BjijJcf7fdppuIQ"),
    ("KBL 공식", "UCoki0B1g_yItdxRWRxe_syg"),
    ("WKBL 공식", "UCLyyt15iUOMUQovmJVde1Zg"),
    ("KBO 공식", "UCoVz66yWHzVsXAFG8WhJK9g"),
)
_YT_FEED_TTL = 900
_yt_cache: Dict[str, Any] = {"feed_at": 0.0, "feed": []}
_yt_lock = threading.Lock()


def _yt_http_get(url: str, timeout: float = 6.0) -> str:
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (SportIQ shorts sync)", "Accept-Language": "ko"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - fixed youtube.com URLs only
        return resp.read(2_500_000).decode("utf-8", errors="ignore")


def _yt_parse_feed(xml_text: str, channel_label: str = "") -> List[Dict[str, Any]]:
    """Shorts only (link under /shorts/); long videos and full-game uploads are left out."""
    import xml.etree.ElementTree as ET

    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    out: List[Dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for entry in root.findall("a:entry", ns):
        vid = (entry.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
        link_el = entry.find("a:link", ns)
        href = link_el.get("href", "") if link_el is not None else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", vid) or "/shorts/" not in href:
            continue
        clean_title = re.sub(r"\s*#\s*shorts\b", "", title, flags=re.I).strip()
        out.append({
            "video_id": vid,
            "title": clean_title,
            "channel": channel_label,
            "published": (entry.findtext("a:published", default="", namespaces=ns) or "").strip(),
            "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        })
    return out


def get_youtube_analysis_shorts(now: Optional[float] = None, limit: int = 12) -> Dict[str, Any]:
    now = time.time() if now is None else now
    with _yt_lock:
        if now - _yt_cache["feed_at"] > _YT_FEED_TTL:
            from concurrent.futures import ThreadPoolExecutor

            def _one(ch: Tuple[str, str]) -> List[Dict[str, Any]]:
                try:
                    return _yt_parse_feed(_yt_http_get(f"https://www.youtube.com/feeds/videos.xml?channel_id={ch[1]}"), ch[0])
                except Exception:
                    return []

            with ThreadPoolExecutor(max_workers=len(_YT_OFFICIAL_SHORTS_CHANNELS)) as pool:
                merged = [it for chunk in pool.map(_one, _YT_OFFICIAL_SHORTS_CHANNELS) for it in chunk]
            if merged:
                merged.sort(key=lambda x: x.get("published") or "", reverse=True)
                _yt_cache["feed"] = merged
                _yt_cache["feed_at"] = now
        items = list(_yt_cache["feed"])
    return {"ok": True, "enabled": bool(items), "count": min(len(items), limit), "items": items[:limit]}


@router.get("/api/shorts/youtube")
def api_youtube_analysis_shorts(limit: int = 12) -> Dict[str, Any]:
    return get_youtube_analysis_shorts(limit=max(1, min(60, limit)))


@router.get("/api/shorts/highlights")
def api_shorts_highlights() -> JSONResponse:
    """Lightweight homepage widget payload: top 3 hot LIVE battles + top 3 recent HOLY_LAND (+100P) hall of fame."""
    _ensure_ready()
    # Home shows real visitors' battles only: AI seed cards carry invented
    # authors and vote counts (e.g. a KBO game in December).
    live_items = [it for it in list_tactical_shorts(status="BATTLE", limit=30) if not it.get("is_ai_seed")]
    holy_items = [it for it in list_tactical_shorts(status="HOLY_LAND", limit=30) if not it.get("is_ai_seed")]

    hot_battles: List[Dict[str, Any]] = []
    for it in live_items[:3]:
        a_pct = int(round(float(it.get("agree_pct") if it.get("agree_pct") is not None else 50.0)))
        d_pct = 100 - a_pct
        hot_battles.append(
            {
                "id": int(it["id"]),
                "league": str(it["league"]),
                "sport_skin": str(it.get("sport_skin") or detect_sport_skin(it["league"])),
                "home_team": str(it["home_team"]),
                "away_team": str(it["away_team"]),
                "headline": str(it["headline"]),
                "author": str(it["author"]),
                "agree_votes": int(it["agree_votes"]),
                "disagree_votes": int(it["disagree_votes"]),
                "total_votes": int(it["agree_votes"]) + int(it["disagree_votes"]),
                "agree_pct": a_pct,
                "disagree_pct": d_pct,
                "has_counter": bool(it.get("has_counter")),
                "counter_author": str(it.get("counter_author") or ""),
                "url": f"/shorts/{int(it['id'])}",
            }
        )

    holy_lands: List[Dict[str, Any]] = []
    for it in holy_items[:3]:
        holy_lands.append(
            {
                "id": int(it["id"]),
                "league": str(it["league"]),
                "sport_skin": str(it.get("sport_skin") or detect_sport_skin(it["league"])),
                "home_team": str(it["home_team"]),
                "away_team": str(it["away_team"]),
                "headline": str(it["headline"]),
                "author": str(it["author"]),
                "final_score": str(it.get("final_score") or "FT"),
                "points_badge": "+100P",
                "fire_count": int(it.get("fire_count") or 0),
                "is_sample": False,
                "url": f"/shorts/{int(it['id'])}",
            }
        )

    if not holy_lands:
        holy_lands.append(
            {
                "id": 0,
                "league": "EPL",
                "sport_skin": "soccer",
                "home_team": "맨체스터 시티",
                "away_team": "토트넘",
                "headline": "[EPL] 맨체스터 시티 vs 토트넘 · 하프스페이스 컷백 성지 등극 (예시)",
                "author": "에티하드마에스트로",
                "final_score": "2 : 1",
                "points_badge": "+100P",
                "fire_count": 184,
                "is_sample": True,
                "url": "/shorts?filter=HOLY_LAND",
            }
        )

    return JSONResponse(
        content={
            "ok": True,
            "hot_battles": hot_battles,
            "holy_lands": holy_lands,
        },
        headers={"Cache-Control": "public, max-age=20"},
    )


def build_shorts_deeplink_url(
    match_id: str = "",
    league: str = "",
    home_team: str = "",
    away_team: str = "",
    short_id: Optional[int] = None,
    *,
    absolute: bool = True,
) -> str:
    """Builds a 1-click /shorts deep-link URL preserving match_id, league, home, and away params."""
    base = f"{SITE}/shorts/{int(short_id)}" if short_id else f"{SITE}/shorts"
    if not absolute:
        base = f"/shorts/{int(short_id)}" if short_id else "/shorts"
    params: Dict[str, str] = {}
    if (match_id or "").strip():
        params["match_id"] = match_id.strip()[:80]
    if (league or "").strip():
        params["league"] = league.strip().upper()[:24]
    if (home_team or "").strip():
        params["home"] = home_team.strip()[:40]
    if (away_team or "").strip():
        params["away"] = away_team.strip()[:40]
    if not params:
        return base
    return f"{base}?{urlencode(params)}"


def build_wp_shorts_cta_html(
    match_id: str,
    home_team: str,
    away_team: str,
    short_id: Optional[int] = None,
    *,
    league: str = "",
    headline: str = "",
) -> str:
    """Self-contained inline-styled HTML CTA card for WordPress (sport-iq.blog / ergrow.com) preview posts."""
    target_url = build_shorts_deeplink_url(
        match_id=match_id,
        league=league,
        home_team=home_team,
        away_team=away_team,
        short_id=short_id,
        absolute=True,
    )
    skin = detect_sport_skin(league)
    sport_badge = {"basketball": "🏀 3D 하드우드 전술숏츠", "baseball": "⚾ 3D 다이아몬드 전술숏츠"}.get(
        skin, "⚽ 3D 브로드캐스트 전술숏츠"
    )
    h_esc = html.escape((home_team or "홈팀").strip(), quote=True)
    a_esc = html.escape((away_team or "원정팀").strip(), quote=True)
    lg_esc = html.escape((league or "SPORTIQ").strip().upper(), quote=True)
    hl_esc = html.escape(
        (headline or f"[{league or 'SPORTIQ'}] {home_team} vs {away_team} 9:16 3D 전술 시뮬레이션").strip(),
        quote=True,
    )
    mid_esc = html.escape((match_id or "").strip(), quote=True)
    url_esc = html.escape(target_url, quote=True)
    return (
        f'<section class="sportiq-wp-shorts-cta" data-match-id="{mid_esc}" '
        'style="margin:24px 0;padding:18px 20px;border-radius:16px;'
        'background:linear-gradient(135deg,#0f172a 0%,#172554 58%,#1e293b 100%);'
        'border:1px solid rgba(56,189,248,0.48);color:#f8fafc;'
        'font-family:Pretendard,-apple-system,BlinkMacSystemFont,sans-serif;box-sizing:border-box;">'
        '<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;">'
        '<div style="min-width:220px;flex:1 1 260px;">'
        '<div style="display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:999px;'
        'background:rgba(56,189,248,0.18);border:1px solid rgba(56,189,248,0.5);'
        f'color:#7dd3fc;font-size:11.5px;font-weight:800;margin-bottom:8px;">⚡ {sport_badge} · {lg_esc}</div>'
        f'<h3 style="margin:0 0 6px;font-size:17px;font-weight:900;line-height:1.35;color:#ffffff;">{h_esc} vs {a_esc}</h3>'
        f'<p style="margin:0;font-size:13px;line-height:1.45;color:#cbd5e1;">{hl_esc}</p>'
        '</div>'
        f'<a href="{url_esc}" target="_blank" rel="noopener noreferrer" '
        'style="display:inline-flex;align-items:center;justify-content:center;min-height:44px;'
        'padding:10px 18px;border-radius:12px;background:linear-gradient(135deg,#ffd166,#f59e0b);'
        'color:#111827;font-size:13.5px;font-weight:900;text-decoration:none;white-space:nowrap;'
        'box-shadow:0 6px 18px rgba(245,158,11,0.32);">🎬 3D 전술 숏츠 보기 &amp; 반박하기 →</a>'
        '</div></section>'
    )


def append_wp_shorts_cta_to_body(
    body_html: str,
    match_id: str,
    home_team: str,
    away_team: str,
    *,
    league: str = "",
    short_id: Optional[int] = None,
    headline: str = "",
    enabled: bool = True,
) -> str:
    """Safely appends the 3D Tactical Shorts CTA banner once at the end of a WordPress HTML preview body."""
    raw = str(body_html or "")
    if not enabled or "sportiq-wp-shorts-cta" in raw:
        return raw
    try:
        resolved_sid = short_id
        resolved_hl = headline
        if resolved_sid is None:
            _ensure_ready()
            mid = (match_id or "").strip()
            h_in = (home_team or "").strip()
            a_in = (away_team or "").strip()
            with _db_conn(write=False) as conn:
                found = None
                if mid:
                    found = conn.execute(
                        "SELECT id, headline FROM tactical_shorts WHERE match_id = ? AND is_ai_seed = 0 ORDER BY id DESC LIMIT 1",
                        (mid,),
                    ).fetchone()
                if not found and h_in and a_in:
                    found = conn.execute(
                        "SELECT id, headline FROM tactical_shorts WHERE lower(home_team) = lower(?) AND lower(away_team) = lower(?) AND is_ai_seed = 0 ORDER BY id DESC LIMIT 1",
                        (h_in, a_in),
                    ).fetchone()
                if found:
                    resolved_sid = int(found["id"])
                    if not resolved_hl:
                        resolved_hl = str(found["headline"] or "")
        cta = build_wp_shorts_cta_html(
            match_id,
            home_team,
            away_team,
            short_id=resolved_sid,
            league=league,
            headline=resolved_hl,
        )
        return (raw.rstrip() + "\n" + cta) if raw.strip() else cta
    except Exception:
        return raw


class WpEnrichPostIn(BaseModel):
    body_html: str
    match_id: str = ""
    home_team: str
    away_team: str
    league: str = "EPL"
    headline: str = ""
    include_shorts_cta: bool = True


@router.post("/api/shorts/wp-enrich")
def api_wp_enrich_post_body(payload: WpEnrichPostIn) -> Dict[str, Any]:
    """Enriches WordPress preview HTML with a deduplicated 3D Tactical Shorts deep-link CTA banner."""
    enriched = append_wp_shorts_cta_to_body(
        payload.body_html,
        payload.match_id,
        payload.home_team,
        payload.away_team,
        league=payload.league,
        headline=payload.headline,
        enabled=payload.include_shorts_cta,
    )
    return {
        "ok": True,
        "cta_appended": "sportiq-wp-shorts-cta" in enriched and "sportiq-wp-shorts-cta" not in (payload.body_html or ""),
        "body_html": enriched,
    }


@router.get("/api/shorts/embed-snippet")
def api_wp_embed_snippet(
    match_id: str = "",
    home_team: str = "",
    away_team: str = "",
    league: str = "",
) -> Dict[str, Any]:
    """Returns a WordPress-ready 3D Tactical Shorts CTA card snippet for sport-iq.blog / ergrow.com."""
    _ensure_ready()
    mid = (match_id or "").strip()
    h_in = (home_team or "").strip()
    a_in = (away_team or "").strip()
    lg_in = (league or "").strip().upper()

    found_row = None
    with _db_conn(write=False) as conn:
        if mid:
            found_row = conn.execute(
                "SELECT * FROM tactical_shorts WHERE match_id = ? AND is_ai_seed = 0 ORDER BY id DESC LIMIT 1",
                (mid,),
            ).fetchone()
        if not found_row and h_in and a_in:
            found_row = conn.execute(
                "SELECT * FROM tactical_shorts WHERE lower(home_team) = lower(?) AND lower(away_team) = lower(?) AND is_ai_seed = 0 ORDER BY id DESC LIMIT 1",
                (h_in, a_in),
            ).fetchone()

    if found_row:
        sid = int(found_row["id"])
        h_out = str(found_row["home_team"])
        a_out = str(found_row["away_team"])
        lg_out = str(found_row["league"])
        hl_out = str(found_row["headline"])
        mid_out = str(found_row["match_id"])
    else:
        sid = None
        h_out = h_in or "오늘의 빅매치"
        a_out = a_in or "핵심 대진"
        lg_out = lg_in or "EPL"
        hl_out = f"[{lg_out}] {h_out} vs {a_out} — 한 줄 승부예측 3D 전술 시뮬레이션"
        mid_out = mid

    snippet_html = build_wp_shorts_cta_html(
        mid_out,
        h_out,
        a_out,
        short_id=sid,
        league=lg_out,
        headline=hl_out,
    )
    target_url = build_shorts_deeplink_url(
        match_id=mid_out,
        league=lg_out,
        home_team=h_out,
        away_team=a_out,
        short_id=sid,
        absolute=True,
    )
    return {
        "ok": True,
        "matched": bool(found_row),
        "short_id": sid,
        "match_id": mid_out,
        "league": lg_out,
        "sport_skin": detect_sport_skin(lg_out),
        "target_url": target_url,
        "html": snippet_html,
    }


@router.post("/api/shorts")
def api_create_tactical_short(payload: TacticalShortCreateIn, request: Request) -> JSONResponse:
    _ensure_ready()
    _enforce_shorts_rate_limit(request, bucket_kind="create")
    home = _assert_clean_text(payload.home_team, "홈팀명")[:40]
    away = _assert_clean_text(payload.away_team, "원정팀명")[:40]
    author = _assert_clean_text(payload.author, "닉네임")[:24]
    one_liner = _assert_clean_text(payload.one_liner, "한줄 전술평")[:180]
    league = _assert_clean_text(payload.league or "EPL", "리그")[:24].upper()
    pick_dir = (payload.pick_direction or "HOME").strip().upper()
    if pick_dir not in ALLOWED_PICKS:
        raise HTTPException(status_code=400, detail="유효하지 않은 승부 픽 방향입니다 (HOME/DRAW/AWAY).")
    if len(home) < 1 or len(away) < 1 or len(author) < 2 or len(one_liner) < 4:
        raise HTTPException(status_code=400, detail="홈/원정 팀명, 닉네임(2자+), 한줄 전술평(4자+)을 입력해 주세요.")
    _enforce_lounge_moderation(
        [author, payload.headline, one_liner],
        kind_label="3D 전술 숏츠",
        actor=author,
        check_flood=True,
    )

    match_id = (payload.match_id or "").strip()[:80]
    kickoff_at = (payload.kickoff_at or "").strip()[:48]
    if _is_match_locked_for_creation(match_id, kickoff_at):
        raise HTTPException(
            status_code=409,
            detail="이미 킥오프가 지난 경기에는 새 전술 숏츠를 등록할 수 없습니다.",
        )

    if not match_id:
        day_s = _now_kst().strftime("%Y-%m-%d")
        sig = f"{day_s}|{league}|{home}|{away}"
        match_id = f"short:{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:14]}"

    kf = build_tactic_vector(
        f"{payload.headline} {one_liner}",
        home,
        away,
        pick_dir,
        league=league,
        pattern=(payload.tactic_pattern or "").strip().lower(),
        counter_enabled=False,
    )
    pattern = kf["pattern"]
    headline = _assert_clean_text(payload.headline, "제목")[:140] if payload.headline.strip() else (
        f"[{_league_display_label(league)}] {home} vs {away} · {ALLOWED_PATTERNS[pattern]} ({ALLOWED_PICKS[pick_dir]})"
    )
    now_iso = _now_kst_iso()

    with _db_conn(write=True) as conn:
        cur = conn.execute(
            """
            INSERT INTO tactical_shorts (
                match_id, league, home_team, away_team, kickoff_at,
                author, pick_direction, one_liner, headline, tactic_pattern,
                keyframes_json, counter_author, counter_liner, counter_keyframes_json,
                agree_votes, disagree_votes, fire_count, clown_count,
                status, final_score, points_awarded, is_ai_seed, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', 1, 0, 1, 0, 'LIVE', '', 0, 0, ?)
            """,
            (
                match_id, league, home, away, kickoff_at,
                author, pick_dir, one_liner, headline, pattern,
                json.dumps(kf, ensure_ascii=False), now_iso,
            ),
        )
        new_id = int(cur.lastrowid)

    _notify_indexnow_async([f"{SITE}/shorts/{new_id}", f"{SITE}/shorts", f"{SITE}/sitemap-shorts.xml"])
    created = get_tactical_short(new_id)
    return JSONResponse(status_code=201, content={"ok": True, "id": new_id, "item": created})


@router.post("/api/shorts/{short_id}/counter")
def api_counter_tactical_short(short_id: int, payload: TacticalCounterIn, request: Request) -> Dict[str, Any]:
    _ensure_ready()
    _enforce_shorts_rate_limit(request, bucket_kind="counter")
    c_author = _assert_clean_text(payload.counter_author, "반박 닉네임")[:24]
    c_liner = _assert_clean_text(payload.counter_liner, "반박 한줄평")[:180]
    if len(c_author) < 2 or len(c_liner) < 4:
        raise HTTPException(status_code=400, detail="반박 닉네임(2자+)과 반박 한줄평(4자+)을 입력해 주세요.")
    _enforce_lounge_moderation(
        [c_author, c_liner],
        kind_label="3D 전술 숏츠 반박",
        actor=c_author,
        check_flood=True,
    )

    with _db_conn(write=True) as conn:
        row = conn.execute("SELECT * FROM tactical_shorts WHERE id = ? LIMIT 1", (int(short_id),)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="해당 전술 숏츠를 찾을 수 없습니다.")
        kf = build_tactic_vector(
            str(row["one_liner"]),
            str(row["home_team"]),
            str(row["away_team"]),
            str(row["pick_direction"]),
            league=str(row["league"] or "EPL"),
            pattern=str(row["tactic_pattern"] or ""),
            counter_enabled=True,
        )
        conn.execute(
            """
            UPDATE tactical_shorts
            SET counter_author = ?, counter_liner = ?, keyframes_json = ?, counter_keyframes_json = ?
            WHERE id = ?
            """,
            (
                c_author,
                c_liner,
                json.dumps(kf, ensure_ascii=False),
                json.dumps(kf["counter"], ensure_ascii=False),
                int(short_id),
            ),
        )
        conn.execute(
            "INSERT INTO tactical_short_danmaku (short_id, author, message, color, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(short_id), c_author, f"⚡ 반박: {c_liner[:60]}", "#fda4af", _now_kst_iso()),
        )

    updated = get_tactical_short(int(short_id))
    return {"ok": True, "item": updated}


@router.post("/api/shorts/{short_id}/vote")
def api_vote_tactical_short(short_id: int, payload: TacticalVoteIn) -> Dict[str, Any]:
    _ensure_ready()
    act = (payload.action or "").strip().lower()
    col_map = {
        "agree": "agree_votes",
        "disagree": "disagree_votes",
        "fire": "fire_count",
        "clown": "clown_count",
    }
    col = col_map.get(act)
    if not col:
        raise HTTPException(status_code=400, detail="유효하지 않은 액션입니다 (agree/disagree/fire/clown).")

    with _db_conn(write=True) as conn:
        row = conn.execute("SELECT id FROM tactical_shorts WHERE id = ? LIMIT 1", (int(short_id),)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="해당 전술 숏츠를 찾을 수 없습니다.")
        conn.execute(f"UPDATE tactical_shorts SET {col} = {col} + 1 WHERE id = ?", (int(short_id),))
        updated_row = conn.execute(
            "SELECT agree_votes, disagree_votes, fire_count, clown_count FROM tactical_shorts WHERE id = ?",
            (int(short_id),),
        ).fetchone()

    agree = int(updated_row["agree_votes"] or 0)
    disagree = int(updated_row["disagree_votes"] or 0)
    tot = agree + disagree
    agree_pct = round((agree * 100.0) / tot, 1) if tot > 0 else 50.0
    return {
        "ok": True,
        "id": int(short_id),
        "action": act,
        "agree_votes": agree,
        "disagree_votes": disagree,
        "agree_pct": agree_pct,
        "disagree_pct": round(100.0 - agree_pct, 1) if tot > 0 else 50.0,
        "fire_count": int(updated_row["fire_count"] or 0),
        "clown_count": int(updated_row["clown_count"] or 0),
    }


@router.post("/api/shorts/{short_id}/danmaku")
def api_danmaku_tactical_short(short_id: int, payload: TacticalDanmakuIn) -> JSONResponse:
    _ensure_ready()
    author = _assert_clean_text(payload.author or "관중", "닉네임")[:20] or "관중"
    msg = _assert_clean_text(payload.message, "탄막 메시지")[:80]
    if len(msg) < 2:
        raise HTTPException(status_code=400, detail="탄막 메시지를 2자 이상 입력해 주세요.")
    raw_color = (payload.color or "#8ec0ff").strip()
    color = raw_color if re.match(r"^#[0-9a-fA-F]{6}$", raw_color) else "#8ec0ff"
    now_iso = _now_kst_iso()

    with _db_conn(write=True) as conn:
        row = conn.execute("SELECT id FROM tactical_shorts WHERE id = ? LIMIT 1", (int(short_id),)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="해당 전술 숏츠를 찾을 수 없습니다.")
        cur = conn.execute(
            "INSERT INTO tactical_short_danmaku (short_id, author, message, color, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(short_id), author, msg, color, now_iso),
        )
        new_id = int(cur.lastrowid)

    return JSONResponse(
        status_code=201,
        content={
            "ok": True,
            "item": {
                "id": new_id,
                "short_id": int(short_id),
                "author": author,
                "message": msg,
                "color": color,
                "created_at": now_iso,
            },
        },
    )


# ---------------------------------------------------------------------------
# Dedicated XML Sitemap (/sitemap-shorts.xml)
# ---------------------------------------------------------------------------
def sitemap_shorts_entries() -> List[Tuple[str, str, str, str]]:
    _ensure_ready()
    now_iso = _now_kst().strftime("%Y-%m-%dT%H:00:00+09:00")
    entries: List[Tuple[str, str, str, str]] = [("/shorts", now_iso, "hourly", "0.85")]
    # Single shorts (/shorts/{id}) are one-line member posts and are noindex since 2026-12-22
    # (_render_shorts_page), so only the hub is listed.
    return entries


@router.api_route("/sitemap-shorts.xml", methods=["GET", "HEAD"])
def serve_sitemap_shorts_xml() -> Response:
    rows = []
    for p, lm, freq, prio in sitemap_shorts_entries():
        rows.append(
            f"  <url>\n    <loc>{SITE}{p}</loc>\n    <lastmod>{html.escape(lm)}</lastmod>\n"
            f"    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>\n"
        )
    xml_body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "".join(rows)
        + "</urlset>\n"
    )
    return Response(
        content=xml_body,
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=300"},
    )


# ---------------------------------------------------------------------------
# SSR HTML Renderer (/shorts & /shorts/{short_id})
# ---------------------------------------------------------------------------
def _author_person_schema(name: str) -> Dict[str, str]:
    clean_name = str(name or "").strip() or "익명전술가"
    return {
        "@type": "Person",
        "name": clean_name,
        "url": f"{SITE}/shorts?author={quote(clean_name, safe='')}",
    }


def _build_short_jsonld(active: Optional[Dict[str, Any]], all_items: List[Dict[str, Any]], canonical_url: str) -> str:
    if active:
        fallback_date = str(active.get("created_at") or _now_kst().isoformat(timespec="seconds"))
        comments: List[Dict[str, Any]] = []

        counter_text = str(active.get("counter_liner") or "").strip()
        if counter_text:
            c_date = str(active.get("settled_at") or fallback_date)
            c_author = str(active.get("counter_author") or "반박전술가").strip() or "반박전술가"
            comments.append(
                {
                    "@type": "Comment",
                    "url": f"{canonical_url}#comment-1",
                    "text": f"[VS 반박] {counter_text}",
                    "datePublished": c_date,
                    "dateCreated": c_date,
                    "author": _author_person_schema(c_author),
                }
            )

        for dm in (active.get("danmaku") or [])[:10]:
            dm_text = str(dm.get("message") or "").strip()
            if not dm_text:
                continue
            dm_author = str(dm.get("author") or "라운지유저").strip() or "라운지유저"
            dm_date = str(dm.get("created_at") or fallback_date)
            idx = len(comments) + 1
            comments.append(
                {
                    "@type": "Comment",
                    "url": f"{canonical_url}#comment-{idx}",
                    "text": dm_text,
                    "datePublished": dm_date,
                    "dateCreated": dm_date,
                    "author": _author_person_schema(dm_author),
                }
            )

        # No invented placeholder comment: an empty thread is emitted as an empty thread.

        ld: Dict[str, Any] = {
            "@context": "https://schema.org",
            "@type": "DiscussionForumPosting",
            "@id": f"{canonical_url}#short",
            "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_url},
            "url": canonical_url,
            "headline": active["headline"],
            "text": f"{active['home_team']} vs {active['away_team']} — {active['one_liner']}"
            + (f" / 반박: {active['counter_liner']}" if active.get("counter_liner") else ""),
            "inLanguage": "ko-KR",
            "articleSection": active["league"],
            "author": _author_person_schema(active["author"]),
            "datePublished": active["created_at"],
            "comment": comments,
            "interactionStatistic": [
                {
                    "@type": "InteractionCounter",
                    "interactionType": "https://schema.org/LikeAction",
                    "userInteractionCount": int(active["fire_count"]) + int(active["agree_votes"]),
                },
                {
                    "@type": "InteractionCounter",
                    "interactionType": "https://schema.org/CommentAction",
                    "userInteractionCount": len(comments),
                },
            ],
        }
    else:
        ld = {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": "SportIQ 9:16 AI 전술 숏츠 커뮤니티 · 3D 브로드캐스트",
            "url": canonical_url,
            "inLanguage": "ko-KR",
            "mainEntity": {
                "@type": "ItemList",
                "itemListElement": [
                    {"@type": "ListItem", "position": i, "url": f"{SITE}/shorts/{it['id']}", "name": it["headline"]}
                    for i, it in enumerate(all_items[:15], start=1)
                ],
            },
        }
    return json.dumps(ld, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")


def _render_shorts_page(
    active_short_id: Optional[int] = None,
    deeplink: Optional[Dict[str, str]] = None,
) -> HTMLResponse:
    _ensure_ready()
    items = list_tactical_shorts(status="ALL", limit=30)
    active: Optional[Dict[str, Any]] = None
    dl = {k: str(v or "").strip() for k, v in (deeplink or {}).items() if str(v or "").strip()}
    deeplink_matched = False

    if active_short_id is not None:
        active = next((it for it in items if int(it["id"]) == int(active_short_id)), None)
        if active is None:
            active = get_tactical_short(int(active_short_id))
            if active is None:
                raise HTTPException(status_code=404, detail="요청하신 3D 전술 숏츠를 찾을 수 없습니다.")
            items = [active] + items
        else:
            items = [active] + [it for it in items if int(it["id"]) != int(active_short_id)]
    elif dl:
        dl_mid = dl.get("match_id", "")
        dl_h = dl.get("home", "").lower()
        dl_a = dl.get("away", "").lower()
        for it in items:
            if dl_mid and str(it.get("match_id") or "").strip() == dl_mid:
                active = it
                deeplink_matched = True
                break
            if dl_h and dl_a:
                ih = str(it.get("home_team") or "").strip().lower()
                ia = str(it.get("away_team") or "").strip().lower()
                if (dl_h in ih or ih in dl_h) and (dl_a in ia or ia in dl_a):
                    active = it
                    deeplink_matched = True
                    break
        if active is not None:
            items = [active] + [it for it in items if int(it["id"]) != int(active["id"])]

    matches, ticker = _sidebar_matches_and_ticker()
    ranking = _holy_land_ranking(limit=8)

    if active is not None:
        canonical_url = f"{SITE}/shorts/{active['id']}"
        skin = str(active.get("sport_skin") or detect_sport_skin(active.get("league", "")))
        sport_icon = {"basketball": "🏀", "baseball": "⚾"}.get(skin, "⚽")
        st_u = str(active.get("status") or "LIVE").upper()
        st_tag = {
            "HOLY_LAND": "[👑성지 등극 +100P]",
            "STUFFED": "[🤡전술 파훼 박제]",
        }.get(st_u, "[🔴LIVE 3D]")
        agree_int = int(round(float(active.get("agree_pct") if active.get("agree_pct") is not None else 50.0)))
        disagree_int = 100 - agree_int
        vote_tag = f"찬성 {agree_int}% vs 반박 {disagree_int}%"
        og_title = f"{sport_icon} {st_tag} {active['headline']} · {vote_tag} | SportIQ 3D 전술 숏츠"
        counter_snip = f" / ⚡반박: {active['counter_liner']}" if active.get("counter_liner") else ""
        og_desc = (
            f"{sport_icon} {st_tag} {vote_tag} | "
            f"[{active['league']}] {active['home_team']} vs {active['away_team']} "
            f"({active['pick_label']}) — {active['one_liner']}{counter_snip}"
        )[:185]
    else:
        canonical_url = f"{SITE}/shorts"
        og_title = "⚡ 9:16 AI 전술 숏츠 커뮤니티 · ⚽🏀⚾ 3D 브로드캐스트 | SportIQ"
        og_desc = "한 줄 승부예측을 38도 3D 중계 카메라 전술 시뮬레이션으로 자동 변환! 반박 역습(VS COUNTER)과 실시간 탄막·성지 등극 랭킹을 즐기세요."

    jsonld_str = _build_short_jsonld(active or (items[0] if items else None), items, canonical_url)
    init_payload = {
        "active_short_id": int(active["id"]) if active else (int(items[0]["id"]) if items else None),
        "deeplink": {**dl, "matched": deeplink_matched} if dl else None,
        "items": items,
        "matches": matches,
        "ticker": ticker,
        "ranking": ranking,
    }
    init_json = json.dumps(init_payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    rendered = (
        tpl.replace("__OG_TITLE__", html.escape(og_title, quote=True))
        .replace("__OG_DESC__", html.escape(og_desc, quote=True))
        .replace("__CANONICAL_URL__", html.escape(canonical_url, quote=True))
        .replace("__OG_IMAGE__", html.escape(f"{SITE}/og-cover.png?v=28", quote=True))
        .replace("__JSON_LD__", jsonld_str)
        # No member short to play: the page opens on the leagues' official shorts instead of an empty stage.
        .replace("__BODY_CLASS__", "" if items else "sq-watch")
        .replace("__INIT_DATA_JSON__", init_json)
    )
    headers = {"Cache-Control": "public, max-age=20"}
    if active is not None:
        headers["X-Robots-Tag"] = "noindex, follow"  # one-line member post: too thin for search
    return HTMLResponse(content=rendered, status_code=200, headers=headers)


@router.api_route("/shorts", methods=["GET", "HEAD"], response_class=HTMLResponse)
def page_tactical_shorts_hub(
    request: Request,
    match_id: str = "",
    league: str = "",
    home: str = "",
    away: str = "",
) -> HTMLResponse:
    dl = {
        "match_id": match_id,
        "league": league,
        "home": home,
        "away": away,
    }
    return _render_shorts_page(active_short_id=None, deeplink=dl)


@router.api_route("/shorts/{short_id}", methods=["GET", "HEAD"], response_class=HTMLResponse)
def page_tactical_short_detail(short_id: int, request: Request) -> HTMLResponse:
    return _render_shorts_page(active_short_id=short_id)


# ---------------------------------------------------------------------------
# Admin Moderation Delete (DELETE /api/shorts/{short_id})
# ---------------------------------------------------------------------------
@router.delete("/api/shorts/{short_id}")
def api_admin_delete_tactical_short(
    short_id: int,
    x_sportiq_admin_key: Optional[str] = Header(default=None, alias="X-SportIQ-Admin-Key"),
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
) -> Dict[str, Any]:
    """Deletes an offending tactical short under SportIQ's standard admin key verification."""
    _ensure_ready()
    eff_key = (x_sportiq_admin_key or x_admin_token or "").strip()
    from app import sportiq_member_upgrade as mu
    mu._require_admin_auth(eff_key)

    with _db_conn(write=True) as conn:
        row = conn.execute("SELECT id, headline FROM tactical_shorts WHERE id = ? LIMIT 1", (int(short_id),)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="삭제할 전술 숏츠를 찾을 수 없습니다.")
        conn.execute("DELETE FROM tactical_short_danmaku WHERE short_id = ?", (int(short_id),))
        conn.execute("DELETE FROM tactical_shorts WHERE id = ?", (int(short_id),))

    return {
        "ok": True,
        "deleted_id": int(short_id),
        "message": "불량 전술 숏츠가 관리자 권한으로 삭제되었습니다.",
    }


# ---------------------------------------------------------------------------
# Lightweight External Iframe Live Embed Card (GET /embed/shorts)
# ---------------------------------------------------------------------------
@router.api_route("/embed/shorts", methods=["GET", "HEAD"], response_class=HTMLResponse)
def page_embed_tactical_short_card(
    id: Optional[int] = None,
    match_id: str = "",
) -> HTMLResponse:
    """Ultra-lightweight (~220px) responsive iframe widget for WordPress & gyeonggipan.com."""
    _ensure_ready()
    item: Optional[Dict[str, Any]] = None
    if id is not None:
        item = get_tactical_short(int(id))
    if item is None and (match_id or "").strip():
        mid = match_id.strip()
        with _db_conn(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM tactical_shorts WHERE match_id = ? AND is_ai_seed = 0 ORDER BY id DESC LIMIT 1",
                (mid,),
            ).fetchone()
        if row:
            item = _row_to_short_dict(row, [])
    if item is None:
        hot = list_tactical_shorts(status="BATTLE", limit=1) or list_tactical_shorts(status="ALL", limit=1)
        item = hot[0] if hot else None

    if item is None:
        target_url = f"{SITE}/shorts"
        skin_icon = "⚽"
        lg = "SPORTIQ"
        matchup = "오늘의 빅매치 3D 전술 배틀"
        headline = "한 줄 승부예측을 3D 브로드캐스트 시뮬레이션으로 바로 확인하세요"
        agree_int, disagree_int, total_votes = 50, 50, 0
        status_badge = "● LIVE 3D"
        status_cls = "live"
    else:
        target_url = f"{SITE}/shorts/{int(item['id'])}"
        skin = str(item.get("sport_skin") or detect_sport_skin(item.get("league", "")))
        skin_icon = {"basketball": "🏀", "baseball": "⚾"}.get(skin, "⚽")
        lg = str(item.get("league") or "EPL")
        matchup = f"{item['home_team']} vs {item['away_team']}"
        headline = str(item.get("headline") or item.get("one_liner") or "")
        agree_int = int(round(float(item.get("agree_pct") if item.get("agree_pct") is not None else 50.0)))
        disagree_int = 100 - agree_int
        total_votes = int(item.get("agree_votes") or 0) + int(item.get("disagree_votes") or 0)
        st = str(item.get("status") or "LIVE").upper()
        if st == "HOLY_LAND":
            status_badge = f"👑 성지 +100P ({item.get('final_score') or 'FT'})"
            status_cls = "holy"
        elif st == "STUFFED":
            status_badge = f"🤡 파훼 박제 ({item.get('final_score') or 'FT'})"
            status_cls = "counter"
        elif item.get("has_counter"):
            status_badge = "⚡ VS COUNTER"
            status_cls = "counter"
        else:
            status_badge = "● LIVE 3D"
            status_cls = "live"

    bar_w = max(8, min(92, agree_int))
    _e = lambda s: html.escape(str(s or ""), quote=True)  # noqa: E731
    embed_html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta name="robots" content="noindex, follow">
  <title>{_e(matchup)} · SportIQ 3D 전술 숏츠 임베드</title>
  <style>
    *, *::before, *::after {{ box-sizing: border-box; }}
    html, body {{
      margin: 0; padding: 0; width: 100%; max-width: 100%; overflow-x: hidden;
      background: transparent;
      font-family: "Pretendard", -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans KR", sans-serif;
    }}
    .sq-em-card {{
      width: 100%; min-height: 198px; max-height: 220px;
      padding: 13px 15px; border-radius: 16px;
      background: linear-gradient(135deg, #0d1424 0%, #15223b 58%, #0f172a 100%);
      border: 1px solid rgba(56, 189, 248, 0.45);
      color: #f8fafc;
      display: flex; flex-direction: column; justify-content: space-between; gap: 8px;
      overflow: hidden;
    }}
    .sq-em-top {{
      display: flex; align-items: center; justify-content: space-between; gap: 6px; min-width: 0;
    }}
    .sq-em-tags {{
      display: flex; align-items: center; gap: 5px; min-width: 0; overflow: hidden;
    }}
    .sq-em-pill {{
      font-size: 11px; font-weight: 800; padding: 2px 8px; border-radius: 999px;
      white-space: nowrap; flex-shrink: 0;
    }}
    .sq-em-pill.lg {{ background: rgba(56, 189, 248, 0.18); border: 1px solid rgba(56, 189, 248, 0.45); color: #7dd3fc; }}
    .sq-em-pill.live {{ background: rgba(244, 63, 94, 0.9); color: #ffffff; }}
    .sq-em-pill.counter {{ background: linear-gradient(135deg, #f43f5e, #fb7185); color: #ffffff; }}
    .sq-em-pill.holy {{ background: linear-gradient(135deg, #ffd166, #f59e0b); color: #111827; }}
    .sq-em-brand {{ font-size: 11px; font-weight: 900; color: #94a3b8; white-space: nowrap; flex-shrink: 0; }}
    .sq-em-title {{
      margin: 0; font-size: 15px; font-weight: 900; line-height: 1.28; color: #ffffff;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }}
    .sq-em-sub {{
      margin: 2px 0 0; font-size: 12.5px; color: #cbd5e1;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }}
    .sq-em-gauge-row {{
      display: flex; align-items: center; justify-content: space-between; gap: 6px;
      font-size: 11.5px; font-weight: 800; margin-bottom: 4px;
    }}
    .sq-em-bar {{
      height: 8px; border-radius: 999px; overflow: hidden; background: #1e293b;
      display: flex; width: 100%; border: 1px solid rgba(255,255,255,0.12);
    }}
    .sq-em-cta {{
      display: flex; align-items: center; justify-content: center;
      width: 100%; min-height: 40px; padding: 8px 14px; border-radius: 11px;
      background: linear-gradient(135deg, #ffd166, #f59e0b);
      color: #111827; font-size: 13px; font-weight: 900; text-decoration: none;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }}
    .sq-em-cta:hover {{ filter: brightness(1.06); }}
  </style>
</head>
<body>
  <article class="sq-em-card" id="sqEmbedShortCard">
    <div class="sq-em-top">
      <div class="sq-em-tags">
        <span class="sq-em-pill lg">{skin_icon} {_e(lg)}</span>
        <span class="sq-em-pill {status_cls}">{_e(status_badge)}</span>
      </div>
      <span class="sq-em-brand">SportIQ 3D</span>
    </div>
    <div style="min-width:0;">
      <h1 class="sq-em-title">{_e(matchup)}</h1>
      <p class="sq-em-sub">{_e(headline)}</p>
    </div>
    <div>
      <div class="sq-em-gauge-row">
        <span style="color:#7dd3fc;">👍 찬성 {agree_int}%</span>
        <span style="color:#94a3b8;font-size:11px;">{total_votes:,}표 참여</span>
        <span style="color:#fda4af;">⚡ 반박 {disagree_int}%</span>
      </div>
      <div class="sq-em-bar">
        <div style="width:{bar_w}%;background:linear-gradient(90deg,#38bdf8,#539bf5);"></div>
        <div style="width:{100 - bar_w}%;background:linear-gradient(90deg,#fb7185,#f43f5e);"></div>
      </div>
    </div>
    <a class="sq-em-cta" href="{_e(target_url)}" target="_blank" rel="noopener noreferrer">⚡ 3D 구장에서 직접 반박하기 →</a>
  </article>
</body>
</html>"""
    return HTMLResponse(
        content=embed_html,
        status_code=200,
        headers={
            "Cache-Control": "public, max-age=20",
            "Content-Security-Policy": "frame-ancestors *;",
        },
    )
