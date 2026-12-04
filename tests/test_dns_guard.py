"""ops/dns_guard.DnsGuard 与它在行情班编排器里的接入（ERR-20260922-001 · 2026-12-04）。

全程用注入的假解析器 / 假 sleep / 假取证命令：不联网、不真等待、不碰真库。
编排器集成部分借 tools/test_marketdata_staleness.py 的装载器（常量改写到临时目录 + 桩 run()）。

验四件事：① 解析失败时取证被写出；② 重试次数与总等待受限；③ 预算耗尽后退出码、状态戳、
步骤调用序列与不带守卫时完全一致；④ 解析正常时守卫零痕迹（成功路径无变化）。
"""
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops"))
sys.path.insert(0, str(ROOT / "tools"))
import dns_guard  # noqa: E402
from dns_guard import BACKOFF, CONTROLS, MAX_FORENSICS, VICTIMS, DnsGuard  # noqa: E402
import test_marketdata_staleness as H  # noqa: E402  （只借 load_instrumented / build_db / 常量）

GAI = "gaierror: [Errno 8] nodename nor servname provided, or not known"

_TMP = []
_real_mkdtemp = tempfile.mkdtemp


def _mkdtemp(*a, **k):                      # 本文件建的临时目录跑完统一清掉
    d = _real_mkdtemp(*a, **k)
    _TMP.append(d)
    return d


tempfile.mkdtemp = _mkdtemp


def tearDownModule():
    tempfile.mkdtemp = _real_mkdtemp
    for d in _TMP:
        shutil.rmtree(d, ignore_errors=True)


class Fake:
    """一套可编程的假环境：解析器按脚本回答，sleep 只记账，取证命令回固定文本。"""

    def __init__(self, tmp, fail_probes=0, always_fail=False, fail_hosts=None, environ=None, backoff=BACKOFF):
        self.logs, self.sleeps, self.resolved, self.cmds = [], [], [], []
        self.fail_left, self.always_fail, self.fail_hosts = fail_probes, always_fail, fail_hosts
        self.path = os.path.join(tmp, "dns_forensics_test.log")
        self.guard = DnsGuard(self.logs.append, self.path, resolver=self.resolver, sleeper=self.sleeps.append,
                              backoff=backoff, cmd_runner=self.cmd, environ=environ or {})

    def resolver(self, host, timeout=None):
        self.resolved.append(host)
        if self.fail_hosts is not None and host not in self.fail_hosts:
            return True, "1.2.3.4"
        if self.always_fail:
            return False, GAI
        if self.fail_left > 0:
            self.fail_left -= 1
            return False, GAI
        return True, "1.2.3.4"

    def cmd(self, argv, timeout=None):
        self.cmds.append(argv[0])
        return {"/usr/sbin/scutil": "resolver #1\n  nameserver[0] : 198.18.0.2\n  if_index : 14 (en0)\n",
                "/usr/bin/pmset": "".join(f"2026-12-04 02:{m:02d}:50 -0800 DarkWake            \tDarkWake from Deep Idle #{m}\n"
                                              for m in range(30))
                }.get(argv[0], "stub\n")

    def forensics_text(self):
        return open(self.path, encoding="utf-8").read() if os.path.exists(self.path) else None


class GuardUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dnsguard_")

    def test_success_path_leaves_no_trace(self):
        f = Fake(self.tmp)
        self.assertTrue(f.guard.ensure("theme_etf", ("api.waditu.com",)))
        f.guard.after_failure("theme_etf", ("api.waditu.com",))          # 步骤因别的原因失败、解析正常
        self.assertEqual(f.logs, [])
        self.assertEqual(f.sleeps, [])
        self.assertEqual(f.cmds, [])
        self.assertIsNone(f.forensics_text())
        self.assertEqual(f.resolved, ["api.waditu.com"] * 2)

    def test_failure_writes_forensics_then_recovers_with_trace(self):
        # 开跑前探 1 次失败 → 取证（5 个域：前 2 个仍失败）→ 第 1 次重试探仍失败？用 fail_probes 精确控制：
        # 探测顺序：ensure 首探(1) · 取证探 5 域(2..6) · 重试 1 探(7) · 重试 2 探(8)。令前 7 次失败。
        f = Fake(self.tmp, fail_probes=7)
        self.assertTrue(f.guard.ensure("stock_daily 落库", ("api.tushare.pro",)))
        self.assertEqual(f.sleeps, [10, 20])
        txt = f.forensics_text()
        self.assertIsNotNone(txt)
        for h in VICTIMS + CONTROLS:                                      # 受害域与对照域都被探并记下
            self.assertIn(h, txt)
        self.assertIn("Errno 8", txt)
        self.assertIn("触发：stock_daily 落库 开跑前解析失败", txt)
        self.assertIn("nameserver[0] : 198.18.0.2", txt)                  # scutil --dns 摘要
        self.assertIn("DarkWake from Deep Idle #29", txt)                 # 电源事件：取的是末尾 12 条
        self.assertIn("DarkWake from Deep Idle #18", txt)
        self.assertNotIn("DarkWake from Deep Idle #17", txt)
        self.assertRegex(txt, r"DNS 取证 #1 · \d{4}-\d\d-\d\d \d\d:\d\d:\d\d 本地")   # 时间
        self.assertIn("恢复：stock_daily 落库 的解析在全班第 2 次重试后恢复（累计等待 30 秒）", txt)
        joined = "\n".join(f.logs)
        self.assertIn("DNS 守卫：stock_daily 落库 开跑前解析失败", joined)
        self.assertIn("第 2 次重试后恢复", joined)                         # 重试成功在日志里留痕
        self.assertIn(f.path, joined)                                     # 日志指到取证文件

    def test_retry_is_bounded_and_budget_is_shared_across_steps(self):
        f = Fake(self.tmp, always_fail=True)
        self.assertFalse(f.guard.ensure("stock_daily 落库", ("api.tushare.pro",)))
        self.assertEqual(f.sleeps, list(BACKOFF))                         # 恰好这么多次，不多不少
        self.assertEqual(sum(f.sleeps), 300)
        self.assertIn("重试预算已用尽", "\n".join(f.logs))
        n_probe, n_log, n_cmd = len(f.resolved), len(f.logs), len(f.cmds)
        for step in ("ks50_index", "theme_etf", "market_amount", "limit_list", "margin", "intl_index"):
            self.assertTrue(f.guard.ensure(step, ("api.waditu.com",)))    # 静默＝直接放行
            f.guard.after_failure(step, ("api.waditu.com",))
        self.assertEqual(f.sleeps, list(BACKOFF))                         # 预算全班共用：后续步骤一秒不等
        # 预算用尽后整班静默：不再探测、不再跑取证命令、不再打日志
        self.assertEqual((len(f.resolved), len(f.logs), len(f.cmds)), (n_probe, n_log, n_cmd))
        self.assertEqual(f.forensics_text().count("DNS 取证 #"), 1)

    def test_forensics_count_is_capped(self):
        f = Fake(self.tmp, always_fail=True)
        for step in "abcdef":
            f.guard.after_failure(step, ("api.waditu.com",))              # 不走重试，只落取证
        self.assertEqual(MAX_FORENSICS, 2)                                # 钉住数值（README 写的是 2 份）
        self.assertEqual(f.guard.forensics_written, 2)
        self.assertEqual(f.forensics_text().count("DNS 取证 #"), 2)
        self.assertEqual(sum("不再重复落" in l for l in f.logs), 1)        # 封顶提示只打一次

    def _clocked(self, script, n_hosts, steps=9, max_overhead=None):
        """假时钟下跑一班：探测耗 5 秒、取证命令各耗尽限时、sleep 按实数走。
        script(i) → 第 i 次探测是否成功。返回 (守卫总开销, guard, sleeps)。"""
        t, n, sleeps = [0.0], [0], []
        def resolver(h, timeout=None):
            t[0] += 5
            n[0] += 1
            return (True, "1.2.3.4") if script(n[0]) else (False, "超时")
        def cmd(argv, timeout=10):
            t[0] += timeout
            return "x"
        def sleeper(s):
            sleeps.append(s)
            t[0] += s
        kw = {} if max_overhead is None else {"max_overhead": max_overhead}
        g = DnsGuard(lambda m: None, os.path.join(self.tmp, f"c{random.random()}.log"), resolver=resolver,
                     sleeper=sleeper, cmd_runner=cmd, environ={}, clock=lambda: t[0], **kw)
        hosts = tuple(f"h{i}" for i in range(n_hosts))
        for i in range(steps):
            g.ensure(f"s{i}", hosts)
            g.after_failure(f"s{i}", hosts)
        return t[0], g, sleeps

    def test_total_overhead_has_a_hard_wall_clock_bound(self):
        """硬上界＝MAX_OVERHEAD ＋ 一个在途动作（最长 20 秒）。用会越过 600 的抖动场景去撞它。"""
        self.assertEqual(dns_guard.MAX_OVERHEAD, 600)
        bound = dns_guard.MAX_OVERHEAD + 20
        rnd = random.Random(20261204)
        worst = 0.0
        scripts = [lambda i: False, lambda i: i % 2 == 0, lambda i: i % 3 == 0, lambda i: i % 7 != 0]
        scripts += [(lambda seq: (lambda i: seq[i % len(seq)]))([rnd.random() < p for _ in range(97)])
                    for p in (0.1, 0.3, 0.5, 0.7, 0.9) for _ in range(60)]
        for n_hosts in (1, 2, 5):
            for sc in scripts:
                total, g, sleeps = self._clocked(sc, n_hosts)
                worst = max(worst, total)
                self.assertLessEqual(total, bound, f"n_hosts={n_hosts}")
                self.assertLessEqual(sum(sleeps), 300)
        self.assertGreater(worst, 500)          # 场景确实逼近了上限，不是轻飘飘就过
        # 把上限关掉后，同一批场景必须能越过 620 —— 证明上面的断言是被上限拦住的，不是场景够不着
        over = max(self._clocked(sc, 5, max_overhead=10 ** 9)[0] for sc in scripts)
        self.assertGreater(over, bound)

    def test_forensics_summary_when_probes_are_skipped(self):
        t = [0.0]
        f = Fake(self.tmp, always_fail=True, backoff=())
        g = f.guard
        g.clock, g.max_overhead = (lambda: t[0]), 5
        g.resolver = lambda h, timeout=None: (t.__setitem__(0, t[0] + 5), (False, "超时"))[1]
        g.after_failure("s", ("h",))
        txt = f.forensics_text()
        self.assertIn("小结：未探（守卫总开销已到上限）", txt)
        self.assertNotIn("0/0", txt)
        self.assertEqual(txt.count("  略   "), 5)                         # 取证里 5 个域都没再探
        self.assertEqual(f.cmds, [])                                      # 取证命令也没再跑

    def test_small_overhead_cap_stops_everything(self):
        total, g, sleeps = self._clocked(lambda i: False, 2, max_overhead=30)
        self.assertLessEqual(total, 30 + 20)
        self.assertTrue(g._silent)

    def test_selective_failure_is_recorded_as_selective(self):
        f = Fake(self.tmp, always_fail=True, fail_hosts=set(VICTIMS), backoff=())
        self.assertFalse(f.guard.ensure("margin", ("api.waditu.com",)))
        txt = f.forensics_text()
        self.assertIn("3/5 个域解析失败（部分失败 ⇒ 按域选择性失败）", txt)
        self.assertIn("OK   query1.finance.yahoo.com", txt)

    def test_total_failure_is_recorded_as_total(self):
        f = Fake(self.tmp, always_fail=True, backoff=())
        f.guard.ensure("margin", ("api.waditu.com",))
        self.assertIn("5/5 个域解析失败（全部失败", f.forensics_text())

    def test_after_failure_writes_forensics_without_waiting(self):
        f = Fake(self.tmp, always_fail=True)
        f.guard.after_failure("guarantee_ratio", ("datacenter-web.eastmoney.com",))
        self.assertEqual(f.sleeps, [])
        self.assertIn("触发：guarantee_ratio 失败后复探解析失败", f.forensics_text())

    def test_proxy_env_disables_guard(self):
        f = Fake(self.tmp, always_fail=True, environ={"https_proxy": "http://127.0.0.1:7890"})
        self.assertTrue(f.guard.ensure("theme_etf", ("api.waditu.com",)))
        f.guard.after_failure("theme_etf", ("api.waditu.com",))
        self.assertEqual((f.resolved, f.sleeps), ([], []))
        self.assertIsNone(f.forensics_text())
        self.assertEqual(len(f.logs), 1)                                  # 只说明一次「不介入」
        self.assertIn("不介入", f.logs[0])

    def test_guard_never_raises(self):
        def boom(*a, **k):
            raise RuntimeError("boom")
        g = DnsGuard(lambda m: None, os.path.join(self.tmp, "x.log"), resolver=boom, sleeper=boom, environ={})
        self.assertTrue(g.ensure("s", ("h",)))                            # 守卫自己坏了 ⇒ 放行
        g.after_failure("s", ("h",))
        f = Fake(self.tmp, always_fail=True, backoff=())
        f.guard.cmd_runner = boom
        f.guard.ensure("s", ("h",))                                       # 取证命令炸了也不抛
        g2 = DnsGuard(boom, "/nonexistent-dir/x.log", resolver=lambda h: (False, GAI), sleeper=lambda s: None,
                      backoff=(1,), cmd_runner=lambda a, timeout=None: "", environ={})
        g2.ensure("s", ("h",))                                            # 连 log 与写文件都炸也不抛

    def test_real_resolve_times_out_instead_of_hanging(self):
        import socket, time
        orig = socket.getaddrinfo
        socket.getaddrinfo = lambda *a, **k: time.sleep(5)
        try:
            t0 = time.time()
            ok, detail = dns_guard.resolve("example.invalid", timeout=0.2)
        finally:
            socket.getaddrinfo = orig
        self.assertFalse(ok)
        self.assertIn("超时", detail)
        self.assertLess(time.time() - t0, 2)

    def test_run_cmd_never_raises(self):
        self.assertIn("无法执行", dns_guard.run_cmd(["/nonexistent/binary"]))
        self.assertIn("超时", dns_guard.run_cmd(["/bin/sleep", "5"], timeout=0.2))


class OrchestratorIntegration(unittest.TestCase):
    """同一张临时库、同一套 run() 桩，带守卫（解析恒失败）与不带守卫各跑一遍 main()，结果必须一致。"""

    GREEN = {t: H.TD_SERIES for t in H.TRADE_TABLES}

    def _run(self, name, with_guard, failing_steps=(), resolver_ok=False):
        work = Path(tempfile.mkdtemp(prefix=f"dnsorch_{name}_"))
        db = work / "t.db"
        H.build_db(db, self.GREEN, H.D0)
        ns = H.load_instrumented(db, work)
        calls = []

        def stub_run(step, args, cwd, timeout=None):
            calls.append((step, tuple(a for a in args if not str(a).startswith(str(work))), timeout))
            return step not in failing_steps
        ns["run"] = stub_run
        fake = None
        if with_guard:
            fake = Fake(str(work), always_fail=not resolver_ok)
            fake.guard.log = ns["log"]                                     # 写进当日日志，如生产
            ns["_guard"] = fake.guard
        rc = ns["main"]()
        log = sorted((work / "logs").glob("mac_marketdata_*.log"))[-1].read_text(encoding="utf-8")
        status = (work / ".last_run_status").read_text(encoding="utf-8").split()[0]
        return rc, status, calls, log, fake

    def test_harness_load_has_guard_off(self):
        ns = H.load_instrumented(Path(tempfile.mkdtemp()) / "none.db", Path(tempfile.mkdtemp()))
        self.assertIsNone(ns["_guard"])                                    # 既有回归夹具不受守卫影响

    def test_exhausted_guard_keeps_exit_code_and_call_sequence(self):
        for failing in ((), ("stock_daily 落库",), ("stock_daily 落库", "ks50_index", "market_amount"),
                        ("guarantee_ratio",)):
            with self.subTest(failing=failing):
                rc0, st0, calls0, log0, _ = self._run("base", False, failing)
                rc1, st1, calls1, log1, fake = self._run("guard", True, failing)
                self.assertEqual((rc1, st1), (rc0, st0))                   # 退出码、状态戳一致
                self.assertEqual(calls1, calls0)                           # 每步恰跑一次、次序与参数一致
                self.assertEqual(fake.sleeps, list(BACKOFF))               # 全班等待封顶 300 秒
                self.assertIn("DNS 取证 #1 已落", log1)
                self.assertIn("重试预算已用尽", log1)
                self.assertNotIn("DNS", log0)
        # 基线自检：全绿桩 ⇒ 0；任一并入 ok 的步骤失败 ⇒ 1；guarantee_ratio 不并入 ok ⇒ 0
        self.assertEqual(self._run("b0", False)[0], 0)
        self.assertEqual(self._run("b1", False, ("stock_daily 落库",))[0], 1)
        self.assertEqual(self._run("b2", False, ("guarantee_ratio",))[0], 0)

    def test_healthy_dns_changes_nothing(self):
        rc0, st0, calls0, log0, _ = self._run("base", False)
        rc1, st1, calls1, log1, fake = self._run("guard", True, resolver_ok=True)
        self.assertEqual((rc1, st1, calls1), (rc0, st0, calls0))
        self.assertEqual((rc1, st1), (0, "OK"))
        self.assertEqual(fake.sleeps, [])
        self.assertIsNone(fake.forensics_text())
        self.assertNotIn("DNS", log1)
        strip = lambda s: [l.split("] ", 1)[-1] for l in s.splitlines()]   # 去时间戳后逐行相同
        self.assertEqual(strip(log1), strip(log0))

    def test_recovery_after_retry_runs_steps_once_and_logs_it(self):
        work_calls = self._run("base", False)[2]
        # 首探失败 + 取证 5 探失败 + 第 1 次重试失败 ⇒ 第 2 次重试恢复
        work = Path(tempfile.mkdtemp(prefix="dnsorch_recover_"))
        db = work / "t.db"
        H.build_db(db, self.GREEN, H.D0)
        ns = H.load_instrumented(db, work)
        calls = []
        ns["run"] = lambda step, args, cwd, timeout=None: (calls.append(step), True)[1]
        fake = Fake(str(work), fail_probes=7)
        fake.guard.log = ns["log"]
        ns["_guard"] = fake.guard
        self.assertEqual(ns["main"](), 0)
        self.assertEqual(calls, [c[0] for c in work_calls])
        self.assertEqual(fake.sleeps, [10, 20])
        log = sorted((work / "logs").glob("mac_marketdata_*.log"))[-1].read_text(encoding="utf-8")
        self.assertIn("第 2 次重试后恢复", log)
        self.assertIn("全部完成 · 无 ❌", log)

    def test_entry_point_wires_real_guard(self):
        src = (ROOT / "ops" / "mac_daily_marketdata.py").read_text(encoding="utf-8")
        tail = src[src.index('if __name__ == "__main__":'):]
        self.assertIn("_guard = DnsGuard(log, os.path.join(LOGDIR,", tail)
        self.assertEqual(src.count("run_net("), 10)                       # 1 处定义 + 9 个取数步

    def test_missing_or_broken_guard_module_does_not_break_the_run(self):
        """dns_guard 载入失败 ⇒ DnsGuard=None、_guard=None，main() 照常出原退出码。"""
        import re
        work = Path(tempfile.mkdtemp(prefix="dnsorch_noguard_"))
        db = work / "t.db"
        H.build_db(db, self.GREEN, H.D0)
        text = H.SRC.read_text(encoding="utf-8")
        text, n = re.subn(r"from dns_guard import DnsGuard", "from dns_guard_missing_module import DnsGuard", text)
        self.assertEqual(n, 1)
        for pat, rep in ((r'DB  = os\.path\.join\(HOME, "Documents/Database/Market-Data/market_data\.db"\)', f"DB = {str(db)!r}"),
                         (r'LOGDIR = os\.path\.join\(ZZ, "logs"\)', f"LOGDIR = {str(work / 'logs')!r}"),
                         (r'STATUS = os\.path\.join\(ZZ, "ops", "\.last_run_status"\)', f"STATUS = {str(work / '.st')!r}")):
            text, n = re.subn(pat, rep, text)
            self.assertEqual(n, 1)
        text = text.replace("    sys.exit(main())", "    _RC = main()")       # 走真实入口分支但不退出进程
        # 入口分支里 run 还没法先打桩 ⇒ 让解释器路径指向一个立刻成功的假程序
        text = text.replace("PY  = sys.executable", "PY  = '/usr/bin/true'")
        ns = {"__name__": "__main__", "__file__": str(H.SRC)}
        exec(compile(text, str(H.SRC), "exec"), ns)
        self.assertIsNone(ns["DnsGuard"])
        self.assertIsNone(ns["_guard"])
        self.assertEqual(ns["_RC"], 0)
        log = sorted((work / "logs").glob("mac_marketdata_*.log"))[-1].read_text(encoding="utf-8")
        self.assertIn("DNS 守卫未能载入", log)
        self.assertIn("全部完成 · 无 ❌", log)

        # 构造抛异常：同样不带守卫照常跑
        work2 = Path(tempfile.mkdtemp(prefix="dnsorch_ctor_"))
        t2 = text.replace("from dns_guard_missing_module import DnsGuard", "from dns_guard import DnsGuard")
        t2 = t2.replace(str(work), str(work2))
        t2 = t2.replace("        else:\n            _guard = DnsGuard(log,",
                        "        else:\n            raise RuntimeError('ctor boom')\n            _guard = DnsGuard(log,")
        self.assertIn("ctor boom", t2)
        shutil.copy(db, work2 / "t.db")
        ns2 = {"__name__": "__main__", "__file__": str(H.SRC)}
        exec(compile(t2, str(H.SRC), "exec"), ns2)
        self.assertIsNone(ns2["_guard"])
        self.assertEqual(ns2["_RC"], 0)
        log2 = sorted((work2 / "logs").glob("mac_marketdata_*.log"))[-1].read_text(encoding="utf-8")
        self.assertIn("DNS 守卫初始化失败（已忽略", log2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
