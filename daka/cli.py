# -*- coding: utf-8 -*-
"""命令行入口。"""

import argparse
import logging
import os
import sys
from datetime import datetime, timedelta

from .config import ENV_PATH, LOG_DIR, load_config
from .errors import DakaError
from .logger import LOG
from .runner import run, run_loop


def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    log_file = os.path.join(LOG_DIR, "csu_daka_%s.log" % datetime.now().strftime("%Y%m%d"))
    LOG.setLevel(logging.INFO)
    LOG.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    fh = logging.FileHandler(log_file, encoding="utf-8")
    fh.setFormatter(fmt)
    LOG.addHandler(fh)

    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    LOG.addHandler(ch)
    return log_file


def cleanup_logs(keep_days):
    """清理超过 keep_days 天的日志文件；失败不影响主流程。"""
    try:
        keep_days = int(keep_days)
    except Exception:
        return 0
    if keep_days <= 0:
        return 0
    cutoff = datetime.now() - timedelta(days=keep_days)
    removed = 0
    try:
        for name in os.listdir(LOG_DIR):
            if not (name.startswith("csu_daka_") and name.endswith(".log")):
                continue
            path = os.path.join(LOG_DIR, name)
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(path))
            except Exception:
                continue
            if mtime < cutoff:
                try:
                    os.remove(path)
                    removed += 1
                except Exception:
                    pass
    except Exception:
        pass
    if removed:
        LOG.info("已清理 %d 个过期日志文件（保留 %d 天）", removed, keep_days)
    return removed


def main():
    parser = argparse.ArgumentParser(description="中南大学学工系统 H5 自动打卡")
    parser.add_argument("--check", action="store_true", help="只校验登录态，不打卡")
    parser.add_argument("--login", action="store_true", help="只走交互式登录，不打卡")
    parser.add_argument("--now", action="store_true", help="立即打卡，忽略时间窗")
    parser.add_argument("--loop", action="store_true", help="常驻：每天在窗口内随机时刻打卡，其余时间保活")
    parser.add_argument("--window", default="", help='临时覆盖时间窗，如 "20:00-23:30"')
    parser.add_argument("--dry-run", action="store_true", help="只演练，不实际打卡")
    parser.add_argument("--no-mail", action="store_true", help="不发送邮件通知")
    parser.add_argument("--config", default=ENV_PATH, help=".env 文件路径（默认仓库根目录的 .env）")
    args = parser.parse_args()

    setup_logging()
    try:
        cfg = load_config(args.config)
    except Exception:
        cfg = None
    if cfg is not None:
        try:
            cleanup_logs(cfg.get("log_keep_days", 30))
        except Exception:
            pass
    try:
        code = run_loop(args, cfg) if args.loop else run(args, cfg)
    except DakaError as e:
        LOG.error("%s", e.message)
        code = e.code
    except KeyboardInterrupt:
        LOG.warning("用户中断")
        code = 130
    except Exception:
        LOG.exception("未预期的异常")
        code = 1
    LOG.info("退出，code=%s", code)
    return code
