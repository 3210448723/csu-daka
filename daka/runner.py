# -*- coding: utf-8 -*-
"""打卡主流程与常驻循环。

设计要点（对应"不能无限重试"与"不要常驻占内存"两条要求）：

* 打卡本身最多 ``1 + max_retry`` 次尝试（默认 4 次），不无限重试；
* 常驻循环出错后按指数退避等待（1→2→4→…分钟，上限 ``backoff_max_seconds``）；
* 连续失败 ``max_consecutive_failures`` 轮后发邮件告警并**熔断退出**（退出码 1），
  由 ``run_daka.bat`` 或用户决定是否重启，避免无人值守时无限刷日志；
* 本地 ``daka_state.json`` 记录最近成功日期：接口异常拿不到 ``sfydk`` 时不盲打，
  先告警并等下一轮，避免同一天重复提交；
* **页面只在干活时存在**：每次需要浏览器时才开一个短命会话（``with Browser``），
  用完立刻关掉。所有长等待都在 ``with`` 块之外纯休眠，等待期间按
  ``keepalive_interval_seconds`` 分片，每片边界开一个短会话探一次登录态。
  登录凭据保存在 Edge 用户目录里，关掉页面不会丢失。
"""

import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from .api import check_range, do_punch, fetch_dkbc
from .auth import ensure_login
from .browser import Browser
from .config import load_config
from .errors import (EXIT_CDP_FAILED, EXIT_LOGIN_TIMEOUT, EXIT_NETWORK,
                     EXIT_OK, EXIT_PAGE_CLOSED, EXIT_PUNCH_FAILED, DakaError)
from .logger import LOG
from .notify import send_mail
from .state import mark_success, punched_today_locally
from .timewin import (parse_window, pick_punch_time, seconds_until,
                       seconds_until_next_window, sleep_until)


# ---- 短会话工具 ----------------------------------------------------------------

def _probe_login(cfg):
    """开一个短会话探测登录态；失效则尝试重新登录。返回最终是否有效。

    探测本身出错（CDP 不通等）不抛异常，返回 False，由调用方决定如何计数。
    """
    try:
        with Browser(cfg) as br:
            ensure_login(br, interactive=cfg.get("keepalive_probe_enabled", True))
            return True
    except DakaError as e:
        LOG.warning("保活探测失败：%s", e.message)
    except Exception as e:
        LOG.warning("保活探测异常：%s", e)
    return False


@dataclass
class _KeepaliveStatus:
    failures: int = 0
    mail_attempts: int = 0
    mail_sent: bool = False

    def recovered(self):
        if self.failures:
            LOG.info("登录校验已恢复（此前连续 %d 次保活失败）", self.failures)
            self.failures = 0
            self.mail_attempts = 0
            self.mail_sent = False

    def record_failure(self, cfg, interval):
        self.failures += 1
        LOG.warning("保活探测失败（连续 %d 次）", self.failures)
        max_mail_attempts = 3
        if (self.failures < 2 or self.mail_sent or self.mail_attempts >= max_mail_attempts
                or not cfg.get("mail_enabled")):
            return

        now = datetime.now()
        self.mail_attempts += 1
        self.mail_sent = send_mail(
            cfg,
            "【登录异常】中南大学学工系统 %s" % now.strftime("%Y-%m-%d"),
            "截至 %s，登录态保活已连续失败 %d 次。\n"
            "脚本仍会按 %d 秒间隔探测，但可能错过打卡窗口。\n\n"
            "请检查 Edge 调试实例（%s），并在 %s 确认能否登录。\n"
            % (now.strftime("%H:%M"), self.failures, interval, cfg.get("cdp_url"), cfg["h5_base"]),
        )
        if not self.mail_sent and self.mail_attempts == max_mail_attempts:
            LOG.warning("本次保活故障的邮件已尝试发送 %d 次，均失败", max_mail_attempts)


def sleep_with_keepalive(cfg, seconds, reason="", *, keepalive=None):
    """分片休眠，只在等待期间打开短会话探测登录态。"""
    if keepalive is None:
        keepalive = _KeepaliveStatus()
    target = datetime.now() + timedelta(seconds=max(0.0, seconds))
    interval = max(60, int(cfg.get("keepalive_interval_seconds") or 900))
    if reason:
        LOG.info("%s，等待 %.0f 秒（至 %s），每 %d 秒保活一次",
                 reason, seconds, target.strftime("%Y-%m-%d %H:%M:%S"), interval)
    while True:
        remaining = seconds_until(target)
        if remaining <= 0:
            return
        sleep_until(datetime.now() + timedelta(seconds=min(remaining, interval)))
        if seconds_until(target) <= 30:
            continue  # 收尾阶段留给下一次计划或执行。
        if _probe_login(cfg):
            keepalive.recovered()
        else:
            keepalive.record_failure(cfg, interval)


# ---- 单次打卡 -------------------------------------------------------------------

def punch_now(br, cfg, args, item):
    """在已登录的会话里提交打卡（含重试）。返回 (退出码, 时间窗文本)。"""
    window_text = cfg["window_override"] or item.get("dksjfw") or ""
    if not window_text:
        raise DakaError(EXIT_PUNCH_FAILED, "接口没有返回可打卡时间窗，且未指定 --window")

    # 范围校验：--now 是调试开关，跳过校验（只提示）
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

    # 打卡 + 重试（最多 1 + max_retry 次，绝不无限重试）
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


# ---- 规划（短会话，立即关页）------------------------------------------------------

def plan(cfg, args, *, keepalive=None):
    """开短会话看一眼状态并决定下一步。返回 dict(action=done|punch|dry_run, target, window)。

    * ``done``：今天已打卡/免打卡/不可打卡，等下一个窗口；
    * ``punch``：需要打卡，``target`` 是窗口内随机时刻（``--now`` 时为 None）；
    * ``dry_run``：演练，算出 ``target`` 即止。
    """
    with Browser(cfg) as br:
        ensure_login(br, interactive=not args.check)
        if keepalive is not None:
            keepalive.recovered()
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

        if str(item.get("sfydk")) == "1":
            LOG.info("今日已打卡（sfydk=1），无需重复操作")
            mark_success(cfg, "服务端已标记打卡（sfydk=1）")
            return {"action": "done", "window": item.get("dksjfw") or ""}
        if str(item.get("sfmdk")) == "1":
            LOG.info("今日免打卡（sfmdk=1），无需操作")
            return {"action": "done", "window": item.get("dksjfw") or ""}
        if item.get("kdk") is False:
            LOG.warning("当前不可打卡：%s", item.get("bkyy") or "无原因说明")
            return {"action": "done", "window": item.get("dksjfw") or ""}

        # 本地兜底：服务端说没打卡，但本地记录今天已成功过 —— 不盲打，先告警
        if punched_today_locally(cfg) and not args.now:
            LOG.warning("本地状态显示今天已成功打卡过，但接口返回 sfydk=%s（可能数据延迟）。"
                        "为避免重复提交，本轮跳过；如确认未打卡请加 --now 强制执行。",
                        item.get("sfydk"))
            return {"action": "done", "window": item.get("dksjfw") or ""}

        window_text = cfg["window_override"] or item.get("dksjfw") or ""
        if not window_text:
            raise DakaError(EXIT_PUNCH_FAILED, "接口没有返回可打卡时间窗，且未指定 --window")

        if args.now:
            LOG.info("--now：立即打卡（忽略时间窗 %s）", window_text)
            return {"action": "punch", "target": None, "window": window_text}

        target = pick_punch_time(window_text, int(cfg["reserve_minutes"]))
        LOG.info("时间窗 %s，扣除 %d 分钟预留后随机选取打卡时刻：%s",
                 window_text, cfg["reserve_minutes"], target.strftime("%Y-%m-%d %H:%M:%S"))
        if args.dry_run:
            LOG.info("--dry-run：仅演练，不做实际打卡")
            return {"action": "dry_run", "target": target, "window": window_text}
        return {"action": "punch", "target": target, "window": window_text}


# ---- 执行（新会话）--------------------------------------------------------------

def act(cfg, args, *, keepalive=None):
    """开新会话完成一次打卡（重新确认状态，避免基于过期信息提交）。"""
    with Browser(cfg) as br:
        ensure_login(br, interactive=True)
        if keepalive is not None:
            keepalive.recovered()
        item = fetch_dkbc(br)
        if str(item.get("sfydk")) == "1":
            LOG.info("执行前复核：服务端已标记打卡（sfydk=1），跳过")
            mark_success(cfg, "服务端已标记打卡（sfydk=1）")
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

    LOG.info("=" * 70)
    LOG.info("学工系统自动打卡启动，时间 %s", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))

    p = plan(cfg, args)
    if p["action"] in ("check", "login", "dry_run", "done"):
        return EXIT_OK
    if p["target"] is not None:
        sleep_with_keepalive(cfg, seconds_until(p["target"]), "等待打卡时刻")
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
    """常驻模式：每天在合法时间窗内随机时刻打卡，其余时间只保活、不占标签页。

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

    failures = 0
    keepalive = _KeepaliveStatus()
    while True:
        code = None
        try:
            p = plan(cfg, args, keepalive=keepalive)
            action = p["action"]

            if action in ("check", "login", "dry_run"):
                return EXIT_OK

            if action == "done":
                # 今天不用打了：睡到下一个窗口起点，期间分片保活
                wait_secs = seconds_until_next_window(p["window"], reserve) or 3600.0
                sleep_with_keepalive(cfg, wait_secs, "今日无需打卡", keepalive=keepalive)
                failures = 0
                continue

            # action == "punch"
            if p["target"] is not None:
                wait_secs = seconds_until(p["target"])
                if wait_secs > 30:
                    sleep_with_keepalive(cfg, wait_secs, "等待打卡时刻", keepalive=keepalive)

            code, round_window = act(cfg, args, keepalive=keepalive)
            LOG.info("本轮结束，code=%s", code)

            if code == EXIT_OK:
                failures = 0
                # 睡到下一次窗口起点（避免当天重复打卡）
                wait_secs = seconds_until_next_window(round_window, reserve)
                if not wait_secs or wait_secs < 600:
                    wait_secs = 3600.0
                sleep_with_keepalive(cfg, wait_secs, "本轮成功", keepalive=keepalive)
            else:
                failures += 1
                LOG.warning("本轮失败，已连续失败 %d/%d 轮", failures, max_failures)
                if failures >= max_failures:
                    _circuit_break(cfg, failures, "连续 %d 轮打卡流程失败，最后退出码：%s" % (failures, code))
                    return EXIT_PUNCH_FAILED
                sleep_with_keepalive(
                    cfg, _backoff_seconds(failures, cfg), "本轮未成功，按退避重试", keepalive=keepalive,
                )

        except DakaError as e:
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
            sleep_with_keepalive(cfg, _backoff_seconds(failures, cfg), reason, keepalive=keepalive)
        except KeyboardInterrupt:
            LOG.info("收到中断信号，退出常驻模式")
            raise
        except Exception as e:
            failures += 1
            LOG.exception("常驻循环未预期异常，已连续失败 %d/%d 轮：%s", failures, max_failures, e)
            if failures >= max_failures:
                _circuit_break(cfg, failures, "连续 %d 轮未预期异常，最后错误：%r" % (failures, e))
                return EXIT_PUNCH_FAILED
            sleep_with_keepalive(cfg, _backoff_seconds(failures, cfg), "未预期异常", keepalive=keepalive)


def _circuit_break(cfg, failures, detail):
    """连续失败到上限：发邮件告警并记录日志。"""
    msg = ("%s，脚本已熔断退出。\n时间：%s\n"
           "请检查 Edge 是否正常运行、登录态是否失效、网络是否可用后手动重启。\n"
           % (detail, datetime.now()))
    LOG.error(msg.replace("\n", " "))
    send_mail(cfg, "【打卡熔断】中南大学学工系统 %s" % datetime.now().strftime("%Y-%m-%d"), msg)
