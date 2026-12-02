# -*- coding: utf-8 -*-
"""纯接口客户端：不启动、不连接任何浏览器，只用 HTTP 完成登录与打卡。

它实现的方法与 :class:`daka.browser.Browser` 完全同形
(``cfg`` / ``ensure_alive`` / ``goto`` / ``on_origin`` / ``eval_js`` /
``storage`` / ``post``)，因此 ``api.py``、``runner.py`` 里的业务逻辑一行都不用改，
换掉的只是"I/O 通道"。

登录走完整的 CAS 流程（无浏览器）：

    1. GET  CAS 登录页（必须带 ?service=，裸 POST 会 500），取 execution 与
       #pwdEncryptSalt；
    2. 用页面自带的 salt 做 AES-CBC 加密密码（见 crypto.encrypt_cas_password）；
    3. POST 7 个字段的表单 → 302 + Location 里带 ticket；
    4. GET 该 Location → 页面里嵌着 uid / lzc 两个 base64 密文；
    5. POST /basesys/rbac-yh/login-other 用 uid/lzc 换 token，casual 由客户端自生成。

凭据会缓存到 ``cfg["auth_cache_path"]``（默认仓库根 ``daka_auth.json``，已被
.gitignore 忽略），这样 ``plan()`` 与 ``act()`` 两个独立生命周期不会一天登录两次。
"""

import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .crypto import _rnd, des_encrypt, encrypt_cas_password
from .errors import EXIT_NETWORK, DakaError
from .logger import LOG


# 页面里取字段用的正则。CAS 的模板里 name/id 与 value 之间可能夹别的属性，
# 所以统一用非贪婪的 [^>]*? 连接，且引号两种都认。
_RE_EXECUTION = re.compile(r"""name=["']execution["'][^>]*?value=["']([^"']*)["']""")
_RE_SALT = re.compile(r"""id=["']pwdEncryptSalt["'][^>]*?value=["']([^"']*)["']""")
_RE_UID = re.compile(r"""\buid\s*=\s*["']([^"']*)["']""")
_RE_LZC = re.compile(r"""\blzc\s*=\s*["']([^"']*)["']""")
_RE_CAPTCHA_DIV = re.compile(r"""<[^>]*id=["']captchaDiv["'][^>]*>""")
_RE_ERROR = re.compile(
    r"""<[^>]*(?:id=["'](?:msg|showErrorTip)["']|class=["'][^"']*auth_error[^"']*["'])[^>]*>(.*?)</""",
    re.S,
)
# 服务端拒绝时，错误提示里出现这些词就说明卡在图形验证码上。
_CAPTCHA_HINTS = ("验证码", "captcha", "CAPTCHA")


def _origin(url):
    """归一化出 scheme://host[:port]，用于和 Browser 的 on_origin 保持同一语义。"""
    parts = urllib.parse.urlsplit(url or "")
    if not parts.scheme or not parts.netloc:
        return ""
    return "%s://%s" % (parts.scheme, parts.netloc)


def _text(raw):
    """把响应体转成文本；CAS 页面是 UTF-8，解不出来就替换掉坏字节而不是抛错。"""
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止自动跟随 3xx：CAS 的 ticket 就在 Location 里，必须自己看。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpClient:
    """与 Browser 同接口的纯 HTTP 客户端。"""

    # auth.ensure_login 用它区分"要不要走人工登录"
    is_browser = False

    def __init__(self, cfg):
        self.cfg = cfg
        self._timeout = int(cfg.get("http_timeout_seconds") or 30)
        self._token = ""
        self._casual = ""
        self._url = ""
        self.last_error = ""
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar)
        )
        self._strict = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar), _NoRedirect
        )
        self._load_cache()

    # ------------------------------------------------------------------ 生命周期
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    # -------------------------------------------------- 与 Browser 同形的方法
    def ensure_alive(self):
        """纯接口没有标签页，永远"活着"。"""

    def goto(self, url, *, redirect_urls=()):
        """记录当前"页面"，供 on_origin 判断；不做任何网络请求。"""
        self._url = url or ""

    def current_url(self):
        return self._url

    def on_origin(self, url):
        expected = _origin(url)
        return bool(expected) and _origin(self._url) == expected

    def eval_js(self, script, arg=None, default=None, *, origin_url=None):
        """没有页面可执行脚本；返回默认值，让调用方按"没拿到"处理。"""
        return default

    def storage(self, retries=5):
        """返回内存里的登录凭据，形状与 Browser.storage 一致。"""
        return {
            "token": self._token,
            "casual": self._casual,
            "authed": "1" if self._token else "",
        }

    def post(self, url, payload, casual):
        """业务接口：DES-ECB 加密报文，请求头与浏览器模式完全一致。"""
        body = des_encrypt(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")), casual
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "deviceType": "4",
            "Authorization": self._token,
            "token": self._token,
            "AppCode": "znzhxgpt",
            "Origin": _origin(self.cfg["h5_base"]),
            "Referer": self.cfg["h5_base"],
        }
        try:
            status, _url, raw, _hdr = self._request(url, body, headers)
        except Exception as e:
            raise DakaError(EXIT_NETWORK, "请求 %s 失败：%s" % (url, e))
        text = _text(raw)
        try:
            data = json.loads(text)
        except ValueError:
            data = {"code": status, "message": text[:200]}
        if not isinstance(data, dict):
            data = {"code": status, "message": text[:200]}
        return status, data

    # ------------------------------------------------------------------ 登录
    def login(self):
        """纯接口登录；成功返回 True，失败返回 False（原因见 last_error）。"""
        username = (self.cfg.get("username") or "").strip()
        password = self.cfg.get("password") or ""
        if not username or not password:
            self.last_error = (
                "未配置账号密码（.env 里的 CSU_USERNAME / CSU_PASSWORD），无法自动登录"
            )
            LOG.info(self.last_error)
            return False
        try:
            return self._login(username, password)
        except DakaError:
            raise
        except Exception as e:                     # 网络/解析异常统一收口
            self.last_error = "自动登录失败：%s" % e
            LOG.warning(self.last_error)
            return False

    def _login(self, username, password):
        cas_url = self.cfg["cas_login_url"]
        if "service=" not in cas_url:
            # 少了 ?service= 时 CAS 会对 POST 直接 500，这里补上
            service = self.cfg.get("cas_service") or ""
            if service:
                cas_url = "%s?service=%s" % (
                    cas_url.split("?")[0],
                    urllib.parse.quote(service, safe=""),
                )
        LOG.info("纯接口模式：开始 CAS 登录")

        status, _url, raw, headers = self._request(cas_url, follow=False)
        location = (headers or {}).get("Location", "") if headers else ""
        if status in (301, 302, 303, 307, 308):
            # 已存在 CAS 会话（CASTGC），直接拿到了 ticket
            LOG.info("CAS 已有会话，直接复用")
            return self._finish(location or _url)

        html = _text(raw)
        execution = _search(_RE_EXECUTION, html)
        salt = _search(_RE_SALT, html)
        if not execution or not salt:
            self.last_error = (
                "CAS 登录页结构变了：没找到 execution 或 pwdEncryptSalt（HTTP %s）" % status
            )
            LOG.warning(self.last_error)
            return False
        # 注意：这里**不**预判图形验证码。CAS 登录页的 #captchaDiv 是常驻 DOM，
        # 显隐由页面 JS 的 captchaSwitch 在运行时决定，静态 HTML 看不出来；
        # 早期按 class 里有没有 hide 判断，导致把本来能登录的账号挡在门外。
        # 唯一可信的信号是服务端的答复，所以直接提交，被拒后再看错误文案。
        form = urllib.parse.urlencode(
            {
                "username": username,
                "password": encrypt_cas_password(password, salt),
                "_eventId": "submit",
                "execution": execution,
                "dllt": "generalLogin",
                "cllt": "userNameLogin",
                "lt": "",
            }
        ).encode("utf-8")
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": cas_url,
            "User-Agent": self.cfg["user_agent"],
            "Origin": _origin(cas_url),
        }
        status, _url, raw, headers = self._request(cas_url, form, headers, follow=False)
        location = (headers or {}).get("Location", "") if headers else ""
        if status not in (301, 302, 303, 307, 308):
            html = _text(raw)
            if _captcha_required(html) and _captcha_error(html):
                # 服务端明确要求验证码（或被拒后页面提示验证码）才走这条，
                # 单纯 DOM 里有 captchaDiv 不算数。
                self.last_error = (
                    "CAS 要求图形验证码，纯接口模式无法自动通过；"
                    "可改用浏览器模式过一次登录：python csu_daka.py --login --browser"
                )
                LOG.warning(self.last_error)
                return False
            self.last_error = "CAS 登录失败：%s" % (_error_text(html) or "HTTP %s" % status)
            LOG.warning(self.last_error)
            return False
        if "ticket=" not in location:
            self.last_error = "CAS 未返回 ticket（Location=%s）" % (location[:120] or "空")
            LOG.warning(self.last_error)
            return False
        LOG.info("CAS 登录成功，已拿到 ticket")
        return self._finish(location)

    def _finish(self, ticket_url):
        """跟 ticket 拿 uid/lzc，再换 token。"""
        status, _url, raw, _hdr = self._request(ticket_url)
        html = _text(raw)
        uid = _search(_RE_UID, html)
        lzc = _search(_RE_LZC, html)
        if not uid or not lzc:
            self.last_error = (
                "拿到 ticket 但业务页里没有 uid/lzc（HTTP %s），无法换取 token" % status
            )
            LOG.warning(self.last_error)
            return False

        casual = _rnd(16)
        body = json.dumps(
            {
                "tyrzpt": "1",
                "channeld": "1",
                "yhzh": urllib.parse.quote(urllib.parse.quote(uid, safe=""), safe=""),
                "lzc": urllib.parse.quote(urllib.parse.quote(lzc, safe=""), safe=""),
                "caasual": casual,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        url = self.cfg["api_base_basesys"] + "/rbac-yh/login-other"
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Origin": _origin(self.cfg["h5_base"]),
            "Referer": self.cfg["h5_base"],
            "User-Agent": self.cfg["user_agent"],
        }
        status, _url, raw, _hdr = self._request(url, body, headers)
        text = _text(raw)
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        token = (data.get("data") or {}).get("token") if isinstance(data, dict) else ""
        if str(data.get("code")) != "200" or not token:
            self.last_error = "换取 token 失败：HTTP %s, code=%s, message=%s" % (
                status,
                data.get("code"),
                data.get("message") or text[:120],
            )
            LOG.warning(self.last_error)
            return False

        self._token = token
        self._casual = casual
        self._url = self.cfg["h5_base"]
        self._save_cache()
        LOG.info("纯接口登录成功（token %d 位）", len(token))
        return True

    # ------------------------------------------------------------------ 请求
    def _request(self, url, data=None, headers=None, follow=True):
        """发一个请求，返回 (status, final_url, body_bytes, headers)。

        4xx/5xx 不抛异常，交给调用方按状态码判断（业务接口的 400 本身就带
        JSON 说明，是"登录态失效"的正常信号）。
        """
        hdrs = {"User-Agent": self.cfg["user_agent"], "Accept": "*/*"}
        hdrs.update(headers or {})
        req = urllib.request.Request(
            url, data=data, headers=hdrs, method="POST" if data is not None else "GET"
        )
        opener = self._opener if follow else self._strict
        try:
            with opener.open(req, timeout=self._timeout) as resp:
                return resp.status, resp.geturl(), resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.geturl() or url, e.read(), dict(e.headers or {})

    # ------------------------------------------------------------------ 缓存
    def _load_cache(self):
        path = self.cfg.get("auth_cache_path") or ""
        if not path or not os.path.isfile(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            LOG.debug("读取登录凭据缓存失败（忽略）：%s", e)
            return
        if not isinstance(data, dict):
            return
        # 换过账号就别复用旧 token 了，否则会拿着别人的凭据去打自己的卡
        if (data.get("username") or "") != (self.cfg.get("username") or "").strip():
            return
        self._token = data.get("token") or ""
        self._casual = data.get("casual") or ""
        self._url = self.cfg["h5_base"]

    def _save_cache(self):
        path = self.cfg.get("auth_cache_path") or ""
        if not path:
            return
        data = {
            "username": (self.cfg.get("username") or "").strip(),
            "token": self._token,
            "casual": self._casual,
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError as e:
            LOG.warning("写入登录凭据缓存失败：%s", e)
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        try:
            os.chmod(path, 0o600)      # Windows 上只影响只读位，POSIX 上是真正的收紧
        except OSError:
            pass


def _search(pattern, text):
    m = pattern.search(text or "")
    return m.group(1).strip() if m else ""


def _captcha_required(html):
    """页面上是否**存在**图形验证码控件。

    只说明"有这个控件"，不代表这次登录真的要求它 —— CAS 的 #captchaDiv 是常驻
    DOM，显隐由页面 JS 的 captchaSwitch 决定，静态 HTML 看不出来。要判断"这次
    要不要验证码"，只能看服务端拒绝时给的理由（见 :func:`_captcha_error`）。
    """
    m = _RE_CAPTCHA_DIV.search(html or "")
    if not m:
        return False
    return "hide" not in m.group(0)


def _captcha_error(html):
    """服务端拒绝的理由里是否提到验证码。

    只看错误提示框里的文字（:func:`_error_text`），不看整页 —— 页面上永远有
    「验证码登录」这个切换标签，用整页判断会一直误判。
    """
    text = _error_text(html)
    if not text:
        return False
    return any(k in text for k in _CAPTCHA_HINTS)


def _error_text(html):
    """从登录失败页里抠出给人看的错误提示。"""
    m = _RE_ERROR.search(html or "")
    if not m:
        return ""
    return re.sub(r"<[^>]+>", "", m.group(1)).strip()[:200]
