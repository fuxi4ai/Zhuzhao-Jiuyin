"""2026-12-03 GAI 问答板一批修复的持久化测试（烛照九阴侧）。

  Q22 ERR-20261116-001  「小鲍总仓位」栏：值以「闸」开头显示「课件未给成数（截至 <日期>）」
  Q23 ERR-20261117-002  生成器 --no-side-effects：槽位不写回、级别读数不带 --update、须配 --output
  Q24 ERR-20261117-003① 美股锚取数截到数据日之前（隔夜映射）
  Q26 ERR-20261202-001  美股锚每班全历史重取（整列同一复权基准）
  Q27 NOTE-20261202-002 固定槽位：宏观上游停更、星空产物过期的显式提示
不联网、不生成日报、不写项目与行情库：库与产物一律在临时目录里造；子进程被桩替换。
"""
import datetime, importlib, logging, os, re, sqlite3, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)
G = importlib.import_module("gen_daily_report")
S = importlib.import_module("integration_slots")
FUS = importlib.import_module("fetch_us_anchor")
SRC = os.path.join(ROOT, "tools", "gen_daily_report.py")


def _no_file_logs(lg):
    for h in list(lg.handlers):
        if isinstance(h, logging.FileHandler):
            lg.removeHandler(h)
            h.close()


class Q22XiaobaoBand(unittest.TestCase):
    def test_gate_text_replaced(self):
        self.assertEqual(G.xb_band_text("闸①：原文无0-1实数总仓位成数→position_repr=NULL；闸②：……", "2026-12-02"),
                         "课件未给成数（截至 2026-12-02）")
        self.assertEqual(G.xb_band_text("  闸①：x", None), "课件未给成数（截至 日期不明）")

    def test_real_band_kept(self):
        self.assertEqual(G.xb_band_text("五成", "2026-06-29"), "五成")
        self.assertEqual(G.xb_band_text("控仓，闸门以下", "2026-06-29"), "控仓，闸门以下")

    def test_render_uses_helper(self):
        src = open(SRC, encoding="utf-8").read()
        self.assertIn('小鲍总仓位：{xb_band_text(_xbp["band"], _xbp.get("date"))}', src)
        self.assertNotIn('小鲍总仓位：{_xbp["band"]}', src)


class Q23NoSideEffects(unittest.TestCase):
    def _calls(self, flag):
        seen = []

        def fake_run(cmd, **kw):
            seen.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 1, "", "stub")

        with mock.patch.object(G, "NO_SIDE_EFFECTS", flag), mock.patch("subprocess.run", side_effect=fake_run), \
                mock.patch("sys.stderr"):
            out = G.grade_section({})
        self.assertIn("级别读数不可用", out)
        return seen

    def test_grade_no_update_when_flag(self):
        seen = self._calls(True)
        self.assertEqual(len(seen), 1)
        self.assertNotIn("--update", seen[0])
        self.assertIn("--json", seen[0])

    def test_grade_default_unchanged(self):
        seen = self._calls(False)
        self.assertIn("--update", seen[0])

    def test_slots_write_back_follows_flag(self):
        src = open(SRC, encoding="utf-8").read()
        self.assertIn("ensure_slots(iso(data_day), write_back=not NO_SIDE_EFFECTS)", src)
        self.assertNotIn("ensure_slots(iso(data_day), write_back=True)", src)
        self.assertFalse(G.NO_SIDE_EFFECTS)

    def test_cli_requires_output_outside_official(self):
        for extra in ([], ["--output", str(G.OUT_DIR)]):
            with self.subTest(extra=extra):
                r = subprocess.run([sys.executable, "-B", SRC, "--no-side-effects", *extra],
                                   capture_output=True, text=True, timeout=120, cwd=ROOT)
                self.assertEqual(r.returncode, 2, r.stderr[-300:])
                self.assertIn("--no-side-effects 必须配 --output", r.stderr)


class Q24AnchorDateCap(unittest.TestCase):
    def test_us_anchor_query_capped(self):
        src = open(SRC, encoding="utf-8").read()
        m = re.search(r'SELECT trade_date, ticker, pct_chg FROM us_anchor_daily "\s*"([^"]*)", \(data_day,\)\)', src)
        self.assertIsNotNone(m, "us_anchor_daily 取数须带数据日参数")
        self.assertIn("trade_date < ?", m.group(1))


class Q26FullRefetch(unittest.TestCase):
    def setUp(self):
        _no_file_logs(FUS.logger)

    def test_fetch_start(self):
        self.assertEqual(FUS.fetch_start("2026-11-27"), FUS.FULL_HISTORY_START)
        self.assertEqual(FUS.fetch_start("2024-06-01"), "2024-06-01")

    def test_main_fetches_full_history(self):
        seen = []

        def fake_yahoo(t, start, end):
            seen.append((t, start, end))
            return [("20250102", t, 1.0, None, 0, "yahoo"), ("20261202", t, 2.0, 1.0, 0, "yahoo")]

        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "md.db")
            with mock.patch.object(FUS, "MARKET_DB", db), mock.patch.object(FUS, "fetch_yahoo", fake_yahoo), \
                    mock.patch.object(FUS.time, "sleep"), \
                    mock.patch.object(sys, "argv", ["fetch_us_anchor.py", "--from", "2026-11-27", "--to", "2026-12-02"]):
                FUS.main()
            n = sqlite3.connect(db).execute("SELECT COUNT(*) FROM us_anchor_daily").fetchone()[0]
        self.assertEqual(len(seen), len(FUS.all_tickers()))
        self.assertTrue(all(s == FUS.FULL_HISTORY_START and e == "2026-12-02" for _, s, e in seen), seen[:3])
        self.assertEqual(n, 2 * len(FUS.all_tickers()))


def _attr_db(path, release_date):
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE macro_event_releases (event_id TEXT, release_date TEXT, event_family TEXT, reference_period TEXT);
        CREATE TABLE macro_standardized_surprises (event_id TEXT, factor_code TEXT, surprise_z REAL);
        CREATE TABLE macro_release_values (event_id TEXT, metric_code TEXT, consensus_surprise_value REAL);
    """)
    c.execute("INSERT INTO macro_event_releases VALUES ('e1', ?, 'CPI', '2026-08')", (release_date,))
    c.commit(); c.close()


class Q27StaleSlots(unittest.TestCase):
    DD = "2026-12-02"

    def eal(self, rel):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "attribution.db"
            _attr_db(p, rel)
            return S.eal_slot(self.DD, p)

    def test_eal_stale(self):
        r = self.eal("2026-09-04")
        self.assertEqual(r["text"], "上游已停更（最新 2026-09-04）")
        self.assertEqual(r["as_of"], "2026-09-04")
        r = self.eal("2026-11-17")   # 15 天
        self.assertTrue(r["text"].startswith("上游已停更"))

    def test_eal_fresh_none(self):
        for rel in ("2026-11-18", "2026-11-25"):   # 14 天及以内仍是「无」
            with self.subTest(rel=rel):
                r = self.eal(rel)
                self.assertEqual(r["text"], "无")
                self.assertEqual(r["as_of"], self.DD)

    def starry(self, lag_days, emerged=None):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "starry.html"
            node = {"name": "某信号", "signal_emerged_at": emerged or "2026-10-16"}
            import json
            p.write_text('<script id="starscape-data" type="application/json">%s</script>'
                         % json.dumps({"nodes": [node]}, ensure_ascii=False), encoding="utf-8")
            t = time.mktime((datetime.date.fromisoformat(self.DD) - datetime.timedelta(days=lag_days)).timetuple()) + 43200
            os.utime(p, (t, t))
            return S.starry_ne_slot(self.DD, p)

    def test_starry_stale(self):
        r = self.starry(7)
        self.assertTrue(r["text"].startswith("渲染产物已过期"), r)
        self.assertIn("早于数据日 7 天", r["text"])
        r = self.starry(27)
        self.assertIn("早于数据日 27 天", r["text"])

    def test_starry_fresh_none(self):
        r = self.starry(6)
        self.assertEqual(r["text"], "无")

    def test_starry_hit_but_stale_noted(self):
        r = self.starry(8, emerged=self.DD)
        self.assertTrue(r["text"].startswith("新出现信号 1 个"))
        self.assertIn("可能已过期", r["note"])


if __name__ == "__main__":
    unittest.main()
