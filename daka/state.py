# -*- coding: utf-8 -*-
"""本地状态文件：记录最近一次成功打卡日期，防止接口异常时重复打卡。

状态文件默认在仓库根的 ``daka_state.json``（由 ``cfg["state_path"]`` 指定），
结构极简：::

    {"last_success_date": "2026-11-28", "last_success_at": "2026-11-28T21:07:31", "last_result": "..."}

它只做"兜底"，不替代服务端 ``sfydk``：服务端说已打卡就以服务端为准；
服务端异常（拿不到 sfydk 或返回 0）时，用这里的日期避免同一天重复提交。
"""

import json
import os
from datetime import datetime

from .logger import LOG


def load_state(cfg):
    """读取状态文件；不存在或损坏时返回空 dict（不抛异常）。"""
    path = cfg.get("state_path") or ""
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        LOG.warning("读取状态文件 %s 失败（按空状态处理）：%s", path, e)
        return {}


def save_state(cfg, state):
    """原子写状态文件（先写临时文件再替换），失败只告警。"""
    path = cfg.get("state_path") or ""
    if not path:
        return
    tmp = path + ".tmp"
    try:
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except Exception as e:
        LOG.warning("写入状态文件 %s 失败：%s", path, e)
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass


def mark_success(cfg, message=""):
    """记录"今天已成功打卡"。"""
    now = datetime.now()
    state = load_state(cfg)
    state["last_success_date"] = now.strftime("%Y-%m-%d")
    state["last_success_at"] = now.strftime("%Y-%m-%dT%H:%M:%S")
    state["last_result"] = str(message)[:500]
    save_state(cfg, state)


def punched_today_locally(cfg):
    """本地状态里今天是否已成功打卡。"""
    state = load_state(cfg)
    return state.get("last_success_date") == datetime.now().strftime("%Y-%m-%d")
