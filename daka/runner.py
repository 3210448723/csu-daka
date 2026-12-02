# -*- coding: utf-8 -*-
"""打卡主流程与常驻循环。

设计要点（对应"不能无限重试"与"不要常驻占内存"两条要求）：

* 打卡本身最多 ``1 + max_retry`` 次尝试（默认 4 次），不无限重试；
* 常驻循环出错后按指数退避等待（1→2→4→…分钟，上限 ``backoff_max_seconds``）；
* 连续失败 ``max_consecutive_failures`` 轮后发邮件告警并熔断退出；
* 本地 ``daka_state.json`` 记录最近成功日期，用于避免重复提交；
* 仅查询事项或执行时打开工作页并检查登录，计划和退避等待均不访问站点。
"""

import time
from datetime import datetime, timedelta

from .api import check_range, do_punch, fetch_dkbc
from .auth import ensure_login
from .config import load_config
from .errors import (EXIT_CDP_FAILED, EXIT_GATE_BLOCKED, EXIT_LOGIN_TIMEOUT, EXIT_NETWORK,
                     EXIT_OK, EXIT_PAGE_CLOSED, EXIT_PUNCH_FAILED, EXIT_SCHEDULE_INVALID, DakaError)
from .httpclient import HttpClient
from .logger import LOG
from .notify import send_mail
from .state import mark_success, punched_today_locally
from .timewin import (format_minute, parse_schedule, pick_punch_time, seconds_until_next_window,
                      sleep_until, usable_window, validate_schedule, within_window)


# 浏览器客户端延迟导入：纯接口模式（默认）不需要 Playwright，
# 没装 playwright 的机器也能正常打卡；用到回退方案时才真正 import。
Browser = None


def make_client(cfg):
    """按配置选 I/O 通道：默认纯接口（零浏览器），``use_browser`` 为真时回退到 Edge。"""
    if cfg.get("use_browser"):
        global Browser
        if Browser is None:
            from .browser import Browser as _Browser
            Browser = _Browser
        return Browser(cfg)
    return HttpClient(cfg)


def _wait_seconds(seconds, reason):
    LOG.info("%s，等待 %.0f 秒", reason, seconds)
    sleep_until(datetime.now() + timedelta(seconds=seconds))


def _check_configured_window(cfg, args):
    if args.check or args.login or args.now:
        return
    if int(cfg["reserve_minutes"]) < 0:
        raise DakaError(EXIT_SCHEDULE_INVALID, "CSU_RESERVE_MINUTES 不能为负数，请修改配置")
    if cfg["window_override"]:
        start, end = parse_schedule(cfg["window_override"])
        if start == end:
            raise DakaError(EXIT_SCHEDULE_INVALID, "现有执行入口接受时间范围。固定时间可用 --validate-schedule 校验")


def _execution_window(cfg, item, *, immediate=False):
    window = item.get("dksjfw") or ""
    reserve = int(cfg["reserve_minutes"])
    usable_window(window, reserve)
    configured = "" if immediate else cfg["window_override"]
    if configured:
        overlaps = validate_schedule(configured, window, reserve)
        start, end = usable_window(configured, reserve)
        if not any(low <= start and end - 1 <= high for low, high in overlaps):
            low, high = usable_window(window, reserve)
            allowed = f"{format_minute(low)}-{format_minute(high - 1)}"
            raise DakaError(EXIT_SCHEDULE_INVALID,
                            f"配置范围 {configured!r} 扣除预留后须落在学校窗口 {window!r} 的可用分钟 {allowed} 内，请修改")
    return window, configured or window


def _skip_item(cfg, item, *, record):
    if str(item.get("sfydk")) == "1":
        LOG.info("服务端已标记打卡，跳过提交")
        if record:
            mark_success(cfg, "服务端已标记打卡（sfydk=1）")
        return True
    if str(item.get("sfmdk")) == "1":
        LOG.info("今日免打卡，跳过提交")
        return True
    if item.get("kdk") is False:
        LOG.warning("当前不可打卡：%s", item.get("bkyy") or "无原因说明")
        return True
    if punched_today_locally(cfg):
        LOG.warning("本地状态显示今日已成功，跳过提交")
        return True
    return False


# ---- 单次打卡 -------------------------------------------------------------------

def punch_now(br, cfg, args, item):
    """在已登录的会话里提交打卡（含重试）。返回 (退出码, 时间窗文本)。"""
    window_text, timing_range = _execution_window(cfg, item, immediate=args.now)
    reserve = int(cfg["reserve_minutes"])

    # 打卡 + 重试（最多 1 + max_retry 次）
    max_attempts = int(cfg["max_retry"]) + 1
    last_msg = ""
    attempts_made = 0
    exit_code = EXIT_PUNCH_FAILED
    needs_range_check = True
    for attempt in range(1, max_attempts + 1):
        if not within_window(timing_range, datetime.now(), reserve_minutes=reserve):
            last_msg = f"当前时间超出执行窗口 {timing_range!r} 的可用时段（两端预留 {reserve} 分钟）"
            exit_code = EXIT_GATE_BLOCKED
            break
        if needs_range_check:
            allowed, reason = check_range(br, item)
            if not allowed:
                message = f"打卡资格校验未通过：{reason}"
                LOG.error("%s", message)
                send_mail(cfg, "【打卡失败】中南大学学工系统", message)
                return EXIT_GATE_BLOCKED, window_text
            needs_range_check = False
            if not within_window(timing_range, datetime.now(), reserve_minutes=reserve):
                last_msg = f"资格检查完成时已超出执行窗口 {timing_range!r} 的可用时段"
                exit_code = EXIT_GATE_BLOCKED
                break
        attempts_made = attempt
        LOG.info("第 %d/%d 次尝试打卡", attempt, max_attempts)
        ok = False
        already = False
        try:
            ok, last_msg, already = do_punch(br, item)
        except DakaError as e:
            if e.code == EXIT_LOGIN_TIMEOUT:
                LOG.warning("打卡时凭据失效，尝试重新登录后重试")
                ensure_login(br, interactive=True)
                item = fetch_dkbc(br)
                if _skip_item(cfg, item, record=True):
                    return EXIT_OK, item.get("dksjfw") or ""
                window_text, timing_range = _execution_window(cfg, item, immediate=args.now)
                needs_range_check = True
                last_msg = e.message
                ok = False
            elif e.code == EXIT_NETWORK:
                LOG.warning("网络异常：%s", e.message)
                last_msg = e.message
                ok = False
            else:
                raise
        if ok:
            if already:
                # 服务端说今天已经打过了：按成功收尾，别把它当成失败去重试/发告警邮件。
                LOG.info("今日已打卡，无需重复操作：%s", last_msg)
                mark_success(cfg, "服务端提示已打卡：%s" % last_msg)
                return EXIT_OK, window_text
            LOG.info("打卡成功：%s", last_msg)
            mark_success(cfg, last_msg)
            if cfg.get("notify_on_success"):
                send_mail(cfg, "【打卡成功】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"),
                          "打卡时间：%s\n结果：%s\n" % (datetime.now(), last_msg))
            return EXIT_OK, window_text
        if attempt < max_attempts:
            delay = int(cfg["retry_delay_seconds"])
            LOG.info("打卡未成功，%d 秒后重试", delay)
            time.sleep(delay)

    LOG.error("打卡未完成，实际提交尝试 %d 次：%s", attempts_made, last_msg)
    send_mail(cfg, "【打卡失败】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"),
              "时间：%s\n提交尝试次数：%d\n原因：%s\n"
              % (datetime.now(), attempts_made, last_msg))
    return exit_code, window_text


# ---- 规划（短会话，立即关页）------------------------------------------------------

def plan(cfg, args):
    """开短会话看一眼状态并决定下一步。返回 dict(action=done|punch|dry_run, target, window)。

    * ``done``：今天已打卡/免打卡/不可打卡，等下一个窗口；
    * ``punch``：需要打卡，``target`` 是窗口内随机时刻（``--now`` 时为 None）；
    * ``dry_run``：演练，算出 ``target`` 即止。
    """
    with make_client(cfg) as br:
        ensure_login(br, interactive=not args.check)
        if args.check:
            LOG.info("--check：登录态校验通过，退出")
            return {"action": "check"}
        if args.login:
            LOG.info("--login：登录态已就绪，退出")
            return {"action": "login"}
        item = fetch_dkbc(br)
        LOG.info("打卡事项：dkbc=%s dksjfw=%s lx=%s sfydk=%s sfmdk=%s kdk=%s",
                 item.get("dkbc"), item.get("dksjfw"), item.get("lx"),
                 item.get("sfydk"), item.get("sfmdk"), item.get("kdk"))

        if _skip_item(cfg, item, record=not args.dry_run):
            return {"action": "done", "window": item.get("dksjfw") or ""}

        window_text, timing_range = _execution_window(cfg, item, immediate=args.now)
        if args.now:
            if not within_window(window_text, datetime.now(), reserve_minutes=int(cfg["reserve_minutes"])):
                raise DakaError(EXIT_GATE_BLOCKED, f"当前时间超出学校时间窗 {window_text!r} 的可用时段")
            return {"action": "dry_run" if args.dry_run else "punch", "target": None, "window": window_text}

        target = pick_punch_time(timing_range, int(cfg["reserve_minutes"]))
        LOG.info("学校窗口 %s，在配置范围 %s 内扣除 %d 分钟预留后选时：%s",
                 window_text, timing_range, cfg["reserve_minutes"], target.strftime("%Y-%m-%d %H:%M:%S"))
        if args.dry_run:
            LOG.info("--dry-run：仅演练，不做实际打卡")
            return {"action": "dry_run", "target": target, "window": window_text}
        return {"action": "punch", "target": target, "window": window_text}


# ---- 执行（新会话）--------------------------------------------------------------

def act(cfg, args):
    """开新会话复核学校返回的资格与时间窗。"""
    with make_client(cfg) as br:
        ensure_login(br, interactive=True)
        item = fetch_dkbc(br)
        if _skip_item(cfg, item, record=True):
            return EXIT_OK, item.get("dksjfw") or ""
        return punch_now(br, cfg, args, item)


# ---- 入口 -----------------------------------------------------------------------

def run(args, cfg=None):
    """单次执行：校验登录 -> 取事项 -> 窗口内随机时刻 -> 打卡。"""
    if cfg is None:
        cfg = load_config(args.config)
    if args.window:
        cfg["window_override"] = args.window
    if args.no_mail:
        cfg["mail_enabled"] = False
    _check_configured_window(cfg, args)

    LOG.info("=" * 70)
    LOG.info("学工系统自动打卡启动，时间 %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    p = plan(cfg, args)
    if p["action"] in ("check", "login", "dry_run", "done"):
        return EXIT_OK
    if p["target"] is not None:
        sleep_until(p["target"])
    code, _window = act(cfg, args)
    return code


def _backoff_seconds(failures, cfg):
    """指数退避：60s * 2^(failures-1)，上限 backoff_max_seconds。"""
    base = 60
    cap = max(60, int(cfg.get("backoff_max_seconds") or 1800))
    try:
        secs = base * (2 ** max(0, failures - 1))
    except OverflowError:
        secs = cap
    return float(min(secs, cap))


def run_loop(args, cfg=None):
    """常驻模式：等待时休眠，查询事项和执行时才校验登录。

    连续失败达到 ``max_consecutive_failures`` 轮会发邮件并退出（熔断），
    不再无限重试。
    """
    if cfg is None:
        cfg = load_config(args.config)
    if args.window:
        cfg["window_override"] = args.window
    if args.no_mail:
        cfg["mail_enabled"] = False
    _check_configured_window(cfg, args)

    LOG.info("=" * 70)
    LOG.info("学工系统自动打卡（常驻模式）启动，时间 %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    max_failures = max(1, int(cfg.get("max_consecutive_failures") or 5))
    LOG.info("连续失败 %d 轮将发邮件告警并退出（熔断）", max_failures)
    reserve = int(cfg["reserve_minutes"])

    failures = 0
    while True:
        code = None
        try:
            p = plan(cfg, args)
            action = p["action"]

            if action in ("check", "login", "dry_run"):
                return EXIT_OK

            if action == "done":
                if args.dry_run:
                    return EXIT_OK
                wait_secs = seconds_until_next_window(p["window"], reserve) or 3600.0
                _wait_seconds(wait_secs, "今日无需打卡")
                failures = 0
                continue

            # action == "punch"
            if p["target"] is not None:
                sleep_until(p["target"])

            code, round_window = act(cfg, args)
            LOG.info("本轮结束，code=%s", code)

            if code == EXIT_OK:
                failures = 0
                # 睡到下一次窗口起点（避免当天重复打卡）
                wait_secs = seconds_until_next_window(round_window, reserve)
                if not wait_secs or wait_secs < 600:
                    wait_secs = 3600.0
                _wait_seconds(wait_secs, "本轮成功")
            else:
                failures += 1
                LOG.warning("本轮失败，已连续失败 %d/%d 轮", failures, max_failures)
                if failures >= max_failures:
                    _circuit_break(cfg, failures, "连续 %d 轮打卡流程失败，最后退出码：%s" % (failures, code))
                    return EXIT_PUNCH_FAILED
                _wait_seconds(_backoff_seconds(failures, cfg), "本轮未成功，按退避重试")

        except DakaError as e:
            if e.code == EXIT_SCHEDULE_INVALID:
                raise
            if args.dry_run:
                raise
            failures += 1
            LOG.error("常驻循环异常：%s（code=%s），已连续失败 %d/%d 轮",
                      e.message, e.code, failures, max_failures)
            if failures >= max_failures:
                _circuit_break(cfg, failures, "连续 %d 轮异常，最后错误：%s（code=%s）"
                               % (failures, e.message, e.code))
                return EXIT_PUNCH_FAILED
            if e.code == EXIT_CDP_FAILED:
                reason = "CDP 不可用（Edge 没开调试端口或自动拉起失败）"
            elif e.code == EXIT_PAGE_CLOSED:
                reason = "工作标签页被关闭"
            else:
                reason = e.message
            _wait_seconds(_backoff_seconds(failures, cfg), reason)
        except KeyboardInterrupt:
            LOG.info("收到中断信号，退出常驻模式")
            raise
        except Exception as e:
            if args.dry_run:
                raise
            failures += 1
            LOG.exception("常驻循环未预期异常，已连续失败 %d/%d 轮：%s", failures, max_failures, e)
            if failures >= max_failures:
                _circuit_break(cfg, failures, "连续 %d 轮未预期异常，最后错误：%r" % (failures, e))
                return EXIT_PUNCH_FAILED
            _wait_seconds(_backoff_seconds(failures, cfg), "未预期异常")


def _circuit_break(cfg, failures, detail):
    """连续失败到上限：发邮件告警并记录日志。"""
    msg = ("%s，脚本已熔断退出。\n时间：%s\n"
           "请检查 Edge 是否正常运行、登录态是否失效、网络是否可用后手动重启。\n"
           % (detail, datetime.now()))
    LOG.error(msg.replace("\n", " "))
    send_mail(cfg, "【打卡熔断】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"), msg)
