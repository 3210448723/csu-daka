# -*- coding: utf-8 -*-
"""打卡业务接口封装（查事项 / 范围校验 / 提交打卡）。"""

import json

from .errors import (ALREADY_PUNCHED_CODES, AUTH_INVALID_CODES, EXIT_LOGIN_TIMEOUT,
                     EXIT_PUNCH_FAILED, DakaError)
from .logger import LOG


def norm_code(value):
    try:
        return int(str(value).strip())
    except Exception:
        return None


def call_api(br, path, payload):
    """带凭据校验的接口调用；casual 从 storage 实时读取。"""
    st = br.storage()
    if not st["token"] or not st["casual"]:
        raise DakaError(EXIT_LOGIN_TIMEOUT, "localStorage 里没有 token/casual，登录态缺失")
    url = br.cfg["api_base_qxj"] + path
    status, data = br.post(url, payload, st["casual"])
    LOG.info("POST %s -> HTTP %s, code=%s, message=%s",
             path, status, data.get("code"), data.get("message"))
    return status, data


def fetch_dkbc(br):
    """查打卡事项。返回 data（dict）。"""
    cfg = br.cfg
    dklb = cfg["dklb_default"]
    status, data = call_api(br, "/qxj-padkglxx/queryKqDkbc", {"paramsData": {"dklb": dklb}})
    code = norm_code(data.get("code"))
    if code in AUTH_INVALID_CODES:
        raise DakaError(EXIT_LOGIN_TIMEOUT, "查打卡事项时登录态失效：code=%s %s"
                        % (data.get("code"), data.get("message")))
    if status != 200 or code != 200:
        raise DakaError(EXIT_PUNCH_FAILED, "查打卡事项失败：HTTP %s code=%s %s"
                        % (status, data.get("code"), data.get("message")))
    item = data.get("data")
    if not item:
        raise DakaError(EXIT_PUNCH_FAILED, "当前没有打卡事项（data 为空）")
    # 实习/离校类别要用 LX 再查一次，拿到对应的打卡事项
    if str(item.get("lx")) == "2" and dklb != "LX":
        status2, data2 = call_api(br, "/qxj-padkglxx/queryKqDkbc", {"paramsData": {"dklb": "LX"}})
        if norm_code(data2.get("code")) == 200 and data2.get("data"):
            item = data2["data"]
    return item


def check_range(br, item):
    """lx=="2" 时校验坐标是否在打卡范围。"""
    if str(item.get("lx")) != "2":
        return True, ""
    cfg = br.cfg
    status, data = call_api(br, "/qxj-padkglxx/jcqqwzsjsfndk", {
        "paramsData": {
            "jd": cfg["longitude"],
            "wd": cfg["latitude"],
            "dklb": "LX",
        }
    })
    payload = data.get("data") or {}
    if norm_code(data.get("code")) != 200:
        return False, "范围校验接口异常：%s %s" % (data.get("code"), data.get("message"))
    can = bool(payload.get("canDk")) or bool(payload.get("bxwz"))
    msg = payload.get("msg") or ""
    if not can and not msg:
        yx = payload.get("yxMc") or ""
        msg = "当前不在打卡范围%s" % ("【%s】" % yx if yx else "")
    return can, msg


def do_punch(br, item):
    """提交打卡。返回 (ok, msg, already)：already 表示服务端说今天已经打过了。"""
    cfg = br.cfg
    status, data = call_api(br, "/qxj-padkglxx/xspadk", {
        "jd": cfg["longitude"],
        "wd": cfg["latitude"],
        "dkbc": item.get("dkbc") or "",
        "dkdz": cfg["dkdz"],
    })
    code = norm_code(data.get("code"))
    if code in AUTH_INVALID_CODES:
        raise DakaError(EXIT_LOGIN_TIMEOUT, "打卡时登录态失效：code=%s %s"
                        % (data.get("code"), data.get("message")))
    if status == 200 and code == 200:
        return True, data.get("message") or "ok", False
    if code in ALREADY_PUNCHED_CODES:
        # 服务端认为今天已打过卡：不是失败，重试只会反复拿到同一句答复。
        LOG.info("服务端提示今日已打卡：code=%s %s", data.get("code"), data.get("message"))
        return True, data.get("message") or "今日已打卡", True
    msg = "%s %s" % (data.get("code"), data.get("message"))
    LOG.error("打卡失败：HTTP %s code=%s message=%s", status, data.get("code"), data.get("message"))
    return False, msg, False
