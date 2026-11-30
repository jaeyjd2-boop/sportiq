import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from html import escape
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

KST = timezone(timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATE_FILE = BASE_DIR / "templates" / "shorts.html"
SITE_URL = os.getenv("SITE_URL", "https://billnojay.com").rstrip("/")
BANNED_WORDS = {"불법", "총판", "카지노", "바카라", "계좌문의"}

router = APIRouter(tags=["TacticalShorts"])
_TABLES_READY = False


def _resolve_db_path() -> str:
    return os.getenv("SPORTIQ_DB_PATH") or os.getenv("DATABASE_PATH") or str(BASE_DIR / "sportiq.db")


@contextmanager
def get_db():
    conn = sqlite3.connect(_resolve_db_path(), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def build_tactic_vector(one_liner: str, home_team: str, away_team: str, pick_side: str) -> dict:
    text = one_liner.strip()
    target_team = home_team if pick_side == "HOME" else (away_team if pick_side == "AWAY" else f"{home_team}·{away_team}")

    if any(k in text for k in ["역습", "뒷공간", "롱볼", "침투", "스피드"]):
        pattern = "counter_through"
        tag = "⚡ 직선 뒷공간 역습 카운터"
        ball_keyframes = [[0.50, 0.78, 0.0], [0.46, 0.54, 0.15], [0.52, 0.22, 0.65], [0.50, 0.05, 0.20]]
    elif any(k in text for k in ["측면", "크로스", "윙어", "헤더", "사이드"]):
        pattern = "wing_cross"
        tag = "🎯 측면 오버래핑 & 얼리크로스"
        ball_keyframes = [[0.78, 0.62, 0.0], [0.86, 0.26, 0.10], [0.52, 0.14, 0.85], [0.49, 0.05, 0.30]]
    elif any(k in text for k in ["압박", "중원", "가로채기", "실책", "게겐"]):
        pattern = "high_press"
        tag = "🔥 전방 질식 압박 & 즉각 슈팅"
        ball_keyframes = [[0.42, 0.42, 0.0], [0.55, 0.30, 0.10], [0.48, 0.16, 0.35], [0.50, 0.05, 0.25]]
    else:
        pattern = "halfspace_cutback"
        tag = "📐 하프스페이스 균열 & 컷백"
        ball_keyframes = [[0.64, 0.58, 0.0], [0.74, 0.24, 0.08], [0.50, 0.18, 0.05], [0.48, 0.05, 0.32]]

    clean_snip = text[:28] + ("…" if len(text) > 28 else "")
    headline = f"[{target_team} 픽] {clean_snip}"

    return {
        "pattern_type": pattern,
        "tactical_badge": tag,
        "headline": headline,
        "loop_duration_ms": 4200,
        "camera_tilt_deg": 38,
        "ball_keyframes": ball_keyframes,
        "intercept_frame_ratio": 0.43,
    }


def init_shorts_tables():
    global _TABLES_READY
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tactical_shorts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL,
                league TEXT DEFAULT 'EPL',
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                kickoff_at TEXT,
                author_nick TEXT NOT NULL,
                is_ai_seed INTEGER DEFAULT 0,
                pick_side TEXT CHECK(pick_side IN ('HOME', 'AWAY', 'DRAW')) NOT NULL,
                one_liner TEXT NOT NULL,
                headline TEXT NOT NULL,
                pattern_type TEXT DEFAULT 'halfspace_cutback',
                tactic_json TEXT NOT NULL,
                counter_liner TEXT DEFAULT NULL,
                counter_author TEXT DEFAULT NULL,
                agree_votes INTEGER DEFAULT 1,
                disagree_votes INTEGER DEFAULT 0,
                fire_count INTEGER DEFAULT 0,
                clown_count INTEGER DEFAULT 0,
                status TEXT CHECK(status IN ('LIVE', 'HOLY_LAND', 'STUFFED')) DEFAULT 'LIVE',
                final_score TEXT DEFAULT NULL,
                reward_points INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_shorts_match ON tactical_shorts(match_id);
            CREATE INDEX IF NOT EXISTS idx_shorts_status ON tactical_shorts(status, id DESC);

            CREATE TABLE IF NOT EXISTS tactical_short_danmaku (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                short_id INTEGER NOT NULL,
                nickname TEXT NOT NULL,
                comment TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        cnt = conn.execute("SELECT COUNT(*) FROM tactical_shorts").fetchone()[0]
        if cnt == 0:
            now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
            seeds = [
                ("EPL_ARS_MCI", "EPL", "아스널", "맨체스터 시티", "SportIQ_AI샌드백", 1, "HOME",
                 "사카 우측 하프스페이스 침투 후 컷백 폭격으로 아스널 62% 우세", 62, 38, 29, None, None),
                ("UCL_RMA_INT", "UCL", "레알 마드리드", "인터 밀란", "베르나베우직관러", 0, "HOME",
                 "음바페 직선 뒷공간 침투 한 방이면 인테르 수비라인 무너진다", 74, 26, 41, "네라주리철벽", "인테르 3백 중원 압박에 레알 빌드업부터 막히고 역습 당함"),
                ("EPL_TOT_CHE", "EPL", "토트넘", "첼시", "북런던전술왕", 0, "HOME",
                 "손흥민 측면 오버래핑 크로스 폭격으로 전반 내 다득점 리드", 81, 19, 53, None, None),
            ]
            for m_id, lg, hm, aw, nick, ai_flag, side, liner, ag, dg, fr, c_auth, c_line in seeds:
                tv = build_tactic_vector(liner, hm, aw, side)
                conn.execute(
                    """
                    INSERT INTO tactical_shorts (
                        match_id, league, home_team, away_team, author_nick, is_ai_seed,
                        pick_side, one_liner, headline, pattern_type, tactic_json,
                        agree_votes, disagree_votes, fire_count, counter_author, counter_liner, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (m_id, lg, hm, aw, nick, ai_flag, side, liner, tv["headline"], tv["pattern_type"],
                     json.dumps(tv, ensure_ascii=False), ag, dg, fr, c_auth, c_line, now_str),
                )
    _TABLES_READY = True


def _ensure_ready():
    if not _TABLES_READY:
        init_shorts_tables()


def _render_shorts_template(meta_title: str, meta_desc: str, canonical_url: str, json_ld_str: str, shorts_json: str, focused_id: int) -> str:
    raw_html = TEMPLATE_FILE.read_text(encoding="utf-8")
    # Jinja2 문법 블록을 표준 파이썬 문자열 치환으로 안전하게 렌더링 (외부 패키지 불필요)
    ld_block = f'<script type="application/ld+json">{json_ld_str}</script>' if (json_ld_str and json_ld_str != "{}") else ""
    raw_html = raw_html.replace("{% if json_ld_str and json_ld_str != '{}' %}", "")
    raw_html = raw_html.replace('<script type="application/ld+json">{{ json_ld_str | safe }}</script>', ld_block)
    raw_html = raw_html.replace("{% endif %}", "")
    raw_html = raw_html.replace("{{ meta_title }}", escape(meta_title))
    raw_html = raw_html.replace("{{ meta_desc }}", escape(meta_desc))
    raw_html = raw_html.replace("{{ canonical_url }}", escape(canonical_url))
    raw_html = raw_html.replace("{{ shorts_json | safe }}", shorts_json)
    raw_html = raw_html.replace("{{ focused_id }}", str(focused_id))
    return raw_html


def validate_clean_text(text: str):
    for bad in BANNED_WORDS:
        if bad in text:
            raise HTTPException(status_code=400, detail="금칙어가 포함되어 등록할 수 없습니다.")


def is_match_locked(kickoff_at: Optional[str]) -> bool:
    if not kickoff_at:
        return False
    try:
        ko_dt = datetime.strptime(kickoff_at[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
        return datetime.now(KST) >= ko_dt
    except ValueError:
        return False


class CreateShortReq(BaseModel):
    match_id: str = Field(default="EPL_ARS_MCI")
    league: str = Field(default="EPL")
    home_team: str
    away_team: str
    kickoff_at: Optional[str] = None
    author_nick: str = Field(default="익명전술가", max_length=20)
    pick_side: str = Field(..., pattern="^(HOME|AWAY|DRAW)$")
    one_liner: str = Field(..., min_length=4, max_length=90)


class CounterShortReq(BaseModel):
    counter_author: str = Field(default="반박장인", max_length=20)
    counter_liner: str = Field(..., min_length=4, max_length=90)


class VoteReq(BaseModel):
    action: str = Field(..., pattern="^(AGREE|DISAGREE|FIRE|CLOWN)$")


class DanmakuReq(BaseModel):
    nickname: str = Field(default="관중석", max_length=16)
    comment: str = Field(..., min_length=2, max_length=50)


@router.get("/shorts", response_class=HTMLResponse)
@router.get("/shorts/{short_id}", response_class=HTMLResponse)
async def render_shorts_page(request: Request, short_id: Optional[int] = None):
    _ensure_ready()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM tactical_shorts ORDER BY CASE WHEN status='HOLY_LAND' THEN 0 ELSE 1 END, id DESC LIMIT 40"
        ).fetchall()
        shorts_list = [dict(r) for r in rows]
        focused = next((s for s in shorts_list if s["id"] == short_id), shorts_list[0] if shorts_list else None)

        for item in shorts_list:
            item["tactic"] = json.loads(item["tactic_json"])
            danmaku_rows = conn.execute(
                "SELECT nickname, comment FROM tactical_short_danmaku WHERE short_id=? ORDER BY id DESC LIMIT 10",
                (item["id"],),
            ).fetchall()
            item["danmaku"] = [dict(d) for d in danmaku_rows]

    if focused:
        page_title = f"{focused['headline']} | SportIQ 9:16 AI 전술 숏츠"
        page_desc = f"{focused['home_team']} vs {focused['away_team']} — {focused['one_liner']}"
        canonical_url = f"{SITE_URL}/shorts/{focused['id']}"
        json_ld = {
            "@context": "https://schema.org",
            "@type": "DiscussionForumPosting",
            "headline": focused["headline"],
            "text": focused["one_liner"],
            "url": canonical_url,
            "datePublished": focused["created_at"],
            "author": {"@type": "Person", "name": focused["author_nick"]},
        }
    else:
        page_title = "9:16 AI 전술 숏츠 라운지 | SportIQ"
        page_desc = "한 줄만 던지면 3D 전술 시뮬레이션 숏츠로 변환! 실시간 맞불 반박 승부예측 커뮤니티"
        canonical_url = f"{SITE_URL}/shorts"
        json_ld = {}

    html_out = _render_shorts_template(
        meta_title=page_title,
        meta_desc=page_desc,
        canonical_url=canonical_url,
        json_ld_str=json.dumps(json_ld, ensure_ascii=False),
        shorts_json=json.dumps(shorts_list, ensure_ascii=False),
        focused_id=short_id or (focused["id"] if focused else 0),
    )
    return HTMLResponse(content=html_out)


@router.get("/sitemap-shorts.xml")
async def sitemap_shorts():
    _ensure_ready()
    with get_db() as conn:
        rows = conn.execute("SELECT id, created_at FROM tactical_shorts ORDER BY id DESC LIMIT 500").fetchall()
    urls = [f"<url><loc>{SITE_URL}/shorts</loc><changefreq>always</changefreq><priority>0.9</priority></url>"]
    for r in rows:
        urls.append(f"<url><loc>{SITE_URL}/shorts/{r['id']}</loc><lastmod>{r['created_at'][:10]}</lastmod><priority>0.8</priority></url>")
    xml = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{"".join(urls)}</urlset>'
    return Response(content=xml, media_type="application/xml")


@router.post("/api/shorts")
async def api_create_short(req: CreateShortReq):
    _ensure_ready()
    validate_clean_text(req.one_liner)
    if is_match_locked(req.kickoff_at):
        raise HTTPException(status_code=403, detail="킥오프 이후에는 새 전술 숏츠를 생성할 수 없습니다.")
    tactic = build_tactic_vector(req.one_liner, req.home_team, req.away_team, req.pick_side)
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO tactical_shorts (
                match_id, league, home_team, away_team, kickoff_at,
                author_nick, is_ai_seed, pick_side, one_liner, headline,
                pattern_type, tactic_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)
            """,
            (req.match_id, req.league, req.home_team, req.away_team, req.kickoff_at,
             req.author_nick.strip() or "익명전술가", req.pick_side, req.one_liner.strip(),
             tactic["headline"], tactic["pattern_type"], json.dumps(tactic, ensure_ascii=False), now_str),
        )
        new_id = cur.lastrowid
    return {"ok": True, "id": new_id, "share_url": f"{SITE_URL}/shorts/{new_id}", "tactic": tactic}


@router.post("/api/shorts/{short_id}/counter")
async def api_counter_short(short_id: int, req: CounterShortReq):
    _ensure_ready()
    validate_clean_text(req.counter_liner)
    with get_db() as conn:
        row = conn.execute("SELECT kickoff_at FROM tactical_shorts WHERE id=?", (short_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="숏츠를 찾을 수 없습니다.")
        if is_match_locked(row["kickoff_at"]):
            raise HTTPException(status_code=403, detail="경기 시작 후에는 반박할 수 없습니다.")
        conn.execute(
            "UPDATE tactical_shorts SET counter_author=?, counter_liner=?, disagree_votes = disagree_votes + 1 WHERE id=?",
            (req.counter_author.strip(), req.counter_liner.strip(), short_id),
        )
    return {"ok": True, "short_id": short_id}


@router.post("/api/shorts/{short_id}/vote")
async def api_vote_short(short_id: int, req: VoteReq):
    _ensure_ready()
    col_map = {"AGREE": "agree_votes", "DISAGREE": "disagree_votes", "FIRE": "fire_count", "CLOWN": "clown_count"}
    col = col_map[req.action]
    with get_db() as conn:
        conn.execute(f"UPDATE tactical_shorts SET {col} = {col} + 1 WHERE id=?", (short_id,))
        updated = conn.execute(
            "SELECT agree_votes, disagree_votes, fire_count, clown_count FROM tactical_shorts WHERE id=?", (short_id,)
        ).fetchone()
        if not updated:
            raise HTTPException(status_code=404, detail="숏츠 없음")
    return {"ok": True, "counts": dict(updated)}


@router.post("/api/shorts/{short_id}/danmaku")
async def api_add_danmaku(short_id: int, req: DanmakuReq):
    _ensure_ready()
    validate_clean_text(req.comment)
    now_str = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO tactical_short_danmaku (short_id, nickname, comment, created_at) VALUES (?, ?, ?, ?)",
            (short_id, req.nickname.strip(), req.comment.strip(), now_str),
        )
    return {"ok": True}


def settle_shorts_for_match(match_id: str, home_score: int, away_score: int):
    _ensure_ready()
    winner = "HOME" if home_score > away_score else ("AWAY" if away_score > home_score else "DRAW")
    score_str = f"{home_score}:{away_score}"
    with get_db() as conn:
        targets = conn.execute("SELECT id, pick_side FROM tactical_shorts WHERE match_id=? AND status='LIVE'", (match_id,)).fetchall()
        for t in targets:
            is_hit = t["pick_side"] == winner
            conn.execute(
                "UPDATE tactical_shorts SET status=?, final_score=?, reward_points=? WHERE id=?",
                ("HOLY_LAND" if is_hit else "STUFFED", score_str, 100 if is_hit else 0, t["id"]),
            )