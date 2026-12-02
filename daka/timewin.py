# -*- coding: utf-8 -*-
"""打卡时间窗解析、随机时刻选取与休眠工具。"""

import random
import re
import time
from datetime import datetime, timedelta

from .errors import EXIT_PUNCH_FAILED, EXIT_SCHEDULE_INVALID, DakaError
from .logger import LOG


_DAY_MINUTES = 24 * 60
_CLOCK = r"([0-9]{1,2}):([0-9]{2})"
_SCHEDULE_RE = re.compile(rf"\s*{_CLOCK}(?:\s*[-~至到]\s*{_CLOCK})?\s*")


def parse_schedule(text):
    """解析本地配置。相同端点表示固定时间，结束早于起点表示跨午夜。"""
    match = _SCHEDULE_RE.fullmatch(text) if isinstance(text, str) else None
    if match:
        sh, sm, eh, em = (int(part) if part is not None else None for part in match.groups())
        if 0 <= sh <= 23 and 0 <= sm <= 59 and (eh is None or (0 <= eh <= 23 and 0 <= em <= 59)):
            start = sh * 60 + sm
            end = start if eh is None else eh * 60 + em
            return start, end + _DAY_MINUTES if end < start else end
    raise DakaError(EXIT_SCHEDULE_INVALID, f"时间配置 {text!r} 无效，请用 21:10 或 20:30-22:00")


def parse_window(text):
    """解析学校开放的非空时间范围。"""
    try:
        start, end = parse_schedule(text)
        if start != end:
            return start, end
    except DakaError:
        pass
    raise DakaError(EXIT_PUNCH_FAILED, f"学校时间窗 {text!r} 缺失或无法解析，请在学工系统核对")


def usable_window(text, reserve_minutes):
    start, end = parse_window(text)
    if reserve_minutes < 0:
        raise DakaError(EXIT_SCHEDULE_INVALID, "CSU_RESERVE_MINUTES 不能为负数，请修改配置")
    low, high = start + reserve_minutes, end - reserve_minutes
    if low >= high:
        raise DakaError(EXIT_SCHEDULE_INVALID,
                        f"时间窗 {text} 扣除两端各 {reserve_minutes} 分钟后无可用区间，请修改预留时间")
    return low, high


def format_minute(minute):
    hour, minute = divmod(minute % _DAY_MINUTES, 60)
    return f"{hour:02d}:{minute:02d}"


def validate_schedule(text, school_window=None, reserve_minutes=10):
    """离线校验配置，返回时段与用户提供的学校安全窗口的交集。"""
    start, end = parse_schedule(text)
    if reserve_minutes < 0:
        raise DakaError(EXIT_SCHEDULE_INVALID, "CSU_RESERVE_MINUTES 不能为负数，请修改配置")
    if school_window is None:
        return [(start, end)]
    try:
        low, end_exclusive = usable_window(school_window, reserve_minutes)
    except DakaError as exc:
        raise DakaError(EXIT_SCHEDULE_INVALID, exc.message) from exc
    high = end_exclusive - 1
    overlaps = []
    for shift in (-_DAY_MINUTES, 0, _DAY_MINUTES):
        left, right = max(start, low + shift), min(end, high + shift)
        if left <= right:
            overlaps.append((left, right))
    if not overlaps:
        allowed = f"{format_minute(low)}-{format_minute(high)}"
        raise DakaError(EXIT_SCHEDULE_INVALID,
                        f"配置 {text!r} 超出学校窗口 {school_window!r}，请改到可用时间 {allowed}")
    return overlaps


def within_window(text, now=None, *, reserve_minutes=0):
    """按本机时间判断是否处于预留后的时段，排除右端点。"""
    start, end = usable_window(text, reserve_minutes)
    now = now or datetime.now()
    minute = now.hour * 60 + now.minute
    return start <= minute < end or start <= minute + _DAY_MINUTES < end


def pick_punch_time(window_text, reserve_minutes, now=None):
    """在预留后的范围内随机取一个时刻，排除右端点。"""
    now = now or datetime.now()
    low, high = usable_window(window_text, reserve_minutes)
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
        span = (hi - lo_eff - timedelta(microseconds=1)) // timedelta(minutes=1)
        picked = lo_eff + timedelta(minutes=random.randint(0, span))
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


def seconds_until(target):
    """距离 target 还有多少秒（不小于 0）。"""
    return max(0.0, (target - datetime.now()).total_seconds())


def sleep_until(target):
    """分段睡眠到 target，便于日志观察与 Ctrl+C 响应。"""
    while True:
        remaining = seconds_until(target)
        if remaining <= 0:
            return
        chunk = min(remaining, 3600.0)
        LOG.info("休眠 %.0f 秒（至 %s）", chunk, target.strftime("%Y-%m-%d %H:%M:%S"))
        time.sleep(chunk)
