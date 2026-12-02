import unittest
from unittest.mock import MagicMock, patch

from daka import browser as browser_mod
from daka import edge
from daka.browser import Browser


def make_process(graceful=True, stop_result=True):
    """伪造一个 EdgeProcess：wait() 表示"是否已自行退出"，stop() 表示"强制回收是否成功"。"""
    process = MagicMock()
    process.wait.return_value = graceful
    process.stop.return_value = stop_result
    return process


def make_browser(launched=True, close_when_done=True, headless=True, process=None):
    cfg = {
        "cdp_url": "http://127.0.0.1:9222",
        "edge_close_when_done": close_when_done,
        "edge_headless": headless,
    }
    br = Browser(cfg)
    # 只有"本次自己拉起"时才有直接身份（job object / 进程组）；附着已有实例时为 None
    br._process = process if process is not None else (make_process() if launched else None)
    br.browser = MagicMock()
    return br


class CloseLaunchedTests(unittest.TestCase):
    def test_attached_instance_is_never_closed(self):
        br = make_browser(launched=False)
        br._close_launched()
        br.browser.new_browser_cdp_session.assert_not_called()

    def test_close_can_be_disabled_by_config(self):
        process = make_process()
        br = make_browser(close_when_done=False, process=process)
        br._close_launched()
        br.browser.new_browser_cdp_session.assert_not_called()
        process.wait.assert_not_called()
        process.stop.assert_not_called()
        # 句柄仍要归还，否则多日运行会泄漏
        process.release.assert_called_once()

    def test_launched_instance_is_closed_via_cdp_and_not_killed(self):
        process = make_process(graceful=True)
        br = make_browser(process=process)
        br._close_launched()
        session = br.browser.new_browser_cdp_session.return_value
        session.send.assert_called_once_with("Browser.close")
        process.wait.assert_called_once()
        process.stop.assert_not_called()
        process.release.assert_called_once()
        # 关闭成功后不重复处理同一个实例
        self.assertIsNone(br._process)

    def test_process_is_reclaimed_when_graceful_close_does_not_exit(self):
        process = make_process(graceful=False)
        br = make_browser(process=process)
        br._close_launched()
        process.stop.assert_called_once()
        process.release.assert_called_once()

    def test_process_is_reclaimed_when_cdp_session_fails(self):
        process = make_process(graceful=False)
        br = make_browser(process=process)
        br.browser.new_browser_cdp_session.side_effect = RuntimeError("no session")
        br._close_launched()
        process.stop.assert_called_once()
        process.release.assert_called_once()

    def test_reclaim_never_looks_up_process_by_port(self):
        """回收只能凭"本次启动的直接身份"，绝不能按端口反查 PID（端口会被复用）。"""
        self.assertFalse(hasattr(browser_mod, "kill_by_port"))
        self.assertFalse(hasattr(browser_mod, "wait_cdp_down"))
        self.assertFalse(hasattr(edge, "kill_by_port"))

    def test_failed_reclaim_still_releases_handles(self):
        process = make_process(graceful=False, stop_result=False)
        br = make_browser(process=process)
        br._close_launched()
        process.release.assert_called_once()


class InitCleanupTests(unittest.TestCase):
    """拉起 Edge 之后初始化失败，必须把实例收干净，不能留孤儿进程。"""

    def _run_enter(self, fail_at):
        cfg = {
            "cdp_url": "http://127.0.0.1:9222",
            "edge_close_when_done": True,
            "edge_headless": True,
            "user_agent": "UA",
        }
        process = make_process(graceful=False)
        br = Browser(cfg)
        pw = MagicMock()
        browser = MagicMock()
        if fail_at == "connect":
            pw.chromium.connect_over_cdp.side_effect = RuntimeError("boom")
        else:
            browser.contexts = [MagicMock()]
            if fail_at == "no_contexts":
                browser.contexts = []
            elif fail_at == "new_page":
                browser.contexts[0].new_page.side_effect = RuntimeError("boom")
            elif fail_at == "init_script":
                page = browser.contexts[0].new_page.return_value
                page.add_init_script.side_effect = RuntimeError("boom")
        with patch.object(browser_mod, "ensure_edge", return_value=(process, "ws://127.0.0.1:9222/devtools/browser/x")), \
                patch.object(browser_mod, "sync_playwright") as sp:
            sp.return_value.start.return_value = pw
            pw.chromium.connect_over_cdp.return_value = browser
            with self.assertRaises(Exception):
                br.__enter__()
        # 无论失败在哪一步，本次拉起的实例都必须被回收并归还句柄
        process.release.assert_called_once()
        self.assertIsNone(br._process)
        return process

    def test_cleanup_when_cdp_connect_fails(self):
        process = self._run_enter("connect")
        process.stop.assert_called_once()

    def test_cleanup_when_no_contexts(self):
        process = self._run_enter("no_contexts")
        process.stop.assert_called_once()

    def test_cleanup_when_new_page_fails(self):
        process = self._run_enter("new_page")
        process.stop.assert_called_once()

    def test_cleanup_when_init_script_fails(self):
        process = self._run_enter("init_script")
        process.stop.assert_called_once()


class CdpPortHelpersTests(unittest.TestCase):
    def test_owner_pid_is_parsed_from_netstat(self):
        # netstat 在 CREATE_NO_WINDOW 下输出 CP936 字节流，必须按 bytes 解析
        sample = (
            b"  TCP    127.0.0.1:9222         0.0.0.0:0              LISTENING       2468\r\n"
            b"  TCP    127.0.0.1:9223         0.0.0.0:0              LISTENING       9999\r\n"
        )
        fake = MagicMock(stdout=sample, returncode=0)
        with patch.object(edge, "_is_windows", return_value=True), \
                patch.object(edge.subprocess, "run", return_value=fake):
            self.assertEqual(edge.cdp_owner_pid("http://127.0.0.1:9222"), 2468)
            self.assertEqual(edge.cdp_owner_pid("http://127.0.0.1:9333"), None)

    def test_owner_pid_survives_cp936_output(self):
        """含中文表头（CP936 字节）时也不能抛 UnicodeDecodeError。"""
        sample = (
            "  TCP    127.0.0.1:9222         0.0.0.0:0              LISTENING       2468\r\n"
            "  活动连接\r\n"
        ).encode("cp936")
        fake = MagicMock(stdout=sample, returncode=0)
        with patch.object(edge, "_is_windows", return_value=True), \
                patch.object(edge.subprocess, "run", return_value=fake):
            self.assertEqual(edge.cdp_owner_pid("http://127.0.0.1:9222"), 2468)

    def test_owner_pid_is_none_when_port_has_many_owners(self):
        sample = (
            b"  TCP    127.0.0.1:9222         0.0.0.0:0              LISTENING       2468\r\n"
            b"  TCP    127.0.0.1:9222         0.0.0.0:0              LISTENING       3579\r\n"
        )
        fake = MagicMock(stdout=sample, returncode=0)
        with patch.object(edge, "_is_windows", return_value=True), \
                patch.object(edge.subprocess, "run", return_value=fake):
            self.assertIsNone(edge.cdp_owner_pid("http://127.0.0.1:9222"))


if __name__ == "__main__":
    unittest.main()
