# -*- coding: utf-8 -*-
"""通过 CDP 附着到本机 Edge，管理本程序自建的标签页。"""

import json
import time

from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

from .crypto import des_encrypt
from .edge import cdp_port, ensure_edge
from .errors import EXIT_CDP_FAILED, EXIT_NETWORK, EXIT_PAGE_CLOSED, DakaError
from .jsscripts import JS_FETCH, UA_OVERRIDE_JS
from .logger import LOG


def _origin(url):
    """以浏览器的 HTTP(S) origin 格式返回协议、主机和非默认端口。"""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return ""
        hostname = parts.hostname
        if ":" in hostname:
            hostname = f"[{hostname}]"
        default_port = 443 if parts.scheme == "https" else 80
        port = f":{parts.port}" if parts.port not in (None, default_port) else ""
        return f"{parts.scheme}://{hostname}{port}"
    except ValueError:
        return ""


class Browser:
    """附着到本机 Edge，管理一个受控标签页。"""

    # 打在 window.name 上的标记：只用来识别"本程序遗留的页面"，绝不认领用户自己开的页
    PAGE_MARK = "csu_daka_worker"

    def __init__(self, cfg):
        self.cfg = cfg
        self.pw = None
        self.browser = None
        self.ctx = None
        self.page = None
        # 只关闭"本程序自己新建"的标签页，用户原有的页面一律不动
        self._own_page = False
        # 本次自己拉起的实例（持有 job object / 进程组这类"直接身份"）；
        # 附着到用户已有实例时为 None，退出时绝不能关它
        self._process = None

    def _reap_stale_pages(self):
        """清理上次异常退出（强杀 / 断电）遗留的、带本程序标记的页面。"""
        reaped = 0
        try:
            pages = list(self.ctx.pages)
        except Exception:
            return 0
        for pg in pages:
            try:
                if pg.is_closed():
                    continue
                url = pg.url or ""
            except Exception:
                continue
            # 扩展页 / 浏览器内部页不可能是我们的工作页，跳过（也避免 evaluate 卡在特权页上）
            if url.startswith(("chrome-extension://", "chrome://", "edge://", "devtools://", "about:devtools")):
                continue
            try:
                name = pg.evaluate("() => window.name || ''")
            except Exception:
                # 页面正在跳转或已崩溃，跳过（下次再收）
                continue
            if name != self.PAGE_MARK:
                continue          # 不是本程序建的，一律不碰
            try:
                pg.close()
                reaped += 1
            except Exception:
                pass
        if reaped:
            LOG.info("已回收 %d 个上次遗留的工作标签页", reaped)
        return reaped

    def __enter__(self):
        # 先确保 Edge 开着调试端口（必要时按 .env 配置自动拉起），再附着。
        # ensure_edge 只在「本次由自己拉起」时返回 (EdgeProcess, endpoint)；
        # 返回 None 表示附着到了已有实例（可能是用户自己开着的），退出时不能关它。
        launched = ensure_edge(self.cfg)
        endpoint = self.cfg["cdp_url"]
        if launched:
            self._process, endpoint = launched
        try:
            self.pw = sync_playwright().start()
            self.browser = self.pw.chromium.connect_over_cdp(endpoint)
        except Exception as e:
            self._abort()
            raise DakaError(
                EXIT_CDP_FAILED,
                "连不上 Edge 的 CDP 端口 %s（请确认 Edge 已用 --remote-debugging-port=%s 启动）：%s"
                % (self.cfg["cdp_url"], cdp_port(self.cfg["cdp_url"]) or 9222, e),
            )
        try:
            ctxs = self.browser.contexts
            if not ctxs:
                raise DakaError(EXIT_CDP_FAILED, "CDP 已连接但没有任何浏览器上下文")
            self.ctx = ctxs[0]
            # 先收掉上次异常退出遗留的自家页面，避免多日累积
            self._reap_stale_pages()
            # 每次运行都新建自己的标签页，退出时销毁；不复用、也不触碰用户已有的页面
            self.page = self.ctx.new_page()
            self._own_page = True
            self.page.add_init_script(UA_OVERRIDE_JS % json.dumps(self.cfg["user_agent"]))
            # 打标记，供下次启动时识别"本程序遗留页"
            self.page.add_init_script(
                "window.name = %s;" % json.dumps(self.PAGE_MARK)
            )
        except BaseException:
            # 启动成功但初始化失败时同样要把本次拉起的实例收干净，否则留下孤儿进程
            self._abort()
            raise
        LOG.info("已附着到 Edge（%s），新建工作标签页（用完即关，不常驻）", self.cfg["cdp_url"])
        return self

    def _abort(self):
        """初始化中途失败：把已经拿到的资源全部收掉，不再向外抛错。"""
        try:
            self.__exit__(None, None, None)
        except Exception:
            pass

    def _close_launched(self):
        """关掉本次自己拉起的实例（用完就丢）；附着到已有实例时什么都不做。

        优先走 CDP ``Browser.close``：这是浏览器的正常退出路径，Chromium 会自己
        把 cookie / localStorage 落盘。只有它迟迟不退时才回收进程，而且必须按
        「本次启动的直接身份」（job object / 进程组）来回收——不能按端口反查 PID，
        端口会被别的进程接手，那样会误杀无关进程。
        """
        process = self._process
        if process is None:
            return
        self._process = None
        try:
            if not self.cfg.get("edge_close_when_done", True):
                return
            sent = False
            try:
                session = self.browser.new_browser_cdp_session()
                session.send("Browser.close")
                sent = True
            except Exception as e:
                LOG.debug("CDP 关闭浏览器失败，改为按进程回收：%s", e)
            if process.wait(8.0):
                LOG.info("本次拉起的 Edge 已关闭（不常驻%s）",
                         "，无头" if self.cfg.get("edge_headless", True) else "")
                return
            LOG.warning("Edge 未在 8 秒内自行退出（CDP 关闭已发送=%s），按本次启动的进程身份回收", sent)
            if process.stop():
                LOG.info("本次拉起的 Edge 已强制回收")
            else:
                LOG.warning("强制回收后 Edge 仍未退出，请手工检查是否有残留进程")
        finally:
            try:
                process.release()
            except Exception:
                pass

    def __exit__(self, exc_type, exc, tb):
        # 只关自己建的那个页面；用户自己开的标签页不受影响
        if self._own_page:
            self._own_page = False
            try:
                if self.page and not self.page.is_closed():
                    self.page.close()
                    LOG.debug("已关闭本程序的工作标签页")
            except Exception:
                pass
        # 自己拉起的实例用完就丢（附着的用户实例不碰）
        try:
            self._close_launched()
        except Exception as e:
            LOG.warning("回收本次拉起的 Edge 失败：%s", e)
        try:
            if self.browser:
                self.browser.close()      # 断开连接（CDP 附着时不会杀浏览器）
        except Exception:
            pass
        try:
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        self.page = None
        self.ctx = None
        self.browser = None
        self.pw = None
        return False

    # ---- 基础动作 ----

    def ensure_alive(self):
        if self.page is None or self.page.is_closed():
            raise DakaError(EXIT_PAGE_CLOSED, "工作标签页已被关闭")

    def goto(self, url, *, redirect_urls=()):
        """打开页面，允许跳转到调用方指定的站点。"""
        self.ensure_alive()
        origins = {_origin(candidate) for candidate in (url, *redirect_urls)} - {""}
        navigated = False

        def expected_navigation(frame):
            return frame == self.page.main_frame and _origin(frame.url) in origins

        def note_navigation(frame):
            nonlocal navigated
            if expected_navigation(frame):
                navigated = True

        self.page.on("framenavigated", note_navigation)
        try:
            try:
                self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except PlaywrightError as exc:
                if not any(marker in str(exc) for marker in (
                    "interrupted by another navigation", "net::ERR_ABORTED",
                )):
                    raise
                LOG.debug("导航中断，等待预期页面加载")
                deadline = time.monotonic() + 15
                # 旧页面可能已经触发 DOMContentLoaded，先确认本次主框架发生过跳转。
                if not navigated or _origin(self.current_url()) not in origins:
                    self.page.wait_for_event(
                        "framenavigated", predicate=expected_navigation, timeout=15000,
                    )
                self.page.wait_for_load_state(
                    "domcontentloaded", timeout=max(1, int((deadline - time.monotonic()) * 1000)),
                )
            if _origin(self.current_url()) not in origins:
                raise DakaError(EXIT_NETWORK, "打开页面后未到达预期站点：%s" % url)
        except PlaywrightError as exc:
            self.ensure_alive()
            raise DakaError(EXIT_NETWORK, "打开页面失败 %s：%s" % (url, exc)) from exc
        finally:
            self.page.remove_listener("framenavigated", note_navigation)

    def on_origin(self, url):
        """当前页面是否与目标 URL 同源。"""
        expected = _origin(url)
        return bool(expected) and _origin(self.current_url()) == expected

    def eval_js(self, script, arg=None, default=None, *, origin_url=None):
        """执行页面 JS。指定站点时，在脚本运行前核对当前文档的源。"""
        self.ensure_alive()
        if origin_url is not None:
            script = f"({{origin, value}}) => window.origin === origin ? ({script})(value) : null"
            arg = {"origin": _origin(origin_url), "value": arg}
        try:
            result = self.page.evaluate(script, arg) if arg is not None else self.page.evaluate(script)
            return default if origin_url is not None and result is None else result
        except Exception as e:
            LOG.debug("执行页面脚本失败（页面可能正在跳转）：%s", e)
            return default

    def current_url(self):
        try:
            return self.page.url if self.page else ""
        except Exception:
            return ""

    def storage(self, retries=5):
        """读取 localStorage。页面跳转期间执行上下文会被销毁，属瞬时错误，重试。"""
        self.ensure_alive()
        last = None
        for i in range(retries):
            if i:
                time.sleep(0.5)
            try:
                state = self.page.evaluate(
                    """(origin) => window.origin === origin ? ({
                        token: localStorage.getItem('token') || '',
                        casual: localStorage.getItem('casual') || '',
                        authed: localStorage.getItem('H5_AUTHED') || ''
                    }) : null""",
                    _origin(self.cfg["h5_base"]),
                )
            except Exception as e:
                last = e
                text = str(e)
                transient = (
                    "Execution context was destroyed" in text
                    or "Cannot find context" in text
                    or "navigating" in text
                    or "Target closed" in text
                )
                if not transient:
                    break
                self.ensure_alive()
            else:
                if state is None:
                    raise DakaError(EXIT_NETWORK, "页面已离开 H5 站点，无法读取登录凭据")
                return state
        raise DakaError(EXIT_PAGE_CLOSED, "读取 localStorage 失败：%s" % last)

    def post(self, url, payload, casual):
        """DES 加密后从页面上下文发 POST，返回 (status, dict)。"""
        self.ensure_alive()
        body = des_encrypt(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), casual)
        try:
            res = self.page.evaluate(JS_FETCH, {
                "url": url, "body": body, "origin": _origin(self.cfg["h5_base"]),
            })
        except Exception as e:
            raise DakaError(EXIT_NETWORK, "请求 %s 失败：%s" % (url, e))
        status = res.get("status")
        text = res.get("text") or ""
        try:
            data = json.loads(text)
        except Exception:
            data = {"code": status, "message": text[:200]}
        if not isinstance(data, dict):
            data = {"code": status, "message": str(data)[:200]}
        return status, data
