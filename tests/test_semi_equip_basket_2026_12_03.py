# -*- coding: utf-8 -*-
"""半导体设备板块（个股篮子锚）接入的守卫测试 · 2026-12-03
PRD：brain/logs/checkpoints/2026-12-03_半导体设备篮子接入_PRD.md（R1 R2 R4 R6 N4）"""
import os, sys, sqlite3, subprocess, unittest, re
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in ("scripts", "tools", ""):
    sys.path.insert(0, os.path.join(ROOT, p))
import fetch_theme_etf as F
import closure_engine as ce
import sector_standardizer as ss
import theme_strength as ts

EQ = "半导体设备"
OLD = "半导体/芯片/半导体材料"


def _alias_db():
    rc = sqlite3.connect(":memory:")
    rc.execute("CREATE TABLE sector_alias(canonical_name TEXT, aliases TEXT)")
    for canon, al in ss.SECTOR_MAP.items():
        rc.execute("INSERT INTO sector_alias VALUES(?,?)", (canon, ",".join(al)))
    return rc


def _market_db(stock_rows, dates, bench=0.5):
    md = sqlite3.connect(":memory:")
    md.execute("CREATE TABLE theme_etf_daily(trade_date TEXT, etf_code TEXT, close REAL, pct_chg REAL, is_benchmark INT)")
    md.execute("CREATE TABLE stock_daily(ts_code TEXT, trade_date TEXT, pct_chg REAL)")
    for d in dates:
        md.execute("INSERT INTO theme_etf_daily VALUES(?,?,?,?,1)", (d, F.BENCHMARK, 1.0, bench))
    md.executemany("INSERT INTO stock_daily VALUES(?,?,?)", stock_rows)
    return md


class TestMapping(unittest.TestCase):
    """R2：设备口径关键词归半导体设备；芯片、封测、代工、材料类不归。"""
    POS = ["技术升级/薄膜沉积", "需求爆发/半导体设备", "国产光刻机消息刺激", "刻蚀设备订单放量", "刻蚀机国产替代",
           "涂胶显影国产化", "半导体清洗设备份额提升", "CMP设备验证通过", "量测设备突破", "离子注入机交付",
           "测试机国产替代", "测试分选机出货", "探针台量产", "划片机份额", "键合机突破",
           "晶圆制造设备招标", "封测设备国产化", "固晶机放量", "减薄机验证", "外延设备交付"]
    NEG_OLD = ["国产芯片", "芯片板块走强", "封测涨价", "晶圆代工扩产", "光刻胶国产化", "EDA 断供"]
    NEG_ANY = ["12英寸硅片", "靶材供不应求", "算力需求爆发", "光模块景气", "刻蚀液涨价", "电子特气/刻蚀气体",
               "销量测算上修", "流量测试", "第三方测试机构", "矿石分选机", "光伏清洗设备", "工业清洗设备",
               # 2026-12-05 二审 D1/D2：守「CVD设备／ALD设备／裸 PECVD」不放宽、「晶圆检测」不加回（后者取自存量信号 1672）
               "光伏PECVD设备", "光伏ALD设备", "CPO检测设备：华盛昌1.6T采样器送样+硅光晶圆检测年内出货"]

    def test_content_only_mention_not_equipment(self):
        """正文里顺带出现「半导体设备」不归设备板块（关键词才算）。"""
        self.assertNotEqual(ce.map_theme("事件催化/抢出口", "关税范围不含半导体设备", self.pairs)[0], EQ)
        self.assertEqual(ce.map_theme("国产替代", "半导体设备订单", self.pairs)[0], OLD)

    @classmethod
    def setUpClass(cls):
        cls.pairs = ce.load_alias(_alias_db())

    def test_positive(self):
        for kw in self.POS:
            self.assertEqual(ce.map_theme(kw, "", self.pairs)[0], EQ, kw)

    def test_negative_stays_old(self):
        for kw in self.NEG_OLD:
            self.assertEqual(ce.map_theme(kw, "", self.pairs)[0], OLD, kw)

    def test_negative_not_equipment(self):
        for kw in self.NEG_ANY:
            self.assertNotEqual(ce.map_theme(kw, "", self.pairs)[0], EQ, kw)

    def test_sample_size(self):
        self.assertGreaterEqual(len(self.POS), 12)
        self.assertGreaterEqual(len(self.NEG_OLD) + len(self.NEG_ANY), 12)


class TestBasketExcess(unittest.TestCase):
    """R1：超额＝当日有行情的成份等权均值 − 基准；N4：缺行情的日子不出数，不填 0。"""

    def test_equal_weight_and_degrade(self):
        codes = F.THEME_STOCK[EQ]
        rows = [(c, "20260105", float(i)) for i, c in enumerate(codes)]          # 全部成份有数
        rows += [(c, "20260106", 2.0) for c in codes[:3]]                        # 只有 3 只有数 → 按可用只数
        md = _market_db(rows, ["20260105", "20260106", "20260107"])              # 20260107 全篮子无数
        dates, ex = ce.load_excess(md)
        n = len(codes)
        self.assertAlmostEqual(ex[EQ]["20260105"], (sum(range(n)) / n - 0.5) / 100, places=12)
        self.assertAlmostEqual(ex[EQ]["20260106"], (2.0 - 0.5) / 100, places=12)
        self.assertNotIn("20260107", ex[EQ])

    def test_stock_table_missing_returns_empty(self):
        md = sqlite3.connect(":memory:")
        self.assertEqual(F.load_stock_px(md), {})


class TestSingleSource(unittest.TestCase):
    """R4：成份只定义一处，各消费方引用同一份。"""

    def test_consumers_share_members(self):
        self.assertEqual(ce.STOCK_BASKET[EQ], F.THEME_STOCK[EQ])
        self.assertEqual(ts.THEME_ETF[EQ], F.THEME_STOCK[EQ])
        self.assertEqual(F.THEMES_ALL[EQ], F.THEME_STOCK[EQ])
        self.assertEqual(len(set(F.THEME_STOCK[EQ])), 10)

    def test_member_literal_only_in_one_file(self):
        code = F.THEME_STOCK[EQ][-1]          # 芯碁微装，别处不会出现
        hits = []
        for sub in ("tools", "scripts", "ops"):
            d = os.path.join(ROOT, sub)
            if not os.path.isdir(d):
                continue
            for fn in os.listdir(d):
                if not fn.endswith(".py"):
                    continue
                with open(os.path.join(d, fn), encoding="utf-8") as fh:
                    if code in fh.read():
                        hits.append(f"{sub}/{fn}")
        self.assertEqual(hits, ["scripts/fetch_theme_etf.py"])


class TestContractGuard(unittest.TestCase):
    """R6：映射指向不存在的主线键 → 引擎启动即非零退出并打印越界清单。"""

    def test_missing_theme_key_fails_fast(self):
        code = ("import sys; sys.path[:0]=[%r,%r,%r]; import fetch_theme_etf as F; "
                "F.THEME_STOCK.pop('半导体设备'); import closure_engine") % (
                    ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "scripts"))
        r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("映射契约破裂", r.stdout + r.stderr)
        self.assertIn("半导体设备", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
