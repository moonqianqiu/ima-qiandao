#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ima「每日登录福利」自动签到

用法:
    python ima_checkin.py            执行签到
    python ima_checkin.py --dry-run  只查询状态, 不签到
    python ima_checkin.py --json     机器可读的一行 JSON 输出

凭证放在同目录 credentials.json (由 extract_credentials.py 生成)。
仅使用 Python 标准库, 任何 3.8+ 的 Python 都可运行。
"""
import argparse
import http.client
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_URL = "https://ima.qq.com"
REFRESH_URL = BASE_URL + "/cgi-bin/auth_login/refresh"
ACTIVITY_INFO_URL = BASE_URL + "/cgi-bin/daily_login_activity/get_activity_info"
CHECK_IN_URL = BASE_URL + "/cgi-bin/daily_login_activity/check_in"

# 固定按北京时间判断"今天/星期几"，不依赖机器或 CI 容器的系统时区。
# 中国无夏令时，固定 UTC+8 即可，无需 tzdata。
CST = timezone(timedelta(hours=8))


def now_cst():
    return datetime.now(CST)

# 与 ima 内置浏览器一致的固定请求头(服务器不严格校验具体值)
FROM_BROWSER_IMA = "1"
EXTENSION_VERSION = "5.17.2"

CHECKIN_TYPE_DAILY = 1
CHECKIN_TYPE_WEEKLY_BONUS = 2

# 服务端状态枚举(来自页面 JS): 1=已过期 2=已领取 3=可领取 4=未解锁
STATUS_CLAIMED = 2
STATUS_AVAILABLE = 3
# 展示用短标签; 0 是接口没给出状态时的兜底
STATUS_TEXT = {0: "未知", 1: "已过期", 2: "已领", 3: "可领", 4: "未解锁"}

BONUS_TITLE = "满签奖励"
# 满签奖励在周日结算发放: 一周签到从周一开始, 第 7 天正好是周日
BONUS_WEEKDAY = 6  # datetime.weekday(): 周一=0 ... 周日=6

# 服务端业务码(实测 2026-10-19 / 2026-12-06):
#   1001 / 1004 = week not fully claimed, dayN unclaimed  未满签(两个码同义, 服务端按缺口天数返回不同值)
#   1002 = today already checked in                        今天已签过
# 注意: 同一接口短时间内被拒多次后服务端直接回 HTTP 403 + 空 body,
# 所以调用失败必须能接住, 不能让异常冒出去打断签到。
CODE_OK = 0
CODE_NOT_FULL_WEEK = (1001, 1004)
CODE_ALREADY_CHECKED_IN = 1002
# 日签目标已达成: 本次签到成功, 或并发下服务端回"今天已签过"
DAILY_DONE_CODES = (CODE_OK, CODE_ALREADY_CHECKED_IN)
# 本地伪码: 网络层失败(DNS/超时/断连)。与业务码区分, 便于给出"别重新扫码"的指引。
CODE_NET_ERROR = -2

CRED_FILE = Path(__file__).resolve().with_name("credentials.json")


def _to_int32(value):
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value >= 0x80000000 else value


def bkn(token):
    """复刻页面 JS 的 djb2 签名算法(l_ 函数), 输出 x-ima-bkn 头。"""
    result = 5381
    for ch in token:
        result += _to_int32(_to_int32(result) << 5) + ord(ch)
    return _to_int32(result) & 0x7FFFFFFF


def _error(code, msg, status=None):
    """统一的失败结构: 调用方只看 .get("code"), 不必区分异常类型。"""
    return {"code": code, "msg": msg, "http_status": status}


def http_post_json(url, body, headers, timeout=20):
    payload = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = exc.code
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        # DNS 解析失败 / 连接超时 / 中途断连 / 响应被截断(BadStatusLine、IncompleteRead 不是 OSError 子类):
        # 属于网络抖动, 不是凭证问题。也必须转成可接住的结构, 否则一次抖动就是一整段 traceback。
        return _error(CODE_NET_ERROR, "网络请求失败: %s" % getattr(exc, "reason", exc))

    # 服务端被连续拒绝后会返回 403 + 空 body, 这里统一转成可接住的结构,
    # 不再抛异常——否则一次"试领失败"就能把整个签到任务打断。
    if not raw.strip():
        return _error(-1, "HTTP %s 空响应(可能被限流, 稍后重试)" % status, status)
    try:
        data = json.loads(raw)
    except ValueError:
        return _error(-1, "HTTP %s 非 JSON 响应: %s" % (status, raw[:200]), status)
    if not isinstance(data, dict):
        # 数组/字符串等非对象响应: 调用方都按 dict 取字段, 这里提前挡住
        return _error(-1, "HTTP %s 非预期响应: %s" % (status, raw[:200]), status)
    data.setdefault("http_status", status)
    return data


def load_credentials():
    if not CRED_FILE.exists():
        sys.exit(
            "[错误] 找不到 credentials.json。\n"
            "  · 本地: 完全退出 ima 客户端后运行 python extract_credentials.py, "
            "或 python ima_recover.py 扫码授权;\n"
            "  · GitHub Actions: 运行「ima 授权维护」工作流完成授权。"
        )
    with open(CRED_FILE, "r", encoding="utf-8") as fp:
        cred = json.load(fp)
    for key in ("ima_uid", "uid_type", "ima_guid", "refresh_token"):
        if not cred.get(key):
            sys.exit("[错误] credentials.json 缺少字段 %r, 请重新提取。" % key)
    return cred


def build_cookie(cred, token):
    parts = [
        "IMA-UID=%s" % cred["ima_uid"],
        "IMA-TOKEN=%s" % token,
        "IMA-REFRESH-TOKEN=%s" % cred["refresh_token"],
        "UID-TYPE=%s" % cred["uid_type"],
        "IMA-GUID=%s" % cred["ima_guid"],
        "PLATFORM=H5",
    ]
    return "; ".join(parts)


def auth_headers(cookie, token=None):
    headers = {
        "Content-Type": "application/json",
        "from_browser_ima": FROM_BROWSER_IMA,
        "extension_version": EXTENSION_VERSION,
        "x-ima-cookie": cookie,
    }
    if token:
        headers["x-ima-bkn"] = str(bkn(token))
    return headers


def refresh_access_token(cred):
    """用长期 refresh_token 换 2 小时有效的 access token。"""
    device_cookie = "IMA-GUID=%s; PLATFORM=H5" % cred["ima_guid"]
    body = {
        "userId": cred["ima_uid"],
        "refreshToken": cred["refresh_token"],
        "tokenType": -1,
    }
    data = http_post_json(REFRESH_URL, body, auth_headers(device_cookie))
    token = data.get("token")
    if data.get("code") == CODE_NET_ERROR:
        sys.exit(
            "[错误] 刷新登录请求未送达: %s\n"
            "这是网络异常, 凭证本身没有失效, 等网络恢复后重跑即可, 不要重新扫码。"
            % data.get("msg")
        )
    if data.get("code") != 0 or not token:
        sys.exit(
            "[错误] 刷新登录失败: code=%s msg=%s\n"
            "凭证（refresh token）已失效，需要重新扫码授权：\n"
            "  · GitHub Actions：运行「ima 授权维护」工作流，邮箱收到二维码后微信扫一下即可；\n"
            "  · 本地：运行 ima_recover.py 扫 login_qr.png；装了 ima 的 Windows 机器也可用 extract_credentials.py。"
            % (data.get("code"), data.get("msg"))
        )
    return token


def get_activity_info(cookie, token):
    return http_post_json(ACTIVITY_INFO_URL, {}, auth_headers(cookie, token))


def check_in(cookie, token, checkin_type):
    return http_post_json(CHECK_IN_URL, {"type": checkin_type}, auth_headers(cookie, token))


def find_item(info, top):
    for item in info.get("infos") or []:
        if item.get("top") == top:
            return item
    return None


def reward_of(resp):
    """签到接口的奖励字段是 snake_case 的 reward_received。"""
    if not isinstance(resp, dict):
        return None
    return resp.get("reward_received", resp.get("rewardReceived"))


def week_summary(info):
    cells = []
    for item in info.get("infos") or []:
        mark = STATUS_TEXT.get(item.get("status"), "?")
        cells.append("%s:%s" % (item.get("top") or "?", mark))
    return "  ".join(cells)


def refetch_info(info, cookie, token):
    """签到后再拉一次状态(满签奖励要在同一次请求里才解锁)。

    拉取失败(网络抖动/限流)不能影响已完成的签到, 保留旧快照继续走。
    """
    fresh = get_activity_info(cookie, token)
    return fresh if fresh.get("code") == 0 else info


def main():
    parser = argparse.ArgumentParser(description="ima 每日登录福利自动签到")
    parser.add_argument("--dry-run", action="store_true", help="只查询状态, 不签到")
    parser.add_argument("--json", dest="as_json", action="store_true", help="输出一行 JSON")
    args = parser.parse_args()

    now = now_cst().strftime("%Y-%m-%d %H:%M:%S")
    cred = load_credentials()

    token = refresh_access_token(cred)
    cookie = build_cookie(cred, token)

    info = get_activity_info(cookie, token)
    code = info.get("code")
    if code == CODE_NET_ERROR:
        sys.exit(
            "[错误] 查询活动信息失败(网络异常): %s\n"
            "与凭证无关, 稍后重跑即可。" % info.get("msg")
        )
    if code != CODE_OK:
        sys.exit("[错误] 查询活动失败: code=%s msg=%s" % (code, info.get("msg")))

    today = find_item(info, "今日")
    if today is None:
        sys.exit("[错误] 未找到今日条目, 活动可能已改版, 请检查。")

    result = {
        "time": now,
        "today_status_before": today.get("status"),
        "dry_run": args.dry_run,
        "checkin_performed": False,
        "checkin_result": None,
        "weekly_bonus_status": None,
        "weekly_bonus_claimed": False,
        "checkin_days": info.get("checkin_days"),
        "total_reward_points": info.get("total_reward_points"),
    }
    messages = []

    # ---------- 1) 日常签到 ----------
    if today.get("status") == STATUS_AVAILABLE:
        if args.dry_run:
            messages.append("今天可签到 (dry-run, 未执行)")
        else:
            resp = check_in(cookie, token, CHECKIN_TYPE_DAILY)
            result["checkin_performed"] = True
            result["checkin_result"] = resp
            resp_code = resp.get("code")
            if resp_code == CODE_OK:
                got = reward_of(resp)
                messages.append(("签到成功, 获得 %s算力" % got) if got is not None else "签到成功")
            elif resp_code == CODE_ALREADY_CHECKED_IN:
                messages.append("今天已签到")
            else:
                messages.append(
                    "签到返回 code=%s msg=%s" % (resp_code, resp.get("msg"))
                )
            # 第 7 天(周日)日签会在同一次请求里解锁「满签奖励」,
            # 必须重新拉状态, 否则下面读到的是签到前的旧快照(满签奖励还显示「未解锁」)。
            info = refetch_info(info, cookie, token)
    elif today.get("status") == STATUS_CLAIMED:
        messages.append("今天已签到")
    else:
        messages.append("今天不可签到 (status=%s)" % today.get("status"))

    # ---------- 2) 满签奖励: 只有周日(第 7 天)签到完才试领一次 ----------
    # 签到周期周一~周日, 满签奖励周日结算。非周日完全静默: 不发请求、不打日志。
    # 周日照常发一次 type=2, 并把服务端返回码全部接住。
    bonus = find_item(info, BONUS_TITLE)
    result["weekly_bonus_status"] = bonus.get("status") if bonus else None

    if now_cst().weekday() == BONUS_WEEKDAY:
        if args.dry_run:
            if bonus is None:
                messages.append("满签奖励: 接口未返回该条目, 活动可能已改版")
            elif bonus.get("status") == STATUS_CLAIMED:
                messages.append("满签奖励本期已领取")
            elif bonus.get("status") == STATUS_AVAILABLE:
                messages.append("满签奖励可领取 (dry-run, 未执行)")
            else:
                messages.append(
                    "满签奖励未解锁 (status=%s, 当前 %s 天)"
                    % (bonus.get("status"), info.get("checkin_days"))
                )
        else:
            resp = check_in(cookie, token, CHECKIN_TYPE_WEEKLY_BONUS)
            result["weekly_bonus_result"] = resp
            bonus_code = resp.get("code")
            if bonus_code == CODE_OK:
                got = reward_of(resp)
                result["weekly_bonus_claimed"] = True
                result["weekly_bonus_reward"] = got
                messages.append("满签奖励已领取%s" % (" +%s算力" % got if got is not None else ""))
                info = refetch_info(info, cookie, token)  # 刷新最终总数
                latest_bonus = find_item(info, BONUS_TITLE)
                if latest_bonus is not None:
                    # 领取成功后状态应从 3(可领) 变为 2(已领), 避免 JSON 里出现"可领但已领取"
                    result["weekly_bonus_status"] = latest_bonus.get("status")
            elif bonus_code in CODE_NOT_FULL_WEEK:
                # 周日但本周没签满, 属于正常情况
                result["weekly_bonus_reason"] = "not_full_week"
                messages.append(
                    "满签奖励未到条件 (%s, 当前 %s 天)"
                    % (resp.get("msg"), info.get("checkin_days"))
                )
            elif bonus_code == CODE_ALREADY_CHECKED_IN:
                result["weekly_bonus_reason"] = "already_checked_in"
                messages.append("满签奖励: 今天已签到, 无需重复")
            else:
                # 含 -1(HTTP 403/空响应/限流) 等未知情况: 只记录, 不影响签到结果
                result["weekly_bonus_reason"] = "error"
                messages.append(
                    "满签奖励试领异常 code=%s msg=%s" % (bonus_code, resp.get("msg"))
                )

    # ---------- 3) 汇总最终状态 ----------
    # 补拉失败时 info 仍是签到前的快照, 这里只在不为空时覆盖, 避免把已有数值写成 null。
    days = info.get("checkin_days")
    points = info.get("total_reward_points")
    result["checkin_days"] = days if days is not None else result["checkin_days"]
    result["total_reward_points"] = points if points is not None else result["total_reward_points"]

    # 今日状态取动作后的快照; 补拉失败但签到确实成功(含返回"已签过" 1002)时按"已领取"记, 不写回旧值。
    daily_done = result["checkin_performed"] and (
        (result["checkin_result"] or {}).get("code") in DAILY_DONE_CODES
    )
    latest_today = find_item(info, "今日")
    result["today_status"] = STATUS_CLAIMED if daily_done else (
        latest_today.get("status") if latest_today else result["today_status_before"]
    )
    result["message"] = " | ".join(messages) if messages else "无可执行动作"

    if args.as_json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("[ima 每日签到] %s" % now)
        print("本周进度: %s" % week_summary(info))
        print(
            "本周: 已签到 %s 天, 共 %s 算力"
            % (info.get("checkin_days"), info.get("total_reward_points"))
        )
        for line in messages:
            print(line)

    # 已尝试签到但未达成(非 0 / 非"已签过")必须非 0 退出, 工作流才会标红并邮件告警;
    # 只写一行日志就正常结束的话, 断签会悄无声息。
    if result["checkin_performed"] and not daily_done:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
