#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DNS 守卫（ERR-20260922-001 · 2026-12-04 加）——行情班遇到域名解析失败时的自动取证与有限重试。

做什么：
  · 取数步开跑前探一次该步所依赖域名的解析；失败 → 当刻落一份取证，再按退避等待后重探，
    恢复即放行，预算用尽也放行（步骤照原样跑、照原样失败）。
  · 取数步失败后再探一次；若此刻解析失败 → 落一份取证（不重跑步骤）。

不做什么（边界）：
  · 不重跑任何取数步、不改任何步骤的成败判定、不改退出码语义——守卫只决定「等不等」，
    步骤成败仍由 run() 的返回值单独决定。
  · 不改系统网络、代理或 DNS 设置；取证命令全部只读。
  · 守卫自身的任何异常都被吞掉并打一行日志，绝不让班因守卫而失败或卡死。

时长上限（两道）：
  ① 退避等待只发生在 BACKOFF 里，全班共用一份预算（默认 10+20+40+80+150＝300 秒）。
  ② 守卫全班总开销（等待＋探测＋取证命令）上限 MAX_OVERHEAD 秒（默认 600）。每个耗时动作
     （一次探测、一条取证命令、一轮等待）**动手前**都先查是否到顶，到顶即停；等待会被截到剩余额度内。
     所以硬上界＝MAX_OVERHEAD ＋ 一个在途动作（最长是 pmset 那条的 20 秒）＝ 620 秒。
  预算用尽或总开销到顶后守卫**整班静默**：不再探测、不再取证、不再打日志，步骤照原样跑。
  单次探测 PROBE_TIMEOUT 秒、单条取证命令 CMD_TIMEOUT 秒（仅 `pmset -g log` 为 20 秒）。
  口径：上界按进程清醒时间计（机器睡眠期间不走表）；写取证文件与日志回调是本地 I/O，不设限时。
  （2026-12-04 独立复验报出：初版预算用尽后仍逐步探测＋取证，解析恒超时时最坏额外耗时约 835 秒，
   与「合计 300 秒」的说法不符；故加第二道总开销上限与静默。二轮复验再报出：上限只在每次调用
   结束后才判，实际可到 700 余秒；故改为逐动作判。）

为什么探「开跑前」而不是「失败后重跑」：历史 9 次复发里，theme_etf / margin / intl_index /
  kr_stocks 在解析失败时照样 exit 0（写 0 行），按退出码重跑根本轮不到它们；而开跑前等解析
  恢复对所有步骤一视同仁，且不引入重复写库。
"""
import os
import socket
import subprocess
import threading
import time
from datetime import datetime

# 受害域（历史日志实见）与对照域（境外）。取证时两组都探，便于判断「全断」还是「按域选择性失败」。
VICTIMS = ("api.tushare.pro", "api.waditu.com", "datacenter-web.eastmoney.com")
CONTROLS = ("query1.finance.yahoo.com", "www.apple.com")

BACKOFF = (10, 20, 40, 80, 150)   # 秒；全班共用，合计 300 秒
PROBE_TIMEOUT = 5                 # 秒；单个域名一次探测
CMD_TIMEOUT = 10                  # 秒；单条取证命令
MAX_FORENSICS = 2                 # 一次运行最多落几份取证，防刷屏
MAX_OVERHEAD = 600                # 秒；守卫全班总开销上限（等待＋探测＋取证），到顶即静默
_PROXY_PROCS = ("clash", "mihomo", "sing-box", "v2ray", "xray", "surge", "shadowsocks", "trojan")
_SKIPPED = "（守卫总开销已到上限，略）"


class _OverBudget(Exception):
    """守卫总开销到顶：中止当前调用并转入静默。只在 DnsGuard 内部流转。"""
_PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")


def resolve(host, timeout=PROBE_TIMEOUT):
    """探一次解析。返回 (ok, 说明)。getaddrinfo 可能长时间不返回，故放线程里并限时。"""
    box = {}

    def _work():
        try:
            box["ok"] = sorted({a[4][0] for a in socket.getaddrinfo(host, 80, proto=socket.IPPROTO_TCP)})
        except Exception as e:                      # gaierror 及其他一律视为解析失败
            box["err"] = f"{type(e).__name__}: {e}"

    t = threading.Thread(target=_work, daemon=True)
    t.start()
    t.join(timeout)
    if "ok" in box:
        return True, ",".join(box["ok"][:4])
    if "err" in box:
        return False, box["err"]
    return False, f"超时（>{timeout} 秒未返回）"


def run_cmd(argv, timeout=CMD_TIMEOUT):
    """跑一条只读取证命令，返回文本；任何失败都变成一行说明，不抛。"""
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, text=True, errors="replace")
        return p.stdout or f"（无输出 · exit {p.returncode}）"
    except subprocess.TimeoutExpired:
        return f"（超时 >{timeout} 秒）"
    except Exception as e:
        return f"（无法执行：{e}）"


def _pick(text, keys, limit, fold=False):
    out = [l.rstrip() for l in text.splitlines()
           if any(k in (l.lower() if fold else l) for k in keys)]
    return out[limit:] if limit < 0 else out[:limit]   # 负数＝取末尾 |limit| 条


class DnsGuard:
    def __init__(self, log, forensics_path, resolver=resolve, sleeper=time.sleep,
                 backoff=BACKOFF, cmd_runner=run_cmd, environ=None, clock=time.monotonic,
                 max_overhead=MAX_OVERHEAD):
        self.log = log
        self.path = forensics_path
        self.resolver = resolver
        self.sleeper = sleeper
        self.cmd_runner = cmd_runner
        self.clock = clock
        self.max_overhead = max_overhead
        self._spent = 0.0          # 守卫已花掉的墙钟秒数（全班累计，截至上一次调用结束）
        self._t0 = None            # 当前这次调用的起点（调用外为 None）
        self._silent = False       # 预算用尽或总开销到顶后置真：整班不再介入
        self._left = list(backoff)
        self._waited = 0
        self._retries = 0
        self.forensics_written = 0
        env = os.environ if environ is None else environ
        # 进程带代理环境变量时，取数库会把请求交给代理、本地解析不再是必经路——此时守卫不介入
        # （launchd 环境没有这些变量；手工在终端补跑时可能有）。
        self.disabled = next((v for v in _PROXY_VARS if env.get(v)), None)
        self._disabled_logged = False
        self._cap_logged = False

    # ── 对外入口 ────────────────────────────────────────────────────────────
    def ensure(self, step, hosts):
        """取数步开跑前调用。返回 True＝解析正常（或守卫不介入），False＝放行时解析仍失败。永不抛。"""
        if self._silent:
            return True
        self._t0 = self._now()
        try:
            return self._ensure(step, hosts)
        except _OverBudget:
            return False
        except Exception as e:
            self._safe_log(f"  ⚠ DNS 守卫自身出错（已忽略，步骤照常跑）：{e}")
            return True
        finally:
            self._account()

    def after_failure(self, step, hosts):
        """取数步失败后调用：此刻解析失败则落取证。不重跑、不改成败。永不抛。"""
        if self._silent:
            return
        self._t0 = self._now()
        try:
            if self._skip(hosts):
                return
            bad = self._probe(hosts)
            if bad:
                self.log(f"  ⚠ DNS 守卫：{step} 失败后复探，仍解析失败：" + self._fmt(bad))
                self.forensics(f"{step} 失败后复探解析失败", bad)
        except _OverBudget:
            pass
        except Exception as e:
            self._safe_log(f"  ⚠ DNS 守卫自身出错（已忽略）：{e}")
        finally:
            self._account()

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _now(self):
        try:
            return float(self.clock())
        except Exception:
            return 0.0

    def _used(self):
        """全班至此刻的守卫总开销（含当前这次调用已花的）。"""
        return self._spent + (max(0.0, self._now() - self._t0) if self._t0 is not None else 0.0)

    def _check(self):
        """每个耗时动作动手前调用：到顶即中止当前调用。"""
        if self._used() >= self.max_overhead:
            raise _OverBudget()

    def _account(self):
        """记账并在总开销到顶时转入静默。永不抛。"""
        try:
            self._spent, self._t0 = self._used(), None
            if not self._silent and self._spent >= self.max_overhead:
                self._silent = True
                self._safe_log(f"  ⚠ DNS 守卫：全班总开销已达上限（{int(self._spent)} ≥ {self.max_overhead} 秒），"
                               "本班余下步骤不再介入")
        except Exception:
            self._silent = True

    def _safe_log(self, msg):
        try:
            self.log(msg)
        except Exception:
            pass

    def _skip(self, hosts):
        if not hosts:
            return True
        if self.disabled:
            if not self._disabled_logged:
                self._disabled_logged = True
                self.log(f"  ℹ DNS 守卫不介入：进程带代理环境变量 {self.disabled}（请求经代理，本地解析非必经路）")
            return True
        return False

    def _probe(self, hosts):
        bad = []
        for h in hosts:
            self._check()
            ok, detail = self.resolver(h)
            if not ok:
                bad.append((h, detail))
        return bad

    @staticmethod
    def _fmt(bad):
        return " · ".join(f"{h}（{d}）" for h, d in bad)

    def _ensure(self, step, hosts):
        if self._skip(hosts):
            return True
        bad = self._probe(hosts)
        if not bad:
            return True
        self.log(f"  ⚠ DNS 守卫：{step} 开跑前解析失败：" + self._fmt(bad))
        self.forensics(f"{step} 开跑前解析失败", bad)
        while self._left:
            self._check()
            w = self._left.pop(0)
            w = max(1, min(w, int(self.max_overhead - self._used())))   # 截到剩余额度内
            self._retries += 1
            self.log(f"  ⏳ DNS 守卫：等待 {w} 秒后重探（全班第 {self._retries} 次重试 · 之后还剩 {len(self._left)} 次）")
            self.sleeper(w)
            self._waited += w
            bad = self._probe(hosts)
            if not bad:
                self.log(f"  ✅ DNS 守卫：{step} 的解析在全班第 {self._retries} 次重试后恢复"
                         f"（全班累计等待 {self._waited} 秒），照常开跑")
                self._append(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] 恢复：{step} 的解析在全班第 "
                             f"{self._retries} 次重试后恢复（累计等待 {self._waited} 秒）\n")
                return True
        self._silent = True
        self.log(f"  ⚠ DNS 守卫：重试预算已用尽（全班共 {self._retries} 次 · 累计等待 {self._waited} 秒），"
                 f"{step} 及余下步骤照原路径开跑，成败由各步自身决定；守卫本班不再介入")
        return False

    def _append(self, text):
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            self._safe_log(f"  ⚠ DNS 取证文件写入失败（已忽略）：{e}")

    def forensics(self, reason, bad=()):
        """落一份当刻取证到 self.path（追加）。只读、限时、永不抛。"""
        try:
            if self.forensics_written >= MAX_FORENSICS:
                if not self._cap_logged:
                    self._cap_logged = True
                    self.log(f"  ℹ DNS 取证本次运行已落 {MAX_FORENSICS} 份，不再重复落")
                return
            self.forensics_written += 1
            now = datetime.now()
            L = [f"==================== DNS 取证 #{self.forensics_written} · "
                 f"{now:%Y-%m-%d %H:%M:%S} 本地 / {datetime.utcnow():%Y-%m-%d %H:%M:%S} UTC ====================",
                 f"触发：{reason}",
                 "触发时失败的域：" + (self._fmt(bad) if bad else "（未给）"),
                 "", "-- 解析结果（受害域）--"]
            n_bad = n_all = 0
            for group, hosts in (("受害域", VICTIMS), ("对照域", CONTROLS)):
                if group == "对照域":
                    L.append("-- 解析结果（对照域 · 境外）--")
                for h in hosts:
                    if self._used() >= self.max_overhead:
                        L.append(f"  略   {h:32s} {_SKIPPED}")
                        continue
                    ok, detail = self.resolver(h)
                    n_all += 1
                    n_bad += (not ok)
                    L.append(f"  {'OK  ' if ok else 'FAIL'} {h:32s} {detail}")
            L.append("  小结：未探（守卫总开销已到上限）" if n_all == 0 else
                     f"  小结：{n_bad}/{n_all} 个域解析失败"
                     + ("（全部失败 ⇒ 解析整体不可用，不是按域选择性失败）" if n_bad == n_all else
                        "（部分失败 ⇒ 按域选择性失败）" if n_bad else ""))
            def cmd(argv, timeout=CMD_TIMEOUT):
                return _SKIPPED if self._used() >= self.max_overhead else self.cmd_runner(argv, timeout=timeout)
            L += ["", "-- scutil --dns 摘要 --"]
            L += _pick(cmd(["/usr/sbin/scutil", "--dns"]),
                       ("resolver #", "nameserver[", "search domain", "domain ", "if_index", "flags", "reach",
                        "No DNS", "（"), 60) or ["（空）"]
            L += ["", "-- scutil --nwi（网络可达性）--"]
            L += cmd(["/usr/sbin/scutil", "--nwi"]).splitlines()[:25]
            L += ["", "-- scutil --proxy --"]
            L += cmd(["/usr/sbin/scutil", "--proxy"]).splitlines()[:25]
            L += ["", "-- 网卡（接口 / inet / status）--"]
            L += _pick(cmd(["/sbin/ifconfig"]), ("flags=", "inet ", "status:"), 70) or ["（空）"]
            L += ["", "-- 代理类进程（pid · 已运行时长 · 命令；看是否刚重启）--"]
            L += _pick(cmd(["/bin/ps", "-axo", "pid,etime,comm"]),
                       _PROXY_PROCS + ("（",), 15, fold=True) or ["（未见代理类进程）"]
            L += ["", "-- 最近电源事件（pmset -g log 末 12 条 Sleep/Wake/DarkWake/Start）--"]
            L += [l[:160] for l in _pick(cmd(["/usr/bin/pmset", "-g", "log"], timeout=20),
                                         (" Sleep  ", " Wake  ", " DarkWake  ", " Start  ", "（"), -12)] or ["（空）"]
            L += ["", "-- 电源来源 --"]
            L += cmd(["/usr/bin/pmset", "-g", "batt"]).splitlines()[:3]
            L.append("")
            self._append("\n".join(L) + "\n")
            self.log(f"  📎 DNS 取证 #{self.forensics_written} 已落：{self.path}"
                     f"（{n_bad}/{n_all} 个域解析失败 · 受害域+对照域+scutil+网卡+代理进程+电源事件）")
        except Exception as e:
            self._safe_log(f"  ⚠ DNS 取证失败（已忽略，不影响本班）：{e}")
