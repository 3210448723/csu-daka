import os
import unittest
from unittest.mock import patch

from daka import edge
from daka.config import DEFAULT_CONFIG, apply_env


class LaunchArgsTests(unittest.TestCase):
    def test_headless_flag_is_added_when_enabled(self):
        args = edge.build_launch_args("msedge.exe", "C:/tmp/prof", 9222, headless=True)
        self.assertIn("--headless=new", args)
        self.assertNotIn("--headless", args)

    def test_headless_flag_is_absent_when_disabled(self):
        args = edge.build_launch_args("msedge.exe", "C:/tmp/prof", 9222, headless=False)
        self.assertFalse([a for a in args if a.startswith("--headless")])

    def test_debug_port_and_profile_are_always_present(self):
        for headless in (True, False):
            with self.subTest(headless=headless):
                args = edge.build_launch_args("msedge.exe", "C:/tmp/prof", 9222, headless=headless)
                self.assertIn("--remote-debugging-port=9222", args)
                self.assertIn("--user-data-dir=%s" % os.path.abspath("C:/tmp/prof"), args)
                self.assertIn("--no-first-run", args)
                self.assertIn("--no-default-browser-check", args)

    def test_port_zero_uses_bare_flag_so_chromium_picks_one(self):
        args = edge.build_launch_args("msedge.exe", "C:/tmp/prof", 0, headless=True)
        self.assertIn("--remote-debugging-port", args)
        self.assertFalse([a for a in args if a.startswith("--remote-debugging-port=")])

    def test_portable_flag_precedes_switches(self):
        args = edge.build_launch_args("msedge.exe", "C:/tmp/prof", 9222, with_portable=True)
        self.assertEqual(args[1], "--portable")

    def test_launch_attempts_fall_back_from_headless_to_headed(self):
        seq = edge.launch_attempts({"edge_headless": True}, want_portable=False)
        self.assertEqual(seq, [(False, True), (True, True), (False, False), (True, False)])

    def test_launch_attempts_never_try_headless_when_disabled(self):
        seq = edge.launch_attempts({"edge_headless": False}, want_portable=False)
        self.assertEqual(seq, [(False, False), (True, False)])

    def test_launch_attempts_skip_duplicate_portable_retry(self):
        seq = edge.launch_attempts({"edge_headless": True}, want_portable=True)
        self.assertEqual(seq, [(True, True), (True, False)])
        self.assertEqual(len(seq), len(set(seq)))

    def test_launch_attempts_try_headless_first(self):
        seq = edge.launch_attempts({"edge_headless": True}, want_portable=True)
        self.assertTrue(seq[0][1])


class HeadlessConfigTests(unittest.TestCase):
    def test_default_is_headless(self):
        self.assertIs(DEFAULT_CONFIG["edge_headless"], True)

    def test_env_can_switch_headless_off(self):
        for raw in ("false", "0", "no", "off"):
            with self.subTest(raw=raw), patch.dict(os.environ, {"CSU_EDGE_HEADLESS": raw}):
                self.assertIs(apply_env(dict(DEFAULT_CONFIG))["edge_headless"], False)

    def test_env_can_switch_headless_on(self):
        for raw in ("true", "1", "yes", "on"):
            with self.subTest(raw=raw), patch.dict(os.environ, {"CSU_EDGE_HEADLESS": raw}):
                self.assertIs(apply_env(dict(DEFAULT_CONFIG))["edge_headless"], True)

    def test_empty_env_value_keeps_default(self):
        with patch.dict(os.environ, {"CSU_EDGE_HEADLESS": ""}):
            self.assertIs(apply_env(dict(DEFAULT_CONFIG))["edge_headless"], True)


class CdpHeadlessProbeTests(unittest.TestCase):
    def test_probe_returns_none_when_port_is_dead(self):
        self.assertIsNone(edge.cdp_is_headless("http://127.0.0.1:1", timeout=0.3))

    def test_probe_reads_user_agent(self):
        import json

        class FakeResponse:
            def __init__(self, payload):
                self.payload = payload

            def read(self):
                return self.payload

            # _cdp_version 用 with 管理响应，保证连接一定被关掉
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        ua = "Mozilla/5.0 HeadlessChrome/155.0.0.0 Safari/537.36"
        payload = json.dumps({"User-Agent": ua}).encode()
        with patch.object(edge, "urlopen", return_value=FakeResponse(payload)):
            self.assertTrue(edge.cdp_is_headless("http://127.0.0.1:9222"))

        payload = json.dumps({"User-Agent": "Mozilla/5.0 Edg/155.0.0.0"}).encode()
        with patch.object(edge, "urlopen", return_value=FakeResponse(payload)):
            self.assertFalse(edge.cdp_is_headless("http://127.0.0.1:9222"))


if __name__ == "__main__":
    unittest.main()
