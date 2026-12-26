"""SOOP 수퍼스 홈구장은 2026-27 시즌부터 SOOP 스타디움이다(옛 이름: 페퍼스타디움)."""
import unittest
from pathlib import Path

from app import sportiq_lounge_router as lr


class SoopArenaTests(unittest.TestCase):
    def test_home_arena_name(self):
        self.assertEqual(lr._KOVO_HOME_CITY_ARENA_V4619["SOOP 수퍼스"][1], "광주 SOOP 스타디움")

    def test_no_soop_game_is_listed_at_the_old_name(self):
        src = Path(lr.__file__).read_text(encoding="utf-8")
        old = [ln[:80] for ln in src.splitlines() if "페퍼스타디움" in ln and "VLEAGUE_W" in ln]
        self.assertEqual(old, [])


if __name__ == "__main__":
    unittest.main()
