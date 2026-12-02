"""라운지 '해외파' 게시판 자동 글(2026-11-29~).

빈 게시판으로 사람을 부르지 않으려고, 기록 글이 먼저 쌓이게 한다.
- 매일 09:00(한국시간) 뒤: "어젯밤 해외파 출전 기록" — 지난 24시간 동안 끝난 소속 팀 경기와 선수의 출전 상태
  (선발·교체·벤치·명단 제외, 골·도움). 끝난 경기가 없는 날(2026-12-02~)은 대신 "오늘 해외파 경기"(오늘 09시~내일 09시
  소속 팀 경기)를 올린다. 단 그 주 시간표 글이 다루는 날(목·금, 시간표가 이미 있는 토·일)에는 겹치지 않게 올리지 않는다.
- 매주 목요일 09:30 뒤(늦어도 금요일): "이번 주 해외파 경기 시간표" — 지금부터 일요일 밤까지 소속 팀 경기(한국시간).
데이터: 징크 공개 API(https://api.zynktv.com/api/v1/public/players). ESPN 선수 정보·경기 명단 기준.
글은 community_member_posts에 league='OVERSEAS', 작성자 '징크 기록봇'으로 직접 넣는다(사람 글과 같은 목록).
글 id가 날짜·주로 정해져 있어 같은 글을 두 번 넣지 않는다. 관리자가 지운 글(tombstone)은 다시 넣지 않는다.
SPORTIQ_OVERSEAS_BOT=0이면 켜지지 않는다. 테스트(unittest/pytest) 중에도 켜지지 않는다.
"""
import json
import logging
import os
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))
LEAGUE = "OVERSEAS"
AUTHOR = "징크 기록봇"
BADGE = "자동 기록"
ZYNK_API = os.environ.get("ZYNK_PLAYERS_API", "https://api.zynktv.com/api/v1/public/players")
DAILY_AT = (9, 0)
WEEKLY_AT = (3, 9, 30)  # 목요일(weekday 3) 09:30
WEEKLY_LAST_DAY = 4  # 금요일(weekday 4)까지만 밀린 주간 글을 올린다
TICK_SECONDS = 600
FOOTER = "기록: 징크 zynktv.com/players · ESPN 명단 기준 · 자동으로 올라오는 글입니다."
# 출전 기록(아침) 글에만: 같은 시간 창의 '해외파 3줄'과 밤사이 결과를 한 페이지로 보는 징크 아침 브리핑
DAILY_LINK = "아침 3줄과 밤사이 경기 결과: zynktv.com/briefing"
WEEKDAY = "월화수목금토일"

_started = False


# ---------- 데이터 ----------
def _get_json(url: str, timeout: float = 60.0) -> Optional[Any]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "sportiq-overseas-bot", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except Exception:  # noqa: BLE001
        return None


def fetch_cards() -> List[Dict[str, Any]]:
    """선수 48명 각자의 카드(다음 경기 5·최근 경기 5와 출전 기록)."""
    lst = _get_json(ZYNK_API, timeout=120)
    out: List[Dict[str, Any]] = []
    for p in (lst or {}).get("players", []):
        if not p.get("available"):
            continue
        c = _get_json(f"{ZYNK_API}/{p['slug']}")
        if c and c.get("available"):
            out.append(c)
    return out


def _kst(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(KST)


def _day(d: datetime) -> str:
    return f"{d.month}/{d.day}({WEEKDAY[d.weekday()]})"


def _team(c: Dict[str, Any]) -> str:
    return c.get("team_ko") or c.get("team") or ""


def _appearance_text(a: Dict[str, Any]) -> str:
    base = a.get("status") or ""
    if base == "선발" and a.get("subbed_out"):
        base = "선발(교체 아웃)"
    extra = []
    if a.get("goals"):
        extra.append(f"{a['goals']}골")
    if a.get("assists"):
        extra.append(f"{a['assists']}도움")
    if a.get("red"):
        extra.append("퇴장")
    elif a.get("yellow"):
        extra.append("경고")
    return " · ".join([base] + extra)


# ---------- 글 만들기 ----------
def daily_post(cards: List[Dict[str, Any]], now: datetime) -> Optional[Tuple[str, str, str, List[str]]]:
    """(id, 제목, 본문, 태그). 지난 24시간(전날 09:00~오늘 09:00 KST) 안에 끝난 경기가 없으면 None."""
    now = now.astimezone(KST)
    end = now.replace(hour=DAILY_AT[0], minute=DAILY_AT[1], second=0, microsecond=0)
    start = end - timedelta(days=1)
    rows = []
    for c in cards:
        for f in c.get("recent") or []:
            k = _kst(f["kickoff_utc"])
            if not (start <= k < end) or not f.get("score"):
                continue
            a = f.get("appearance")
            # 스코어는 홈-원정 순서라 경기도 홈 vs 원정으로 쓴다(원정 팀 이름을 앞에 쓰면 4-0 패가 4-0 승처럼 읽힌다)
            outcome = f.get("outcome") or ""
            line = (f"{c['name_ko']} — {f['home_ko']} {f['score']} {f['away_ko']} "
                    f"({_team(c)} {outcome}) · {_appearance_text(a) if a else '출전 기록 확인 중'}")
            played = bool(a and a.get("status") in ("선발", "교체 출전"))
            score = (a or {}).get("goals", 0) * 3 + (a or {}).get("assists", 0) * 2 + (1 if played else 0)
            game = f"{f['home_ko']} {f['score']} {f['away_ko']}"
            rows.append((k, score, line, c["name_ko"], a, game))
    if not rows:
        return None
    rows.sort(key=lambda r: (r[0], -r[1]))
    stars = [r for r in sorted(rows, key=lambda r: -r[1]) if r[4] and (r[4].get("goals") or r[4].get("assists"))][:2]
    head = ", ".join(f"{r[3]} {_appearance_text(r[4]).split(' · ', 1)[-1]}" for r in stars)
    played = [r for r in rows if r[4] and r[4].get("status") in ("선발", "교체 출전")]
    body = [f"{_day(start)} 09시 ~ {_day(end)} 09시(한국시간)에 끝난 해외파 소속 팀 경기와 출전 기록입니다.", ""]
    if played:
        title = f"[출전 기록] {_day(end)} 해외파 {len(played)}명 출전" + (f" — {head}" if head else "")
        body += [f"• {r[2]}" for r in played]
    else:
        # 뛴 선수가 없는 날: "0명 출전" 대신 누가 어떤 상태였는지, 팀 경기 결과는 어땠는지를 쓴다.
        names = list(dict.fromkeys(r[3] for r in rows))
        status = {r[3]: (_appearance_text(r[4]) if r[4] else "출전 기록 확인 중") for r in rows}
        if len(names) <= 2:
            who = ", ".join(f"{n} {status[n].replace('(미출전)', '')}" for n in names)
        else:
            who = f"{len(names)}명 미출전"
        title = f"[출전 기록] {_day(end)} 해외파 출전 없음 — {who}"
        body.append("• 이 시간에 뛴 선수가 없습니다. 소속 팀 경기 결과:")
        games: Dict[str, List[str]] = {}
        for r in rows:
            games.setdefault(r[5], []).append(f"{r[3]} {status[r[3]]}")
        body += [f"  - {g} — {', '.join(dict.fromkeys(ps))}" for g, ps in games.items()]
        body += ["", DAILY_LINK, FOOTER]
        return f"mp_bot_overseas_daily_{end:%Y%m%d}", title[:140], "\n".join(body)[:4000], ["#해외파", "#출전기록"]
    # 뛰지 않은 선수는 이름만 한 줄로(글이 너무 길어지지 않게)
    for label, test in (("벤치(미출전)", lambda a: a and a.get("status") == "벤치(미출전)"),
                        ("명단 제외", lambda a: a and a.get("status") == "명단 제외"),
                        ("출전 기록 확인 중", lambda a: not a)):
        names = [r[3] for r in rows if test(r[4])]
        if names:
            body.append(f"{label}: {', '.join(dict.fromkeys(names))}")
    body += ["", DAILY_LINK, FOOTER]
    return f"mp_bot_overseas_daily_{end:%Y%m%d}", title[:140], "\n".join(body)[:4000], ["#해외파", "#출전기록"]


def today_post(cards: List[Dict[str, Any]], now: datetime) -> Optional[Tuple[str, str, str, List[str]]]:
    """밤사이 끝난 경기가 없는 날: 오늘 09:00~내일 09:00(KST) 소속 팀 경기. 아침 글과 같은 id(하루 한 글)."""
    now = now.astimezone(KST)
    start = now.replace(hour=DAILY_AT[0], minute=DAILY_AT[1], second=0, microsecond=0)
    end = start + timedelta(days=1)
    games: Dict[str, Dict[str, Any]] = {}
    for c in cards:
        for f in c.get("next") or []:
            k = _kst(f["kickoff_utc"])
            if not (start <= k < end):
                continue
            g = games.setdefault(f"{f['kickoff_utc']}|{f['home']}|{f['away']}", {"k": k, "f": f, "team": _team(c), "players": []})
            if c["name_ko"] not in g["players"]:
                g["players"].append(c["name_ko"])
    if not games:
        return None
    rows = sorted(games.values(), key=lambda g: g["k"])
    names = list(dict.fromkeys(n for g in rows for n in g["players"]))
    who = "·".join(names[:3]) + (f" 외 {len(names) - 3}명" if len(names) > 3 else "")
    title = f"[오늘 경기] {_day(start)} 해외파 {len(rows)}경기 — {who}"
    body = [f"어젯밤에는 끝난 해외파 소속 팀 경기가 없었습니다. {_day(start)} 09시 ~ {_day(end)} 09시(한국시간)에 열리는 경기입니다.",
            "출전 여부는 경기 직전 명단이 나와야 알 수 있어요.", ""]
    for g in rows:
        f = g["f"]
        when = f"{g['k']:%H:%M}" if g["k"].date() == start.date() else f"{_day(g['k'])} {g['k']:%H:%M}"
        opp = f["away_ko"] if f.get("is_home") else f["home_ko"]
        body.append(f"• {when} {'·'.join(g['players'])} — {g['team']} {'vs' if f.get('is_home') else '원정 vs'} {opp} ({f.get('competition') or ''})")
    body += ["", FOOTER]
    return f"mp_bot_overseas_daily_{start:%Y%m%d}", title[:140], "\n".join(body)[:4000], ["#해외파", "#오늘경기"]


def _week_id(now: datetime) -> str:
    return f"mp_bot_overseas_week_{(now - timedelta(days=now.weekday())).date():%Y%m%d}"


def quiet_day_post_allowed(now: datetime) -> bool:
    """'오늘 해외파 경기' 글을 올려도 되는 날. 목·금은 주간 시간표 글 차례라, 토·일은 그 주 시간표가 이미 있으면 겹친다."""
    wd = now.astimezone(KST).weekday()
    if wd <= 2:
        return True
    if wd in (3, 4):
        return False
    return not exists(_week_id(now.astimezone(KST)))


def weekly_post(cards: List[Dict[str, Any]], now: datetime) -> Optional[Tuple[str, str, str, List[str]]]:
    """지금부터 이번 주 일요일 밤(KST)까지의 소속 팀 경기. 같은 경기에 나오는 선수는 한 줄로 묶는다."""
    now = now.astimezone(KST)
    sunday = (now + timedelta(days=(6 - now.weekday()))).replace(hour=23, minute=59, second=59, microsecond=0)
    games: Dict[str, Dict[str, Any]] = {}
    for c in cards:
        for f in c.get("next") or []:
            k = _kst(f["kickoff_utc"])
            if not (now <= k <= sunday):
                continue
            key = f"{f['kickoff_utc']}|{f['home']}|{f['away']}"
            g = games.setdefault(key, {"k": k, "f": f, "team": _team(c), "players": []})
            g["players"].append(c["name_ko"])
    if not games:
        return None
    rows = sorted(games.values(), key=lambda g: g["k"])
    monday = (now - timedelta(days=now.weekday())).date()
    title = f"[경기 시간표] 이번 주 해외파 {len(rows)}경기 ({_day(now)}~{_day(sunday)}, 한국시간)"
    body = ["이번 주 해외파 소속 팀 경기 시간입니다(한국시간). 출전 여부는 경기 직전 명단이 나와야 알 수 있어요.", ""]
    prev = ""
    for g in rows:
        f = g["f"]
        d = _day(g["k"])
        if d != prev:
            body.append(f"[{d}]")
            prev = d
        opp = f["away_ko"] if f.get("is_home") else f["home_ko"]
        body.append(f"• {g['k']:%H:%M} {'·'.join(g['players'])} — {g['team']} {'vs' if f.get('is_home') else '원정 vs'} {opp} ({f.get('competition') or ''})")
    body += ["", FOOTER]
    return f"mp_bot_overseas_week_{monday:%Y%m%d}", title[:140], "\n".join(body)[:4000], ["#해외파", "#경기시간표"]


# ---------- 저장 ----------
def _session(write: bool = False):
    from app import sportiq_member_upgrade as smu  # 늦게 가져온다(라운지 모듈이 표를 만든 뒤)
    return smu._db_session(write=write)


def exists(post_id: str) -> bool:
    try:
        with _session() as conn:
            if conn.execute("SELECT 1 FROM community_member_posts WHERE id=?", (post_id,)).fetchone():
                return True
            try:
                return bool(conn.execute("SELECT 1 FROM admin_deleted_tombstones WHERE target_id=?", (post_id,)).fetchone())
            except Exception:  # noqa: BLE001 — 표가 아직 없을 수 있다
                return False
    except Exception:  # noqa: BLE001
        return True  # 확인을 못 하면 넣지 않는다


def insert_post(post_id: str, title: str, body: str, tags: List[str], now_ts: Optional[float] = None) -> bool:
    if exists(post_id):
        return False
    now_ts = now_ts or time.time()
    with _session(write=True) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO community_member_posts(
                id, league, author, author_badge, is_pro, trust, title, body, tags_json, likes, pin_hash, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 0, 90, ?, ?, ?, 1, '', ?, ?)
            """,
            (post_id, LEAGUE, AUTHOR, BADGE, title, body, json.dumps(tags, ensure_ascii=False), now_ts, now_ts),
        )
        if not cur.rowcount:
            return False
        try:
            conn.execute("INSERT OR IGNORE INTO community_post_like_totals(post_id, like_count, updated_at) VALUES (?, 1, ?)",
                         (post_id, now_ts))
        except Exception:  # noqa: BLE001
            pass
    try:
        from app import sportiq_member_upgrade as smu
        threading.Thread(target=smu._trigger_pg_backup, args=("community_member_posts", "community_post_like_totals"),
                         daemon=True).start()
    except Exception:  # noqa: BLE001
        pass
    logger.info("overseas bot posted %s", post_id)
    return True


# ---------- 일정 ----------
def due(now: datetime) -> List[str]:
    """지금 올릴 차례인 글 종류("daily"·"weekly"). 이미 올린 글은 빼고."""
    now = now.astimezone(KST)
    out = []
    daily_id = f"mp_bot_overseas_daily_{now:%Y%m%d}"
    if (now.hour, now.minute) >= DAILY_AT and daily_id not in _nothing and not exists(daily_id):
        out.append("daily")
    monday = (now - timedelta(days=now.weekday())).date()
    week_id = f"mp_bot_overseas_week_{monday:%Y%m%d}"
    # 목요일 09:30부터 금요일까지(그 주 글이 아직 없으면) — 목요일에 서버가 꺼져 있었어도 금요일에는 올린다.
    # 토·일에는 밀린 주간 글을 올리지 않는다(2026-11-29 일요일에 1경기짜리 시간표가 올라갔다).
    if WEEKLY_AT <= (now.weekday(), now.hour, now.minute) and now.weekday() <= WEEKLY_LAST_DAY             and week_id not in _nothing and not exists(week_id):
        out.append("weekly")
    return out


# 올릴 내용이 없던 글 id(예: 그날 끝난 해외파 경기가 없음). 같은 날 10분마다 48명을 다시 묻지 않게 기억한다.
_nothing: set = set()


def tick(now: Optional[datetime] = None, cards_fn=fetch_cards) -> List[str]:
    now = now or datetime.now(KST)
    kinds = due(now)
    if not kinds:
        return []
    cards = cards_fn()
    if not cards:
        return []  # 데이터를 못 받으면 다음 틱에 다시 시도
    posted = []
    for kind in kinds:
        made = daily_post(cards, now) if kind == "daily" else weekly_post(cards, now)
        if made is None and kind == "daily" and quiet_day_post_allowed(now):
            made = today_post(cards, now)
        if made is None:
            mon = (now - timedelta(days=now.weekday())).date()
            _nothing.add(f"mp_bot_overseas_daily_{now:%Y%m%d}" if kind == "daily" else f"mp_bot_overseas_week_{mon:%Y%m%d}")
            continue
        if insert_post(*made):
            posted.append(made[0])
    return posted


def _loop() -> None:
    from app import sportiq_member_upgrade as smu
    # 시작할 때 Postgres에서 표를 되살리기 전에는 쓰지 않는다(되살린 내용과 섞이지 않게)
    for _ in range(120):
        if smu._PG_SYNC_STATE.get("initial_restore_done"):
            break
        time.sleep(5)
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001
            logger.warning("overseas bot tick failed", exc_info=True)
        time.sleep(TICK_SECONDS)


def start_overseas_bot() -> bool:
    global _started
    if _started or os.environ.get("SPORTIQ_OVERSEAS_BOT", "1") == "0":
        return False
    if "unittest" in sys.modules or "pytest" in sys.modules:
        return False
    _started = True
    threading.Thread(target=_loop, name="sportiq-overseas-bot", daemon=True).start()
    return True
