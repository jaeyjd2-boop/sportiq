import asyncio
from threading import Event

import unittest
from unittest.mock import patch
from fastapi import HTTPException

from app import main


class HealthProbeTests(unittest.TestCase):
    def test_health_probe_is_bounded_and_shared(self):
        entered = Event()
        release = Event()
        calls = []

        def check():
            calls.append(1)
            entered.set()
            release.wait(timeout=2)
            return True

        async def scenario():
            try:
                first = asyncio.create_task(main.health())
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                second = asyncio.create_task(main.health())
                for task in (first, second):
                    with self.assertRaises(HTTPException) as exc:
                        await task
                    self.assertEqual(exc.exception.status_code, 503)
                self.assertEqual(calls, [1])
            finally:
                release.set()
                await asyncio.shield(main._health_probe)
            self.assertEqual(await main.health(), {"status": "ok", "service": "sportiq-api"})

        with patch.object(main, "_check_health_db", check), patch.object(main, "_health_probe", None), patch.object(main, "_HEALTH_TIMEOUT", 0.05):
            asyncio.run(scenario())

    def test_unavailable_database_returns_503(self):
        with patch.object(main, "_check_health_db", lambda: False), patch.object(main, "_health_probe", None):
            with self.assertRaises(HTTPException) as exc:
                asyncio.run(main.health())
            self.assertEqual(exc.exception.status_code, 503)
