#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Mac 原生 · 每日行情落库 编排器（launchd 入口）
-------------------------------------------------------------
根治：沙箱经 FUSE 整库写回丢大表(stock_daily)导致日报隔天退回。
在本机原生文件系统上按序落 market_data.db，写入即 durable。

为什么是 .py 而不是 .sh：launchd 执行的顶层程序即 TCC(完全磁盘访问) 的授权主体。
用 bash 跑则主体是 /bin/bash（未授 FDA → 写 ~/Documents 被拦）；改用 python3.13
直接跑，主体就是已授 FDA 的 python3.13，整条链（含它 spawn 的 python 子进程）都覆盖。

由 launchd (com.zhuzhao.marketdata) 周一~五 02:30(本地时区) 触发；也可手动：
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13 \
        ops/mac_daily_marketdata.py

失败可见性铁律：任一步非零退出 → 日志标 ❌ 且本程序退出码非 0，绝不静默。

陈旧可见性（2026-09-22 加）：**子步退出码为 0 不等于数据落地**——有的取数脚本把网络失败降级成
WARNING 或「0 日新增」照样 exit 0（09-22 实撞：theme_etf / margin 报 ✅ 而当日一行未落）。
故收尾加「各表 vs 市场时钟」判定，应到未到的硬档位折进本程序退出码（见 STALE_POLICY）。
"""
import os, re, sys, subprocess
from datetime import datetime, timedelta

PY  = sys.executable                                   # 当前 python3.13（已授 FDA）
HOME = os.path.expanduser("~")
ZZ  = os.path.join(HOME, "Documents/Claude/Projects/Financial/烛照九阴")
JQ  = os.path.join(HOME, "Documents/Claude/Projects/Financial/剑酒青丘/infrastructure/取数工具")
DB  = os.path.join(HOME, "Documents/Database/Market-Data/market_data.db")
LOGDIR = os.path.join(ZZ, "logs")
os.makedirs(LOGDIR, exist_ok=True)
LOG    = os.path.join(LOGDIR, f"mac_marketdata_{datetime.now():%Y%m%d}.log")
STATUS = os.path.join(ZZ, "ops", ".last_run_status")

# --from 增量起点：回看 7 天（INSERT OR IGNORE 幂等，重叠无害）
# 服务五个脚本：theme_etf / market_amount / limit_list / margin / ks50_index（2026-10-13 加）。
# （intl_index / kr_stocks 不吃 --from；guarantee_ratio 用 --fetch。原注写「五表」与实际不符，2026-08-01 订正。）
FROM = (datetime.now() - timedelta(days=7)).strftime("%Y%m%d")
# 交易所统计、国内流动性回看 20 天（两个取数脚本的文件头要求定时调用至少回看 20 天；
# 先到为准、重叠不改写）。2026-12-02 加。
FROM_WIDE = (datetime.now() - timedelta(days=20)).strftime("%Y%m%d")

# ── 陈旧判定策略（2026-09-22 加）──────────────────────────────────────────────
# 动机＝2026-09-22 实撞：margin_daily 与 margin_guarantee_ratio 双双停在 09-15，其后
#   09-16/17/18/21/22 五个交易日无数据（按东财 T+1 口径，当班时点应有的是前四个），
#   而旧自检是「两表互比」——COUNT(margin_daily WHERE trade_date > MAX(stat_date))
#   ⇒ 两表一起停更时恒为 0，共模停更完全不可见。风险日报 build_risk_daily.py 的同款护栏
#     用的是同一条自指查询，因而同样失明（页面照常显示 09-15 的 R，无任何陈旧标记）。
#   ⇒ 改与**市场时钟**比：最近交易日 D0 与其前一交易日 D1。
#     ⚠ 2026-09-27 订正（本段初版已过时）：时钟**优先取 trade_cal**（独立日历表，见收尾段
#     `clock_src`），仅在缺失时回退 stock_daily 并**显式标注**共模盲区。下文「档位依据」与
#     「选 stock_daily 的理由」两句属初版语境，保留作沿革，**判读一律以收尾段代码为准**。
# 档位依据＝实读 09-15/09-16 两份运行日志的落库行为：
#   D0（当日 17:30 北京可得）：stock_daily / daily_market / theme_etf_daily / market_amount_daily
#   D1（T+1 发布）：limit_list_daily / margin_daily / us_anchor_daily / intl_index_daily
# ⚠ 本表**不含 stock_daily**：D0 就是由它定义的 ⇒ `stock_daily < D0` 恒假，写进来只是一条
#   **恒真死条目**，会让「被覆盖了」是错觉。它自己的时效由收尾段的**市场时钟判定**单独负责
#   （阈值随来源而异：trade_cal 3 天 / stock_daily 回退 12 天 —— 见收尾段；初版此句写
#   「与日历天比 >7 天才报，A 股最长连休约 8–10 天」**是错的**，已于 2026-09-22 按全历史实算订正）。
# ⚠ 残留盲区（如实标注 · 2026-09-27 订正）：**trade_cal 路径**下时钟已独立于行情表，网络共模
#   停摆不再使本判定全绿；**仅回退路径**仍带共模盲区，且回退时 `clock_src` 会显式标出。
#   （本段初版写「彻底根治需独立日历源（当前 market_data.db 无 trade_cal 表）」——该表已于
#   2026-09-22 建表并落数，此句作废。）
#   缓解：各取数子步失败已让退出码非 0；且时钟陈旧本身会被显式打出。
# 每项第二字段＝是否计入本程序退出码。标 False 的是「境外市场假期与 A 股不同步」，
#   判红会天天误报 —— G-X122：一条误报就能让真信号从此没人看。
STALE_POLICY = {
    "daily_market":        ("D0", True),
    "theme_etf_daily":     ("D0", True),
    "market_amount_daily": ("D0", True),
    "limit_list_daily":    ("D1", True),
    "margin_daily":        ("D1", True),
    "intl_index_daily":    ("D0", False),
    "us_anchor_daily":     ("D1", False),
}

# 中间缺日自检窗口（开市日数）：约两个月，盖住国庆、春节连休后回看窗口漏补的日子
GAP_WINDOW = 40
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gap_check import gap_days  # noqa: E402
try:                                    # 守卫缺失或坏掉不得拖垮整班（2026-12-04 独立复验报出）
    from dns_guard import DnsGuard  # noqa: E402
except Exception:
    DnsGuard = None

# ── DNS 守卫（ERR-20260922-001 · 2026-12-04 加）────────────────────────────────
# 取数步开跑前探所依赖域名的解析；失败则当刻落取证（logs/dns_forensics_YYYYMMDD.log）并按退避
# 等待重探，全班共用一份预算（合计 300 秒，见 ops/dns_guard.py），用尽即放行。
# 只决定「等不等」：不重跑步骤、不改任何步骤的成败、不改退出码与 STALE_POLICY 判定。
# `_guard` 只在作为入口程序运行时才建（见文件末尾）；被回归夹具 exec 装载时为 None ⇒ 守卫不介入。
_guard = None
H_TUSHARE_HTTP = ("api.tushare.pro",)                    # ingest_stock_daily / fetch_ks50_index（urllib 直连）
H_TUSHARE_SDK  = ("api.waditu.com",)                     # tushare SDK（theme_etf / market_amount / limit_list / margin）
H_EASTMONEY    = ("datacenter-web.eastmoney.com",)       # akshare 东财（guarantee_ratio）
H_YAHOO        = ("query1.finance.yahoo.com",)           # intl_index / kr_stocks

_logf = open(LOG, "a", encoding="utf-8", buffering=1)
def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S %Z}] {msg}"
    print(line, flush=True)
    _logf.write(line + "\n")

def run(name, args, cwd, timeout=None):
    # timeout（秒）：2026-12-02 加，只给新接入的步骤用——它们排在收尾核对之前，
    #   上游站点挂起而不超时会让整班到不了收尾、写不出状态戳。既有步骤不传，行为不变。
    log(f"▶ {name}")
    try:
        p = subprocess.run([PY] + args, cwd=cwd, stdout=_logf, stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired:
        log(f"❌ {name} 超时（>{timeout} 秒，已终止）")
        return False
    except Exception as e:
        log(f"❌ {name} 无法启动：{e}")
        return False
    if p.returncode == 0:
        log(f"✅ {name} 完成")
        return True
    log(f"❌ {name} 失败 (exit {p.returncode})（详见上方日志）")
    return False

def run_net(name, args, cwd, hosts, timeout=None):
    """先过 DNS 守卫再照常 run()。返回值就是 run() 的返回值——守卫不重跑、不改成败。"""
    if _guard is not None:
        _guard.ensure(name, hosts)
    r = run(name, args, cwd, timeout)
    if not r and _guard is not None:
        _guard.after_failure(name, hosts)
    return r

# ── 状态戳追加式（NOTE-20260922-002 · Doctor 2026-10-23 批）──────────────────
# 旧 open(STATUS,"w") 覆盖写只留最后一行——同日重跑（手工补跑/kickstart）会把当天的
# FAIL 抹成 OK，同一盲区已三次咬人（09-18 判连停 / 09-22 查 launchd / 09-22 补跑）。
# 改为追加 + 滚动保留最近 STATUS_KEEP_DAYS 天：最后一行仍是「此刻最新一次是成是败」
# （既有消费口径不变——看门狗 SKILL 与人读的都是末行），历史行让同日多次跑各自成败可追。
# 不换文件名（.jsonl 改名会打断 cat ops/.last_run_status 的既有消费方；.gitignore
# 已按现名忽略——纯运行态不入仓）。
STATUS_KEEP_DAYS = 30
_STATUS_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def write_status(line):
    """追加式状态戳 + 按天滚动。写失败只打日志、不折进退出码（旧行为同款裸写无保护）。"""
    try:
        lines = []
        if os.path.exists(STATUS):
            with open(STATUS, encoding="utf-8") as f:
                lines = [l.rstrip("\n") for l in f if l.strip()]
        lines.append(line)
        floor = (datetime.now() - timedelta(days=STATUS_KEEP_DAYS)).strftime("%Y-%m-%d")
        kept = []
        for l in lines:
            m = _STATUS_DATE.search(l)
            if m is None or m.group(1) >= floor:
                kept.append(l)
        kept = kept[-500:]   # 封顶防呆：无日期行（理论上不存在）也不致撑爆
        with open(STATUS, "w", encoding="utf-8") as f:
            f.write("\n".join(kept) + "\n")
    except OSError as e:
        log(f"⚠ 状态戳写入失败（不折进退出码）：{e}")

def main():
    log("==================== Mac 原生行情落库 开始 ====================")
    log(f"python={PY}")
    log(f"四表 --from={FROM}（theme_etf/market_amount/limit_list/margin · 回看 7 天，去重幂等）")
    ok = True
    # ① 公共层锚点大表（FUSE 下最易丢的就是它）
    ok &= run_net("stock_daily 落库", [os.path.join(ZZ, "ops/ingest_stock_daily.py")], ZZ, H_TUSHARE_HTTP)
    # ② 句芒派生（只填空不覆盖）
    ok &= run("aggregate_derived", [os.path.join(JQ, "aggregate_derived.py")], JQ)
    ok &= run("fill_index_north",  [os.path.join(JQ, "fill_index_north.py")], JQ)
    # 科创50 指数日线 → cn_index_daily（2026-10-13 Doctor 裁「取数器集成进 marketdata 班」：
    #   V1 仓位管理策略日更信号器消费 KS50 收盘；本步即提示器取数器的 KS50 腿迁入市场班）
    ok &= run_net("ks50_index",   [os.path.join(JQ, "fetch_ks50_index.py"), "--from", FROM], JQ, H_TUSHARE_HTTP)
    # ③ 烛照五表
    ok &= run_net("theme_etf",    [os.path.join(ZZ, "scripts/fetch_theme_etf.py"),     "--from", FROM], ZZ, H_TUSHARE_SDK)
    ok &= run_net("market_amount",[os.path.join(ZZ, "scripts/fetch_market_amount.py"), "--from", FROM], ZZ, H_TUSHARE_SDK)
    ok &= run_net("limit_list",   [os.path.join(ZZ, "scripts/fetch_limit_list.py"),    "--from", FROM], ZZ, H_TUSHARE_SDK)
    ok &= run_net("margin",       [os.path.join(ZZ, "scripts/fetch_margin.py"),        "--from", FROM], ZZ, H_TUSHARE_SDK)
    # R 值（全市场平均维持担保比例）→ margin_guarantee_ratio。走 akshare 东财、非 tushare，参数是 --fetch 不是 --from。
    # 2026-08-01 补：此前该表**没有任何主人**——日更步骤只写在一份从未生效的 SKILL 里（落在
    #   ~/Documents/Claude/Scheduled/ 那棵调度器不读的树上，见 [[通用教训]] G-X118），
    #   现有数据全部来自 2026-07-28 06:10 的一次手动回填（3355 行·stat_date 止于 20260727），此后零写入。
    #   消费方＝风险日报「杠杆踩踏」爆仓点位法（Projects/Financial/风险日报/build_risk_daily.py L103）。
    # ⚠ 刻意不并入 ok：东财全量拉 3300+ 行**已知易 ChunkedEncodingError**（脚本自带 3 次指数退避），
    #   而下游 build_risk_daily.py 已有 R 陈旧护栏（>3 交易日页面标 ⚠、>10 交易日 buffer 降参考）。
    #   并进 ok 会让一条已知偶发的网络腿把整个 launchd job 标 FAIL，造成告警疲劳、反而掩盖真问题。
    #   失败仍由 run() 打 ❌ 进日志，看得见；停更由下游护栏兜底。
    run_net("guarantee_ratio", [os.path.join(ZZ, "scripts/fetch_guarantee_ratio.py"), "--fetch"], ZZ, H_EASTMONEY)
    ok &= run_net("intl_index",   [os.path.join(ZZ, "scripts/fetch_intl_index.py")], ZZ, H_YAHOO)
    ok &= run_net("kr_stocks",    [os.path.join(ZZ, "scripts/fetch_kr_stocks.py")], ZZ, H_YAHOO)

    # ③b 原句芒云端班（market-data-daily-update）独写的腿迁入本入口（2026-12-02 Doctor 批 ·
    #   写者收敛首批；方案见 Event-Attribution-Ledger/records/写者收敛与库职责划分-执行方案-2026-12-02.md）。
    #   起因：该云端班自 2026-11-28 起每班空转（触发器失去设备绑定，通用教训 G-X311），
    #   exchange_daily_info、cn_liquidity_daily 停在 20261127。
    #   前两个脚本的安全闸在脚本内：写真实库须 --real 并持公共单写者锁（被占退出 3），取数在锁外，
    #   单事务写入，先到为准，行数只增不减。--real 只在目标确是真实库时给（回归测试会把 DB 换成临时库）。
    _real = []
    try:
        if os.path.samefile(DB, os.path.join(HOME, "Documents/Database/Market-Data/market_data.db")):
            _real = ["--real"]
    except OSError:
        pass
    ok &= run("exchange_info", [os.path.join(JQ, "fetch_exchange_daily_info.py"), "--db", DB,
                                "--from", FROM_WIDE] + _real, JQ, timeout=600)
    # ⚠ 下两步刻意不并入 ok（同 guarantee_ratio 的理由）：cn_liquidity 依赖外汇交易中心、中债、央行、
    #   巨潮等多个站点，任一组失败即退出 1；fred_ust 依赖 FRED。失败由 run() 打 ❌ 进日志，
    #   风险日报对各序列另有时效显示。并入 ok 会让偶发的站点故障把整班标 FAIL。
    run("cn_liquidity", [os.path.join(JQ, "fetch_cn_liquidity.py"), "--db", DB,
                         "--from", FROM_WIDE] + _real, JQ, timeout=900)
    # 美债 FRED 序列 → fred_ust_daily（原仅烛阴云端班写；脚本无参数，目标库由 config 决定）
    run("fred_ust", [os.path.join(ZZ, "scripts/fetch_fred_ust.py")], ZZ, timeout=300)

    # ④ 收尾：核各表 max 落日志 + 陈旧判定（2026-09-22 加）
    #    ⚠ 本段必须在**所有写库方之后**跑（2026-06-30 为 Market-Data 立的「体检挪到末位写库方」）。
    log("---- 各表 MAX(trade_date) ----")
    _stale_hard, _stale_soft, _closing_failed = [], [], False
    try:
        import sqlite3
        con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=1", uri=True)
        for t in ["stock_daily","daily_market","theme_etf_daily","market_amount_daily",
                  "limit_list_daily","margin_daily","us_anchor_daily","intl_index_daily","cn_index_daily",
                  "exchange_daily_info","fred_ust_daily"]:
            try:
                log(f"  {t:22s} {con.execute(f'SELECT MAX(trade_date) FROM {t}').fetchone()[0]}")
            except Exception as e:
                log(f"  {t:22s} ERR {e}")
        # margin_guarantee_ratio 单独一行：它的日期列是 stat_date 不是 trade_date，
        # 塞进上面的循环只会打印 ERR（2026-08-01 加）。同时算出下游护栏用的「落后几个交易日」，
        # 让停更在本日志里就看得见，不必等风险日报页面才发现。
        # `bj`/`cutoff` 提到此处（2026-09-27）：本行与下方「陈旧判定」共用同一条收盘截点规则，
        #   写两遍必然漂移。
        bj = datetime.utcnow() + timedelta(hours=8)               # 北京时间
        # 今日尚未收盘（北京 <15:00）时把日历截到昨日，否则会把还没产生的当日数据算成缺口
        cutoff = (bj.strftime("%Y%m%d") if bj.hour >= 15
                  else (bj - timedelta(days=1)).strftime("%Y%m%d"))
        try:
            _r = con.execute("SELECT MAX(stat_date) FROM margin_guarantee_ratio").fetchone()[0]
            # 2026-09-22 订正基数：原基数是 margin_daily ⇒ 两表一起停更时恒为 0（共模盲区，
            #   风险日报同款护栏一并失明）。
            # 2026-09-27 二次订正（承未参与实施的审核者报出「半修残留」）：上一版基数取
            #   stock_daily —— 它自己也**待取数**，网络共模停摆时与 R 一起冻结 ⇒ 落后被自动
            #   压缩到 ≤3、本行照常打印却不带 ⚠（**低报 + 相对静默**）；而下游
            #   `build_risk_daily.py` 的 R 护栏已改用 trade_cal ⇒ 同一次班里日志行与页面
            #   口径打架（页面标「⚠R 陈旧」，日志说「落后大盘 1 交易日」）。今与下游同源。
            #   回退 stock_daily 时**在行内显式标注**，让共模盲区在日志里看得见（照 clock_src 成例）。
            # ⚠ trade_cal 取的是「开市日计数」，且**表空不得接**——接了就是 0 ＝ fail-open，
            #   正是本行要消灭的那种静默，故一并取开市日总数作守卫。
            #   残留（如实登记 · 2026-09-27 第四轮独立复验报出）：「非空但**陈旧**」的 trade_cal
            #   （日历停在过去某月）仍会给出 `_lag_cal=0` 且不带 ⚠。
            #   兜底**只有一半**：下方「市场时钟」行的时效闸（`_thr=3`）确实会同时亮（第五轮复验
            #   在临时库实测 `_cal_lag=27 > 3`，三场景均触发）；但同行 `落后 margin_daily N` 是
            #   **裸计数、无阈值无 ⚠**，且在共模停摆场景下恰为 0 —— **它不构成兜底**。
            #   （首版此句写「两者会同时亮」，经 2026-09-27 第五轮独立复验实测**证伪**，已订正。）
            #   本行自身**不设日历时效判据**——未修，登记待裁。
            # ⚠ stock_daily 回退路必须 COUNT(DISTINCT trade_date)：它是**每股一行**（每日 ~5500 行），
            #   COUNT(*) 会把 5 个交易日算成 27763（2026-09-22 实测踩到，靠真实形状夹具逮出）。
            _lag_cal, _lag_src = None, None
            try:
                _tot, _n = con.execute(
                    "SELECT (SELECT COUNT(*) FROM trade_cal WHERE is_open=1),"
                    "       (SELECT COUNT(*) FROM trade_cal WHERE is_open=1"
                    "         AND cal_date > ? AND cal_date <= ?)", (_r, cutoff)).fetchone()
                if _tot:
                    _lag_cal, _lag_src = _n, "trade_cal"
            except Exception:
                pass
            if _lag_src is None:
                _lag_cal = con.execute(
                    "SELECT COUNT(DISTINCT trade_date) FROM stock_daily WHERE trade_date > ?",
                    (_r,)).fetchone()[0]
                _lag_src = "stock_daily(回退·有共模盲区)"
            _lag_peer = con.execute(
                "SELECT COUNT(DISTINCT trade_date) FROM margin_daily WHERE trade_date > ?",
                (_r,)).fetchone()[0]
            _flag = "" if _lag_cal <= 3 else f"  ⚠陈旧{_lag_cal}交易日（下游 build_risk_daily 将标警）"
            log(f"  {'margin_guarantee_ratio':22s} {_r}  (stat_date · 落后大盘 {_lag_cal} 交易日"
                f" [{_lag_src}] · 落后 margin_daily {_lag_peer} 交易日){_flag}")
        except Exception as e:
            log(f"  {'margin_guarantee_ratio':22s} ERR {e}")

        # ── 陈旧判定：各表 vs 市场时钟（STALE_POLICY）──
        # 时钟来源（2026-09-22 二轮复验后改）：**优先 trade_cal** —— 它是独立于行情表的日历接口
        #   （ingest_stock_daily.persist_trade_cal 落表），一次拉多天、网络暴露面小。
        #   缺失时退回 stock_daily **并显式标注共模盲区**（G-X193：网络整体中断时二者一起冻结）。
        # `bj` / `cutoff` 已于 2026-09-27 上移到 margin 展示行之前——两处共用一次计算，
        #   避免「同一条收盘截点规则写两遍」的漂移。
        D0 = D1 = clock_src = None
        try:
            _c = [r[0] for r in con.execute(
                "SELECT cal_date FROM trade_cal WHERE is_open=1 AND cal_date <= ? "
                "ORDER BY cal_date DESC LIMIT 2", (cutoff,))]
            if len(_c) >= 2:
                D0, D1, clock_src = str(_c[0]), str(_c[1]), "trade_cal"
        except Exception:
            pass
        if clock_src is None:
            _days = [r[0] for r in con.execute(
                "SELECT DISTINCT trade_date FROM stock_daily ORDER BY trade_date DESC LIMIT 2")]
            if len(_days) >= 2:
                D0, D1, clock_src = str(_days[0]), str(_days[1]), "stock_daily(回退·有共模盲区)"
        if clock_src is None:
            log("  ⚠ 市场时钟不可得（trade_cal 缺失且 stock_daily 交易日 < 2），本次跳过陈旧判定"
                "——「全绿」不成立，请人工看")
        else:
            log(f"---- 陈旧判定（市场时钟 = {clock_src} · D0={D0} · D1={D1} · 截到 {cutoff}）----")
            # 时钟自身时效。阈值随来源而不同：
            #  · trade_cal：日历一次拉多天且与行情无耦合 ⇒ 健康的日历**永远**给出 D0=cutoff 当日
            #    （或最近的已收盘开市日），故 >3 天即说明日历没刷新/拉取失败，可判得紧。
            #  · stock_daily 回退：日历天含长假，据二轮复验对真实库全历史实算，相邻交易日间隔
            #    **最大 11 天、13 处 >7 天**（春节/国庆）⇒ 必须放到 12 天，否则每个长假误报。
            #    （原注释写「A 股最长连休约 8–10 天」是错的，已订正。）
            _cal_lag = (datetime.strptime(cutoff, "%Y%m%d") - datetime.strptime(D0, "%Y%m%d")).days
            _thr = 3 if clock_src == "trade_cal" else 12
            log(f"  {'市场时钟':22s} {D0}（落后截点 {_cal_lag} 日历天·阈值 {_thr}）"
                + ("  ⚠ 时钟本身疑似冻结——此时「各表达档」不可信" if _cal_lag > _thr else ""))
            _skipped = []
            for _t, (_tier, _hard) in STALE_POLICY.items():
                _floor = D0 if _tier == "D0" else D1
                try:
                    _mx = con.execute(f"SELECT MAX(trade_date) FROM {_t}").fetchone()[0]
                except Exception as e:
                    log(f"  {_t:22s} 判定跳过 ERR {e}")
                    # 判不了 ≠ 没问题：硬档位表无法判定时按「应到未到」处理（fail-visible）
                    if _hard:
                        _skipped.append(_t)
                    continue
                if _mx is None or str(_mx) < _floor:
                    (_stale_hard if _hard else _stale_soft).append(f"{_t}({_mx}<{_floor})")
            if _stale_hard:
                log(f"  ❌ 应到未到（计入退出码）：" + " · ".join(_stale_hard))
            if _skipped:
                log(f"  ❌ 硬档位表无法判定（计入退出码）：" + " · ".join(_skipped))
                _stale_hard += [f"{t}(判定失败)" for t in _skipped]
            if _stale_soft:
                log(f"  ⚠ 应到未到（仅记录·境外假期不同步）：" + " · ".join(_stale_soft))
            # 中间缺日（2026-12-04 · NOTE-20261118-001 预防门禁 · Doctor 问答板 8A）：上面只比 MAX，
            #   表中间漏一天看不出（margin_daily 09-30 漏补即此）。只查计入退出码的 A 股表、近 GAP_WINDOW
            #   个开市日、截到各自档位的地板日；境外表假期不同步，不查。
            if clock_src == "trade_cal":
                _gaps = []
                for _t, (_tier, _hard) in STALE_POLICY.items():
                    if not _hard:
                        continue
                    try:
                        _g = gap_days(con, _t, D0 if _tier == "D0" else D1, GAP_WINDOW)
                    except Exception as e:
                        _g = None
                        log(f"  {_t:22s} 缺日自检 ERR {e}")
                    if _g is None:
                        _gaps.append(f"{_t}(缺日自检判定失败)")
                    elif _g:
                        _gaps.append(f"{_t}(缺 {len(_g)} 日：{','.join(_g[:6])}{'…' if len(_g) > 6 else ''})")
                if _gaps:
                    log(f"  ❌ 中间缺日（近 {GAP_WINDOW} 个开市日 · 计入退出码）：" + " · ".join(_gaps))
                    _stale_hard += _gaps
                else:
                    log(f"  ✅ 近 {GAP_WINDOW} 个开市日各硬档位表无中间缺日")
            else:
                log("  ⚠ 市场时钟非 trade_cal，本次跳过中间缺日自检（回退时钟本身有共模盲区）")
            if not _stale_hard and not _stale_soft:
                log("  ✅ 各表均达到市场时钟所要求的档位（时钟时效见上一行；时钟自身的残余"
                    "共模盲区见文件头 STALE_POLICY 注）")
        con.close()
    except Exception as e:
        # fail-visible：收尾核验本身失败意味着「本轮没有任何陈旧判定」，绝不能默认放行
        log(f"  ❌ 收尾核对失败（本轮无陈旧判定，按失败处理）：{e}")
        _closing_failed = True
    ok &= (not _stale_hard) and (not _closing_failed)

    # ⑤ 收尾附加（2026-12-03 · 写者收敛执行方案 2026-12-02 第二步 · 句芒云端班停用后接手）
    #   健康自检：只读、写 _health.json；第四步迁到烛阴班开工第一步后从这里撤掉。不计入整班成败。
    run("market_health", [os.path.join(JQ, "market_health.py")], JQ, timeout=120)
    #   周五整库快照：备份跟写者走，在本班写完后库处于一致状态时做。不计入整班成败。
    if datetime.now().weekday() == 4:
        run("snapshot_market_db", [os.path.join(JQ, "snapshot_market_db.py")], JQ, timeout=900)

    stamp = f"{datetime.now():%Y-%m-%d %H:%M:%S %Z}"
    if ok:
        log("==================== 全部完成 · 无 ❌ ====================")
        write_status(f"OK {stamp}")
        return 0
    log("==================== 完成但有 ❌ · 见日志 ====================")
    write_status(f"FAIL {stamp}")
    return 1

if __name__ == "__main__":
    try:
        if DnsGuard is None:
            log("⚠ DNS 守卫未能载入（ops/dns_guard.py 缺失或有错），本班不带守卫照常跑")
        else:
            _guard = DnsGuard(log, os.path.join(LOGDIR, f"dns_forensics_{datetime.now():%Y%m%d}.log"))
    except Exception as e:
        _guard = None
        log(f"⚠ DNS 守卫初始化失败（已忽略，本班不带守卫照常跑）：{e}")
    sys.exit(main())
