# -*- coding: utf-8 -*-
"""Edge 可执行文件探测与远程调试实例的拉起 / 附着。

设计原则：

* **用户不需要手工配置 ``--remote-debugging-port``**：只要 Edge 装在机器上，
  本模块就能得到一个可附着的调试实例；
* **不硬编码任何本机路径**：优先用配置里的 ``edge_path`` / ``edge_user_data``
  （来自 .env 的 ``CSU_EDGE_PATH`` / ``CSU_EDGE_USER_DATA``），留空时再按
  注册表 → 常见安装目录 → PATH 的顺序自动探测；
* **只回收本次启动的进程**：关闭失败时按启动时记录的进程归属回收；
* **不和用户日常的 Edge 抢 profile**：Chromium 不允许两个实例共用一个用户目录，
  再启动一个带调试端口的 Edge 只会把命令行转交给已有实例然后自己退出，端口永远不会
  出现。所以策略是**分而治之**：

  1. CDP 已经活着 → 直接附着（用户自己带了调试端口启动，这是最省资源的用法）；
  2. 配置了专用用户目录且没被占 → 用它拉起一个带调试端口的实例；
  3. 配置的目录正被一个**没开调试端口**的 Edge 占着（或没配目录、而日常 Edge 正在
     跑着）→ **换一个专用目录**（``CSU_EDGE_DEDICATED_USER_DATA`` 未配置时自动落到
     ``%LOCALAPPDATA%\\csu-daka-edge``）拉起，而不是报错让用户去退出 Edge。
     只有「连专用目录也被占」这种自相矛盾的情况才报错。

「目录被谁占着」的判据不依赖任何特定发行版（安装版 / 便携版 / Beta / Canary
都一样），按可靠性依次为：

1. **问浏览器**：目录里的 ``DevToolsActivePort`` 文件记录着实际端口，与配置不一致 ⇒ 是它；
2. **问系统**：存在使用该目录的 ``msedge.exe`` 主进程，但命令行里没有
   ``--remote-debugging-port`` ⇒ 是它，且它没开端口；
3. **问目录**：没有这样的主进程，目录里却残留 ``lockfile``（Edge 正常退出会删掉它）
   ⇒ 上次崩溃或仍被占用。

便携版注意事项：某些便携版二进制**不带 ``--portable`` 就会静默退出（exit 0）**。
本模块会从「正在运行的实例」或「同一目录下的启动器」推断出需要 ``--portable``，
不把它写死。
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from ipaddress import ip_address
from urllib.parse import urlparse, urlunparse
from urllib.request import urlopen
from urllib.error import URLError

from .edge_process import EdgeProcess
from .errors import EXIT_CDP_FAILED, DakaError
from .logger import LOG


APP_PATHS_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"

# 拉起 Edge 后等 CDP 就绪的轮询间隔（秒）
_POLL_INTERVAL = 1.0

# 启动器进程退出后，再给 CDP 多少秒出现（启动器可能正常地派生真实进程后自己退出）
# 启动器进程退出后，再给 CDP 多久出现。安装版的启动器会一直活着直到浏览器退出，
# 所以这个宽限只对「启动器很快退出」的情况生效：便携版漏 --portable 时约 2 秒内
# exit 0；正常「派生真实进程后自己退出」的启动器，端口通常 1 秒内就起来。
_LAUNCHER_EXIT_GRACE = 4.0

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
    """安装版 Edge 不带 --user-data-dir 时使用的默认用户目录。"""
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


# ---------------------------------------------------------------------------
# 便携版识别：某些便携版二进制不带 --portable 就会静默退出（exit 0），必须带上。
# 不写死任何路径，从「正在跑的实例」和「二进制旁边的启动器」两处推断。
# ---------------------------------------------------------------------------

def _portable_from_running(mains):
    """有正在运行的实例带了 --portable ⇒ 这个二进制就是便携版。"""
    for _pid, cl in mains or []:
        if re.search(r"(^|\s)--portable(\s|$)", cl):
            return True
    return False


def _portable_from_neighbours(exe):
    """二进制旁边若有便携启动器（.lnk/.bat/.cmd）且带 --portable ⇒ 便携版。"""
    folder = os.path.dirname(exe)
    for parent in (folder, os.path.dirname(folder)):
        try:
            names = os.listdir(parent)
        except OSError:
            continue
        for name in names:
            low = name.lower()
            if not low.endswith((".bat", ".cmd", ".lnk")):
                continue
            path = os.path.join(parent, name)
            if _launcher_has_portable(path):
                return True
    return False


def _launcher_has_portable(path):
    low = path.lower()
    try:
        if low.endswith((".bat", ".cmd")):
            with open(path, "rb") as f:
                return b"--portable" in f.read()
        if low.endswith(".lnk"):
            # .lnk 是二进制，参数以 UTF-16 或 ASCII 出现，两种都查
            with open(path, "rb") as f:
                data = f.read()
            return b"--portable" in data or "--portable".encode("utf-16-le") in data
    except OSError:
        return False
    return False


def needs_portable_flag(exe, mains=None):
    """判断该 msedge.exe 是否需要 ``--portable`` 才能正常启动。

    这只是一个**快速路径提示**，不是正确性的来源：线索来自正在运行的实例命令行
    或二进制旁边的便携启动器。线索不足时返回 False，``ensure_edge`` 会先按普通方式
    拉起，失败再带 ``--portable`` 重试，所以推断漏掉也不会影响结果。
    """
    mains = edge_mains() if mains is None else mains
    exe_key = os.path.normcase(os.path.abspath(exe)) if exe else None
    for _pid, cl in mains:
        if exe_key and exe_key not in os.path.normcase(cl):
            continue
        if re.search(r"(^|\s)--portable(\s|$)", cl):
            return True
    return _portable_from_neighbours(exe) if exe else False


def profile_blockers(user_data, port, mains=None):
    """判断用户目录是否正被「一个没开调试端口的 Edge」占着。

    返回 None 表示没发现问题；否则返回给用户看的错误说明。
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
                "这种情况下再启动一个 Edge 也拿不到调试端口。"
                % (user_data, port or 9222)
            )

    # 3) 问目录：没有主进程却残留 lockfile
    if not mains_here and _has_lockfile(user_data):
        return (
            "Edge 用户目录 %s 里有 lockfile，说明它正被一个 Edge 实例占用（且该实例没开调试端口）。"
            "请在任务管理器里结束所有 msedge.exe 后重试，或换一个 CSU_EDGE_USER_DATA 目录。"
            % user_data
        )

    return None


def _dedicated_profile_dir(cfg):
    """脚本专用用户目录：**只认** CSU_EDGE_DEDICATED_USER_DATA；未配置时落到
    %LOCALAPPDATA%\\csu-daka-edge。

    注意这里**不**回落到 ``edge_user_data``：那个目录可能是用户日常 Edge 正在用的，
    回落到它就等于回到「两个实例抢一个 profile」的死局。
    """
    return (cfg.get("edge_dedicated_user_data") or "").strip() or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "csu-daka-edge"
    )


def build_launch_args(exe, user_data, port, with_portable=False, headless=True):
    """拼出一条完整的 Edge 启动命令行（纯函数，便于单测）。

    ``headless=True`` 时加 ``--headless=new``。必须用 new 模式：旧 ``--headless``
    在 Edge/Chromium 上已废弃，且对现代站点兼容性差。
    """
    args = [exe]
    if with_portable:
        args.append("--portable")
    args.extend(["--no-first-run", "--no-default-browser-check"])
    if headless:
        args.append("--headless=new")
    if port:
        args.append("--remote-debugging-port=%d" % port)
    else:
        args.append("--remote-debugging-port")
    args.append("--user-data-dir=%s" % os.path.abspath(user_data))
    return args


def launch_attempts(cfg, want_portable):
    """列出 (with_portable, headless) 尝试序列。

    顺序：先无头，失败再换有界面——回退只做一轮，不无限重试。
    每一轮内部保留原有的「缺 --portable 时补一次」逻辑。
    """
    portable_seq = [True] if want_portable else [False, True]
    headless_seq = [True, False] if cfg.get("edge_headless", True) else [False]
    return [(p, h) for h in headless_seq for p in portable_seq]


def _cdp_version(cdp_url, timeout=3.0):
    try:
        with urlopen(cdp_url.rstrip("/") + "/json/version", timeout=timeout) as response:
            data = json.load(response)
    except (URLError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cdp_is_headless(cdp_url, timeout=3.0):
    """探测已附着的实例是不是无头：True/False，探测不了返回 None。"""
    ua = _cdp_version(cdp_url, timeout).get("User-Agent")
    return "HeadlessChrome" in ua if isinstance(ua, str) and ua else None


def cdp_owner_pid(cdp_url):
    """查本地调试端点的监听 PID，只用于确认连接归属。"""
    port = cdp_port(cdp_url)
    if not port or not _is_windows():
        return None
    host = urlparse(cdp_url).hostname or ""
    try:
        addresses = {ip_address(host)} if host != "localhost" else {ip_address("127.0.0.1"), ip_address("::1")}
    except ValueError:
        return None
    if not all(address.is_loopback for address in addresses):
        return None
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, timeout=10, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    owners = set()
    # 表头使用 Windows 本地代码页，监听行所需字段都是 ASCII。
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) != 5 or parts[0] != b"TCP" or parts[3] != b"LISTENING":
            continue
        address, _, local_port = parts[1].rpartition(b":")
        if local_port != str(port).encode("ascii"):
            continue
        try:
            local_address = ip_address(address.strip(b"[]").decode("ascii"))
            if local_address in addresses or (local_address.is_unspecified and any(
                target.version == local_address.version for target in addresses
            )):
                owners.add(int(parts[4]))
        except ValueError:
            continue
    return owners.pop() if len(owners) == 1 else None


def _owned_websocket(cdp_url, process):
    """固定到本次实例的 WebSocket 路径，避免复用端口时误连。"""
    pid = cdp_owner_pid(cdp_url)
    if not process.owns_pid(pid):
        return None
    version = _cdp_version(cdp_url)
    try:
        path = urlparse(version.get("webSocketDebuggerUrl") or "").path
    except (TypeError, ValueError):
        return None
    if not re.fullmatch(r"/devtools/browser/[0-9A-Fa-f-]+", path) or cdp_owner_pid(cdp_url) != pid:
        return None
    address = urlparse(cdp_url)
    scheme = "wss" if address.scheme == "https" else "ws"
    return urlunparse((scheme, address.netloc, path, "", "", ""))


def _wait_for_edge(process, cdp_url, timeout):
    deadline = time.monotonic() + timeout
    launcher_gone_at = None
    while True:
        if cdp_alive(cdp_url):
            endpoint = _owned_websocket(cdp_url, process) if _is_windows() else cdp_url
            if endpoint:
                return None, endpoint
        now = time.monotonic()
        exit_code = process.poll()
        if exit_code is not None and launcher_gone_at is None:
            launcher_gone_at = now
            LOG.info("Edge 启动器进程已退出（exit %s），继续等 CDP 就绪…", exit_code)
        if now >= deadline or (launcher_gone_at is not None and now - launcher_gone_at >= _LAUNCHER_EXIT_GRACE):
            return exit_code, None
        time.sleep(min(_POLL_INTERVAL, deadline - now))


def ensure_edge(cfg):
    """确保有一个开着远程调试端口的 Edge 可供附着；失败抛 DakaError(EXIT_CDP_FAILED)。

    返回 (本次启动的 EdgeProcess, CDP 连接地址)，复用已有实例时返回 None。

    用户**不需要**手工配置 ``--remote-debugging-port``：
      * CDP 已活 → 直接附着；
      * 否则用**脚本专用目录**拉起一个带调试端口的实例，与用户日常的 Edge 互不干扰。
    """
    cdp_url = cfg["cdp_url"]
    if cdp_alive(cdp_url):
        return None

    port = cdp_port(cdp_url)
    exe = find_edge(cfg)
    mains = edge_mains()
    configured_dir = (cfg.get("edge_user_data") or "").strip()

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

    # 选目录：配置的目录若正被没开调试端口的 Edge 占着，就退到脚本专用目录，
    # 而不是要求用户退出 Edge。只有专用目录本身也被占（自相矛盾）才报错。
    user_data = configured_dir or _dedicated_profile_dir(cfg)
    blockers = profile_blockers(user_data, port, mains)
    if blockers and configured_dir:
        LOG.warning("配置的 CSU_EDGE_USER_DATA 正被日常 Edge 占用，改用脚本专用目录：%s",
                    _dedicated_profile_dir(cfg))
        user_data = _dedicated_profile_dir(cfg)
        blockers = profile_blockers(user_data, port, mains)
    if blockers:
        raise DakaError(EXIT_CDP_FAILED, blockers)

    os.makedirs(user_data, exist_ok=True)
    timeout = float(cfg.get("edge_start_timeout_seconds") or 30)

    # 第 1 轮按已知线索决定要不要 --portable（运行中实例 / 旁边的启动器）。
    # 若启动器静默退出而 CDP 始终不起（便携版漏 --portable 的典型表现），不报错，
    # 而是带上 --portable 再试一次——这样对任何便携包都成立，且对安装版无害
    # （安装版第一次就能起来，根本走不到重试）。
    # 无头同理：先无头，起不来再退回有界面（只退一次）。
    want_portable = needs_portable_flag(exe, mains)
    attempts = launch_attempts(cfg, want_portable)
    last_exit = None
    for idx, (with_portable, headless) in enumerate(attempts, 1):
        args = build_launch_args(exe, user_data, port, with_portable, headless)
        LOG.info(
            "CDP 端口不可用，自动拉起 Edge（第 %d/%d 次，%s）：%s",
            idx, len(attempts), "无头" if headless else "有界面", " ".join(args),
        )
        try:
            process = EdgeProcess(args, headless)
        except OSError as exc:
            raise DakaError(EXIT_CDP_FAILED, "拉起 Edge 失败：%s" % exc) from exc

        endpoint = None
        try:
            last_exit, endpoint = _wait_for_edge(process, cdp_url, timeout)
        finally:
            if endpoint is None:
                try:
                    stopped = process.stop()
                except OSError as exc:
                    raise DakaError(EXIT_CDP_FAILED, "回收本次启动的 Edge 失败：%s" % exc) from exc
                finally:
                    process.release()
                if not stopped:
                    raise DakaError(EXIT_CDP_FAILED, "本次启动的 Edge 未能退出，停止后续启动尝试")
        if endpoint:
            LOG.info("Edge 已启动，CDP 就绪（%s，用户目录 %s，%s）",
                     cdp_url, user_data, "无头" if headless else "有界面")
            return process, endpoint
        if idx < len(attempts):
            nxt_portable, nxt_headless = attempts[idx]
            if nxt_headless != headless:
                LOG.warning("无头模式未能启动 CDP，回退到有界面重试一次")
            elif nxt_portable != with_portable:
                LOG.info("本次拉起未产生调试端口，改用 --portable 重试一次")

    if last_exit is not None:
        raise DakaError(
            EXIT_CDP_FAILED,
            "Edge 启动后立即退出（exit %s），CDP 未就绪。请确认 CSU_EDGE_PATH 指向的 msedge.exe "
            "能正常启动（可在命令行手动运行它看看），或换一个 CSU_EDGE_USER_DATA 目录。"
            % last_exit,
        )
    raise DakaError(
        EXIT_CDP_FAILED,
        "拉起 Edge 后 %d 秒内 CDP 仍未就绪（%s）。请检查用户目录 %s 是否被占用，"
        "或手动以 --remote-debugging-port=%s 启动 Edge。"
        % (int(timeout), cdp_url, user_data, port or 9222),
    )
