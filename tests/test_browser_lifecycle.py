import unittest
from unittest.mock import MagicMock, patch

from daka import edge
from daka.browser import Browser


def make_browser(launched=True, close_when_done=True, headless=True):
    cfg = {
        "cdp_url": "http://127.0.0.1:9222",
        "edge_close_when_done": close_when_done,
        "edge_headless": headless,
    }
    br = Browser(cfg)
    br._launched = launched
    br.browser = MagicMock()
    return br


class CloseLaunchedTests(unittest.TestCase):
    def test_attached_instance_is_never_closed(self):
        br = make_browser(launched=False)
        with patch("daka.browser.wait_cdp_down") as wait, patch("daka.browser.kill_by_port") as kill:
            br._close_launched()
        br.browser.new_browser_cdp_session.assert_not_called()
        wait.assert_not_called()
        kill.assert_not_called()

    def test_close_can_be_disabled_by_config(self):
        br = make_browser(launched=True, close_when_done=False)
        with patch("daka.browser.wait_cdp_down") as wait, patch("daka.browser.kill_by_port") as kill:
            br._close_launched()
        br.browser.new_browser_cdp_session.assert_not_called()
        wait.assert_not_called()
        kill.assert_not_called()

    def test_launched_instance_is_closed_via_cdp_and_not_killed(self):
        br = make_browser()
        with patch("daka.browser.wait_cdp_down", return_value=True) as wait, \
                patch("daka.browser.kill_by_port") as kill:
            br._close_launched()
        session = br.browser.new_browser_cdp_session.return_value
        session.send.assert_called_once_with("Browser.close")
        wait.assert_called_once()
        kill.assert_not_called()

    def test_process_is_reclaimed_when_graceful_close_does_not_exit(self):
        br = make_browser()
        with patch("daka.browser.wait_cdp_down", return_value=False), \
                patch("daka.browser.kill_by_port") as kill:
            br._close_launched()
        kill.assert_called_once_with("http://127.0.0.1:9222")

    def test_process_is_reclaimed_when_cdp_session_fails(self):
        br = make_browser()
        br.browser.new_browser_cdp_session.side_effect = RuntimeError("no session")
        with patch("daka.browser.wait_cdp_down", return_value=False), \
                patch("daka.browser.kill_by_port") as kill:
            br._close_launched()
        kill.assert_called_once()


class CdpPortHelpersTests(unittest.TestCase):
    def test_wait_cdp_down_returns_true_once_port_disappears(self):
        with patch.object(edge, "cdp_alive", side_effect=[True, True, False]):
            self.assertTrue(edge.wait_cdp_down("http://127.0.0.1:9222", timeout=1))

    def test_wait_cdp_down_returns_false_when_port_stays(self):
        with patch.object(edge, "cdp_alive", return_value=True), \
                patch.object(edge.time, "sleep", return_value=None):
            self.assertFalse(edge.wait_cdp_down("http://127.0.0.1:9222", timeout=0))

    def test_owner_pid_is_parsed_from_netstat(self):
        sample = (
            "  TCP    127.0.0.1:9222         0.0.0.0:0              LISTENING       2468\r\n"
            "  TCP    127.0.0.1:9223         0.0.0.0:0              LISTENING       9999\r\n"
        )
        fake = MagicMock(stdout=sample, returncode=0)
        with patch.object(edge, "_is_windows", return_value=True), \
                patch.object(edge.subprocess, "run", return_value=fake):
            self.assertEqual(edge.cdp_owner_pid("http://127.0.0.1:9222"), 2468)
            self.assertEqual(edge.cdp_owner_pid("http://127.0.0.1:9333"), None)


if __name__ == "__main__":
    unittest.main()
