# -*- coding: utf-8 -*-
"""登录态校验与（半）自动登录。

登录策略（三级回落）：
    1. 已有有效登录态（localStorage 里有 token + casual，且接口返回 200）→ 直接返回；
    2. 配置了账号密码 → 自动登录：
       - 纯接口模式（默认）：直接走 CAS 的 HTTP 流程，零浏览器；
       - 浏览器模式（--browser）：打开 CAS 页自动填充并提交，图形验证码需人工填一次；
    3. 没配账号密码 / 自动登录失败 → 回落到原有的"人工点统一身份认证登录"流程
       （仅浏览器模式可用；纯接口模式直接给出可操作提示）。
"""

import time

from .api import norm_code
from .edge import cdp_is_headless
from .errors import EXIT_LOGIN_TIMEOUT, DakaError
from .jsscripts import CAS_CAPTCHA_STATE_JS, CAS_ERROR_JS, CAS_FILL_JS, CAS_SUBMIT_JS
from .logger import LOG


# 无头实例没有窗口，人工登录（输密码、填验证码）根本无处可点。
_HEADLESS_HINT = (
    "当前 Edge 是无头实例（没有窗口），无法手动输入账号密码或验证码。"
    "请先在 .env 里设置 CSU_EDGE_HEADLESS=false，再运行 python csu_daka.py --login 完成一次登录；"
    "登录凭据存在 Edge 用户目录里，之后的自动打卡可以继续用无头模式。"
)


# 纯接口模式登录失败时的提示：没有任何浏览器可以人工兜底，只能换模式或改配置。
_HTTP_HINT = (
    "纯接口模式无法完成自动登录。请检查：\n"
    "1) .env 里的 CSU_USERNAME / CSU_PASSWORD 是否正确；\n"
    "2) 该账号是否被要求图形验证码——若是，用浏览器模式登录一次把凭据缓存下来：\n"
    "   python csu_daka.py --login --browser\n"
    "3) 登录成功后 daka_auth.json 会被写入，之后纯接口模式可直接复用。"
)


# 上一次确认的登录状态。登录由有效变为无效时记录一次警告。
_STATE = {"valid": None}


def login_is_valid(br):
    """探测登录态：code==200 才算有效。"""
    if not br.on_origin(br.cfg["h5_base"]):
        return False
    st = br.storage()
    if not st["token"] or not st["casual"]:
        _note_invalid("本地没有 token / casual")
        return False
    status, data = br.post(
        br.cfg["api_base_qxj"] + "/qxj-padkglxx/queryKqDkbc",
        {"paramsData": {"dklb": br.cfg["dklb_default"]}},
        st["casual"],
    )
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


def _poll_login(br):
    """登录页跳转期间暂时无法校验时，下次轮询再试。"""
    try:
        return login_is_valid(br)
    except DakaError as exc:
        LOG.debug("暂时无法校验登录态：%s", exc.message)
        return False


def _wait_for_token(br, timeout):
    """轮询等待服务端确认登录态有效。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        br.ensure_alive()
        time.sleep(2)
        if _poll_login(br):
            return True
    return False


def _headless_now(cfg):
    """探测当前附着的实例是不是无头。

    探不到（或配置里没有 cdp_url）时按有界面处理，不要因为一次探测失败就
    把本来能人工登录的流程堵死。
    """
    cdp_url = cfg.get("cdp_url")
    if not cdp_url:
        return False
    try:
        return cdp_is_headless(cdp_url) is True
    except Exception as e:      # 探测只是提示用的附加信息，不能影响登录主流程
        LOG.debug("探测 Edge 是否无头失败：%s", e)
        return False


def _cas_autofill(br, cfg):
    """打开 CAS 页自动填账号密码并提交；成功返回 True。"""
    username = (cfg.get("username") or "").strip()
    password = cfg.get("password") or ""
    if not username or not password:
        LOG.info("未配置账号密码（.env 里的 CSU_USERNAME / CSU_PASSWORD），跳过自动填充")
        return False

    cas_url = cfg["cas_login_url"]
    LOG.info("尝试自动填充 CAS 登录表单……")
    try:
        if not br.on_origin(cas_url):
            br.goto(cas_url, redirect_urls=(cfg["h5_base"],))
    except DakaError as e:
        LOG.warning("打开 CAS 登录页失败：%s", e.message)
        return False

    time.sleep(2)
    if br.on_origin(cfg["h5_base"]):
        LOG.info("CAS 已跳转回业务系统，检查是否已复用会话")
        if _wait_for_token(br, 60):
            LOG.info("自动登录成功（复用 CAS 会话）")
            return True
        LOG.warning("CAS 跳转后仍未拿到登录凭据，回落到手工登录")
        return False
    if not br.on_origin(cas_url):
        LOG.warning("CAS 未到达预期站点，回落到手工登录")
        return False

    res = br.eval_js(CAS_FILL_JS, {"username": username, "password": password}, origin_url=cas_url)
    if not res or not res.get("ok"):
        LOG.warning("自动填充失败（页面结构可能变了，reason=%s），回落到手工登录",
                    res.get("reason") if res else "unknown")
        return False
    LOG.info("已填入 CAS 登录信息")

    if res.get("needCaptcha"):
        if _headless_now(cfg):
            # 无头实例没有窗口，验证码无处可填，别干等
            LOG.warning("CAS 需要图形验证码，但当前 Edge 是无头实例，无法人工填写")
            return False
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

    br.eval_js(CAS_SUBMIT_JS, origin_url=cas_url)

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
    cas_url = cfg["cas_login_url"]
    br.goto(cfg["h5_base"], redirect_urls=(cas_url,))
    try:
        valid = login_is_valid(br)
    except DakaError:
        # H5 可能在读凭据前发起跳转。确认已经到 CAS 时，继续登录流程。
        if not br.on_origin(cas_url):
            raise
        valid = False
    if valid:
        LOG.info("登录态有效（token 已存在且接口返回 200）")
        return

    if not interactive:
        raise DakaError(EXIT_LOGIN_TIMEOUT, "登录态无效且当前不允许交互式登录")

    if not getattr(br, "is_browser", True):
        # 纯接口模式：没有页面可填，直接走 CAS 的 HTTP 流程
        if br.login():
            return
        reason = getattr(br, "last_error", "") or "自动登录失败"
        LOG.warning("=" * 70)
        for line in _HTTP_HINT.splitlines():
            LOG.warning(line)
        LOG.warning("=" * 70)
        raise DakaError(EXIT_LOGIN_TIMEOUT, reason + "\n" + _HTTP_HINT)

    if cfg.get("cas_autofill") and _cas_autofill(br, cfg):
        return

    if _headless_now(cfg):
        # 无头实例没有窗口，人工登录无处可点，直接给出可操作提示而不是干等超时
        LOG.warning("=" * 70)
        for line in _HEADLESS_HINT.splitlines():
            LOG.warning(line)
        LOG.warning("=" * 70)
        raise DakaError(EXIT_LOGIN_TIMEOUT, _HEADLESS_HINT)

    login_url = cfg["h5_base"] + "#/pages/login/entry"
    LOG.warning("=" * 70)
    LOG.warning("需要人工登录一次。")
    LOG.warning("请在 Edge 标签页里点【统一身份认证登录】，输入账号密码并完成验证码。")
    LOG.warning("登录成功后脚本会自动继续，无需关闭页面。")
    LOG.warning("页面：%s", login_url)
    LOG.warning("=" * 70)
    if not br.on_origin(cas_url):
        br.goto(login_url, redirect_urls=(cas_url,))

    deadline = time.monotonic() + cfg["login_timeout_seconds"]
    next_notice = time.monotonic() + 60
    while time.monotonic() < deadline:
        br.ensure_alive()
        time.sleep(2)
        if _poll_login(br):
            LOG.info("登录成功，继续执行")
            return
        now = time.monotonic()
        if next_notice <= now < deadline:
            LOG.info("仍在等待人工登录……（剩余 %d 秒）", int(deadline - now))
            next_notice += 60
    raise DakaError(EXIT_LOGIN_TIMEOUT, "等待人工登录超时（%d 秒）" % cfg["login_timeout_seconds"])
