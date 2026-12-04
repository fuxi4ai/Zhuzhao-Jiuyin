#!/usr/bin/env python3
"""三栏改版（2026-12-03）· 渊图边际增量取数的守卫测试：不读生产库，全用内存与临时文件。"""
import json, os, sqlite3, sys, tempfile, unittest
from collections import defaultdict
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
import config
import gen_daily_report as g

AI = "AI算力/AI硬件/科技硬件"
DATES = ["20261127", "20261130", "20261201", "20261202", "20261203"]


def _rc():
    rc = sqlite3.connect(":memory:")
    rc.execute("CREATE TABLE sector_alias (canonical_name TEXT, aliases TEXT)")
    rc.execute("INSERT INTO sector_alias VALUES ('光模块/CPO', '光模块,算力')")
    rc.execute("INSERT INTO sector_alias VALUES ('AI算力', 'AI算力,算力')")
    return rc


def _px(drop=None):
    px = defaultdict(dict)
    for codes in list(g.THEME_ETF.values()) + [[g.BENCHMARK]]:
        for c in codes:
            if c != drop:
                for d in DATES:
                    px[c][d] = 0.01
    return px


def _node(i, **kw):
    n = {"id": f"n{i}", "name": f"节点{i}", "trend": "↑", "created_at": "2026-12-01",
         "description": "", "data_sources": [{"reference": "r", "confidence_level": "C1", "data_vintage": "2026-12-01"}]}
    n.update(kw)
    return n


class YtIncr(unittest.TestCase):
    def _run(self, nodes, px=None):
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "kg.json")
            json.dump({"nodes": nodes, "edges": []}, open(p, "w", encoding="utf-8"), ensure_ascii=False)
            old = config.YUANTU_KG
            config.YUANTU_KG = p
            try:
                return g.gather_yt_incr(_rc(), px or _px(), DATES, DATES[-1])
            finally:
                config.YUANTU_KG = old

    def test_missing_file_is_visible_failure(self):
        old = config.YUANTU_KG
        config.YUANTU_KG = "/nonexistent/kg.json"
        try:
            r = g.gather_yt_incr(_rc(), _px(), DATES, DATES[-1])
        finally:
            config.YUANTU_KG = old
        self.assertFalse(r["ok"]); self.assertIn("FileNotFoundError", r["err"])

    def test_malformed_nodes_skipped_not_fatal(self):
        r = self._run([_node(1), {"name": "缺id", "trend": "↑", "created_at": "2026-12-01"}, "notadict"])
        self.assertTrue(r["ok"]); self.assertEqual((r["n_up"], r["skipped"]), (1, 1))

    def test_trend_only_four_values(self):
        r = self._run([_node(1, trend="↑↑"), _node(2, trend="↓"), _node(3, trend="→"),
                       _node(4, trend="↓（对比X）"), _node(5, trend=None)])
        self.assertEqual((r["n_up"], r["n_dn"]), (1, 1))

    def test_window_and_fallback(self):
        r = self._run([_node(1, created_at="2026-11-26"), _node(2, created_at="2026-11-27"),
                       _node(3, created_at="2026-12-04")])
        self.assertEqual([i["id"] for i in r["items"]], ["n2"]); self.assertFalse(r["fallback"])
        r = self._run([_node(1, created_at="2026-10-01")])
        self.assertTrue(r["fallback"]); self.assertEqual(r["win_to"], "2026-10-01")

    def test_tie_goes_to_theme_named_by_alias(self):
        r = self._run([_node(1, name="某公司算力部署规模")])
        self.assertEqual(r["items"][0]["theme"], AI)

    def test_longer_display_hint_beats_shorter_alias(self):
        r = self._run([_node(1, name="算力高速背板连接器份额")])
        self.assertEqual((r["items"][0]["theme"], r["items"][0]["tier"]), (AI, "展示补充词"))

    def test_r5_compound_and_missing_leg_is_none(self):
        r = self._run([_node(1, name="算力")])
        self.assertAlmostEqual(r["items"][0]["r5"], round((1.01 ** 5 - 1) * 100, 2))
        self.assertAlmostEqual(r["items"][0]["ex5"], 0.0)
        r = self._run([_node(1, name="算力")], px=_px(drop=g.THEME_ETF[AI][0]))
        self.assertIsNone(r["items"][0]["r5"])

    def test_publish_date_from_raw_file_not_ingest_date(self):
        src = lambda **k: [dict({"reference": "r", "confidence_level": "C1"}, **k)]
        r = self._run([
            _node(1, data_sources=src(file="2026.11.25-某研究：标题.md", data_vintage="2026-11-20")),
            _node(2, data_sources=src(data_vintage="2026-11-28")),
            _node(3, data_sources=src()),
        ])
        by = {i["id"]: i for i in r["items"]}
        self.assertEqual((by["n1"]["pub"], by["n1"]["pub_src"]), ("2026-11-25", "原文文件名"))
        self.assertEqual((by["n2"]["pub"], by["n2"]["pub_src"]), ("2026-11-28", "来源的信息日字段"))
        self.assertEqual(by["n3"]["pub"], "")          # 没有原文日期就留空，不拿入图日 2026-12-01 顶替
        self.assertEqual([i["id"] for i in r["items"]], ["n2", "n1", "n3"])   # 按发布时间从新到旧

    def test_unmapped_has_no_return(self):
        r = self._run([_node(1, name="无关名称")])
        self.assertEqual((r["items"][0]["short"], r["items"][0]["r5"]), ("未映射", None))


if __name__ == "__main__":
    unittest.main()
