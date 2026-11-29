# -*- coding: utf-8 -*-
"""通过 CDP 附着到本机 Edge，管理本程序自建的标签页。"""

import json
import time

from playwright.sync_api import sync_playwright

from .crypto import des_encrypt
from .edge import cdp_port, ensure_edge
from .errors import EXIT_CDP_FAILED, EXIT_NETWORK, EXIT_PAGE_CLOSED, DakaError
from .jsscripts import JS_FETCH, UA_OVERRIDE_JS
from .logger import LOG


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
        # 先确保 Edge 开着调试端口（必要时按 .env 配置自动拉起），再附着
        ensure_edge(self.cfg)
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.connect_over_cdp(self.cfg["cdp_url"])
        except Exception as e:
            self.pw.stop()
            raise DakaError(
                EXIT_CDP_FAILED,
                "连不上 Edge 的 CDP 端口 %s（请确认 Edge 已用 --remote-debugging-port=%s 启动）：%s"
                % (self.cfg["cdp_url"], cdp_port(self.cfg["cdp_url"]) or 9222, e),
            )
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
        LOG.info("已附着到 Edge（%s），新建工作标签页（用完即关，不常驻）", self.cfg["cdp_url"])
        return self

    def __exit__(self, exc_type, exc, tb):
        # 只关自己建的那个页面；用户自己开的标签页不受影响
        if self._own_page:
            try:
                if self.page and not self.page.is_closed():
                    self.page.close()
                    LOG.debug("已关闭本程序的工作标签页")
            except Exception:
                pass
        try:
            if self.browser:
                self.browser.close()      # 只断开连接，不杀浏览器
        except Exception:
            pass
        try:
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        return False

    # ---- 基础动作 ----

    def ensure_alive(self):
        if self.page is None or self.page.is_closed():
            raise DakaError(EXIT_PAGE_CLOSED, "工作标签页已被关闭")

    def goto(self, url):
        self.ensure_alive()
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            raise DakaError(EXIT_NETWORK, "打开页面失败 %s：%s" % (url, e))

    def eval_js(self, script, arg=None, default=None):
        """在页面里执行一段 JS；页面正在跳转等瞬时错误返回 default 而不是抛异常。"""
        self.ensure_alive()
        try:
            return self.page.evaluate(script, arg) if arg is not None else self.page.evaluate(script)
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
                return self.page.evaluate(
                    """() => ({
                        token: localStorage.getItem('token') || '',
                        casual: localStorage.getItem('casual') || '',
                        authed: localStorage.getItem('H5_AUTHED') || ''
                    })"""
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
        raise DakaError(EXIT_PAGE_CLOSED, "读取 localStorage 失败：%s" % last)

    def post(self, url, payload, casual):
        """DES 加密后从页面上下文发 POST，返回 (status, dict)。"""
        self.ensure_alive()
        body = des_encrypt(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), casual)
        try:
            res = self.page.evaluate(JS_FETCH, {"url": url, "body": body})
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
