"""ops/gap_check.gap_days：按 trade_cal 开市日查行情表中间缺日（NOTE-20261118-001 · 2026-12-04）。"""
import os, sqlite3, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "ops"))
from gap_check import gap_days  # noqa: E402


def mk(open_days, have):
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE trade_cal(cal_date TEXT, is_open INT)")
    con.executemany("INSERT INTO trade_cal VALUES (?,1)", [(d,) for d in open_days])
    con.execute("INSERT INTO trade_cal VALUES ('20261001',0)")          # 休市日不算缺
    con.execute("CREATE TABLE margin_daily(trade_date TEXT, v REAL)")
    con.executemany("INSERT INTO margin_daily VALUES (?,1)", [(d,) for d in have])
    return con


DAYS = ["20260926", "20260929", "20260930", "20261009", "20261010"]


class GapDays(unittest.TestCase):
    def test_finds_middle_gap_even_when_max_is_current(self):
        con = mk(DAYS, [d for d in DAYS if d != "20260930"])
        self.assertEqual(gap_days(con, "margin_daily", "20261010", 40), ["20260930"])

    def test_no_gap(self):
        self.assertEqual(gap_days(mk(DAYS, DAYS), "margin_daily", "20261010", 40), [])

    def test_days_after_floor_not_counted(self):
        # D1 表：地板日之后的当日数据还没到，不算缺
        con = mk(DAYS, DAYS[:-1])
        self.assertEqual(gap_days(con, "margin_daily", "20261009", 40), [])

    def test_window_limits_lookback(self):
        con = mk(DAYS, DAYS[2:])                     # 缺最早两天
        self.assertEqual(gap_days(con, "margin_daily", "20261010", 3), [])
        self.assertEqual(gap_days(con, "margin_daily", "20261010", 5), ["20260926", "20260929"])

    def test_empty_or_missing_calendar_is_none(self):
        con = mk([], DAYS)
        self.assertIsNone(gap_days(con, "margin_daily", "20261010", 40))
        con2 = sqlite3.connect(":memory:")
        self.assertIsNone(gap_days(con2, "margin_daily", "20261010", 40))


if __name__ == "__main__":
    unittest.main()
