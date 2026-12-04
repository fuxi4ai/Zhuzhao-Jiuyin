# -*- coding: utf-8 -*-
"""烛照 NOTE-20261204-001：fetch_kr_stocks 不再显式写 updated_at，交给表默认 CURRENT_TIMESTAMP（UTC、空格格式）。
不连网、不碰正式库：取真实建表语句（只读）建临时库，按脚本里的 INSERT 语句写一行再读回。"""
import pathlib, re, sqlite3, tempfile, unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = (ROOT / "scripts" / "fetch_kr_stocks.py").read_text(encoding="utf-8")
MARKET_DB = pathlib.Path.home() / "Documents" / "Database" / "Market-Data" / "market_data.db"


class KrStocksUtc(unittest.TestCase):
    def test_insert_does_not_write_updated_at(self):
        m = re.search(r'"INSERT OR REPLACE INTO intl_index_daily "\s*"\(([^)]*)\) "', SRC)
        self.assertIsNotNone(m)
        self.assertNotIn("updated_at", m.group(1))
        self.assertNotIn("isoformat(", SRC)

    @unittest.skipUnless(MARKET_DB.exists(), "本机无行情库")
    def test_default_fills_utc_space_format(self):
        ro = sqlite3.connect(f"file:{MARKET_DB}?mode=ro", uri=True)
        ddl = ro.execute("SELECT sql FROM sqlite_master WHERE name='intl_index_daily'").fetchone()[0]
        ro.close()
        with tempfile.TemporaryDirectory() as d:
            con = sqlite3.connect(pathlib.Path(d) / "t.db")
            con.execute(ddl)
            cols = re.search(r'"INSERT OR REPLACE INTO intl_index_daily "\s*"\(([^)]*)\) "', SRC).group(1)
            n = len(cols.split(","))
            con.execute(f"INSERT OR REPLACE INTO intl_index_daily ({cols}) VALUES ({','.join('?'*n)})",
                        ("20261203", "KR_SAMSUNG", "005930.KS", "三星电子", "kr_stock", 1.0, 0.5, "yahoo", "")[:n])
            ua, now = con.execute("SELECT updated_at, CURRENT_TIMESTAMP FROM intl_index_daily").fetchone()
            con.close()
        self.assertRegex(ua, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(ua[:13], now[:13])        # 与 SQLite 的 UTC 当前时间同一小时


if __name__ == "__main__":
    unittest.main()
