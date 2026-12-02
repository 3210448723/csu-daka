# -*- coding: utf-8 -*-
"""默认配置与 .env 加载（单一配置文件）。

配置只有一个来源：仓库根目录的 ``.env``（复制 ``.env.example`` 得到）。
读取顺序：

    1. DEFAULT_CONFIG（本文件内的安全默认值）
    2. 真实环境变量 / ``.env``（后者不覆盖前者，符合十二要素约定）

所有敏感信息（学号、密码、邮箱授权码）以及**与本机环境耦合的信息**
（Edge 安装路径、用户目录、调试端口、Python 解释器）都只放在 ``.env``，
代码里不出现任何本机路径。``.env`` 已被 ``.gitignore`` 排除。
"""

import os

from dotenv import load_dotenv

from .logger import LOG


# 仓库根目录：本文件位于 <root>/daka/config.py，所以上跳两级
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LOG_DIR = os.path.join(BASE_DIR, "logs")

ENV_PATH = os.path.join(BASE_DIR, ".env")


DEFAULT_CONFIG = {
    # ---- 运行模式 ----
    # False（默认）= 纯接口模式：不启动、不连接任何浏览器，只用 HTTP 完成
    #   登录与打卡；机器上没装 Edge / Playwright 也能跑。
    # True = 浏览器模式：经 CDP 驱动 Edge，作为纯接口模式的回退兜底
    #   （例如账号被要求图形验证码时，用它人工过一次登录）。
    "use_browser": False,
    "http_timeout_seconds": 30,      # 纯接口模式的单次请求超时
    # ---- 浏览器 / CDP ----
    "cdp_url": "http://127.0.0.1:9222",
    "edge_path": "",                 # msedge.exe 完整路径；留空则自动探测
    # 优先尝试附着的用户目录：若该目录正被一个没开调试端口的 Edge 占着，
    # 会自动改用 edge_dedicated_user_data 拉起专用实例，不与日常 Edge 抢 profile
    "edge_user_data": "",
    "edge_dedicated_user_data": "",   # 脚本专用目录；留空 = %LOCALAPPDATA%\csu-daka-edge
    "edge_autostart": True,          # CDP 不可用时自动拉起 Edge
    # 无头模式：由脚本拉起的 Edge 不带窗口（--headless=new）。
    # 只对「脚本自己拉起的实例」生效——附着到已开着的 Edge 时无从控制。
    "edge_headless": True,
    # 用完就丢：脚本自己拉起的实例在本次操作结束时关闭（附着的实例绝不动）。
    # 下次操作需要时再拉一个，无头冷启动约 2 秒。
    "edge_close_when_done": True,
    "edge_start_timeout_seconds": 30, # 拉起后等 CDP 就绪的上限
    # ---- 站点 ----
    "h5_base": "https://zhxg.csu.edu.cn/znzhxgpt_h5/",
    "api_base_qxj": "https://zhxg.csu.edu.cn/znzhxgpt/qxj",
    "api_base_basesys": "https://zhxg.csu.edu.cn/znzhxgpt/basesys",
    "cas_login_url": (
        "https://ca.csu.edu.cn/authserver/login"
        "?service=https://zhxg.csu.edu.cn/fdcwonsun/caslogin_h5.jsp"
    ),
    # CAS 登录成功后由它跳回的业务地址（拼 ?service= 时用，须与 cas_login_url 里的一致）
    "cas_service": "https://zhxg.csu.edu.cn/fdcwonsun/caslogin_h5.jsp",
    # 手机 UA。注意 **不能含 MicroMessenger**：纯接口模式下带微信标识会被 CAS
    # 302 到 open.weixin.qq.com 的 OAuth 页，拿不到 ticket。闸门本身只嗅
    # mobile|android|iphone，所以去掉 MicroMessenger 后浏览器模式同样能过。
    "user_agent": (
        "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/116.0.0.0 Mobile Safari/537.36"
    ),
    # ---- 打卡位置（lx != "2" 时不校验范围，但接口仍要这两个字段）----
    "latitude": 28.1690,
    "longitude": 112.9300,
    "dkdz": "中南大学",
    # ---- 时间窗 ----
    "window_override": "20:00-21:00",  # 默认随机范围，仍需满足学校的打卡时间窗
    "reserve_minutes": 10,          # 距窗口两端至少预留的分钟数
    "log_keep_days": 30,             # 保留最近多少天的日志文件，0 表示不清理
    # ---- 重试与熔断 ----
    "max_retry": 3,                  # 单次打卡失败后最多重试次数（总尝试 = 1 + max_retry）
    "retry_delay_seconds": 60,
    "backoff_max_seconds": 1800,     # 常驻循环指数退避上限
    "max_consecutive_failures": 5,   # 连续失败多少轮后熔断退出（禁止无限重试）
    # ---- 登录 ----
    "login_timeout_seconds": 600,    # 首次需人工过 CAS 验证码的等待上限
    "cas_autofill": True,           # 有账号密码时尝试自动填充 CAS 表单
    "username": "",                  # 从 .env 的 CSU_USERNAME 读取
    "password": "",                  # 从 .env 的 CSU_PASSWORD 读取
    # ---- 邮件通知 ----
    "mail_enabled": True,
    "mail_smtp_host": "smtp.qq.com",
    "mail_smtp_port": 465,
    "mail_from_name": "csu-daka",
    "mail_from_addr": "",           # 从 .env 的 MAIL_FROM_ADDR 读取
    "mail_from_pwd": "",            # 从 .env 的 MAIL_FROM_PWD 读取（QQ 邮箱授权码）
    "mail_to_addr": [],             # 从 .env 的 MAIL_TO_ADDR 读取（逗号分隔）
    "notify_on_success": False,
    # ---- 本地状态 ----
    "state_path": os.path.join(BASE_DIR, "daka_state.json"),
    # 纯接口模式的登录凭据缓存（token/casual）。含敏感信息，已被 .gitignore 忽略。
    # plan()/act() 是两个独立的 client 生命周期，缓存可避免一天登录两次。
    "auth_cache_path": os.path.join(BASE_DIR, "daka_auth.json"),
    # ---- 其它 ----
    "dklb_default": "PA",
    "python_exe": "",                # 仅 run_daka.bat 读取（CSU_PYTHON）；Python 侧不使用
}


# 环境变量名 -> (配置键, 类型)。类型决定解析方式：str / int / float / bool / list
ENV_MAP = {
    "CSU_USE_BROWSER": ("use_browser", "bool"),
    "CSU_HTTP_TIMEOUT": ("http_timeout_seconds", "int"),
    "CSU_USERNAME": ("username", "str"),
    "CSU_PASSWORD": ("password", "str"),
    "CSU_CDP_URL": ("cdp_url", "str"),
    "CSU_EDGE_PATH": ("edge_path", "str"),
    "CSU_EDGE_USER_DATA": ("edge_user_data", "str"),
    "CSU_EDGE_DEDICATED_USER_DATA": ("edge_dedicated_user_data", "str"),
    "CSU_EDGE_AUTOSTART": ("edge_autostart", "bool"),
    "CSU_EDGE_HEADLESS": ("edge_headless", "bool"),
    "CSU_EDGE_CLOSE_WHEN_DONE": ("edge_close_when_done", "bool"),
    "CSU_EDGE_START_TIMEOUT": ("edge_start_timeout_seconds", "int"),
    "CSU_H5_BASE": ("h5_base", "str"),
    "CSU_API_BASE": ("api_base_qxj", "str"),
    "CSU_API_BASE_BASESYS": ("api_base_basesys", "str"),
    "CSU_CAS_LOGIN_URL": ("cas_login_url", "str"),
    "CSU_CAS_SERVICE": ("cas_service", "str"),
    "CSU_USER_AGENT": ("user_agent", "str"),
    "CSU_LATITUDE": ("latitude", "float"),
    "CSU_LONGITUDE": ("longitude", "float"),
    "CSU_DKDZ": ("dkdz", "str"),
    "CSU_DKLB": ("dklb_default", "str"),
    "CSU_WINDOW": ("window_override", "str"),
    "CSU_RESERVE_MINUTES": ("reserve_minutes", "int"),
    "CSU_LOG_KEEP_DAYS": ("log_keep_days", "int"),
    "CSU_MAX_RETRY": ("max_retry", "int"),
    "CSU_RETRY_DELAY_SECONDS": ("retry_delay_seconds", "int"),
    "CSU_BACKOFF_MAX_SECONDS": ("backoff_max_seconds", "int"),
    "MAX_CONSECUTIVE_FAILURES": ("max_consecutive_failures", "int"),
    "CSU_LOGIN_TIMEOUT_SECONDS": ("login_timeout_seconds", "int"),
    "CSU_CAS_AUTOFILL": ("cas_autofill", "bool"),
    "CSU_STATE_PATH": ("state_path", "str"),
    "CSU_AUTH_CACHE": ("auth_cache_path", "str"),
    "CSU_PYTHON": ("python_exe", "str"),
    "MAIL_ENABLED": ("mail_enabled", "bool"),
    "MAIL_SMTP_HOST": ("mail_smtp_host", "str"),
    "MAIL_SMTP_PORT": ("mail_smtp_port", "int"),
    "MAIL_FROM_NAME": ("mail_from_name", "str"),
    "MAIL_FROM_ADDR": ("mail_from_addr", "str"),
    "MAIL_FROM_PWD": ("mail_from_pwd", "str"),
    "MAIL_TO_ADDR": ("mail_to_addr", "list"),
    "MAIL_NOTIFY_ON_SUCCESS": ("notify_on_success", "bool"),
}


_TRUE_WORDS = {"1", "true", "yes", "on", "y"}
_FALSE_WORDS = {"0", "false", "no", "off", "n"}


def _parse(value, kind, name, default):
    """把字符串环境变量转成目标类型；非法值告警并用默认值。"""
    if kind == "int":
        try:
            return int(value)
        except ValueError:
            LOG.warning("环境变量 %s=%r 不是整数，忽略", name, value)
    elif kind == "float":
        try:
            return float(value)
        except ValueError:
            LOG.warning("环境变量 %s=%r 不是数字，忽略", name, value)
    elif kind == "bool":
        low = value.lower()
        if low in _TRUE_WORDS:
            return True
        if low in _FALSE_WORDS:
            return False
        LOG.warning("环境变量 %s=%r 不是布尔值，忽略", name, value)
    elif kind == "list":
        items = [x.strip() for x in value.replace(";", ",").split(",")]
        return [x for x in items if x] or default
    return value


def apply_env(cfg):
    """把 .env / 系统环境变量里的值合并进 cfg（就地修改并返回）。

    空字符串视为「未设置」，不会把默认值覆盖成空。
    """
    for name, (key, kind) in ENV_MAP.items():
        raw = os.environ.get(name)
        if raw is None:
            continue
        value = raw.strip()
        if not value:
            continue
        parsed = _parse(value, kind, name, cfg.get(key))
        if parsed is None:
            continue
        cfg[key] = parsed
    return cfg


def load_config(env_path=None):
    """加载配置：默认值 -> .env / 环境变量。

    ``env_path`` 指向 .env 文件（默认仓库根的 ``.env``）；不存在的路径会被跳过。
    """
    path = env_path or ENV_PATH
    if os.path.isfile(path):
        load_dotenv(path, override=False)     # 真实环境变量优先于 .env
    cfg = dict(DEFAULT_CONFIG)
    apply_env(cfg)
    if any(name in os.environ for name in ("CSU_KEEPALIVE_SECONDS", "CSU_KEEPALIVE_PROBE")):
        LOG.info("等待期间已取消登录保活，可从配置中删除 CSU_KEEPALIVE_SECONDS 和 CSU_KEEPALIVE_PROBE")

    # 相对路径的 state_path / auth_cache_path 按仓库根补全，避免受当前工作目录影响
    for key in ("state_path", "auth_cache_path"):
        value = cfg.get(key) or ""
        if value and not os.path.isabs(value):
            cfg[key] = os.path.join(BASE_DIR, value)

    # 收件人为空时默认发给自己，避免配了发件人却静默不发
    if not cfg.get("mail_to_addr") and cfg.get("mail_from_addr"):
        cfg["mail_to_addr"] = [cfg["mail_from_addr"]]
    return cfg
