# -*- coding: utf-8 -*-
"""Edge 可执行文件探测与远程调试实例拉起。

设计原则：

* **不硬编码任何本机路径**：优先用配置里的 ``edge_path`` / ``edge_user_data``
  （来自 .env 的 ``CSU_EDGE_PATH`` / ``CSU_EDGE_USER_DATA``），留空时再按
  注册表 → 常见安装目录 → PATH 的顺序自动探测；
* **只拉起、不杀进程**：本模块永远不会结束任何已存在的 msedge.exe；
* **不堆进程**：如果用户目录里已有 ``DevToolsActivePort`` 但记录的端口与配置
  端口不一致，说明这个 profile 正被另一个（没开调试端口的）Edge 占着。此时
  直接抛出可操作的错误，而不是再拉起一个必然抢不到 profile 的 Edge。
"""

import os
import shutil
import subprocess
import sys
import time
from urllib.parse import urlparse
from urllib.request import urlopen
from urllib.error import URLError

from .errors import EXIT_CDP_FAILED, DakaError
from .logger import LOG


APP_PATHS_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"

# 拉起 Edge 后等 CDP 就绪的轮询间隔（秒）
_POLL_INTERVAL = 1.0


def _is_windows():
    return sys.platform.startswith("win")


def cdp_alive(cdp_url, timeout=3.0):
    """CDP 端口是否可连：请求 /json/version，2xx 即视为活着。"""
    base = (cdp_url or "").rstrip("/")
    if not base:
        return False
    try:
        with urlopen(base + "/json/version", timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 0) < 300
    except (URLError, OSError, ValueError):
        return False


def cdp_port(cdp_url):
    """从 CDP 地址里取端口号；解析失败返回 None。"""
    try:
        port = urlparse(cdp_url).port
        if port:
            return int(port)
    except ValueError:
        pass
    return None


def read_active_port(user_data_dir):
    """读取 Edge/Chromium 写在用户目录里的 DevToolsActivePort（首行是端口号）。

    文件不存在或读不出来返回 None。浏览器崩溃后文件可能残留，调用方需自行校验端口。
    """
    if not user_data_dir:
        return None
    path = os.path.join(user_data_dir, "DevToolsActivePort")
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            first = f.readline().strip()
        return int(first) if first.isdigit() else None
    except (OSError, ValueError):
        return None


def _registry_edge_paths():
    """从注册表 App Paths 里取 Edge 路径（含 32/64 位视图）。"""
    found = []
    if not _is_windows():
        return found
    try:
        import winreg
    except ImportError:
        return found
    views = (0, getattr(winreg, "KEY_WOW64_32KEY", 0), getattr(winreg, "KEY_WOW64_64KEY", 0))
    roots = (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER)
    for root in roots:
        for view in views:
            try:
                with winreg.OpenKey(root, APP_PATHS_KEY, 0, winreg.KEY_READ | view) as key:
                    val, _type = winreg.QueryValueEx(key, None)
                    if val:
                        found.append(str(val))
            except OSError:
                continue
    return found


def _common_edge_paths():
    """常见安装目录（系统级、用户级）。"""
    found = []
    for env_name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if base:
            found.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    return found


def find_edge(cfg):
    """按优先级找出 msedge.exe 的完整路径；找不到返回空字符串。

    顺序：配置的 edge_path → 注册表 App Paths → 常见安装目录 → PATH。
    只返回真实存在的文件路径，避免「配了一个不存在的路径」被静默接受。
    """
    configured = (cfg.get("edge_path") or "").strip()
    candidates = []
    if configured:
        candidates.append(configured)
    candidates.extend(_registry_edge_paths())
    candidates.extend(_common_edge_paths())
    for name in ("msedge", "microsoft-edge"):
        hit = shutil.which(name)
        if hit:
            candidates.append(hit)

    seen = set()
    for path in candidates:
        try:
            expanded = os.path.expandvars(os.path.expanduser(path.strip('"')))
        except Exception:
            continue
        if not expanded or expanded.lower() in seen:
            continue
        seen.add(expanded.lower())
        if os.path.isfile(expanded):
            if configured and os.path.abspath(expanded) != os.path.abspath(configured):
                LOG.info("CSU_EDGE_PATH 未配置或不存在，自动探测到 Edge：%s", expanded)
            return os.path.abspath(expanded)

    if configured:
        LOG.warning("配置的 CSU_EDGE_PATH 不存在：%s", configured)
    return ""


def ensure_edge(cfg):
    """确保有一个开着远程调试端口的 Edge 可供附着；失败抛 DakaError(EXIT_CDP_FAILED)。

    返回值：CDP 已就绪时返回 Edge 可执行文件路径（已就绪但探测不到时返回 ""）。
    """
    cdp_url = cfg["cdp_url"]
    if cdp_alive(cdp_url):
        return ""

    port = cdp_port(cdp_url)
    user_data = (cfg.get("edge_user_data") or "").strip()
    exe = find_edge(cfg)

    # 用户目录被另一个 Edge 进程占着（且它没开调试端口）：再拉起一个也没用，
    # 那个新进程只会把参数转交给已有实例然后退出。直接报错，避免每轮都堆一个进程。
    active = read_active_port(user_data) if user_data else None
    if user_data and os.path.isdir(user_data) and active is not None and port and active != port:
        raise DakaError(
            EXIT_CDP_FAILED,
            "Edge 用户目录 %s 正被另一个 Edge 实例占用（调试端口 %s ≠ 配置的 %s）。"
            "请彻底退出所有 Edge 后重试，或换一个 CSU_EDGE_USER_DATA 目录。"
            % (user_data, active, port),
        )

    if not exe:
        raise DakaError(
            EXIT_CDP_FAILED,
            "找不到 Edge 可执行文件。请在 .env 里设置 CSU_EDGE_PATH（msedge.exe 的完整路径）。",
        )

    if not cfg.get("edge_autostart", True):
        raise DakaError(
            EXIT_CDP_FAILED,
            "CDP 端口不可用（%s），且 CSU_EDGE_AUTOSTART=false，不自动拉起 Edge。"
            "请手动以 --remote-debugging-port=%s 启动 Edge。" % (cdp_url, port or 9222),
        )

    os.makedirs(user_data, exist_ok=True) if user_data else None
    args = [exe]
    if port:
        args.append("--remote-debugging-port=%d" % port)
    else:
        args.append("--remote-debugging-port")
    if user_data:
        args.append("--user-data-dir=%s" % os.path.abspath(user_data))
    args.extend(["--no-first-run", "--no-default-browser-check"])

    LOG.info("CDP 端口不可用，自动拉起 Edge：%s", " ".join(args))
    try:
        subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0),
        )
    except OSError as e:
        raise DakaError(EXIT_CDP_FAILED, "拉起 Edge 失败：%s" % e)

    timeout = float(cfg.get("edge_start_timeout_seconds") or 30)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(_POLL_INTERVAL)
        if cdp_alive(cdp_url):
            LOG.info("Edge 已启动，CDP 就绪（%s）", cdp_url)
            return exe
    raise DakaError(
        EXIT_CDP_FAILED,
        "拉起 Edge 后 %d 秒内 CDP 仍未就绪（%s）。请检查 CSU_EDGE_USER_DATA 是否被占用，"
        "或手动以 --remote-debugging-port=%s 启动 Edge。" % (int(timeout), cdp_url, port or 9222),
    )
