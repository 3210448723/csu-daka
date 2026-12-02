import unittest
from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import call, patch

from daka import cli, runner, timewin
from daka.config import DEFAULT_CONFIG
from daka.errors import EXIT_GATE_BLOCKED, EXIT_LOGIN_TIMEOUT, EXIT_OK, EXIT_SCHEDULE_INVALID, DakaError


class ScheduleValidationTests(unittest.TestCase):
    def test_identical_endpoints_and_exact_time_are_equivalent(self):
        for value in ("21:10", "21:10-21:10"):
            with self.subTest(value=value):
                self.assertEqual(timewin.validate_schedule(value, "20:00-23:30"), [(1270, 1270)])

    def test_cross_midnight_window_and_reserve(self):
        self.assertEqual(timewin.validate_schedule("00:15", "23:50-00:30"), [(15, 15)])
        self.assertEqual(timewin.validate_schedule("23:40-00:15", "23:50-00:30"), [(1440, 1455)])
        for point in ("23:59", "00:20"):
            with self.subTest(point=point), self.assertRaises(DakaError) as err:
                timewin.validate_schedule(point, "23:50-00:30")
            self.assertEqual(err.exception.code, EXIT_SCHEDULE_INVALID)

    def test_invalid_schedule_and_school_window_have_actionable_exit(self):
        for value, school in (("24:01", None), ("21:10", "未知"), ("21:10", "21:00-21:20")):
            with self.subTest(value=value, school=school), self.assertRaises(DakaError) as err:
                timewin.validate_schedule(value, school)
            self.assertEqual(err.exception.code, EXIT_SCHEDULE_INVALID)

    def test_offline_entry_never_enters_operational_runner(self):
        args = ["csu_daka.py", "--validate-schedule", "21:10-21:10", "--school-window", "20:00-23:30", "--loop"]
        with patch.object(cli.sys, "argv", args), patch.object(cli, "setup_logging"), \
                patch.object(cli, "load_config", return_value=DEFAULT_CONFIG), \
                patch.object(cli, "run") as run, patch.object(cli, "run_loop") as loop:
            self.assertEqual(cli.main(), EXIT_OK)
        run.assert_not_called()
        loop.assert_not_called()

    def test_random_time_does_not_include_exclusive_end(self):
        now = datetime(2026, 1, 1, 20, 0)
        with patch.object(timewin.random, "randint", side_effect=lambda low, high: high):
            actual = timewin.pick_punch_time("20:00-20:30", 10, now)
        self.assertEqual(actual, datetime(2026, 1, 1, 20, 19))


class RunnerScheduleTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(DEFAULT_CONFIG, max_retry=1)
        self.args = SimpleNamespace(window="", check=False, login=False, now=False, dry_run=False, no_mail=True)
        self.item = {"dksjfw": "20:00-23:30", "lx": "2", "kdk": True}
        with ExitStack() as patches:
            self.clock = patches.enter_context(patch.object(runner, "datetime"))
            self.clock.now.return_value = datetime(2026, 1, 1, 20, 30)
            self.browser = patches.enter_context(patch.object(runner, "make_client"))
            self.login = patches.enter_context(patch.object(runner, "ensure_login"))
            self.fetch = patches.enter_context(patch.object(runner, "fetch_dkbc", return_value=self.item))
            self.range_check = patches.enter_context(patch.object(runner, "check_range", return_value=(True, "")))
            self.submit = patches.enter_context(patch.object(runner, "do_punch", return_value=(True, "ok", False)))
            self.mark = patches.enter_context(patch.object(runner, "mark_success"))
            self.sleep = patches.enter_context(patch.object(runner, "sleep_until"))
            patches.enter_context(patch.object(runner, "punched_today_locally", return_value=False))
            patches.enter_context(patch.object(runner, "send_mail"))
            patches.enter_context(patch.object(runner.time, "sleep"))
            self.addCleanup(patches.pop_all().close)

    def test_wait_has_no_browser_activity(self):
        session = self.browser.return_value

        def inspect_wait(target):
            self.assertEqual(self.browser.call_count, 1)
            session.__exit__.assert_called_once()
            self.assertEqual(self.login.call_count, 1)
            self.submit.assert_not_called()

        self.sleep.side_effect = inspect_wait
        self.assertEqual(runner.run(self.args, self.cfg), EXIT_OK)
        self.sleep.assert_called_once()
        self.assertEqual(self.login.call_args_list, [call(session.__enter__.return_value, interactive=True)] * 2)
        self.assertEqual(session.__exit__.call_count, 2)
        self.submit.assert_called_once()

    def test_dry_run_combined_with_now_or_loop_never_submits(self):
        self.args.dry_run = True
        self.args.now = True
        self.assertEqual(runner.run(self.args, self.cfg), EXIT_OK)
        self.assertEqual(runner.run_loop(self.args, self.cfg), EXIT_OK)
        self.item["sfydk"] = "1"
        self.assertEqual(runner.run_loop(self.args, self.cfg), EXIT_OK)
        self.submit.assert_not_called()
        self.mark.assert_not_called()
        self.sleep.assert_not_called()

    def test_now_outside_school_window_stops_before_submission(self):
        self.args.now = True
        self.clock.now.return_value = datetime(2026, 1, 1, 23, 20)
        with self.assertRaises(DakaError) as err:
            runner.run(self.args, self.cfg)
        self.assertEqual(err.exception.code, EXIT_GATE_BLOCKED)
        self.range_check.assert_not_called()
        self.submit.assert_not_called()

    def test_now_checks_range_before_submitting(self):
        self.args.now = True
        self.range_check.return_value = (False, "不在范围")
        self.assertEqual(runner.run(self.args, self.cfg), EXIT_GATE_BLOCKED)
        self.range_check.assert_called_once()
        self.submit.assert_not_called()

    def test_configured_range_cannot_extend_school_window(self):
        self.args.window = "19:30-21:00"
        with self.assertRaises(DakaError) as err:
            runner.run_loop(self.args, self.cfg)
        self.assertEqual(err.exception.code, EXIT_SCHEDULE_INVALID)
        self.sleep.assert_not_called()
        self.submit.assert_not_called()

    def test_retry_stops_when_window_closes(self):
        self.submit.return_value = (False, "暂时失败", False)
        self.clock.now.side_effect = [datetime(2026, 1, 1, 20, 49)] * 2 + [datetime(2026, 1, 1, 20, 50)] * 3
        code, _ = runner.punch_now(self.browser, self.cfg, self.args, self.item)
        self.assertEqual(code, EXIT_GATE_BLOCKED)
        self.submit.assert_called_once()

    def test_relogin_rechecks_the_updated_range_eligibility(self):
        self.submit.side_effect = DakaError(EXIT_LOGIN_TIMEOUT, "过期")
        self.range_check.side_effect = [(True, ""), (False, "不在范围")]
        code, _ = runner.punch_now(self.browser, self.cfg, self.args, self.item)
        self.assertEqual(code, EXIT_GATE_BLOCKED)
        self.login.assert_called_once()
        self.fetch.assert_called_once()
        self.submit.assert_called_once()
        self.assertEqual(self.range_check.call_count, 2)
