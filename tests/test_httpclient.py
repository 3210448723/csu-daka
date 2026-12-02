# -*- coding: utf-8 -*-
"""纯接口客户端（HttpClient）的单元测试。

这些用例全部离线：网络层被替换成假的 ``_request``，因此不依赖账号、
不产生任何真实请求，可以在 CI 里反复跑。
"""

import json
import os
import tempfile
import unittest
import urllib.parse
from unittest import mock

from daka.config import DEFAULT_CONFIG
from daka.crypto import des_encrypt, encrypt_cas_password
from daka.httpclient import (HttpClient, _captcha_error, _captcha_required, _error_text, _origin,
                             _search, _text, _RE_EXECUTION, _RE_SALT)


CAS = "https://ca.csu.edu.cn/authserver/login?service=https://zhxg.csu.edu.cn/fdcwonsun/caslogin_h5.jsp"
TICKET = "https://zhxg.csu.edu.cn/fdcwonsun/caslogin_h5.jsp?ticket=ST-1-abc"
BUSINESS = "https://zhxg.csu.edu.cn/znzhxgpt/basesys/rbac-yh/login-other"

# 一个最小的 CAS 登录页：只要 execution 与 pwdEncryptSalt 两个字段
CAS_PAGE = """
<html><body><form id="pwdFromId">
<input type="hidden" name="execution" value="e1s1"/>
<input type="hidden" id="pwdEncryptSalt" value="rjBFAaHsNkKAhpoi"/>
<input id="username" name="username"/>
<input id="password" name="passwordText" readonly/>
</form></body></html>
"""

BUSINESS_PAGE = "<script>var uid = 'UIDVALUE'; var lzc = 'LZCVALUE';</script>"


def make_cfg(**over):
    cfg = dict(
        DEFAULT_CONFIG,
        username="test-user",
        password="test-password",
        auth_cache_path="",          # 不读、不写真实缓存
    )
    cfg.update(over)
    return cfg


def json_response(payload, status=200):
    return status, "", json.dumps(payload).encode("utf-8"), {}


class HelperTests(unittest.TestCase):
    def test_origin_normalizes_to_scheme_and_host(self):
        self.assertEqual(_origin("https://a.b.c/x/y?z=1"), "https://a.b.c")
        self.assertEqual(_origin("http://127.0.0.1:9222/json"), "http://127.0.0.1:9222")

    def test_origin_of_unusable_url_is_empty(self):
        for bad in ("", None, "not-a-url", "/relative/path"):
            self.assertEqual(_origin(bad), "")

    def test_text_tolerates_bad_bytes(self):
        self.assertEqual(_text("already-str"), "already-str")
        self.assertEqual(_text(b"ok"), "ok")
        self.assertEqual(_text(b"a\xffb"), "a\ufffdb")

    def test_search_returns_empty_when_missing(self):
        self.assertEqual(_search(_RE_EXECUTION, CAS_PAGE), "e1s1")
        self.assertEqual(_search(_RE_SALT, CAS_PAGE), "rjBFAaHsNkKAhpoi")
        self.assertEqual(_search(_RE_EXECUTION, "<html></html>"), "")
        self.assertEqual(_search(_RE_EXECUTION, ""), "")

    def test_captcha_div_without_hide_class_means_required(self):
        self.assertFalse(_captcha_required(CAS_PAGE))
        self.assertFalse(_captcha_required('<div id="captchaDiv" class="input_box hide"></div>'))
        self.assertTrue(_captcha_required('<div id="captchaDiv" class="input_box"></div>'))

    def test_captcha_error_only_reads_the_error_box(self):
        # 页面里常驻 captchaDiv 但错误框没提验证码 -> 不算验证码拦截
        self.assertFalse(_captcha_error('<div id="captchaDiv" class="input_box"></div>' + CAS_PAGE))
        self.assertFalse(_captcha_error(""))
        # 错误框明确说验证码 -> 才算
        self.assertTrue(_captcha_error('<div id="msg">请输入验证码</div>'))
        self.assertTrue(_captcha_error('<div id="msg">captcha invalid</div>'))

    def test_error_text_strips_tags(self):
        html = '<div id="msg"><span>用户名或密码错误</span></div>'
        self.assertEqual(_error_text(html), "用户名或密码错误")
        self.assertEqual(_error_text("<html></html>"), "")


class CryptoContractTests(unittest.TestCase):
    def test_encrypt_cas_password_is_base64_and_randomized(self):
        a = encrypt_cas_password("secret", "rjBFAaHsNkKAhpoi")
        b = encrypt_cas_password("secret", "rjBFAaHsNkKAhpoi")
        self.assertNotEqual(a, b)                     # IV 与随机前缀都随机
        self.assertNotIn("secret", a)
        import base64
        self.assertEqual(len(base64.b64decode(a)) % 16, 0)

    def test_des_encrypt_is_deterministic_and_hex(self):
        out = des_encrypt('{"a":1}', "133457799BBCDFF1")
        self.assertEqual(out, des_encrypt('{"a":1}', "133457799BBCDFF1"))
        int(out, 16)                                  # 合法 hex


class HttpClientShapeTests(unittest.TestCase):
    """HttpClient 必须与 Browser 同形，业务层才不会感知到通道被换掉。"""

    def setUp(self):
        self.client = HttpClient(make_cfg())

    def test_is_browser_flag_routes_auth_away_from_cas_autofill(self):
        self.assertIs(self.client.is_browser, False)

    def test_context_manager_returns_self_and_swallows_nothing(self):
        with self.client as c:
            self.assertIs(c, self.client)

    def test_ensure_alive_is_a_noop(self):
        self.assertIsNone(self.client.ensure_alive())

    def test_goto_only_records_url(self):
        self.client.goto("https://zhxg.csu.edu.cn/znzhxgpt_h5/")
        self.assertEqual(self.client.current_url(), "https://zhxg.csu.edu.cn/znzhxgpt_h5/")

    def test_on_origin_compares_scheme_and_host(self):
        self.client.goto("https://zhxg.csu.edu.cn/znzhxgpt_h5/#/x")
        self.assertTrue(self.client.on_origin("https://zhxg.csu.edu.cn/other"))
        self.assertFalse(self.client.on_origin("https://evil.example.com/"))

    def test_eval_js_returns_the_default(self):
        self.assertIsNone(self.client.eval_js("1+1"))
        self.assertEqual(self.client.eval_js("1+1", default="fallback"), "fallback")

    def test_storage_matches_browser_shape(self):
        self.assertEqual(self.client.storage(),
                         {"token": "", "casual": "", "authed": ""})
        self.client._token = "T"
        self.client._casual = "C"
        self.assertEqual(self.client.storage(),
                         {"token": "T", "casual": "C", "authed": "1"})


class LoginWithoutCredentialsTests(unittest.TestCase):
    def test_missing_username_reports_actionable_error(self):
        client = HttpClient(make_cfg(username="", password=""))
        with mock.patch.object(client, "_request") as req:
            self.assertFalse(client.login())
        req.assert_not_called()
        self.assertIn("CSU_USERNAME", client.last_error)


class LoginFlowTests(unittest.TestCase):
    def setUp(self):
        self.client = HttpClient(make_cfg())

    def _install(self, responses):
        return mock.patch.object(self.client, "_request", side_effect=responses)

    def test_full_login_gets_token_and_hides_password(self):
        responses = [
            (200, CAS, CAS_PAGE.encode("utf-8"), {}),          # GET CAS 页
            (302, CAS, b"", {"Location": TICKET}),             # POST 表单
            (200, TICKET, BUSINESS_PAGE.encode("utf-8"), {}),  # GET ticket
            json_response({"code": "200", "data": {"token": "T" * 914}}),
        ]
        with self._install(responses) as req:
            self.assertTrue(self.client.login())

        self.assertEqual(self.client.storage()["token"], "T" * 914)
        self.assertEqual(len(self.client.storage()["casual"]), 16)

        # 第二次调用是表单提交：密码必须是密文，且 7 个字段齐全
        form = urllib.parse.parse_qs(req.call_args_list[1].args[1].decode("utf-8"),
                                     keep_blank_values=True)
        self.assertEqual(form["username"], ["test-user"])
        self.assertNotEqual(form["password"], ["test-password"])
        self.assertEqual(form["_eventId"], ["submit"])
        self.assertEqual(form["execution"], ["e1s1"])
        self.assertEqual(form["dllt"], ["generalLogin"])
        self.assertEqual(form["cllt"], ["userNameLogin"])
        self.assertEqual(form["lt"], [""])

    def test_login_appends_service_when_missing(self):
        bare = "https://ca.csu.edu.cn/authserver/login"
        client = HttpClient(make_cfg(cas_login_url=bare))
        responses = [
            (200, bare, CAS_PAGE.encode("utf-8"), {}),
            (302, bare, b"", {"Location": TICKET}),
            (200, TICKET, BUSINESS_PAGE.encode("utf-8"), {}),
            json_response({"code": "200", "data": {"token": "T"}}),
        ]
        with mock.patch.object(client, "_request", side_effect=responses) as req:
            self.assertTrue(client.login())
        first_url = req.call_args_list[0].args[0]
        self.assertIn("service=", first_url)
        self.assertIn(
            urllib.parse.quote("https://zhxg.csu.edu.cn/fdcwonsun/caslogin_h5.jsp", safe=""),
            first_url,
        )

    def test_existing_cas_session_skips_the_form(self):
        responses = [
            (302, CAS, b"", {"Location": TICKET}),             # 已有 CASTGC
            (200, TICKET, BUSINESS_PAGE.encode("utf-8"), {}),
            json_response({"code": "200", "data": {"token": "T"}}),
        ]
        with self._install(responses) as req:
            self.assertTrue(self.client.login())
        self.assertEqual(req.call_count, 3)                   # 没走表单 POST

    def test_captcha_challenge_fails_with_browser_hint(self):
        # 页面里常驻 captchaDiv 不是理由：GET 照样继续提交，只有服务端拒绝
        # 且错误框提到验证码时，才判定为验证码拦截。
        page = '<div id="captchaDiv" class="input_box"></div>' + CAS_PAGE
        rejected = '<div id="msg">请输入验证码</div>' + page
        responses = [
            (200, CAS, page.encode("utf-8"), {}),
            (200, CAS, rejected.encode("utf-8"), {}),          # 没有 302
        ]
        with self._install(responses) as req:
            self.assertFalse(self.client.login())
        self.assertEqual(req.call_count, 2)                    # 提交过表单
        self.assertIn("图形验证码", self.client.last_error)
        self.assertIn("--browser", self.client.last_error)

    def test_captcha_div_alone_does_not_block_login(self):
        # 关键回归：captchaDiv 常驻但服务端接受 -> 必须登录成功
        page = '<div id="captchaDiv" class="input_box"></div>' + CAS_PAGE
        responses = [
            (200, CAS, page.encode("utf-8"), {}),
            (302, CAS, b"", {"Location": TICKET}),
            (200, TICKET, BUSINESS_PAGE.encode("utf-8"), {}),
            json_response({"code": "200", "data": {"token": "T"}}),
        ]
        with self._install(responses):
            self.assertTrue(self.client.login())

    def test_missing_execution_or_salt_is_reported(self):
        with self._install([(200, CAS, b"<html>changed</html>", {})]):
            self.assertFalse(self.client.login())
        self.assertIn("execution", self.client.last_error)

    def test_rejected_credentials_surface_page_error(self):
        bad_page = '<div id="msg">用户名或密码错误</div>'
        responses = [
            (200, CAS, CAS_PAGE.encode("utf-8"), {}),
            (200, CAS, bad_page.encode("utf-8"), {}),         # 没有 302
        ]
        with self._install(responses):
            self.assertFalse(self.client.login())
        self.assertIn("用户名或密码错误", self.client.last_error)

    def test_redirect_without_ticket_is_reported(self):
        responses = [
            (200, CAS, CAS_PAGE.encode("utf-8"), {}),
            (302, CAS, b"", {"Location": "https://ca.csu.edu.cn/authserver/login?error=1"}),
        ]
        with self._install(responses):
            self.assertFalse(self.client.login())
        self.assertIn("ticket", self.client.last_error)

    def test_business_page_without_uid_or_lzc_is_reported(self):
        responses = [
            (200, CAS, CAS_PAGE.encode("utf-8"), {}),
            (302, CAS, b"", {"Location": TICKET}),
            (200, TICKET, b"<html>nothing</html>", {}),
        ]
        with self._install(responses):
            self.assertFalse(self.client.login())
        self.assertIn("uid", self.client.last_error)

    def test_token_exchange_failure_is_reported(self):
        responses = [
            (200, CAS, CAS_PAGE.encode("utf-8"), {}),
            (302, CAS, b"", {"Location": TICKET}),
            (200, TICKET, BUSINESS_PAGE.encode("utf-8"), {}),
            json_response({"code": "500", "message": "服务异常"}, status=500),
        ]
        with self._install(responses):
            self.assertFalse(self.client.login())
        self.assertIn("换取 token 失败", self.client.last_error)
        self.assertEqual(self.client.storage()["token"], "")


class PostTests(unittest.TestCase):
    def setUp(self):
        self.client = HttpClient(make_cfg())
        self.client._token = "TOK"
        self.client._casual = "CASUAL1234567890"

    def test_post_encrypts_body_and_sends_expected_headers(self):
        captured = {}

        def fake_request(url, data=None, headers=None, follow=True):
            captured.update(url=url, data=data, headers=headers or {}, follow=follow)
            return 200, url, json.dumps({"code": "200"}).encode("utf-8"), {}

        with mock.patch.object(self.client, "_request", side_effect=fake_request):
            status, data = self.client.post("https://x/y", {"paramsData": {"dklb": "1"}},
                                            self.client._casual)

        self.assertEqual(status, 200)
        self.assertEqual(data, {"code": "200"})
        self.assertEqual(captured["headers"]["Authorization"], "TOK")
        self.assertEqual(captured["headers"]["token"], "TOK")
        self.assertEqual(captured["headers"]["AppCode"], "znzhxgpt")
        self.assertEqual(captured["headers"]["deviceType"], "4")
        # 报文是 DES 密文（hex），不含明文
        body = captured["data"].decode("utf-8")
        self.assertNotIn("paramsData", body)
        int(body, 16)

    def test_post_wraps_network_errors_as_daka_error(self):
        from daka.errors import EXIT_NETWORK, DakaError

        with mock.patch.object(self.client, "_request", side_effect=OSError("boom")):
            with self.assertRaises(DakaError) as ctx:
                self.client.post("https://x/y", {}, self.client._casual)
        self.assertEqual(ctx.exception.code, EXIT_NETWORK)

    def test_non_json_response_becomes_a_message_dict(self):
        with mock.patch.object(self.client, "_request",
                               return_value=(502, "", b"<html>bad gateway</html>", {})):
            status, data = self.client.post("https://x/y", {}, self.client._casual)
        self.assertEqual(status, 502)
        self.assertEqual(data["code"], 502)
        self.assertIn("bad gateway", data["message"])


class CacheTests(unittest.TestCase):
    def test_save_then_load_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "daka_auth.json")
            cfg = make_cfg(auth_cache_path=path)
            first = HttpClient(cfg)
            first._token, first._casual = "T" * 10, "C" * 16
            first._save_cache()
            self.assertTrue(os.path.isfile(path))

            second = HttpClient(cfg)
            self.assertEqual(second.storage()["token"], "T" * 10)
            self.assertEqual(second.storage()["casual"], "C" * 16)

    def test_cache_is_ignored_when_username_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "daka_auth.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"username": "someone-else", "token": "OLD", "casual": "C"}, fh)
            client = HttpClient(make_cfg(auth_cache_path=path))
        self.assertEqual(client.storage()["token"], "")

    def test_corrupted_cache_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "daka_auth.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            client = HttpClient(make_cfg(auth_cache_path=path))
        self.assertEqual(client.storage()["token"], "")

    def test_missing_cache_file_is_not_an_error(self):
        client = HttpClient(make_cfg(auth_cache_path=os.path.join("no", "such", "file.json")))
        self.assertEqual(client.storage()["token"], "")


if __name__ == "__main__":
    unittest.main()
