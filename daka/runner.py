# -*- coding: utf-8 -*-
"""打卡主流程与常驻循环。

设计要点（对应"不能无限重试"的要求）：

* 打卡本身最多 ``1 + max_retry`` 次尝试（默认 4 次），不无限重试；
* 常驻循环出错后按指数退避等待（1→2→4→…分钟，上限 ``backoff_max_seconds``）；
* 连续失败 ``max_consecutive_failures`` 轮后发邮件告警并**熔断退出**（退出码 1），
  由 ``run_daka.bat`` 或用户决定是否重启，避免无人值守时无限刷日志；
* 本地 ``daka_state.json`` 记录最近成功日期：接口异常拿不到 ``sfydk`` 时不盲打，
  先告警并等下一轮，避免同一天重复提交。
"""

import time
from datetime import datetime, timedelta

from .api import check_range, do_punch, fetch_dkbc
from .auth import ensure_login, login_is_valid
from .browser import Browser
from .config import load_config
from .errors import (EXIT_CDP_FAILED, EXIT_LOGIN_TIMEOUT, EXIT_NETWORK,
                     EXIT_OK, EXIT_PAGE_CLOSED, EXIT_PUNCH_FAILED, DakaError)
from .logger import LOG
from .notify import send_mail
from .state import mark_success, punched_today_locally
from .timewin import (in_usable_window, parse_window, pick_punch_time,
                      seconds_until_next_window)


def wait_until(br, target, keepalive_interval):
    """等到 target 时刻；期间按间隔做保活探测，失效则重新登录。"""
    while True:
        remaining = (target - datetime.now()).total_seconds()
        if remaining <= 0:
            return
        chunk = min(remaining, keepalive_interval)
        LOG.info("距离打卡时刻 %s 还有 %.0f 秒，休眠 %.0f 秒",
                 target.strftime("%Y-%m-%d %H:%M:%S"), remaining, chunk)
        time.sleep(chunk)
        if (target - datetime.now()).total_seconds() <= 0:
            return
        if not login_is_valid(br):
            LOG.warning("保活探测发现登录态失效，尝试重新登录")
            ensure_login(br, interactive=True)


def punch_once(br, cfg, args):
    """查事项 -> 判断是否已打卡/免打卡 -> 窗口内随机定时 -> 打卡（含重试）。

    返回 (退出码, 时间窗文本)。
    """
    # 1) 查打卡事项
    item = fetch_dkbc(br)
    LOG.info("打卡事项：dkbc=%s dksjfw=%s lx=%s sfydk=%s sfmdk=%s kdk=%s",
             item.get("dkbc"), item.get("dksjfw"), item.get("lx"),
             item.get("sfydk"), item.get("sfmdk"), item.get("kdk"))

    if str(item.get("sfydk")) == "1":
        LOG.info("今日已打卡（sfydk=1），无需重复操作")
        mark_success(cfg, "服务端已标记打卡（sfydk=1）")
        return EXIT_OK, item.get("dksjfw") or ""
    if str(item.get("sfmdk")) == "1":
        LOG.info("今日免打卡（sfmdk=1），无需操作")
        return EXIT_OK, item.get("dksjfw") or ""
    if item.get("kdk") is False:
        LOG.warning("当前不可打卡：%s", item.get("bkyy") or "无原因说明")
        return EXIT_OK, item.get("dksjfw") or ""

    # 1.5) 本地兜底：服务端说没打卡，但本地记录今天已成功过 —— 不盲打，先告警
    if punched_today_locally(cfg) and not args.now:
        LOG.warning("本地状态显示今天已成功打卡过，但接口返回 sfydk=%s（可能数据延迟）。"
                    "为避免重复提交，本轮跳过；如确认未打卡请加 --now 强制执行。",
                    item.get("sfydk"))
        return EXIT_OK, item.get("dksjfw") or ""

    # 2) 确定打卡时刻
    window_text = cfg["window_override"] or item.get("dksjfw") or ""
    if not window_text:
        raise DakaError(EXIT_PUNCH_FAILED, "接口没有返回可打卡时间窗，且未指定 --window")

    if args.now:
        target = datetime.now()
        LOG.info("--now：立即打卡（忽略时间窗 %s）", window_text)
    else:
        target = pick_punch_time(window_text, int(cfg["reserve_minutes"]))
        LOG.info("时间窗 %s，扣除 %d 分钟预留后随机选取打卡时刻：%s",
                 window_text, cfg["reserve_minutes"], target.strftime("%Y-%m-%d %H:%M:%S"))

    if args.dry_run:
        LOG.info("--dry-run：仅演练，不做实际打卡")
        return EXIT_OK, window_text

    # 3) 等待（含保活）；--now 不等
    if not args.now:
        wait_until(br, target, int(cfg["keepalive_interval_seconds"]))

    # 4) 范围校验：--now 是调试开关，跳过校验（只提示）
    if args.now:
        LOG.warning("--now：跳过打卡范围校验（正式运行时请去掉该参数）")
    else:
        ok, msg = check_range(br, item)
        if not ok:
            err = "不在打卡范围：%s" % msg
            LOG.error(err)
            send_mail(cfg, "【打卡失败】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"),
                      "打卡时间：%s\n失败原因：%s\n" % (datetime.now(), err))
            return EXIT_PUNCH_FAILED, window_text

    # 5) 打卡 + 重试（最多 1 + max_retry 次，绝不无限重试）
    max_attempts = int(cfg["max_retry"]) + 1
    last_msg = ""
    for attempt in range(1, max_attempts + 1):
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

    LOG.error("打卡在 %d 次尝试后仍失败：%s", max_attempts, last_msg)
    send_mail(cfg, "【打卡失败】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"),
              "打卡时间：%s\n尝试次数：%d\n最后错误：%s\n请尽快手动打卡。\n"
              % (datetime.now(), max_attempts, last_msg))
    return EXIT_PUNCH_FAILED, window_text


def run(args, cfg=None):
    """单次执行：校验登录 -> 取事项 -> 窗口内随机时刻 -> 打卡。"""
    if cfg is None:
        cfg = load_config(args.config)
    if args.window:
        cfg["window_override"] = args.window
    if args.no_mail:
        cfg["mail_enabled"] = False

    LOG.info("=" * 70)
    LOG.info("学工系统自动打卡启动，时间 %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    with Browser(cfg) as br:
        ensure_login(br, interactive=not args.check)
        if args.check:
            LOG.info("--check：登录态校验通过，退出")
            return EXIT_OK
        if args.login:
            LOG.info("--login：登录态已就绪，退出")
            return EXIT_OK
        code, _window = punch_once(br, cfg, args)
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


def _sleep_with_notice(br, cfg, seconds, reason):
    """带日志的等待；期间若还持有浏览器则继续保活。"""
    target = datetime.now() + timedelta(seconds=seconds)
    LOG.warning("%s，%.0f 秒后重试（%s）", reason, seconds,
                target.strftime("%Y-%m-%d %H:%M:%S"))
    if br is not None:
        try:
            wait_until(br, target, int(cfg["keepalive_interval_seconds"]))
            return
        except DakaError as e:
            LOG.warning("等待期间保活失败（%s），改为纯休眠", e.message)
        except Exception as e:
            LOG.warning("等待期间保活异常（%s），改为纯休眠", e)
    time.sleep(seconds)


def run_loop(args, cfg=None):
    """常驻模式：每天在合法时间窗内随机时刻打卡，其余时间保活登录凭据。

    连续失败达到 ``max_consecutive_failures`` 轮会发邮件并退出（熔断），
    不再无限重试。
    """
    if cfg is None:
        cfg = load_config(args.config)
    if args.window:
        cfg["window_override"] = args.window
    if args.no_mail:
        cfg["mail_enabled"] = False

    LOG.info("=" * 70)
    LOG.info("学工系统自动打卡（常驻模式）启动，时间 %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    max_failures = max(1, int(cfg.get("max_consecutive_failures") or 5))
    LOG.info("连续失败 %d 轮将发邮件告警并退出（熔断）", max_failures)

    reserve = int(cfg["reserve_minutes"])
    keepalive = int(cfg["keepalive_interval_seconds"])
    failures = 0

    while True:
        code = None
        round_window = ""
        br_holder = None
        try:
            with Browser(cfg) as br:
                br_holder = br
                ensure_login(br, interactive=True)

                # 先取一次事项，拿到时间窗（窗口文本可能每天不同）
                item = fetch_dkbc(br)
                window_text = cfg["window_override"] or item.get("dksjfw") or ""
                LOG.info("今日时间窗：%s", window_text or "(接口未返回)")

                if str(item.get("sfydk")) == "1":
                    LOG.info("今日已打卡（sfydk=1），等待下一个窗口")
                    wait_next_round = seconds_until_next_window(window_text, reserve) or 3600.0
                    LOG.info("%.0f 秒后进入下一次窗口（期间保活）", wait_next_round)
                    wait_until(br, datetime.now() + timedelta(seconds=wait_next_round), keepalive)
                    failures = 0
                    continue
                if str(item.get("sfmdk")) == "1":
                    LOG.info("今日免打卡（sfmdk=1），等待下一个窗口")
                    wait_next_round = seconds_until_next_window(window_text, reserve) or 3600.0
                    LOG.info("%.0f 秒后进入下一次窗口（期间保活）", wait_next_round)
                    wait_until(br, datetime.now() + timedelta(seconds=wait_next_round), keepalive)
                    failures = 0
                    continue

                # 睡到窗口起点（含预留），期间保活；若当前已在可用区间内则直接打
                if in_usable_window(window_text, reserve):
                    LOG.info("当前已在可用打卡区间内，直接打卡")
                else:
                    wait_secs = seconds_until_next_window(window_text, reserve)
                    if wait_secs is None:
                        # None 有两种含义：窗口文本解析不了，或距可用起点已不足 30 秒
                        try:
                            parse_window(window_text)
                        except DakaError:
                            LOG.warning("无法解析时间窗 %r，60 分钟后重试", window_text)
                            wait_until(br, datetime.now() + timedelta(minutes=60), keepalive)
                        else:
                            LOG.info("已临近窗口可用起点（%r），60 秒后再判断", window_text)
                            wait_until(br, datetime.now() + timedelta(seconds=60), keepalive)
                        continue
                    if wait_secs > 60:
                        target = datetime.now() + timedelta(seconds=wait_secs)
                        LOG.info("距离窗口可用起点还有 %.0f 秒（%s），期间每 %d 秒保活一次",
                                 wait_secs, target.strftime("%Y-%m-%d %H:%M:%S"), keepalive)
                        wait_until(br, target, keepalive)

                code, round_window = punch_once(br, cfg, args)
                LOG.info("本轮结束，code=%s", code)

                if code == EXIT_OK:
                    failures = 0
                else:
                    failures += 1
                    LOG.warning("本轮失败，已连续失败 %d/%d 轮", failures, max_failures)

                # 熔断：连续失败到上限，发邮件告警并退出，交给外部决定是否重启
                if failures >= max_failures:
                    msg = ("连续 %d 轮打卡流程失败，脚本已熔断退出。\n"
                           "最后退出码：%s\n时间：%s\n请检查登录态/网络后手动重启。\n"
                           % (failures, code, datetime.now()))
                    LOG.error(msg.replace("\n", " "))
                    send_mail(cfg, "【打卡熔断】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"),
                              msg)
                    return EXIT_PUNCH_FAILED

                # 一轮结束后的等待：成功则睡到下一次窗口起点（避免当天重复打卡），
                # 未成功则按退避重试（当天窗口内还有机会补救）。
                # 放在 with 块内，等待期间继续用 wait_until 保活登录凭据。
                if code == EXIT_OK:
                    wait_secs = seconds_until_next_window(round_window, reserve)
                    if not wait_secs or wait_secs < 600:
                        wait_secs = 3600.0
                    LOG.info("本轮成功，%.0f 秒后进入下一次窗口（期间保活）", wait_secs)
                    wait_until(br, datetime.now() + timedelta(seconds=wait_secs), keepalive)
                else:
                    wait_secs = _backoff_seconds(failures, cfg)
                    LOG.info("本轮未成功（code=%s），按退避 %.0f 秒后重试（期间保活）",
                             code, wait_secs)
                    wait_until(br, datetime.now() + timedelta(seconds=wait_secs), keepalive)

        except DakaError as e:
            failures += 1
            LOG.error("常驻循环异常：%s（code=%s），已连续失败 %d/%d 轮",
                      e.message, e.code, failures, max_failures)
            if failures >= max_failures:
                send_mail(cfg, "【打卡熔断】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"),
                          "连续 %d 轮异常，脚本已熔断退出。\n最后错误：%s（code=%s）\n时间：%s\n"
                          "请检查 Edge 是否仍以 --remote-debugging-port=9222 运行、登录态是否失效。\n"
                          % (failures, e.message, e.code, datetime.now()))
                LOG.error("已达连续失败上限，熔断退出")
                return EXIT_PUNCH_FAILED
            secs = _backoff_seconds(failures, cfg)
            if e.code == EXIT_CDP_FAILED:
                reason = "CDP 不可用（请确认 Edge 以 --remote-debugging-port=9222 运行）"
            elif e.code == EXIT_PAGE_CLOSED:
                reason = "工作标签页被关闭"
            else:
                reason = e.message
            _sleep_with_notice(None, cfg, secs, reason)
            continue
        except KeyboardInterrupt:
            LOG.info("收到中断信号，退出常驻模式")
            raise
        except Exception as e:
            failures += 1
            LOG.exception("常驻循环未预期异常，已连续失败 %d/%d 轮：%s", failures, max_failures, e)
            if failures >= max_failures:
                send_mail(cfg, "【打卡熔断】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"),
                          "连续 %d 轮未预期异常，脚本已熔断退出。\n最后错误：%r\n时间：%s\n"
                          % (failures, e, datetime.now()))
                LOG.error("已达连续失败上限，熔断退出")
                return EXIT_PUNCH_FAILED
            _sleep_with_notice(None, cfg, _backoff_seconds(failures, cfg), "未预期异常")
            continue
