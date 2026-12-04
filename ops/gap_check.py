# -*- coding: utf-8 -*-
"""行情表中间缺日自检（NOTE-20261118-001 预防门禁 · Doctor 2026-12-04 问答板 8A）。

编排器原有的陈旧判定只比各表 MAX(trade_date) 与市场时钟，表中间缺一天看不出来
（margin_daily 缺 2026-09-30：国庆连休跨过了 7 天回看窗口，之后 MAX 照常前进）。
本模块按 trade_cal 开市日，列出某表在「最近 n 个、不晚于 floor 的开市日」里缺哪几天。
只读；trade_cal 为空或读不到时返回 None（判不了 ≠ 不缺，由调用方按判定失败处理）。
"""


def gap_days(con, table, floor, n=40):
    """返回缺失开市日列表（升序，YYYYMMDD 字符串）；trade_cal 不可用返回 None。"""
    try:
        cal = [str(r[0]) for r in con.execute(
            "SELECT cal_date FROM trade_cal WHERE is_open=1 AND cal_date <= ? "
            "ORDER BY cal_date DESC LIMIT ?", (str(floor), int(n)))]
    except Exception:
        return None
    if not cal:
        return None
    lo = min(cal)
    have = {str(r[0]) for r in con.execute(
        f"SELECT DISTINCT trade_date FROM {table} WHERE trade_date >= ? AND trade_date <= ?",
        (lo, str(floor)))}
    return sorted(d for d in cal if d not in have)
