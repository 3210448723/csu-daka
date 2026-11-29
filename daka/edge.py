# -*- coding: utf-8 -*-
"""Edge 可执行文件探测与远程调试实例的拉起 / 附着。

设计原则：

* **不硬编码任何本机路径**：优先用配置里的 ``edge_path`` / ``edge_user_data``
  （来自 .env 的 ``CSU_EDGE_PATH`` / ``CSU_EDGE_USER_DATA``），留空时再按
  注册表 → 常见安装目录 → PATH 的顺序自动探测；
* **只拉起、不杀进程**：本模块永远不会结束任何已存在的 msedge.exe；
* **不堆进程**：Chromium 不允许两个实例共用一个用户目录。如果配置的目录正被
  一个**没开调试端口**的 Edge 占着（典型场景：平时双击快捷方式打开的 Edge，
  与脚本共用同一个 profile），再启动一个带调试端口的 Edge 只会把命令行转交给
  已有实例然后自己退出，端口永远不会出现。此时直接抛出可操作的错误，而不是
  每轮堆一个进程。

「目录被谁占着」的判据不依赖任何特定发行版（安装版 / 便携版 / Beta / Canary
都一样），按可靠性依次为：

1. **问浏览器**：目录里的 ``DevToolsActivePort`` 文件（任何 Chromium 都会在开启
   调试端口时写）记录着实际端口，与配置不一致 ⇒ 就是它；
2. **问系统**：存在使用该目录的 ``msedge.exe`` 主进程，但命令行里没有
   ``--remote-debugging-port`` ⇒ 是它，且它没开端口；
3. **问目录**：没有这样的主进程，目录里却残留 ``lockfile``（Edge 正常退出会删掉
   它）⇒ 上次崩溃或仍被占用，不允许盲拉。
"""

import os
import re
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

# Chromium 在用户目录根写的「我被占用」标记文件（不同发行版名字不同，都认）
_LOCKFILE_NAMES = ("lockfile", "lockfile.tmp", "SingletonLock", "SingletonCookie", "SingletonSocket")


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
    """读取浏览器写在用户目录里的 DevToolsActivePort（首行是端口号）。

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


def _has_lockfile(user_data_dir):
    """用户目录里是否有 Chromium 的占用标记文件。"""
    if not user_data_dir or not os.path.isdir(user_data_dir):
        return False
    return any(os.path.exists(os.path.join(user_data_dir, name)) for name in _LOCKFILE_NAMES)


def edge_mains():
    """列出正在运行的所有 msedge.exe **主进程**（无 ``--type=``），返回 [(pid, 命令行)]。

    非 Windows 或查询失败时返回空列表（表示「不知道」，调用方据此跳过基于进程的
    判据，不误报）。
    """
    if not _is_windows():
        return []
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" |"
        " Where-Object { $_.CommandLine -and $_.CommandLine -notmatch '--type=' } |"
        " ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    result = []
    for line in (out.stdout or "").splitlines():
        line = line.strip()
        if not line or "\t" not in line:
            continue
        pid_s, cmdline = line.split("\t", 1)
        try:
            result.append((int(pid_s), cmdline))
        except ValueError:
            continue
    return result


def _profile_of(cmdline):
    """从 msedge.exe 主进程命令行里取 --user-data-dir；没写则返回 None。"""
    m = re.search(r"--user-data-dir=(?:\"([^\"]+)\"|(\S+))", cmdline)
    if not m:
        return None
    used = m.group(1) or m.group(2)
    try:
        return os.path.normcase(os.path.abspath(used))
    except (OSError, ValueError):
        return None


def _edge_mains_for_profile(user_data_dir, mains=None):
    """列出正在运行、且使用 ``user_data_dir`` 的 msedge.exe 主进程，返回 [(pid, 命令行)]。"""
    if not user_data_dir:
        return []
    target = os.path.normcase(os.path.abspath(user_data_dir))
    mains = edge_mains() if mains is None else mains
    return [(pid, cl) for pid, cl in mains if _profile_of(cl) == target]


def _default_profile_dir():
    """安装版 Edge 不带 --user-data-dir 时使用的默认用户目录（用于「未配置」时的推断）。"""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return os.path.join(base, "Microsoft", "Edge", "User Data")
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


def profile_blockers(user_data, port, mains=None):
    """判断配置的用户目录是否正被「一个没开调试端口的 Edge」占着。

    返回 None 表示没发现问题（可以尝试拉起）；否则返回给用户看的错误说明。
    CDP 已经活着的情况不会走到这里——调用方保证先检查过 cdp_alive。
    """
    if not user_data or not os.path.isdir(user_data):
        return None

    # 1) 问浏览器：DevToolsActivePort 记录的实际端口与配置不一致
    active = read_active_port(user_data)
    if active is not None and port and active != port:
        return (
            "Edge 用户目录 %s 正被另一个 Edge 实例占用（它开的调试端口是 %s，"
            "而配置的是 %s）。请彻底退出所有 Edge 后重试，或换一个 CSU_EDGE_USER_DATA 目录。"
            % (user_data, active, port)
        )

    # 2) 问系统：有主进程在用这个目录，却没带 --remote-debugging-port
    mains_here = _edge_mains_for_profile(user_data, mains)
    for _pid, cmdline in mains_here:
        if "--remote-debugging-port" not in cmdline:
            return (
                "Edge 正在运行并占着用户目录 %s，但它启动时没有带 "
                "--remote-debugging-port=%s（可能是平时双击快捷方式打开的那个）。"
                "这种情况下再启动一个 Edge 也拿不到调试端口。请彻底退出所有 Edge 后重试，"
                "或在 .env 里给 CSU_EDGE_USER_DATA 换一个脚本专用的目录。"
                % (user_data, port or 9222)
            )

    # 3) 问目录：没有主进程却残留 lockfile（Edge 正常退出会删掉它；残留说明被占或上次崩溃）
    if not mains_here and _has_lockfile(user_data):
        return (
            "Edge 用户目录 %s 里有 lockfile，说明它正被一个 Edge 实例占用（且该实例没开调试端口）。"
            "请在任务管理器里结束所有 msedge.exe 后重试，或换一个 CSU_EDGE_USER_DATA 目录。"
            % user_data
        )

    return None


def ensure_edge(cfg):
    """确保有一个开着远程调试端口的 Edge 可供附着；失败抛 DakaError(EXIT_CDP_FAILED)。

    返回值：成功拉起时返回 Edge 可执行文件路径；CDP 本来就活着时返回 ""。
    """
    cdp_url = cfg["cdp_url"]
    if cdp_alive(cdp_url):
        return ""

    port = cdp_port(cdp_url)
    user_data = (cfg.get("edge_user_data") or "").strip()
    exe = find_edge(cfg)
    mains = edge_mains()

    # 用户目录被另一个**没开调试端口**的 Edge 占着：再拉起一个也没用，
    # 那个新进程只会把命令行转交给已有实例然后退出。直接报错，避免每轮都堆一个进程。
    blockers = profile_blockers(user_data, port, mains)
    if blockers:
        raise DakaError(EXIT_CDP_FAILED, blockers)

    # 通用场景：没配置用户目录，但有一个 Edge 主进程已在跑（安装版双击图标启动的
    # 那个，命令行里通常没有 --user-data-dir，用的是默认目录）。它没开调试端口，
    # 我们再拉一个带端口的 Edge 会落到同一个默认目录 → 转交 → 退出，端口永不出现。
    # 所以这里也报可操作的错误，并建议换一个专用目录。
    if not user_data and mains:
        with_flag = [cl for _pid, cl in mains if "--remote-debugging-port" in cl]
        if not with_flag:
            default_dir = _default_profile_dir()
            raise DakaError(
                EXIT_CDP_FAILED,
                "Edge 正在运行（%d 个实例），但都没带 --remote-debugging-port=%s，"
                "而 .env 里没有配置 CSU_EDGE_USER_DATA，脚本若再拉起一个 Edge 会与之共用"
                "默认用户目录（%s）而拿不到调试端口。请二选一：彻底退出所有 Edge 后重试；"
                "或在 .env 里设置一个脚本专用的 CSU_EDGE_USER_DATA 目录。"
                % (len(mains), port or 9222, default_dir or "默认目录"),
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

    if user_data:
        os.makedirs(user_data, exist_ok=True)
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
