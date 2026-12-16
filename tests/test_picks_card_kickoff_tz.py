"""/picks match cards showed 'V-리그 모레(금) 04:00' for a Thursday 19:00 KST game: the hub sends
'2026-12-17 19:00' with no zone and the label read it as server (UTC) time."""
import os
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch

os.environ.setdefault("SPORTIQ_LOUNGE_DB", os.path.join(tempfile.mkdtemp(), "lounge_test.db"))

from app import sportiq_quick_picks as qp  # noqa: E402


class _FixedNow(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 16, 22, 0, tzinfo=qp.KST)


class KickoffLabelIsKst(unittest.TestCase):
    def test_naive_hub_kickoff_is_kst(self):
        with patch.object(qp, "datetime", _FixedNow):
            self.assertEqual(qp._kickoff_label("2026-12-17 19:00"), "내일(목) 19:00")

    def test_zoned_values_still_convert(self):
        with patch.object(qp, "datetime", _FixedNow):
            self.assertEqual(qp._kickoff_label("2026-12-17T19:00:00+09:00"), "내일(목) 19:00")
            self.assertEqual(qp._kickoff_label("2026-12-17T10:00:00Z"), "내일(목) 19:00")


if __name__ == "__main__":
    unittest.main()
