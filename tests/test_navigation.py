import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import Error, Page, TimeoutError

from daka import auth
from daka.browser import Browser
from daka.errors import EXIT_LOGIN_TIMEOUT, EXIT_NETWORK, DakaError
from daka.jsscripts import CAS_FILL_JS


H5 = "https://app.example.test/"
CAS = "https://login.example.test/auth"
UNEXPECTED = "https://other.example.test/"


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.browser = Browser({"h5_base": H5})
        self.page = Mock(spec=Page)
        self.page.is_closed.return_value = False
        self.page.url = "about:blank"
        self.browser.page = self.page

    def test_aborted_navigation_does_not_accept_previous_loaded_document(self):
        self.page.goto.side_effect = Error("net::ERR_ABORTED")
        self.page.wait_for_event.side_effect = TimeoutError("no new top-level document")

        for previous_url in ("about:blank", H5):
            with self.subTest(previous_url=previous_url):
                self.page.url = previous_url
                with self.assertRaises(DakaError) as raised:
                    self.browser.goto(H5)
                self.assertEqual(raised.exception.code, EXIT_NETWORK)

        self.page.wait_for_load_state.assert_not_called()
        self.assertEqual(self.page.remove_listener.call_count, 2)

    def test_interrupted_navigation_accepts_a_loaded_cas_redirect(self):
        self.page.goto.side_effect = Error("interrupted by another navigation")

        def redirect(event, predicate, timeout):
            self.assertEqual(event, "framenavigated")
            self.assertFalse(predicate(Mock(url=CAS)))  # iframe
            self.page.main_frame.url = UNEXPECTED
            self.assertFalse(predicate(self.page.main_frame))
            self.page.url = self.page.main_frame.url = CAS
            self.assertTrue(predicate(self.page.main_frame))
            return self.page.main_frame

        self.page.wait_for_event.side_effect = redirect
        self.browser.goto(H5, redirect_urls=(CAS,))

        self.assertEqual(self.page.wait_for_load_state.call_args.args, ("domcontentloaded",))
        self.assertTrue(self.browser.on_origin(CAS))
        self.page.remove_listener.assert_called_once()

    def test_committed_redirect_with_load_timeout_is_a_navigation_failure(self):
        def start_redirect(*args, **kwargs):
            self.page.url = self.page.main_frame.url = CAS
            self.page.on.call_args.args[1](self.page.main_frame)
            raise Error("interrupted by another navigation")

        self.page.goto.side_effect = start_redirect
        self.page.wait_for_load_state.side_effect = TimeoutError("document still loading")

        with self.assertRaises(DakaError) as raised:
            self.browser.goto(H5, redirect_urls=(CAS,))

        self.assertEqual(raised.exception.code, EXIT_NETWORK)
        self.page.wait_for_event.assert_not_called()
        self.page.remove_listener.assert_called_once()

    def test_loaded_unexpected_origin_is_a_navigation_failure(self):
        self.page.url = "https://login.example.test.other.example.test/auth"
        with self.assertRaises(DakaError) as raised:
            self.browser.goto(H5, redirect_urls=(CAS,))
        self.assertEqual(raised.exception.code, EXIT_NETWORK)


class AuthOriginTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "h5_base": H5,
            "cas_login_url": CAS,
            "cas_autofill": True,
            "login_timeout_seconds": 10,
            "api_base_qxj": H5.rstrip("/"),
            "dklb_default": "test",
            "username": "test-user",
            "password": "test-password",
        }

    def test_wrong_origin_is_not_a_credential_failure(self):
        browser = Mock(cfg=self.cfg)
        browser.on_origin.return_value = False

        with patch.object(auth, "_STATE", {"valid": True}):
            self.assertFalse(auth.login_is_valid(browser))
            self.assertTrue(auth._STATE["valid"])

        browser.storage.assert_not_called()
        browser.post.assert_not_called()

    def test_navigation_failure_does_not_start_login_recovery(self):
        browser = Mock(cfg=self.cfg)
        browser.goto.side_effect = DakaError(EXIT_NETWORK, "navigation timeout")

        with patch.object(auth, "_STATE", {"valid": True}):
            with self.assertRaises(DakaError) as raised:
                auth.ensure_login(browser)
            self.assertEqual(raised.exception.code, EXIT_NETWORK)
            self.assertTrue(auth._STATE["valid"])

        browser.goto.assert_called_once_with(H5, redirect_urls=(CAS,))
        browser.storage.assert_not_called()
        browser.eval_js.assert_not_called()

    def test_cas_redirect_reuses_page_and_scopes_password_fill_to_cas(self):
        browser = Mock(cfg=self.cfg)
        browser.on_origin.side_effect = lambda url: url == CAS
        browser.eval_js.side_effect = [
            {"ok": True, "needCaptcha": False}, {"ok": True}, "", {"value": ""},
        ]

        with patch.object(auth.time, "sleep"), patch.object(auth, "_wait_for_token", return_value=True):
            auth.ensure_login(browser)

        browser.goto.assert_called_once_with(H5, redirect_urls=(CAS,))
        fill = browser.eval_js.call_args_list[0]
        self.assertEqual(fill.args, (CAS_FILL_JS, {"username": "test-user", "password": "test-password"}))
        self.assertEqual(fill.kwargs, {"origin_url": CAS})
        browser.storage.assert_not_called()

    def test_cas_sso_return_waits_for_h5_credentials(self):
        browser = Mock(cfg=self.cfg)
        browser.on_origin.side_effect = lambda url: url == H5

        with patch.object(auth.time, "sleep"), patch.object(auth, "_wait_for_token", return_value=True) as wait:
            self.assertTrue(auth._cas_autofill(browser, self.cfg))

        browser.goto.assert_called_once_with(CAS, redirect_urls=(H5,))
        wait.assert_called_once_with(browser, 60)
        browser.eval_js.assert_not_called()

    def test_manual_login_waits_on_cas_without_reading_cross_origin_storage(self):
        self.cfg["cas_autofill"] = False
        browser = Mock(cfg=self.cfg)
        current_origin = CAS

        def same_origin(url):
            return url == current_origin

        def return_to_app(_):
            nonlocal current_origin
            current_origin = H5

        browser.on_origin.side_effect = same_origin
        browser.storage.return_value = {"token": "dummy-token", "casual": "dummy-key"}
        browser.post.return_value = (200, {"code": 200})
        with patch.object(auth.time, "sleep", side_effect=return_to_app), patch.object(auth, "_STATE", {"valid": None}):
            auth.ensure_login(browser)

        browser.goto.assert_called_once_with(H5, redirect_urls=(CAS,))
        browser.storage.assert_called_once_with()
        browser.post.assert_called_once()


class HeadlessLoginGuardTests(unittest.TestCase):
    """无头实例没有窗口，人工登录无处可点，必须立刻给出可操作提示而不是干等超时。"""

    def setUp(self):
        self.cfg = {
            "h5_base": H5,
            "cas_login_url": CAS,
            "cas_autofill": False,
            "login_timeout_seconds": 10,
            "api_base_qxj": H5.rstrip("/"),
            "dklb_default": "test",
            "username": "",
            "password": "",
            "cdp_url": "http://127.0.0.1:9222",
        }

    def test_headless_instance_fails_fast_instead_of_waiting_for_a_human(self):
        browser = Mock(cfg=self.cfg)
        browser.on_origin.return_value = False

        with patch.object(auth, "_headless_now", return_value=True), \
                patch.object(auth, "_STATE", {"valid": None}), \
                patch.object(auth.time, "sleep") as sleep:
            with self.assertRaises(DakaError) as raised:
                auth.ensure_login(browser)

        self.assertEqual(raised.exception.code, EXIT_LOGIN_TIMEOUT)
        self.assertIn("CSU_EDGE_HEADLESS=false", raised.exception.message)
        sleep.assert_not_called()

    def test_captcha_on_headless_instance_does_not_wait_for_a_human(self):
        cfg = dict(self.cfg, username="test-user", password="test-password")
        browser = Mock(cfg=cfg)
        browser.on_origin.side_effect = lambda url: url == CAS
        browser.eval_js.return_value = {"ok": True, "needCaptcha": True}

        with patch.object(auth, "_headless_now", return_value=True), \
                patch.object(auth.time, "sleep"):
            self.assertFalse(auth._cas_autofill(browser, cfg))

        browser.eval_js.assert_called_once()

    def test_probe_failure_is_treated_as_headed(self):
        # 探测不到（None / 抛错 / 没配 cdp_url）时不能把人工登录流程堵死
        with patch.object(auth, "cdp_is_headless", return_value=None):
            self.assertFalse(auth._headless_now(self.cfg))
        with patch.object(auth, "cdp_is_headless", side_effect=RuntimeError("boom")):
            self.assertFalse(auth._headless_now(self.cfg))
        self.assertFalse(auth._headless_now({"h5_base": H5}))
