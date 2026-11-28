# -*- coding: utf-8 -*-
"""登录态校验与（半）自动登录。

登录策略（三级回落）：
    1. 已有有效登录态（localStorage 里有 token + casual，且接口返回 200）→ 直接返回；
    2. 配置了账号密码 → 直接打开 CAS 页自动填充并提交；图形验证码需要人工填一次，
       脚本检测到验证码填好后会自动点【登录】；
    3. 没配账号密码 / 自动填充失败 → 回落到原有的"人工点统一身份认证登录"流程。
"""

import time

from .api import norm_code
from .errors import EXIT_LOGIN_TIMEOUT, DakaError
from .jsscripts import CAS_CAPTCHA_STATE_JS, CAS_ERROR_JS, CAS_FILL_JS, CAS_SUBMIT_JS
from .logger import LOG


# 上一次探测到的登录态，用来把"有效 -> 无效"的翻转只告警一次，
# 避免常驻保活时每分钟刷一条 warning。
_STATE = {"valid": None}


def login_is_valid(br):
    """探测登录态：code==200 才算有效。"""
    try:
        st = br.storage()
        if not st["token"] or not st["casual"]:
            _note_invalid("本地没有 token / casual")
            return False
        status, data = br.post(
            br.cfg["api_base_qxj"] + "/qxj-padkglxx/queryKqDkbc",
            {"paramsData": {"dklb": br.cfg["dklb_default"]}},
            st["casual"],
        )
    except DakaError as e:
        _note_invalid("探测请求异常：%s" % e.message)
        return False
    code = norm_code(data.get("code"))
    if status == 200 and code == 200:
        if _STATE["valid"] is False:
            LOG.info("登录态已恢复")
        _STATE["valid"] = True
        return True
    _note_invalid("HTTP %s, code=%s, message=%s" % (status, data.get("code"), data.get("message")))
    return False


def _note_invalid(reason):
    """登录态无效：只在"有效 -> 无效"翻转的那一次打 warning，其余降为 debug。"""
    if _STATE["valid"] is False:
        LOG.debug("登录态仍然无效：%s", reason)
    else:
        LOG.warning("登录态无效（%s），需要重新登录", reason)
    _STATE["valid"] = False


def _wait_for_token(br, timeout):
    """轮询等待 localStorage 出现有效 token，成功返回 True。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        br.ensure_alive()
        time.sleep(2)
        try:
            st = br.storage()
        except DakaError:
            continue          # 页面正在跳转，读不到不算失败
        if st and st["token"] and st["casual"] and login_is_valid(br):
            return True
    return False


def _cas_autofill(br, cfg):
    """打开 CAS 页自动填账号密码并提交；成功返回 True。"""
    username = (cfg.get("username") or "").strip()
    password = cfg.get("password") or ""
    if not username or not password:
        LOG.info("未配置账号密码（.env 里的 CSU_USERNAME / CSU_PASSWORD），跳过自动填充")
        return False

    LOG.info("尝试自动填充 CAS 登录表单……")
    try:
        br.goto(cfg["cas_login_url"])
    except DakaError as e:
        LOG.warning("打开 CAS 登录页失败：%s", e.message)
        return False

    # CAS 侧可能还留着 SSO 会话：带 service= 打开会被直接签票跳回业务系统，
    # 此时页面上根本没有登录表单，属于「可复用会话」而非失败。
    time.sleep(2)
    url = br.current_url() or ""
    if "ca.csu.edu.cn" not in url:
        LOG.info("CAS 已有会话，页面已跳转回业务系统（%s）", url[:80])
        if _wait_for_token(br, 60):
            LOG.info("自动登录成功（复用 CAS 会话）")
            return True
        LOG.warning("CAS 跳转后仍未拿到登录凭据，回落到手工登录")
        return False

    res = br.eval_js(CAS_FILL_JS, {"username": username, "password": password}, default=None)
    if not res or not res.get("ok"):
        LOG.warning("自动填充失败（页面结构可能变了，reason=%s），回落到手工登录",
                    res.get("reason") if res else "unknown")
        return False
    LOG.info("已填入账号（%s），密码长度 %s", res.get("username"), res.get("pwdLen"))

    if res.get("needCaptcha"):
        LOG.warning("=" * 70)
        LOG.warning("CAS 需要图形验证码：请在弹出的 Edge 页面里手动填入验证码。")
        LOG.warning("脚本检测到你填好后会自动点【登录】，无需其他操作。")
        LOG.warning("=" * 70)
        deadline = time.time() + cfg["login_timeout_seconds"]
        filled = False
        while time.time() < deadline:
            br.ensure_alive()
            time.sleep(1)
            st = br.eval_js(CAS_CAPTCHA_STATE_JS, default=None) or {}
            if st.get("value"):
                filled = True
                break
        if not filled:
            LOG.warning("等待验证码超时，回落到手工登录")
            return False
        LOG.info("检测到验证码已填写，提交登录……")
    else:
        LOG.info("页面未要求验证码，直接提交登录……")

    br.eval_js(CAS_SUBMIT_JS, default=None)

    # 提交后先看有没有报错，再等 token 出现
    for _ in range(5):
        time.sleep(2)
        err = br.eval_js(CAS_ERROR_JS, default="")
        if err:
            LOG.warning("CAS 返回提示：%s", err)
            return False
        st = br.eval_js(CAS_CAPTCHA_STATE_JS, default=None) or {}
        if st.get("value") == "":
            break             # 验证码框已被清空，说明表单已提交成功
    if _wait_for_token(br, 60):
        LOG.info("自动登录成功")
        return True
    LOG.warning("自动登录未拿到登录凭据，回落到手工登录")
    return False


def ensure_login(br, interactive=True):
    """确保拿到有效登录态；无效时先试自动登录，再回落人工过一次 CAS 验证码。"""
    cfg = br.cfg
    br.goto(cfg["h5_base"])
    if login_is_valid(br):
        LOG.info("登录态有效（token 已存在且接口返回 200）")
        return

    if not interactive:
        raise DakaError(EXIT_LOGIN_TIMEOUT, "登录态无效且当前不允许交互式登录")

    if cfg.get("cas_autofill") and _cas_autofill(br, cfg):
        return

    login_url = cfg["h5_base"] + "#/pages/login/entry"
    LOG.warning("=" * 70)
    LOG.warning("需要人工登录一次。")
    LOG.warning("请在 Edge 标签页里点【统一身份认证登录】，输入账号密码并完成验证码。")
    LOG.warning("登录成功后脚本会自动继续，无需关闭页面。")
    LOG.warning("页面：%s", login_url)
    LOG.warning("=" * 70)
    br.goto(login_url)

    deadline = time.time() + cfg["login_timeout_seconds"]
    next_notice = time.time() + 60          # 每分钟提示一次，但不延长总超时
    while time.time() < deadline:
        br.ensure_alive()
        time.sleep(2)
        try:
            st = br.storage()
        except DakaError as e:
            # 用户可能正在点登录/页面正在跳转，读不到凭据不算失败，继续等
            LOG.debug("读取登录凭据失败（页面可能正在跳转）：%s", e.message)
            st = None
        if st and st["token"] and st["casual"]:
            LOG.info("检测到登录凭据，校验接口……")
            try:
                if login_is_valid(br):
                    LOG.info("登录成功，继续执行")
                    return
            except DakaError as e:
                LOG.debug("校验登录态失败（页面可能正在跳转）：%s", e.message)
        if time.time() >= next_notice:
            LOG.info("仍在等待人工登录……（剩余 %d 秒）", int(deadline - time.time()))
            next_notice += 60
    raise DakaError(EXIT_LOGIN_TIMEOUT, "等待人工登录超时（%d 秒）" % cfg["login_timeout_seconds"])
