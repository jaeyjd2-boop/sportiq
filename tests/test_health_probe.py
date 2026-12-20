import asyncio
from threading import Event

import pytest
from fastapi import HTTPException

from app import main


def test_health_probe_is_bounded_and_shared(monkeypatch):
    entered = Event()
    release = Event()
    calls = []

    def check():
        calls.append(1)
        entered.set()
        release.wait(timeout=2)
        return True

    monkeypatch.setattr(main, "_check_health_db", check)
    monkeypatch.setattr(main, "_health_probe", None)
    monkeypatch.setattr(main, "_HEALTH_TIMEOUT", 0.05)

    async def scenario():
        try:
            first = asyncio.create_task(main.health())
            await asyncio.to_thread(entered.wait, 1)
            second = asyncio.create_task(main.health())
            for task in (first, second):
                with pytest.raises(HTTPException) as exc:
                    await task
                assert exc.value.status_code == 503
            assert calls == [1]
        finally:
            release.set()
            await asyncio.shield(main._health_probe)
        assert await main.health() == {"status": "ok", "service": "sportiq-api"}

    asyncio.run(scenario())


def test_unavailable_database_returns_503(monkeypatch):
    monkeypatch.setattr(main, "_check_health_db", lambda: False)
    monkeypatch.setattr(main, "_health_probe", None)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(main.health())
    assert exc.value.status_code == 503
