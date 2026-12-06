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
    """把网络层换成按调用顺序吐固定响应, 返回解析后的 JSON 结果。"""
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
        m.main()
    return buf.getvalue()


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


class TodayStatusTest(unittest.TestCase):
    def test_after_success_reports_claimed(self):
        result = json.loads(run_main([], [info(3), info(2)],
                                       [{"code": 0, "reward_received": 50}]))
        self.assertEqual(result["today_status_before"], 3)
        self.assertEqual(result["today_status"], 2)

    def test_checkin_failure_keeps_before(self):
        result = json.loads(run_main([], [info(3)], [{"code": 500, "msg": "boom"}]))
        self.assertEqual(result["today_status"], 3)

    def test_refetch_failure_still_reports_claimed(self):
        # 签到成功但补拉状态失败: 不能因为快照旧就说"还能领"
        result = json.loads(run_main([], [info(3), {"code": -1, "msg": "HTTP 403"}],
                                       [{"code": 0, "reward_received": 50}]))
        self.assertEqual(result["today_status"], 2)

    def test_zero_reward_shows_number(self):
        result = json.loads(run_main([], [info(3), info(2)],
                                       [{"code": 0, "reward_received": 0}]))
        self.assertIn("获得 0算力", result["message"])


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
