# -*- coding: utf-8 -*-
"""路径常量、默认配置、环境变量与配置文件加载。

配置优先级（后者覆盖前者）：
    1. DEFAULT_CONFIG（本文件内的安全默认值）
    2. csu_daka_config.json（可选，用户自建）
    3. .env / 系统环境变量（存放账号、密码、邮箱授权码等敏感信息）

所有敏感信息（学号、密码、邮箱授权码）都**不写进代码**，只从 .env 读取。
"""

import json
import os

from dotenv import load_dotenv

from .logger import LOG


# 仓库根目录：本文件位于 <root>/daka/config.py，所以上跳两级
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

LOG_DIR = os.path.join(BASE_DIR, "logs")

CONFIG_PATH = os.path.join(BASE_DIR, "csu_daka_config.json")

ENV_PATH = os.path.join(BASE_DIR, ".env")


DEFAULT_CONFIG = {
    # 浏览器 / CDP
    "cdp_url": "http://127.0.0.1:9222",
    "h5_base": "https://zhxg.csu.edu.cn/znzhxgpt_h5/",
    "api_base_qxj": "https://zhxg.csu.edu.cn/znzhxgpt/qxj",
    # CAS 统一身份认证（自动填充账号密码用）
    "cas_login_url": (
        "https://ca.csu.edu.cn/authserver/login"
        "?service=https://zhxg.csu.edu.cn/fdcwonsun/caslogin_h5.jsp"
    ),
    # 手机 + 微信 UA（闸门只认 mobile 字样，但带上 MicroMessenger 更贴近真实）
    "user_agent": (
        "Mozilla/5.0 (Linux; Android 13; SM-G991B) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/116.0.0.0 Mobile Safari/537.36 "
        "MicroMessenger/8.0.40"
    ),
    # 打卡坐标与地址（lx != "2" 时不校验范围，但接口仍要这两个字段）
    "latitude": 28.1690,
    "longitude": 112.9300,
    "dkdz": "中南大学",
    # 时间窗
    "window_override": "",          # 非空则忽略接口返回的 dksjfw，如 "20:00-23:30"
    "reserve_minutes": 10,          # 距窗口两端至少预留的分钟数
    "keepalive_interval_seconds": 900,   # 等待期间的保活探测间隔
    "log_keep_days": 30,            # 保留最近多少天的日志文件，0 表示不清理
    # 重试与熔断
    "max_retry": 3,                 # 单次打卡失败后最多重试次数（总尝试 = 1 + max_retry）
    "retry_delay_seconds": 60,
    "backoff_max_seconds": 1800,    # 常驻循环指数退避上限
    "max_consecutive_failures": 5,  # 连续失败多少轮后熔断退出（禁止无限重试）
    # 登录
    "login_timeout_seconds": 600,   # 首次需人工过 CAS 验证码的等待上限
    "cas_autofill": True,           # 有账号密码时尝试自动填充 CAS 表单
    "username": "",                 # 从 .env 的 CSU_USERNAME 读取
    "password": "",                 # 从 .env 的 CSU_PASSWORD 读取
    # 邮件通知
    "mail_enabled": True,
    "mail_smtp_host": "smtp.qq.com",
    "mail_smtp_port": 465,
    "mail_from_name": "csu-daka",
    "mail_from_addr": "",           # 从 .env 的 MAIL_FROM_ADDR 读取
    "mail_from_pwd": "",            # 从 .env 的 MAIL_FROM_PWD 读取（QQ 邮箱授权码）
    "mail_to_addr": [],             # 从 .env 的 MAIL_TO_ADDR 读取（逗号分隔）
    "notify_on_success": False,
    # 本地状态
    "state_path": os.path.join(BASE_DIR, "daka_state.json"),
    # 其它
    "dklb_default": "PA",
}


def _env_str(name, default=""):
    value = os.environ.get(name)
    return default if value is None else value.strip()


def _env_int(name, default):
    value = _env_str(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        LOG.warning("环境变量 %s=%r 不是整数，忽略", name, value)
        return default


def _env_float(name, default):
    value = _env_str(name)
    if not value:
        return default
    try:
        return float(value)
    except ValueError:
        LOG.warning("环境变量 %s=%r 不是数字，忽略", name, value)
        return default


def _env_bool(name, default):
    value = _env_str(name).lower()
    if not value:
        return default
    if value in ("1", "true", "yes", "on", "y"):
        return True
    if value in ("0", "false", "no", "off", "n"):
        return False
    LOG.warning("环境变量 %s=%r 不是布尔值，忽略", name, value)
    return default


def _env_list(name, default):
    value = _env_str(name)
    if not value:
        return default
    items = [x.strip() for x in value.replace(";", ",").split(",")]
    return [x for x in items if x] or default


def apply_env_overrides(cfg):
    """把 .env / 系统环境变量里的值合并进 cfg（就地修改并返回）。"""
    cfg["username"] = _env_str("CSU_USERNAME", cfg.get("username") or "")
    cfg["password"] = _env_str("CSU_PASSWORD", cfg.get("password") or "")
    cfg["cdp_url"] = _env_str("CSU_CDP_URL", cfg.get("cdp_url") or "")
    cfg["latitude"] = _env_float("CSU_LATITUDE", cfg.get("latitude"))
    cfg["longitude"] = _env_float("CSU_LONGITUDE", cfg.get("longitude"))
    cfg["dkdz"] = _env_str("CSU_DKDZ", cfg.get("dkdz") or "")
    cfg["mail_from_name"] = _env_str("MAIL_FROM_NAME", cfg.get("mail_from_name") or "")
    cfg["mail_from_addr"] = _env_str("MAIL_FROM_ADDR", cfg.get("mail_from_addr") or "")
    cfg["mail_from_pwd"] = _env_str("MAIL_FROM_PWD", cfg.get("mail_from_pwd") or "")
    cfg["mail_to_addr"] = _env_list("MAIL_TO_ADDR", cfg.get("mail_to_addr") or [])
    cfg["mail_enabled"] = _env_bool("MAIL_ENABLED", bool(cfg.get("mail_enabled", True)))
    cfg["notify_on_success"] = _env_bool(
        "MAIL_NOTIFY_ON_SUCCESS", bool(cfg.get("notify_on_success", False))
    )
    cfg["max_consecutive_failures"] = _env_int(
        "MAX_CONSECUTIVE_FAILURES", int(cfg.get("max_consecutive_failures", 5))
    )
    return cfg


def load_config(path=CONFIG_PATH):
    """加载配置：默认值 -> JSON -> .env/环境变量。"""
    # override=False：真实环境变量优先于 .env，符合十二要素约定
    if os.path.isfile(ENV_PATH):
        load_dotenv(ENV_PATH, override=False)

    cfg = dict(DEFAULT_CONFIG)
    if path and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
                LOG.info("已加载配置文件：%s", path)
        except Exception as e:
            LOG.warning("配置文件读取失败（忽略，用默认值）：%s", e)

    apply_env_overrides(cfg)

    # 收件人为空时默认发给自己，避免配了发件人却静默不发
    if not cfg.get("mail_to_addr") and cfg.get("mail_from_addr"):
        cfg["mail_to_addr"] = [cfg["mail_from_addr"]]
    return cfg
