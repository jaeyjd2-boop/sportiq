"""Read-only football history coverage diagnostics (sport-scoped CTE + 60s TTL cache)."""
import threading
import time
from fastapi import APIRouter, Query
from sqlalchemy import text
from app.db import engine
from app.details import POISSON_MODEL

router = APIRouter(prefix="/v1/diagnostics", tags=["diagnostics"])

_DIAG_CACHE = {}
_DIAG_LOCK = threading.Lock()
_DIAG_TTL_SEC = 60.0


@router.get("/football-history")
def football_history(limit: int = Query(200, ge=1, le=2000)):
    """Coverage of upcoming fixtures by exact stored team IDs; no cross-provider guessing."""
    cache_key = (id(engine), int(limit))
    now_m = time.monotonic()
    with _DIAG_LOCK:
        hit = _DIAG_CACHE.get(cache_key)
        if hit and (now_m - hit[0]) < _DIAG_TTL_SEC:
            return hit[1]

    sql = text("""
        WITH fb_sport AS (
            SELECT id FROM sports WHERE code = 'football' LIMIT 1
        ), upcoming AS (
            SELECT m.id, m.sport_id, m.start_time, m.home_team_id, m.away_team_id,
                   ht.provider_team_id AS home_provider_id,
                   at.provider_team_id AS away_provider_id
            FROM matches m
            JOIN fb_sport fs ON fs.id = m.sport_id
            LEFT JOIN teams ht ON ht.id = m.home_team_id
            LEFT JOIN teams at ON at.id = m.away_team_id
            WHERE m.start_time > CURRENT_TIMESTAMP
              AND m.status NOT IN ('FT','AET','PEN')
            ORDER BY m.start_time, m.id LIMIT :limit
        ), needed_teams AS (
            SELECT DISTINCT home_team_id AS team_id FROM upcoming WHERE home_team_id IS NOT NULL
            UNION
            SELECT DISTINCT away_team_id AS team_id FROM upcoming WHERE away_team_id IS NOT NULL
        ), max_horizon AS (
            SELECT MAX(start_time) AS max_start FROM upcoming
        ), prior_games AS (
            SELECT p.home_team_id AS team_id, p.start_time
            FROM matches p
            JOIN fb_sport fs ON fs.id = p.sport_id
            JOIN needed_teams nt ON nt.team_id = p.home_team_id
            CROSS JOIN max_horizon mh
            WHERE p.status IN ('FT','AET','PEN')
              AND p.home_score IS NOT NULL AND p.away_score IS NOT NULL
              AND p.start_time < mh.max_start
            UNION ALL
            SELECT p.away_team_id AS team_id, p.start_time
            FROM matches p
            JOIN fb_sport fs ON fs.id = p.sport_id
            JOIN needed_teams nt ON nt.team_id = p.away_team_id
            CROSS JOIN max_horizon mh
            WHERE p.status IN ('FT','AET','PEN')
              AND p.home_score IS NOT NULL AND p.away_score IS NOT NULL
              AND p.start_time < mh.max_start
        ), coverage AS (
            SELECT u.*,
              (SELECT COUNT(*) FROM prior_games pg
               WHERE pg.team_id = u.home_team_id AND pg.start_time < u.start_time) AS home_history,
              (SELECT COUNT(*) FROM prior_games pg
               WHERE pg.team_id = u.away_team_id AND pg.start_time < u.start_time) AS away_history
            FROM upcoming u
        )
        SELECT CASE WHEN home_provider_id LIKE 'fd:%' AND away_provider_id LIKE 'fd:%'
                    THEN 'football-data.org'
                    WHEN home_provider_id IS NULL OR away_provider_id IS NULL
                    THEN 'missing-team-id'
                    WHEN home_provider_id NOT LIKE 'fd:%' AND away_provider_id NOT LIKE 'fd:%'
                    THEN 'other-or-legacy'
                    ELSE 'mixed' END AS provider_group,
               COUNT(*) AS upcoming_matches,
               COUNT(*) FILTER (WHERE home_history >= 1) AS home_with_history,
               COUNT(*) FILTER (WHERE away_history >= 1) AS away_with_history,
               COUNT(*) FILTER (WHERE home_history >= 3 AND away_history >= 3) AS forecast_eligible,
               COUNT(*) FILTER (WHERE home_history >= 5 AND away_history >= 5) AS full_five_match_history,
               COUNT(*) FILTER (WHERE home_history >= 20 AND away_history >= 20) AS full_twenty_match_history
        FROM coverage GROUP BY 1 ORDER BY 1
    """)
    with engine.connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, {"limit": limit}).mappings().all()]
    payload = {
        "model_version": POISSON_MODEL,
        "sample_limit": limit,
        "total_sampled": sum(int(r["upcoming_matches"]) for r in rows),
        "forecast_eligible": sum(int(r["forecast_eligible"]) for r in rows),
        "full_twenty_match_history": sum(int(r["full_twenty_match_history"]) for r in rows),
        "groups": rows,
        "note": "Provider groups are inferred from stored ID prefixes; no team IDs are merged.",
    }
    with _DIAG_LOCK:
        _DIAG_CACHE[cache_key] = (time.monotonic(), payload)
    return payload
