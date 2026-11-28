# -*- coding: utf-8 -*-
"""打卡时间窗解析、随机时刻选取与休眠工具。"""

import random
import re
import time
from datetime import datetime, timedelta

from .logger import LOG


_WINDOW_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*[-~至到]\s*(\d{1,2}):(\d{2})\s*$")


def parse_window(text):
    """解析 "20:00-23:30" -> (start_min, end_min)；跨零点时 end_min > 1440。"""
    m = _WINDOW_RE.match(text or "")
    if not m:
        raise DakaError(EXIT_PUNCH_FAILED, "无法解析打卡时间窗：%r" % (text,))
    sh, sm, eh, em = (int(x) for x in m.groups())
    start = sh * 60 + sm
    end = eh * 60 + em
    if end <= start:            # 跨零点，如 22:00-02:00
        end += 24 * 60
    return start, end


def pick_punch_time(window_text, reserve_minutes, now=None):
    """在 [start+reserve, end-reserve] 内随机取一个未来时刻。"""
    now = now or datetime.now()
    start, end = parse_window(window_text)
    low, high = start + reserve_minutes, end - reserve_minutes
    if high <= low:
        raise DakaError(
            EXIT_PUNCH_FAILED,
            "时间窗 %s 扣除 %d 分钟预留后已无可用区间" % (window_text, reserve_minutes),
        )
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for day in (0, 1):
        b = base + timedelta(days=day)
        lo = b + timedelta(minutes=low)
        hi = b + timedelta(minutes=high)
        if hi <= now:
            continue
        lo_eff = max(lo, now)
        if hi <= lo_eff:
            continue
        span = int((hi - lo_eff).total_seconds() // 60)
        picked = lo_eff + timedelta(minutes=random.randint(0, max(0, span)))
        return picked
    raise DakaError(EXIT_PUNCH_FAILED, "时间窗 %s 未来两天内没有可用区间" % window_text)


def seconds_until_next_window(window_text, reserve_minutes, now=None):
    """返回距离「下一个可打卡窗口起点（start + 预留分钟）」的秒数。

    窗口文本解析失败时返回 None，调用方据此走"稍后重试"分支。
    """
    now = now or datetime.now()
    try:
        start, _end = parse_window(window_text)
    except DakaError:
        return None
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    low = start + int(reserve_minutes)
    for day in (0, 1):
        cand = base + timedelta(minutes=low + day * 24 * 60)
        if (cand - now).total_seconds() > 30:
            return (cand - now).total_seconds()
    return None


def in_usable_window(window_text, reserve_minutes, now=None):
    """当前时刻是否已落在「可用打卡区间」[start+预留, end-预留] 内。

    跨零点窗口（如 23:00-01:00）需要同时看前一天与当天的区间。
    """
    now = now or datetime.now()
    try:
        start, end = parse_window(window_text)
    except DakaError:
        return False
    low = start + int(reserve_minutes)
    high = end - int(reserve_minutes)
    if high <= low:
        return False
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for day in (-1, 0):
        lo = base + timedelta(minutes=low + day * 24 * 60)
        hi = base + timedelta(minutes=high + day * 24 * 60)
        if lo <= now <= hi:
            return True
    return False


def sleep_until(target):
    """分段睡眠到 target，便于日志观察与 Ctrl+C 响应。"""
    while True:
        remaining = (target - datetime.now()).total_seconds()
        if remaining <= 0:
            return
        chunk = min(remaining, 3600.0)
        LOG.info("休眠 %.0f 秒（至 %s）", chunk, target.strftime("%Y-%m-%d %H:%M:%S"))
        time.sleep(chunk)
