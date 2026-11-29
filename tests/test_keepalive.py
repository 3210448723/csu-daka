import unittest
from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from daka import runner
from daka.errors import EXIT_NETWORK, EXIT_OK, DakaError


class Clock:
    def __init__(self):
        self.now_at = datetime(2026, 1, 1, 20, 0)

    def now(self):
        return self.now_at

    def sleep_until(self, target):
        self.now_at = target

    def seconds_until(self, target):
        return max(0, (target - self.now_at).total_seconds())


class KeepaliveTests(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "h5_base": "https://app.example.test/",
            "keepalive_interval_seconds": 60,
            "mail_enabled": True,
            "reserve_minutes": 10,
        }
        patches = ExitStack()
        self.addCleanup(patches.close)
        clock = Clock()
        patches.enter_context(patch.multiple(
            runner, datetime=clock, sleep_until=clock.sleep_until, seconds_until=clock.seconds_until,
        ))
        self.real_probe = runner._probe_login
        self.probe = patches.enter_context(patch.object(runner, "_probe_login", return_value=False))
        self.mail = patches.enter_context(patch.object(runner, "send_mail", return_value=True))

    def test_failed_probes_across_backoff_waits_only_alert_once(self):
        # 两次规划之间始终无法登录。每个退避等待只容纳一次探活。
        offline = DakaError(EXIT_NETWORK, "offline")
        args = SimpleNamespace(window=None, no_mail=False)
        plans = [offline, offline, offline, {"action": "check"}]
        with patch.object(runner, "plan", side_effect=plans), patch.object(runner, "_backoff_seconds", return_value=100):
            self.assertEqual(runner.run_loop(args, self.cfg), EXIT_OK)

        self.assertEqual(self.probe.call_count, 3)
        self.mail.assert_called_once()
        self.assertIn("连续失败 2 次", self.mail.call_args.args[2])

    def test_failed_delivery_retries_across_waits_and_stops_after_success(self):
        self.mail.side_effect = [False, True]
        keepalive = runner._KeepaliveStatus()
        runner.sleep_with_keepalive(self.cfg, 160, keepalive=keepalive)
        self.mail.assert_called_once()
        self.assertFalse(keepalive.mail_sent)

        runner.sleep_with_keepalive(self.cfg, 280, keepalive=keepalive)
        self.assertEqual(self.probe.call_count, 6)
        self.assertEqual(self.mail.call_count, 2)
        self.assertTrue(keepalive.mail_sent)

    def test_mail_failures_are_capped_until_login_recovers(self):
        self.mail.return_value = False
        keepalive = runner._KeepaliveStatus()
        runner.sleep_with_keepalive(self.cfg, 400, keepalive=keepalive)
        self.assertEqual(self.probe.call_count, 6)
        self.assertEqual(self.mail.call_count, 3)

        self.probe.side_effect = [True, False, False]
        self.mail.return_value = True
        runner.sleep_with_keepalive(self.cfg, 220, keepalive=keepalive)
        self.assertEqual(self.mail.call_count, 4)
        self.assertIn("连续失败 2 次", self.mail.call_args.args[2])

    def test_successful_plan_login_resets_outage_even_if_business_request_fails(self):
        keepalive = runner._KeepaliveStatus(failures=2, mail_attempts=1, mail_sent=True)
        args = SimpleNamespace(check=False, login=False)
        self.probe.side_effect = [False, False]
        query_failure = DakaError(EXIT_NETWORK, "query failed")
        with ExitStack() as patches:
            patches.enter_context(patch.object(runner, "Browser"))
            patches.enter_context(patch.object(runner, "ensure_login"))
            patches.enter_context(patch.object(runner, "fetch_dkbc", side_effect=query_failure))
            with self.assertRaises(DakaError):
                runner.plan(self.cfg, args, keepalive=keepalive)

        runner.sleep_with_keepalive(self.cfg, 160, keepalive=keepalive)
        self.mail.assert_called_once()
        self.assertIn("连续失败 2 次", self.mail.call_args.args[2])

    def test_disable_auto_login_keeps_alerts_enabled(self):
        self.cfg["keepalive_probe_enabled"] = False
        runner.sleep_with_keepalive(self.cfg, 160)
        self.mail.assert_called_once()

    def test_disable_mail_does_not_retry_delivery(self):
        self.cfg["mail_enabled"] = False
        runner.sleep_with_keepalive(self.cfg, 400)
        self.assertEqual(self.probe.call_count, 6)
        self.mail.assert_not_called()

    def test_probe_uses_short_browser_session_and_respects_auto_login_setting(self):
        self.cfg["keepalive_probe_enabled"] = False
        # 此测试使用真实 _probe_login，其浏览器与登录校验仍由替身提供。
        with patch.object(runner, "Browser") as browser, patch.object(runner, "ensure_login") as login:
            self.assertTrue(self.real_probe(self.cfg))
            session = browser.return_value.__enter__.return_value
            login.assert_called_once_with(session, interactive=False)
            browser.return_value.__exit__.assert_called_once()
