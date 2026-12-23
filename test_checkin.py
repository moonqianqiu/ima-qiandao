# -*- coding: utf-8 -*-
"""回归测试: 非对象 JSON 响应、今日状态取值、0 算力提示、Cookie 前缀剥离。

跑法: python test_checkin.py      (纯本地, 不联网)
"""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ima_checkin as m
from extract_credentials import decode_cookie_value

CST = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 3, 7, 0, tzinfo=CST)  # 周四, 不触发满签奖励


class FakeResp:
    def __init__(self, body):
        self.body = body
        self.status = 200

    def read(self):
        return self.body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def info(status=3, days=4, points=200):
    return {"code": 0, "msg": "ok", "checkin_days": days, "total_reward_points": points,
            "infos": [{"top": "今日", "status": status},
                      {"top": "满签奖励", "status": 4}]}


def run_main(argv, infos, checkins):
    """把网络层换成按调用顺序吐固定响应, 返回 (stdout 文本, main 返回码)。"""
    seq = {"i": 0, "c": 0}

    def fake_info(cookie, token):
        i = seq["i"]
        seq["i"] += 1
        return infos[min(i, len(infos) - 1)]

    def fake_checkin(cookie, token, checkin_type):
        i = seq["c"]
        seq["c"] += 1
        return checkins[min(i, len(checkins) - 1)]

    m.get_activity_info = fake_info
    m.check_in = fake_checkin
    m.refresh_access_token = lambda cred: "TOKEN"
    m.load_credentials = lambda: {"ima_uid": "u", "uid_type": "2",
                                  "ima_guid": "g", "refresh_token": "r"}
    m.now_cst = lambda: NOW
    sys.argv = ["x", "--json"] + argv
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = m.main()
    return buf.getvalue(), code


class HttpJsonTest(unittest.TestCase):
    def _post(self, body):
        import urllib.request
        orig = urllib.request.urlopen
        urllib.request.urlopen = lambda *a, **k: FakeResp(body)
        try:
            return m.http_post_json("http://x", {}, {})
        finally:
            urllib.request.urlopen = orig

    def test_non_object_json_becomes_error(self):
        # 数组/字符串/null 都不能漏到调用方去触发 AttributeError
        for body in ("[1,2]", '"str"', "null"):
            data = self._post(body)
            self.assertEqual(data["code"], -1)
            self.assertIn("非预期响应", data["msg"])

    def test_object_json_keeps_fields(self):
        data = self._post('{"code":0,"token":"T"}')
        self.assertEqual((data["code"], data["token"], data["http_status"]), (0, "T", 200))

    def test_incomplete_read_is_caught(self):
        # http.client.IncompleteRead/BadStatusLine 不是 OSError 子类, 也必须转成可接住的网络失败
        import http.client
        import urllib.request
        orig = urllib.request.urlopen

        def boom(*a, **k):
            raise http.client.IncompleteRead(b"")

        urllib.request.urlopen = boom
        try:
            data = m.http_post_json("http://x", {}, {})
        finally:
            urllib.request.urlopen = orig
        self.assertEqual(data["code"], m.CODE_NET_ERROR)
        self.assertIn("网络请求失败", data["msg"])


class TodayStatusTest(unittest.TestCase):
    def test_after_success_reports_claimed(self):
        out, code = run_main([], [info(3), info(2)],
                             [{"code": 0, "reward_received": 50}])
        result = json.loads(out)
        self.assertEqual(result["today_status_before"], 3)
        self.assertEqual(result["today_status"], 2)
        self.assertEqual(code, 0)

    def test_checkin_failure_keeps_before(self):
        out, code = run_main([], [info(3)], [{"code": 500, "msg": "boom"}])
        result = json.loads(out)
        self.assertEqual(result["today_status"], 3)
        # 签到本身失败必须非 0 退出, 否则工作流绿勾、断签无人知晓
        self.assertEqual(code, 1)

    def test_checkin_network_error_exits_nonzero(self):
        out, code = run_main([], [info(3)], [{"code": -2, "msg": "网络请求失败: timed out"}])
        self.assertEqual(code, 1)
        self.assertIn("网络请求失败", json.loads(out)["message"])

    def test_already_checked_in_is_not_failure(self):
        # 竞态下服务端返回 1002(今天已签过) 视作目标已达成, 不算失败
        out, code = run_main([], [info(3), info(2)], [{"code": 1002, "msg": "today already checked in"}])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["message"], "今天已签到")

    def test_already_checked_in_marks_claimed_even_if_refetch_fails(self):
        # 1002 说明服务端已确认今天签过: 补拉状态失败也不能把 today_status 写回"可领"
        out, code = run_main([], [info(3), {"code": -1, "msg": "HTTP 403"}],
                             [{"code": 1002, "msg": "today already checked in"}])
        result = json.loads(out)
        self.assertEqual((code, result["today_status"]), (0, 2))

    def test_dry_run_does_not_sign_or_fail(self):
        out, code = run_main(["--dry-run"], [info(3)], [{"code": 500, "msg": "boom"}])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["checkin_performed"])

    def test_refetch_failure_still_reports_claimed(self):
        # 签到成功但补拉状态失败: 不能因为快照旧就说"还能领"
        out, code = run_main([], [info(3), {"code": -1, "msg": "HTTP 403"}],
                             [{"code": 0, "reward_received": 50}])
        self.assertEqual(json.loads(out)["today_status"], 2)
        self.assertEqual(code, 0)

    def test_zero_reward_shows_number(self):
        out, _ = run_main([], [info(3), info(2)],
                          [{"code": 0, "reward_received": 0}])
        self.assertIn("获得 0算力", json.loads(out)["message"])


class RecoverRefreshTest(unittest.TestCase):
    """try_refresh 三态: 网络异常不能当成凭证失效(否则会误导重新扫码)。"""

    CRED = {"ima_uid": "u", "ima_guid": "g", "refresh_token": "r"}

    def _probe(self, fake):
        import ima_recover as r
        orig = r.http_post_json
        r.http_post_json = fake
        try:
            return r.try_refresh(self.CRED)
        finally:
            r.http_post_json = orig

    def test_ok(self):
        state, _ = self._probe(lambda *a, **k: {"code": 0, "token": "T"})
        self.assertEqual(state, "ok")

    def test_invalid(self):
        state, why = self._probe(lambda *a, **k: {"code": 600001, "msg": "expired"})
        self.assertEqual(state, "invalid")
        self.assertIn("600001", why)

    def test_network_error_is_not_invalid(self):
        def boom(*a, **k):
            raise OSError("timed out")
        state, why = self._probe(boom)
        self.assertEqual(state, "net_error")
        self.assertIn("timed out", why)

    def test_non_object_response_is_net_error(self):
        state, _ = self._probe(lambda *a, **k: ["unexpected"])
        self.assertEqual(state, "net_error")


class RecoverTlsTest(unittest.TestCase):
    """SMTP 必须校验证书: smtplib 默认 context 不校验, 会被中间人拿走授权码。"""

    class FakeMsg(dict):
        def as_string(self):
            return "x"

    class FakeSMTP:
        def __init__(self, log, kind):
            self.log = log
            self.kind = kind

        def login(self, *a):
            pass

        def sendmail(self, *a):
            pass

        def starttls(self, context=None):
            self.log.append((self.kind + "-starttls", context))

        def quit(self):
            pass

    def _deliver_with(self, port):
        import ssl
        import ima_recover as r
        log = []
        orig_cls, orig_smtp = r.smtplib.SMTP_SSL, r.smtplib.SMTP

        def fake_ssl(host, p, timeout=None, context=None):
            log.append(("SMTP_SSL", context))
            return self.FakeSMTP(log, "ssl")

        def fake_plain(host, p, timeout=None):
            return self.FakeSMTP(log, "plain")

        r.smtplib.SMTP_SSL, r.smtplib.SMTP = fake_ssl, fake_plain
        try:
            r._deliver(self.FakeMsg(To="a@b.c"), "smtp.example.com", port, "u", "p")
        finally:
            r.smtplib.SMTP_SSL, r.smtplib.SMTP = orig_cls, orig_smtp
        ctx = log[-1][1]
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        return log

    def test_ssl_465_verifies_certificate(self):
        self.assertEqual(self._deliver_with(465)[-1][0], "SMTP_SSL")

    def test_starttls_587_verifies_certificate(self):
        self.assertEqual(self._deliver_with(587)[-1][0], "plain-starttls")


class CookieDecodeTest(unittest.TestCase):
    TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJ1aWQiOiIxMjM0NTY3ODkwIn0.sig-abcdef"

    def test_strip_new_prefix(self):
        import hashlib
        prefix = hashlib.sha256(b".qq.com").digest()  # 新版 Chromium 的前缀是二进制哈希
        self.assertEqual(decode_cookie_value(prefix + self.TOKEN.encode()), self.TOKEN)

    def test_keep_old_value_intact(self):
        # 旧版没有前缀: 若无条件剥 32 字节, 这里会把 token 切掉前 32 个字符
        self.assertEqual(decode_cookie_value(self.TOKEN.encode()), self.TOKEN)


if __name__ == "__main__":
    unittest.main(verbosity=2)
