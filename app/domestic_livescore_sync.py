"""Domestic Korean leagues real-time livescore bridge (WKBL, KBL, V-League, KBO).

Fetches live & finished scores with short timeouts (<=4s) and safe fallbacks from:
  1. WKBL official livecast (www.wkbl.or.kr/main/data/2026_main_sch.asp +
     /live11/path_live_player.asp + /live11/path_live_sms.asp) — real-time quarter
     scores, game clock, and final status.
  2. KBL official match API (api.kbl.or.kr/match/list).
  3. KOVO official schedule/live API (user-api.kovo.co.kr/stat/game-schedule).
  4. Naver Sports public schedule JSON (api-gw.sports.naver.com/schedule/games)
     with fast fail-open circuit breaker so cloud hosts where Naver drops TCP
     never stall the scoreboard.

Also provides:
  - Bidirectional domestic club name normalization (full/city/sponsor/English -> canonical short Korean).
  - 20s live-window TTL cache and last-known score preservation so transient
    upstream hiccups never blank out an in-progress score back to 0:0 / "-".
"""
from __future__ import annotations

import html as _html
import json
import logging
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, wait as _cf_wait
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

log = logging.getLogger("sportiq.domestic_livescore")

KST = timezone(timedelta(hours=9))
DEFAULT_HTTP_TIMEOUT = 3.6
LIVE_CACHE_TTL_SEC = 20.0
OFF_DAY_CACHE_TTL_SEC = 300.0
LAST_KNOWN_MAX_AGE_SEC = 10800.0
NAVER_FAIL_COOLDOWN_SEC = 120.0

DOMESTIC_LEAGUE_META: Dict[str, Tuple[str, str, str]] = {
    "WKBL": ("basketball", "WKBL", "WKBL 여자프로농구"),
    "KBL": ("basketball", "KBL", "KBL 남자프로농구"),
    "VLEAGUE_M": ("volleyball", "V-리그 남자부", "도드람 V-리그 남자부"),
    "VLEAGUE_W": ("volleyball", "V-리그 여자부", "도드람 V-리그 여자부"),
    "KBO": ("baseball", "KBO", "KBO 프로야구"),
}

# Bidirectional alias tables (compact lowercased key -> canonical Korean club name)
_WKBL_ALIASES: Dict[str, str] = {
    "우리은행": "우리은행",
    "아산우리은행": "우리은행",
    "우리은행우리won": "우리은행",
    "아산우리은행우리won": "우리은행",
    "아산우리은행우리원": "우리은행",
    "우리은행우리원": "우리은행",
    "우리won": "우리은행",
    "wooribank": "우리은행",
    "wooriwon": "우리은행",
    "wooriwonw": "우리은행",
    "asanwooribank": "우리은행",
    "hansaewooriw": "우리은행",
    "hansaewoori": "우리은행",
    "05": "우리은행",
    "신한은행": "신한은행",
    "인천신한은행": "신한은행",
    "신한은행에스버드": "신한은행",
    "인천신한은행에스버드": "신한은행",
    "에스버드": "신한은행",
    "shinhanbank": "신한은행",
    "shinhansbirds": "신한은행",
    "sbirds": "신한은행",
    "sbirdsw": "신한은행",
    "incheonshinhanbank": "신한은행",
    "07": "신한은행",
    "kb스타즈": "KB스타즈",
    "청주kb스타즈": "KB스타즈",
    "kb국민은행": "KB스타즈",
    "청주kb국민은행": "KB스타즈",
    "kb국민은행스타즈": "KB스타즈",
    "kbstars": "KB스타즈",
    "kbstarsw": "KB스타즈",
    "cheongjukbstars": "KB스타즈",
    "01": "KB스타즈",
    "삼성생명": "삼성생명",
    "용인삼성생명": "삼성생명",
    "삼성생명블루밍스": "삼성생명",
    "용인삼성생명블루밍스": "삼성생명",
    "블루밍스": "삼성생명",
    "samsunglife": "삼성생명",
    "samsungblueminx": "삼성생명",
    "blueminx": "삼성생명",
    "blueminxw": "삼성생명",
    "03": "삼성생명",
    "하나은행": "하나은행",
    "부천하나은행": "하나은행",
    "부천하나원큐": "하나은행",
    "하나원큐": "하나은행",
    "hanabank": "하나은행",
    "hana1q": "하나은행",
    "hana1qw": "하나은행",
    "bucheonhanabank": "하나은행",
    "09": "하나은행",
    "bnk썸": "BNK썸",
    "부산bnk썸": "BNK썸",
    "bnksum": "BNK썸",
    "bnksumw": "BNK썸",
    "busanbnksum": "BNK썸",
    "bnk": "BNK썸",
    "썸": "BNK썸",
    "11": "BNK썸",
}

_KBL_ALIASES: Dict[str, str] = {
    "원주db": "원주 DB",
    "원주db프로미": "원주 DB",
    "db프로미": "원주 DB",
    "db": "원주 DB",
    "창원lg": "창원 LG",
    "창원lg세이커스": "창원 LG",
    "lg세이커스": "창원 LG",
    "lg": "창원 LG",
    "서울sk": "서울 SK",
    "서울sk나이츠": "서울 SK",
    "sk나이츠": "서울 SK",
    "sk": "서울 SK",
    "수원kt": "수원 KT",
    "수원kt소닉붐": "수원 KT",
    "kt소닉붐": "수원 KT",
    "kt": "수원 KT",
    "부산kcc": "부산 KCC",
    "부산kcc이지스": "부산 KCC",
    "kcc이지스": "부산 KCC",
    "kcc": "부산 KCC",
    "안양정관장": "안양 정관장",
    "안양정관장레드부스터스": "안양 정관장",
    "정관장레드부스터스": "안양 정관장",
    "정관장": "안양 정관장",
    "울산현대모비스": "울산 현대모비스",
    "울산현대모비스피버스": "울산 현대모비스",
    "현대모비스": "울산 현대모비스",
    "현대모비스피버스": "울산 현대모비스",
    "서울삼성": "서울 삼성",
    "서울삼성썬더스": "서울 삼성",
    "삼성썬더스": "서울 삼성",
    "삼성": "서울 삼성",
    "고양소노": "고양 소노",
    "고양소노스카이거너스": "고양 소노",
    "소노": "고양 소노",
    "소노스카이거너스": "고양 소노",
    "대구한국가스공사": "대구 한국가스공사",
    "대구한국가스공사페가수스": "대구 한국가스공사",
    "한국가스공사": "대구 한국가스공사",
    "한국가스공사페가수스": "대구 한국가스공사",
}

_VLEAGUE_ALIASES: Dict[str, str] = {
    "대한항공": "대한항공",
    "인천대한항공": "대한항공",
    "인천대한항공점보스": "대한항공",
    "대한항공점보스": "대한항공",
    "현대캐피탈": "현대캐피탈",
    "천안현대캐피탈": "현대캐피탈",
    "천안현대캐피탈스카이워커스": "현대캐피탈",
    "현대캐피탈스카이워커스": "현대캐피탈",
    "kb손해보험": "KB손해보험",
    "의정부kb손해보험": "KB손해보험",
    "의정부kb손해보험스타즈": "KB손해보험",
    "kb손해보험스타즈": "KB손해보험",
    "우리카드": "우리카드",
    "서울우리카드": "우리카드",
    "서울우리카드우리won": "우리카드",
    "서울우리카드우리won프로배구단": "우리카드",
    "우리카드우리won": "우리카드",
    "한국전력": "한국전력",
    "수원한국전력": "한국전력",
    "수원한국전력빅스톰": "한국전력",
    "한국전력빅스톰": "한국전력",
    "삼성화재": "삼성화재",
    "대전삼성화재": "삼성화재",
    "대전삼성화재블루팡스": "삼성화재",
    "삼성화재블루팡스": "삼성화재",
    "ok저축은행": "OK저축은행",
    "안산ok저축은행": "OK저축은행",
    "부산ok저축은행": "OK저축은행",
    "ok저축은행읏맨": "OK저축은행",
    "ok금융그룹": "OK저축은행",
    "흥국생명": "흥국생명",
    "인천흥국생명": "흥국생명",
    "인천흥국생명핑크스파이더스": "흥국생명",
    "흥국생명핑크스파이더스": "흥국생명",
    "현대건설": "현대건설",
    "수원현대건설": "현대건설",
    "수원현대건설힐스테이트": "현대건설",
    "현대건설힐스테이트": "현대건설",
    "한국도로공사": "한국도로공사",
    "김천한국도로공사": "한국도로공사",
    "한국도로공사하이패스": "한국도로공사",
    "한국도로공사하이패스배구단": "한국도로공사",
    "gs칼텍스": "GS칼텍스",
    "서울gs칼텍스": "GS칼텍스",
    "gs칼텍스kixx": "GS칼텍스",
    "ibk기업은행": "IBK기업은행",
    "화성ibk기업은행": "IBK기업은행",
    "ibk기업은행알토스": "IBK기업은행",
    "정관장": "정관장",
    "대전정관장": "정관장",
    "정관장레드스파크스": "정관장",
    "페퍼저축은행": "SOOP 수퍼스",
    "ai페퍼스": "SOOP 수퍼스",
    "광주페퍼저축은행": "SOOP 수퍼스",
    "soop": "SOOP 수퍼스",
    "soopsoopers": "SOOP 수퍼스",
    "soop수퍼스": "SOOP 수퍼스",
}

_KBO_ALIASES: Dict[str, str] = {
    "lg": "LG 트윈스",
    "lg트윈스": "LG 트윈스",
    "kia": "KIA 타이거즈",
    "기아": "KIA 타이거즈",
    "kia타이거즈": "KIA 타이거즈",
    "기아타이거즈": "KIA 타이거즈",
    "삼성": "삼성 라이온즈",
    "삼성라이온즈": "삼성 라이온즈",
    "두산": "두산 베어스",
    "두산베어스": "두산 베어스",
    "kt": "KT 위즈",
    "kt위즈": "KT 위즈",
    "ssg": "SSG 랜더스",
    "ssg랜더스": "SSG 랜더스",
    "롯데": "롯데 자이언츠",
    "롯데자이언츠": "롯데 자이언츠",
    "한화": "한화 이글스",
    "한화이글스": "한화 이글스",
    "nc": "NC 다이노스",
    "nc다이노스": "NC 다이노스",
    "키움": "키움 히어로즈",
    "키움히어로즈": "키움 히어로즈",
}

_CACHE_LOCK = threading.Lock()
_DOMESTIC_LIVE_CACHE: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
_DOMESTIC_LAST_GOOD_SCORE: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
_KOVO_SEASON_CACHE: Tuple[float, str] = (0.0, "")
_NAVER_LAST_FAIL_TS: float = 0.0
_DOMESTIC_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="sq-dom-live")


def reset_domestic_live_caches() -> None:
    """Clear in-memory caches (for deterministic unit testing)."""
    global _KOVO_SEASON_CACHE, _NAVER_LAST_FAIL_TS
    with _CACHE_LOCK:
        _DOMESTIC_LIVE_CACHE.clear()
        _DOMESTIC_LAST_GOOD_SCORE.clear()
        _KOVO_SEASON_CACHE = (0.0, "")
        _NAVER_LAST_FAIL_TS = 0.0


def _compact_key(raw: str) -> str:
    return re.sub(r"[\s\.\-_·'\"()\[\]]+", "", _html.unescape(str(raw or ""))).lower()


def normalize_domestic_team_name(raw_name: str, league_code: str = "") -> str:
    """Normalize Korean/English/full/short club names into SportIQ canonical names."""
    s = _html.unescape(str(raw_name or "")).strip()
    if not s:
        return ""
    k = _compact_key(s)
    lg = str(league_code or "").strip().upper()
    if lg == "WKBL":
        if k in _WKBL_ALIASES:
            return _WKBL_ALIASES[k]
        for alias_k, canon in _WKBL_ALIASES.items():
            if len(alias_k) >= 3 and alias_k in k:
                return canon
        return s
    if lg == "KBL":
        if k in _KBL_ALIASES:
            return _KBL_ALIASES[k]
        for alias_k, canon in _KBL_ALIASES.items():
            if len(alias_k) >= 2 and alias_k in k:
                return canon
        return s
    if lg in ("VLEAGUE_M", "VLEAGUE_W"):
        if k in _VLEAGUE_ALIASES:
            return _VLEAGUE_ALIASES[k]
        for alias_k, canon in _VLEAGUE_ALIASES.items():
            if len(alias_k) >= 2 and alias_k in k:
                return canon
        return s
    if lg == "KBO":
        if k in _KBO_ALIASES:
            return _KBO_ALIASES[k]
        for alias_k, canon in _KBO_ALIASES.items():
            if len(alias_k) >= 2 and alias_k in k:
                return canon
        return s
    for tbl in (_WKBL_ALIASES, _VLEAGUE_ALIASES, _KBL_ALIASES, _KBO_ALIASES):
        if k in tbl:
            return tbl[k]
    return s


def _http_request_text(
    url: str,
    *,
    method: str = "GET",
    data: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = DEFAULT_HTTP_TIMEOUT,
) -> str:
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/xml, text/html, */*;q=0.8",
        "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
    }
    if headers:
        hdrs.update(headers)
    for unverified in (False, True):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            ctx = ssl._create_unverified_context() if unverified else None
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                if resp.status != 200:
                    return ""
                raw = resp.read()
                ct = str(resp.headers.get("Content-Type") or "").lower()
                if "euc-kr" in ct or "cp949" in ct:
                    return raw.decode("cp949", errors="replace")
                try:
                    return raw.decode("utf-8", errors="strict")
                except UnicodeDecodeError:
                    return raw.decode("cp949", errors="replace")
        except Exception as exc:
            if not unverified and ("SSL" in str(exc).upper() or "CERTIFICATE" in str(exc).upper()):
                continue
            return ""
    return ""


# ---------------------------------------------------------------------------
# 1. WKBL Official Real-Time Livecast Parser & Fetcher (www.wkbl.or.kr)
# ---------------------------------------------------------------------------
def parse_wkbl_main_schedule_html(html_text: str, target_ymd: str) -> List[Dict[str, Any]]:
    """Parse POST /main/data/2026_main_sch.asp cards for target_ymd (YYYY-MM-DD)."""
    if not html_text or not re.match(r"^\d{4}-\d{2}-\d{2}$", target_ymd):
        return []
    yy_mm_dd = f"{target_ymd[2:4]}.{target_ymd[5:7]}.{target_ymd[8:10]}"

    # Extract all livecast forms: gr0 -> {season_gu, game_type, game_no}
    forms_by_idx: Dict[str, Dict[str, str]] = {}
    for fm in re.finditer(r"<form[^>]+name=['\"]gr(\d*)['\"][^>]*>(.*?)</form>", html_text, flags=re.I | re.S):
        f_idx = fm.group(1) or ""
        f_body = fm.group(2)
        inputs = dict(
            re.findall(r"name=['\"]([^'\"]+)['\"][^>]*value=['\"]([^'\"]*)['\"]", f_body, flags=re.I)
        )
        sg = inputs.get(f"season_gu{f_idx}") or inputs.get("season_gu0") or inputs.get("season_gu") or ""
        gt = inputs.get(f"game_type{f_idx}") or inputs.get("game_type0") or inputs.get("game_type") or ""
        gn = inputs.get(f"game_no{f_idx}") or inputs.get("game_no0") or inputs.get("game_no") or ""
        if sg and gt and gn:
            forms_by_idx[f_idx] = {"season_gu": sg, "game_type": gt, "game_no": gn}

    # Split slider items cleanly by <li ...>
    cards = re.findall(r"<li\b[^>]*>(.*?)</li>", html_text, flags=re.I | re.S)
    out: List[Dict[str, Any]] = []
    for card in cards:
        if yy_mm_dd not in card:
            continue
        m_dt = re.search(rf"{re.escape(yy_mm_dd)}\([^)]+\)\s*(\d{{1,2}}:\d{{2}})", card)
        hhmm = m_dt.group(1) if m_dt else "19:00"
        if len(hhmm) == 4:
            hhmm = "0" + hhmm

        # Venue span after <span class='bar'></span>
        m_vn = re.search(r"class=['\"]bar['\"][^>]*></span>\s*<span[^>]*data-kr=['\"]([^'\"]+)['\"]", card, flags=re.I)
        venue = m_vn.group(1).strip() if m_vn else ""

        team_names = re.findall(r"<p[^>]+class=['\"][^'\"]*name[^'\"]*['\"][^>]*>(.*?)</p>", card, flags=re.I | re.S)
        team_names = [re.sub(r"<[^>]+>", "", _html.unescape(t)).strip() for t in team_names]
        if len(team_names) < 2:
            continue
        home = normalize_domestic_team_name(team_names[0], "WKBL")
        away = normalize_domestic_team_name(team_names[1], "WKBL")

        scores_raw = re.findall(r"<p[^>]+class=['\"][^'\"]*score[^'\"]*['\"][^>]*>(.*?)</p>", card, flags=re.I | re.S)
        scores_clean = [re.sub(r"\D+", "", s) for s in scores_raw]
        hs: Optional[int] = int(scores_clean[0]) if len(scores_clean) >= 2 and scores_clean[0] else None
        as_: Optional[int] = int(scores_clean[1]) if len(scores_clean) >= 2 and scores_clean[1] else None

        m_live = re.search(r"goLive(\d*)\s*\(\s*\)", card, flags=re.I)
        live_key = forms_by_idx.get(m_live.group(1) or "") if m_live else None

        out.append(
            {
                "league_code": "WKBL",
                "ymd": target_ymd,
                "hhmm": hhmm,
                "home": home,
                "away": away,
                "home_score": hs,
                "away_score": as_,
                "venue": venue,
                "live_key": live_key,
            }
        )
    return out


def parse_wkbl_live_xml(player_xml: str, sms_xml: str) -> Optional[Dict[str, Any]]:
    """Parse WKBL path_live_player.asp + path_live_sms.asp XML into live/final score & quarter."""
    team_cum_h: List[int] = []
    team_cum_a: List[int] = []
    if player_xml and "<team>" in player_xml:
        try:
            root_p = ET.fromstring(player_xml.strip())
            team_el = root_p.find("team")
            if team_el is not None:
                for q in range(1, 9):
                    hv = int((team_el.findtext(f"home_qu{q}") or "0").strip() or 0)
                    av = int((team_el.findtext(f"away_qu{q}") or "0").strip() or 0)
                    team_cum_h.append(hv)
                    team_cum_a.append(av)
        except Exception:
            pass

    # Extract per-quarter deltas from cumulative scores (Q1..Q4, OT1..OT4)
    q_parts: List[str] = []
    prev_h, prev_a = 0, 0
    latest_cum_h, latest_cum_a = 0, 0
    highest_q_idx = 0
    for idx, (ch, ca) in enumerate(zip(team_cum_h, team_cum_a), start=1):
        if ch > 0 or ca > 0:
            dh = max(0, ch - prev_h)
            da = max(0, ca - prev_a)
            q_lbl = f"Q{idx}" if idx <= 4 else f"OT{idx - 4}"
            q_parts.append(f"{q_lbl} {dh}-{da}")
            prev_h, prev_a = ch, ca
            latest_cum_h, latest_cum_a = ch, ca
            highest_q_idx = idx

    # Parse play-by-play SMS for exact quarter, clock, live score, and game-end signal
    last_q_code = ""
    last_event_text = ""
    last_clock = ""
    sms_h, sms_a = 0, 0
    has_sms_events = False
    is_finished = False
    is_quarter_end = False

    if sms_xml and "<playhistory>" in sms_xml:
        try:
            root_s = ET.fromstring(sms_xml.strip())
            events = [el.text.strip() for el in root_s.findall("playhistory") if el.text and el.text.strip()]
            for ev in events:
                parts = ev.split("|")
                if len(parts) < 3:
                    continue
                has_sms_events = True
                qc = parts[0].strip().upper()
                desc = parts[2].strip()
                sh = parts[3].strip() if len(parts) > 3 else ""
                sa = parts[4].strip() if len(parts) > 4 else ""
                clk = parts[5].strip() if len(parts) > 5 else ""
                if qc:
                    last_q_code = qc
                if desc:
                    last_event_text = desc
                if clk:
                    last_clock = clk
                if sh.isdigit() and sa.isdigit():
                    sms_h, sms_a = int(sh), int(sa)
                if "게임종료" in desc or "경기종료" in desc:
                    is_finished = True
            if events:
                is_quarter_end = ("쿼터종료" in last_event_text) and not is_finished
        except Exception:
            pass

    final_h = max(latest_cum_h, sms_h)
    final_a = max(latest_cum_a, sms_a)
    if not has_sms_events and final_h == 0 and final_a == 0:
        return None

    q_name_map = {
        "Q1": "1Q",
        "Q2": "2Q",
        "Q3": "3Q",
        "Q4": "4Q",
        "X1": "연장1",
        "X2": "연장2",
        "X3": "연장3",
        "X4": "연장4",
    }
    q_label = q_name_map.get(last_q_code) or (f"{highest_q_idx}Q" if 1 <= highest_q_idx <= 4 else (f"연장{highest_q_idx - 4}" if highest_q_idx > 4 else "진행중"))

    if is_finished:
        state = "post"
        status_badge = "종료"
    elif is_quarter_end and last_q_code == "Q2":
        state = "in"
        status_badge = "LIVE 전반 종료"
    elif is_quarter_end:
        state = "in"
        status_badge = f"LIVE {q_label} 종료"
    else:
        state = "in"
        clk_clean = last_clock if (last_clock and last_clock != "00:00") else ""
        status_badge = f"LIVE {q_label} {clk_clean}".strip()

    period_scores = " · ".join(q_parts)
    return {
        "state": state,
        "status_badge": status_badge,
        "home_score": final_h,
        "away_score": final_a,
        "period_scores": period_scores,
        "quarter_label": q_label,
    }


def fetch_wkbl_official_live_games(target_k: datetime, timeout: float = DEFAULT_HTTP_TIMEOUT) -> List[Dict[str, Any]]:
    """Fetch WKBL today/target games + live scores directly from wkbl.or.kr."""
    ymd = target_k.strftime("%Y-%m-%d")
    sch_html = _http_request_text(
        "https://www.wkbl.or.kr/main/data/2026_main_sch.asp",
        method="POST",
        data=b"",
        headers={"Referer": "https://www.wkbl.or.kr/main/"},
        timeout=min(timeout, 3.8),
    )
    cards = parse_wkbl_main_schedule_html(sch_html, ymd)
    if not cards:
        return []

    now_k = datetime.now(KST)
    out: List[Dict[str, Any]] = []
    for c in cards:
        hs = c.get("home_score")
        as_ = c.get("away_score")
        live_key = c.get("live_key")
        state = "pre"
        status_badge = "예정"
        period_scores = ""

        # If main schedule card already shows final numeric score
        if hs is not None and as_ is not None and (hs > 0 or as_ > 0):
            state = "post"
            status_badge = "종료"
        elif live_key:
            # Check if near/after kickoff (or past date) to query official live XML
            try:
                kh, km = [int(x) for x in str(c.get("hhmm") or "19:00").split(":")[:2]]
                kick_dt = target_k.replace(hour=kh, minute=km, second=0, microsecond=0)
                elapsed_min = (now_k - kick_dt).total_seconds() / 60.0
            except Exception:
                elapsed_min = 0.0
            if elapsed_min >= -15.0:
                sg = live_key["season_gu"]
                gt = live_key["game_type"]
                gn = live_key["game_no"]
                ref = {"Referer": "https://www.wkbl.or.kr/live11/realtime2.asp"}
                u_player = f"https://www.wkbl.or.kr/live11/path_live_player.asp?ckey={urllib.parse.quote(f'{sg}|{gt}|{gn}|', safe='|')}"
                u_sms = f"https://www.wkbl.or.kr/live11/path_live_sms.asp?season_gu0={sg}&game_type0={gt}&game_no0={gn}&quarter_gu0=H&seq0=0"
                f_p = _DOMESTIC_POOL.submit(_http_request_text, u_player, headers=ref, timeout=min(timeout, 3.5))
                f_s = _DOMESTIC_POOL.submit(_http_request_text, u_sms, headers=ref, timeout=min(timeout, 3.5))
                _cf_wait([f_p, f_s], timeout=min(timeout, 3.8))
                p_xml = f_p.result(timeout=0.05) if f_p.done() else ""
                s_xml = f_s.result(timeout=0.05) if f_s.done() else ""
                parsed_live = parse_wkbl_live_xml(p_xml, s_xml)
                if parsed_live:
                    state = parsed_live["state"]
                    status_badge = parsed_live["status_badge"]
                    hs = parsed_live["home_score"]
                    as_ = parsed_live["away_score"]
                    period_scores = parsed_live["period_scores"]

        out.append(
            {
                "league_code": "WKBL",
                "sport": "basketball",
                "ymd": ymd,
                "hhmm": c["hhmm"],
                "home": c["home"],
                "away": c["away"],
                "home_score": hs if hs is not None else 0,
                "away_score": as_ if as_ is not None else 0,
                "has_score": (hs is not None and as_ is not None and (hs > 0 or as_ > 0)) or state == "post",
                "state": state,
                "status_badge": status_badge,
                "period_scores": period_scores,
                "venue": c.get("venue") or "",
                "source": "wkbl_live",
            }
        )
    return out


# ---------------------------------------------------------------------------
# 2. KBL Official Match API Parser & Fetcher (api.kbl.or.kr)
# ---------------------------------------------------------------------------
def parse_kbl_match_list_live(payload: Any, target_ymd: str) -> List[Dict[str, Any]]:
    """Parse api.kbl.or.kr/match/list JSON into live/scheduled/finished KBL matches."""
    if not isinstance(payload, list):
        return []
    ymd_compact = target_ymd.replace("-", "")
    out: List[Dict[str, Any]] = []
    for it in payload:
        if not isinstance(it, dict):
            continue
        if str(it.get("gameDate") or "") != ymd_compact:
            continue
        home_raw = str(it.get("tnameH") or "").strip()
        away_raw = str(it.get("tnameA") or "").strip()
        if not home_raw or not away_raw:
            continue
        home = normalize_domestic_team_name(home_raw, "KBL")
        away = normalize_domestic_team_name(away_raw, "KBL")
        st_raw = str(it.get("gameStart") or "1900")
        hhmm = f"{st_raw[:2]}:{st_raw[2:4]}" if re.match(r"^\d{4}$", st_raw) else "19:00"
        try:
            hs = int(it.get("scoreH") or 0)
            as_ = int(it.get("scoreA") or 0)
        except (TypeError, ValueError):
            hs, as_ = 0, 0
        ended = it.get("isEnded") in (1, "1", True)
        q_raw = str(it.get("quarter") or it.get("gameQuarter") or it.get("statusName") or "").strip()
        if ended:
            state, badge = "post", "종료"
        elif hs > 0 or as_ > 0 or (q_raw and q_raw not in ("0", "예정")):
            state = "in"
            if re.match(r"^[1-4]$", q_raw):
                badge = f"LIVE {q_raw}Q"
            elif q_raw:
                badge = f"LIVE {q_raw}" if not q_raw.upper().startswith("LIVE") else q_raw
            else:
                badge = "LIVE 진행중"
        else:
            state, badge = "pre", "예정"
        out.append(
            {
                "league_code": "KBL",
                "sport": "basketball",
                "ymd": target_ymd,
                "hhmm": hhmm,
                "home": home,
                "away": away,
                "home_score": hs,
                "away_score": as_,
                "has_score": (hs > 0 or as_ > 0) or ended,
                "state": state,
                "status_badge": badge,
                "period_scores": "",
                "venue": str(it.get("stadiumnameF") or it.get("stadiumname") or "").strip(),
                "source": "kbl_official",
            }
        )
    return out


def fetch_kbl_official_live_games(target_k: datetime, timeout: float = DEFAULT_HTTP_TIMEOUT) -> List[Dict[str, Any]]:
    ymd = target_k.strftime("%Y-%m-%d")
    yyyymmdd = target_k.strftime("%Y%m%d")
    txt = _http_request_text(
        f"https://api.kbl.or.kr/match/list?fromDate={yyyymmdd}&toDate={yyyymmdd}&seasonGrade=1",
        headers={
            "Channel": "WEB",
            "TeamCode": "XX",
            "Origin": "https://www.kbl.or.kr",
            "Referer": "https://www.kbl.or.kr/",
        },
        timeout=min(timeout, 3.5),
    )
    if not txt:
        return []
    try:
        return parse_kbl_match_list_live(json.loads(txt), ymd)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# 3. KOVO Official Live/Schedule API Parser & Fetcher (user-api.kovo.co.kr)
# ---------------------------------------------------------------------------
def parse_kovo_schedule_live(payload: Any, target_ymd: str) -> List[Dict[str, Any]]:
    """Parse KOVO user-api /stat/game-schedule JSON for target_ymd."""
    content = payload.get("content") if isinstance(payload, dict) else payload
    if not isinstance(content, list):
        return []
    out: List[Dict[str, Any]] = []
    for it in content:
        if not isinstance(it, dict):
            continue
        if str(it.get("gdate") or "") != target_ymd:
            continue
        if str(it.get("leagueCode") or "") != "201":
            continue
        lg_code = {"1": "VLEAGUE_M", "2": "VLEAGUE_W"}.get(str(it.get("gender") or ""))
        if not lg_code:
            continue
        home = normalize_domestic_team_name(str(it.get("hsname") or it.get("hname") or ""), lg_code)
        away = normalize_domestic_team_name(str(it.get("asname") or it.get("aname") or ""), lg_code)
        if not home or not away:
            continue
        try:
            hs = int(it.get("hspoint") or 0)
            as_ = int(it.get("aspoint") or 0)
        except (TypeError, ValueError):
            hs, as_ = 0, 0
        set_parts: List[str] = []
        active_set = 0
        for s_idx in range(1, 6):
            sv_h = int(it.get(f"hscore{s_idx}") or it.get(f"hset{s_idx}") or it.get(f"hs{s_idx}point") or 0)
            sv_a = int(it.get(f"ascore{s_idx}") or it.get(f"aset{s_idx}") or it.get(f"as{s_idx}point") or 0)
            if sv_h > 0 or sv_a > 0:
                set_parts.append(f"{s_idx}세트 {sv_h}-{sv_a}")
                active_set = s_idx
        # KOVO fills each set's points some time after the set ends (12-10: 2:0 in sets while only
        # 1세트 points were in). Say so instead of showing a line that looks like only one set was played.
        for s_idx in range(len(set_parts) + 1, min(5, hs + as_) + 1):
            set_parts.append(f"{s_idx}세트 기록 대기")
        # KOVO fills "result" (W/L) for whoever leads as soon as the first set ends, so it is
        # not an end signal. A game is over when the end time is recorded or a side has 3 sets.
        ended = bool(str(it.get("getime") or "").strip()) or max(hs, as_) >= 3
        if ended:
            state, badge = "post", "종료"
        elif hs > 0 or as_ > 0 or active_set > 0:
            state = "in"
            badge = f"LIVE {max(active_set, min(5, hs + as_ + 1))}세트"
        else:
            state, badge = "pre", "예정"
        out.append(
            {
                "league_code": lg_code,
                "sport": "volleyball",
                "ymd": target_ymd,
                "hhmm": str(it.get("gstime") or "19:00")[:5],
                "home": home,
                "away": away,
                "home_score": hs,
                "away_score": as_,
                "has_score": (hs > 0 or as_ > 0 or bool(set_parts)) or state == "post",
                "state": state,
                "status_badge": badge,
                "period_scores": " · ".join(set_parts),
                "venue": str(it.get("place") or "").strip(),
                "source": "kovo_official",
            }
        )
    return out


def fetch_kovo_official_live_games(target_k: datetime, timeout: float = DEFAULT_HTTP_TIMEOUT) -> List[Dict[str, Any]]:
    global _KOVO_SEASON_CACHE
    ymd = target_k.strftime("%Y-%m-%d")
    hdr = {"Accept-Language": "ko", "Referer": "https://kovo.co.kr/", "Accept": "application/json"}
    now_m = time.monotonic()
    with _CACHE_LOCK:
        sc_ts, sc_val = _KOVO_SEASON_CACHE
    if not sc_val or (now_m - sc_ts) > 21600.0:
        s_txt = _http_request_text(
            "https://user-api.kovo.co.kr/stat/season-list?gcode=001",
            headers=hdr,
            timeout=min(timeout, 3.0),
        )
        if s_txt:
            try:
                s_list = (json.loads(s_txt) or {}).get("payload") or []
                cand = sorted(
                    (x for x in s_list if isinstance(x, dict) and x.get("seasonCode")),
                    key=lambda x: str(x["seasonCode"]),
                    reverse=True,
                )
                if cand:
                    sc_val = str(cand[0]["seasonCode"])
                    with _CACHE_LOCK:
                        _KOVO_SEASON_CACHE = (now_m, sc_val)
            except Exception:
                pass
    if not sc_val:
        return []
    q = urllib.parse.urlencode({"seasonCode": sc_val, "leagueCode": "201"})
    txt = _http_request_text(
        f"https://user-api.kovo.co.kr/stat/game-schedule?{q}",
        headers=hdr,
        timeout=min(timeout, 3.5),
    )
    if not txt:
        return []
    try:
        js = json.loads(txt)
        return parse_kovo_schedule_live(js.get("payload") if isinstance(js, dict) else js, ymd)
    except Exception:
        return []


# ---------------------------------------------------------------------------
# 4. Naver Sports Public Schedule JSON Parser & Safe Fetcher
# ---------------------------------------------------------------------------
_NAVER_CAT_TO_LEAGUE: Dict[str, str] = {
    "wkbl": "WKBL",
    "kbl": "KBL",
    "kovo": "VLEAGUE_M",
    "wkovo": "VLEAGUE_W",
    "kbo": "KBO",
}


def parse_naver_domestic_games(payload: Any, target_ymd: str) -> List[Dict[str, Any]]:
    """Parse api-gw.sports.naver.com/schedule/games JSON for domestic leagues."""
    if not isinstance(payload, dict):
        return []
    games = ((payload.get("result") or {}).get("games")) or payload.get("games") or []
    if not isinstance(games, list):
        return []
    out: List[Dict[str, Any]] = []
    for g in games:
        if not isinstance(g, dict) or g.get("cancel"):
            continue
        cat_id = str(g.get("categoryId") or g.get("sectionId") or "").strip().lower()
        lg_code = _NAVER_CAT_TO_LEAGUE.get(cat_id)
        if not lg_code:
            continue
        sport, _, _ = DOMESTIC_LEAGUE_META[lg_code]
        dt_str = str(g.get("gameDateTime") or g.get("gameDate") or "").strip()
        if dt_str and not dt_str.startswith(target_ymd):
            continue
        m_hm = re.search(r"(\d{2}:\d{2})", str(g.get("gameStartTime") or dt_str))
        hhmm = m_hm.group(1) if m_hm else "19:00"
        home = normalize_domestic_team_name(str(g.get("homeTeamName") or ""), lg_code)
        away = normalize_domestic_team_name(str(g.get("awayTeamName") or ""), lg_code)
        if not home or not away:
            continue
        sc_code = str(g.get("statusCode") or "").strip().upper()
        if sc_code in ("CANCELED", "CANCELLED", "POSTPONED", "SUSPENDED"):
            continue
        st_info = str(g.get("statusInfo") or "").strip()
        try:
            hs = int(float(g.get("homeTeamScore") or 0))
            as_ = int(float(g.get("awayTeamScore") or 0))
        except (TypeError, ValueError):
            hs, as_ = 0, 0
        if sc_code in ("STARTED", "LIVE", "ING", "IN_PROGRESS") or any(
            tok in st_info for tok in ("Q", "쿼터", "세트", "전반", "후반", "회초", "회말", "연장")
        ):
            state = "in"
            badge = f"LIVE {st_info}".strip() if st_info else "LIVE 진행중"
        elif sc_code in ("RESULT", "ENDED", "END", "FINAL") or "종료" in st_info:
            state = "post"
            badge = "종료"
        else:
            state = "pre"
            badge = "예정"
        out.append(
            {
                "league_code": lg_code,
                "sport": sport,
                "ymd": target_ymd,
                "hhmm": hhmm,
                "home": home,
                "away": away,
                "home_score": hs,
                "away_score": as_,
                "has_score": (hs > 0 or as_ > 0) or state == "post",
                "state": state,
                "status_badge": badge,
                "period_scores": st_info if state == "in" else "",
                "venue": str(g.get("stadium") or "").strip(),
                "source": "naver_gw",
            }
        )
    return out


def fetch_naver_domestic_games(target_k: datetime, timeout: float = DEFAULT_HTTP_TIMEOUT) -> List[Dict[str, Any]]:
    """Optional Naver Sports live JSON query with 4s timeout & fail-open circuit breaker."""
    global _NAVER_LAST_FAIL_TS
    now_m = time.monotonic()
    with _CACHE_LOCK:
        if (now_m - _NAVER_LAST_FAIL_TS) < NAVER_FAIL_COOLDOWN_SEC:
            return []
    ymd = target_k.strftime("%Y-%m-%d")
    hdrs = {
        "Referer": "https://m.sports.naver.com/schedule/",
        "Origin": "https://m.sports.naver.com",
        "Accept": "application/json, text/plain, */*",
    }
    urls = [
        f"https://api-gw.sports.naver.com/schedule/games?fields=basic,schedule&upperCategoryId=basketball&fromDate={ymd}&toDate={ymd}",
        f"https://api-gw.sports.naver.com/schedule/games?fields=basic,schedule&upperCategoryId=volleyball&fromDate={ymd}&toDate={ymd}",
    ]
    if 3 <= target_k.month <= 11:
        urls.append(
            f"https://api-gw.sports.naver.com/schedule/games?fields=basic,schedule&upperCategoryId=kbaseball&fromDate={ymd}&toDate={ymd}"
        )
    futs = [_DOMESTIC_POOL.submit(_http_request_text, u, headers=hdrs, timeout=min(timeout, 3.2)) for u in urls]
    done, not_done = _cf_wait(futs, timeout=min(timeout, 3.5))
    for nf in not_done:
        nf.cancel()
    out: List[Dict[str, Any]] = []
    any_ok = False
    for fut in done:
        try:
            txt = fut.result(timeout=0.05) or ""
        except Exception:
            txt = ""
        if not txt:
            continue
        try:
            parsed = parse_naver_domestic_games(json.loads(txt), ymd)
            any_ok = True
            out.extend(parsed)
        except Exception:
            continue
    if not any_ok:
        with _CACHE_LOCK:
            _NAVER_LAST_FAIL_TS = time.monotonic()
    return out


# ---------------------------------------------------------------------------
# 5. Unified Aggregator + Last-Known Score Preservation
# ---------------------------------------------------------------------------
def _record_priority(rec: Dict[str, Any]) -> Tuple[int, int, int, int]:
    st = str(rec.get("state") or "pre")
    tot = int(rec.get("home_score") or 0) + int(rec.get("away_score") or 0)
    if st == "post" and tot > 0:
        st_rank = 4
    elif st == "in" and tot > 0:
        st_rank = 3
    elif st == "in":
        st_rank = 2
    elif st == "post":
        st_rank = 1
    else:
        st_rank = 0
    has_per = 1 if str(rec.get("period_scores") or "").strip() else 0
    src_rank = {"wkbl_live": 4, "kbl_official": 4, "kovo_official": 4, "naver_gw": 3}.get(
        str(rec.get("source") or ""), 1
    )
    return (st_rank, tot, has_per, src_rank)


def fetch_domestic_realtime_scores(
    target_k: datetime,
    date_offset: int = 0,
    timeout: float = 4.0,
) -> List[Dict[str, Any]]:
    """Aggregate live/finished domestic scores with 20s TTL for today and safe fallback."""
    off_i = int(date_offset or 0)
    if abs(off_i) > 5:
        return []
    ymd = target_k.strftime("%Y-%m-%d")
    ck = f"{off_i}:{ymd}"
    ttl = LIVE_CACHE_TTL_SEC if off_i == 0 else OFF_DAY_CACHE_TTL_SEC
    now_m = time.monotonic()

    with _CACHE_LOCK:
        cached = _DOMESTIC_LIVE_CACHE.get(ck)
        if cached and (now_m - cached[0]) < ttl:
            return [dict(x) for x in cached[1]]

    futs = {
        "wkbl": _DOMESTIC_POOL.submit(fetch_wkbl_official_live_games, target_k, min(timeout, 3.8)),
        "kbl": _DOMESTIC_POOL.submit(fetch_kbl_official_live_games, target_k, min(timeout, 3.5)),
        "kovo": _DOMESTIC_POOL.submit(fetch_kovo_official_live_games, target_k, min(timeout, 3.5)),
        "naver": _DOMESTIC_POOL.submit(fetch_naver_domestic_games, target_k, min(timeout, 3.2)),
    }
    done, not_done = _cf_wait(list(futs.values()), timeout=min(timeout, 4.0))
    for nf in not_done:
        nf.cancel()

    by_pair: Dict[Tuple[str, Any], Dict[str, Any]] = {}
    for fut in done:
        try:
            rows = fut.result(timeout=0.05) or []
        except Exception:
            rows = []
        for rec in rows:
            lg = str(rec.get("league_code") or "").upper()
            h = normalize_domestic_team_name(str(rec.get("home") or ""), lg)
            a = normalize_domestic_team_name(str(rec.get("away") or ""), lg)
            if not lg or not h or not a:
                continue
            rec = dict(rec)
            rec["home"] = h
            rec["away"] = a
            pk = (lg, frozenset([h, a]))
            prev = by_pair.get(pk)
            if prev is None or _record_priority(rec) > _record_priority(prev):
                by_pair[pk] = rec

    merged = list(by_pair.values())
    with _CACHE_LOCK:
        _DOMESTIC_LIVE_CACHE[ck] = (time.monotonic(), [dict(x) for x in merged])
        if len(_DOMESTIC_LIVE_CACHE) > 16:
            for old_k in list(_DOMESTIC_LIVE_CACHE.keys())[:-16]:
                _DOMESTIC_LIVE_CACHE.pop(old_k, None)
        for rec in merged:
            hs = int(rec.get("home_score") or 0)
            as_ = int(rec.get("away_score") or 0)
            if hs > 0 or as_ > 0:
                sk = (ymd, rec["league_code"], rec["home"], rec["away"])
                _DOMESTIC_LAST_GOOD_SCORE[sk] = {
                    "ts": time.monotonic(),
                    "home_score": hs,
                    "away_score": as_,
                    "state": rec["state"],
                    "status_badge": rec["status_badge"],
                    "period_scores": rec.get("period_scores") or "",
                    "source": rec.get("source") or "domestic_live",
                }
    return merged


def _stored_final_score(ymd: str, lg: str, home: str, away: str) -> Optional[Tuple[int, int]]:
    """Final score the match hub saved on the day of the game. The WKBL site only lists nearby days, so a
    game from three days ago came back as "종료·집계중 0-0" although its score was known here."""
    try:
        from app import sportiq_pro_hub as ph
        ph._init_tables()
        with ph._hub_conn(write=False) as conn:
            rows = conn.execute(
                "SELECT home_team, away_team, home_score, away_score FROM pro_hub_matches "
                "WHERE match_date = ? AND state = 'post' AND sport = ?",
                (ymd, DOMESTIC_LEAGUE_META[lg][0]),
            ).fetchall()
        for r in rows:
            rh = normalize_domestic_team_name(str(r["home_team"] or ""), lg)
            ra = normalize_domestic_team_name(str(r["away_team"] or ""), lg)
            if {rh, ra} != {home, away}:
                continue
            hs, as_ = int(r["home_score"]), int(r["away_score"])
            if hs == as_:
                continue
            return (hs, as_) if rh == home else (as_, hs)
    except Exception:
        pass
    return None


def _league_final_score(ymd: str, lg: str, home: str, away: str) -> Optional[Tuple[int, int]]:
    """Final score from the league's own season schedule, for a game the match hub never saved as finished."""
    try:
        from app import sportiq_lounge_router as lr
        games, _src = lr._fetch_official_kr_schedule_v4710(lg)
        for g in games or []:
            if g.get("date") != ymd or g.get("hs") is None or g.get("as") is None:
                continue
            gh = normalize_domestic_team_name(str(g.get("home") or ""), lg)
            ga = normalize_domestic_team_name(str(g.get("away") or ""), lg)
            hs, as_ = int(g["hs"]), int(g["as"])
            if {gh, ga} != {home, away} or hs == as_:
                continue
            return (hs, as_) if gh == home else (as_, hs)
    except Exception:
        pass
    return None


def apply_domestic_last_known_guard(items: List[Dict[str, Any]], target_k: datetime) -> int:
    """Preserve last-known live/final domestic scores on transient upstream failure,
    and update any truly unscored live item copy to '공식 기록 수신 대기중'."""
    if not items:
        return 0
    ymd = target_k.strftime("%Y-%m-%d")
    now_m = time.monotonic()
    restored = 0
    unscored: List[Tuple[Dict[str, Any], str, str, str]] = []
    with _CACHE_LOCK:
        for it in items:
            if not isinstance(it, dict):
                continue
            lg = str(it.get("league_code") or "").strip().upper()
            if lg not in DOMESTIC_LEAGUE_META:
                continue
            h = normalize_domestic_team_name(str(it.get("home") or ""), lg)
            a = normalize_domestic_team_name(str(it.get("away") or ""), lg)
            if not h or not a:
                continue
            hs = int(it.get("home_score") or 0)
            as_ = int(it.get("away_score") or 0)
            st = str(it.get("state") or "pre")
            sk = (ymd, lg, h, a)
            sk_rev = (ymd, lg, a, h)
            if hs > 0 or as_ > 0:
                _DOMESTIC_LAST_GOOD_SCORE[sk] = {
                    "ts": now_m,
                    "home_score": hs,
                    "away_score": as_,
                    "state": st,
                    "status_badge": str(it.get("status_badge") or ""),
                    "period_scores": str(it.get("period_scores") or ""),
                    "source": str(it.get("_src_v4616") or "domestic_live"),
                }
                continue
            if st in ("in", "post"):
                prev = _DOMESTIC_LAST_GOOD_SCORE.get(sk)
                flipped = False
                if prev is None:
                    prev = _DOMESTIC_LAST_GOOD_SCORE.get(sk_rev)
                    flipped = prev is not None
                if prev and (now_m - float(prev.get("ts") or 0.0)) <= LAST_KNOWN_MAX_AGE_SEC:
                    it["home_score"] = int(prev["away_score"] if flipped else prev["home_score"])
                    it["away_score"] = int(prev["home_score"] if flipped else prev["away_score"])
                    if prev.get("status_badge"):
                        it["status_badge"] = str(prev["status_badge"])
                    if prev.get("period_scores"):
                        it["period_scores"] = str(prev["period_scores"])
                    if prev.get("state") == "post":
                        it["state"] = "post"
                    restored += 1
                elif st == "post":
                    unscored.append((it, lg, h, a))
                elif st == "in":
                    ps = str(it.get("period_scores") or "").strip()
                    if not ps or ps == "실시간 스코어 연동중":
                        it["period_scores"] = "공식 기록 수신 대기중"
    # Outside the lock: the league lookup can take a few seconds.
    for it, lg, h, a in unscored:
        final = _stored_final_score(ymd, lg, h, a) or _league_final_score(ymd, lg, h, a)
        if final:
            it["home_score"], it["away_score"] = final
            it["status_badge"] = "종료"
            if "집계중" in str(it.get("period_scores") or ""):
                it["period_scores"] = ""
            restored += 1
    return restored
