"""/match/ 페이지 백업 범위(2026-12-21): 재배포 뒤에도 몇 주 지난 경기 페이지가 404가 되지 않게."""

import inspect
import unittest

from app import sportiq_pro_hub as hub


class ProHubBackupWindowTest(unittest.TestCase):
    def test_backup_keeps_weeks_of_matches(self):
        self.assertGreaterEqual(hub._PG_HUB_RETENTION_DAYS, 30)
        self.assertGreaterEqual(hub._PG_HUB_MAX_ROWS, 4000)
        self.assertGreaterEqual(hub._PG_HUB_BACKUP_COOLDOWN, 60)

    def test_backup_query_uses_row_cap_not_fixed_1200(self):
        src = inspect.getsource(hub._backup_pro_hub_to_pg_once)
        self.assertNotIn("LIMIT 1200", src)
        self.assertIn("_PG_HUB_MAX_ROWS", src)


if __name__ == "__main__":
    unittest.main()
