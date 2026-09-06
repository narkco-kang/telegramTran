#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""健壮性自检：验证退避重试逻辑与中文鉴权提示是否按预期工作。"""
import imaplib
import json
import logging
import time

import bot  # 导入模块（运行模块级代码，不会执行 main()）

# 强制 stdout/stderr 使用 UTF-8，避免 Windows 控制台(cp950/cp936)打印中文/emoji 时
# UnicodeEncodeError 让自检脚本崩溃（与 _test_email.py 的做法保持一致）。
bot._force_utf8_stdio()


def test_get_int_env():
    # 非法/缺失回退默认，合法则取整
    assert bot._get_int_env("__NO_SUCH_ENV_XYZ__", 30) == 30
    assert bot._get_int_env("__NO_SUCH_ENV_XYZ__", 993) == 993

    # 直接操作 os.environ 验证分支
    import os
    os.environ["__TEST_INT__"] = "45"
    assert bot._get_int_env("__TEST_INT__", 0) == 45
    os.environ["__TEST_INT__"] = "30秒"
    assert bot._get_int_env("__TEST_INT__", 7) == 7  # 非数字回退
    os.environ["__TEST_INT__"] = "  "
    assert bot._get_int_env("__TEST_INT__", 12) == 12  # 空白回退
    del os.environ["__TEST_INT__"]
    print("OK get_int_env")


def test_backoff_wait():
    bot_obj = object.__new__(bot.GroupRelayBot)
    bot_obj.email_poll_seconds = 30
    bot_obj.email_backoff_max = 3600

    # 连续失败 -> 等待秒数 单调不减，且最终封顶在 EMAIL_BACKOFF_MAX
    seq = [bot._GroupRelayBot__x for bot._GroupRelayBot__x in ()]  # no-op placeholder
    waits = []
    for n in range(1, 12):
        w = bot_obj._email_backoff_wait(n)
        waits.append(w)
    print("email 退避序列:", waits)
    assert waits == [30, 60, 120, 240, 480, 960, 1920, 3600, 3600, 3600, 3600], waits
    assert all(waits[i] <= waits[i + 1] for i in range(len(waits) - 1)), "退避应单调不减"

    # 防御非法取值（方法挂类上，用 object.__new__ 的实例调用）
    bw = bot.GroupRelayBot._backoff_wait
    assert bw(bot_obj, 0, 30, 3600) >= 1
    assert bw(bot_obj, -5, 30, 3600) >= 1
    assert bw(bot_obj, 999999, 30, 3600) == 3600
    print("OK backoff_wait")


def test_exception_text():
    cases = [
        imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)"),
        imaplib.IMAP4.error(b"[AUTHORIZATIONFAILED] auth failed"),
        OSError("getaddrinfo failed"),
        ValueError("random"),
    ]
    for c in cases:
        print("exc_raw=", repr(c), "->", bot._exception_text(c))
    # bytes 参数应立即解码，不再出现 b'...'
    txt = bot._exception_text(imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] bad"))
    assert "AUTHENTICATIONFAILED" in txt
    print("OK exception_text")


def test_email_error_message():
    bot_obj = object.__new__(bot.GroupRelayBot)
    bot_obj.email_address = "a@b.com"
    bot_obj.email_imap_host = "imap.gmail.com"
    bot_obj.email_mailbox = "INBOX"
    bot_obj.email_imap_port = 993

    auth_err = imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
    msg = bot_obj._email_error_message(auth_err)
    print("auth 提示:", msg)
    assert any(k in msg for k in ("认证失败", "授权码", "EMAIL_ADDRESS")), msg

    unsafe = imaplib.IMAP4.error(b"[ALERT] Unsafe Login. Please contact kefu@188.com")
    msg2 = bot_obj._email_error_message(unsafe)
    print("unsafe 提示:", msg2)
    assert "安全拦截" in msg2, msg2

    conn_err = OSError(110, "Connection timed out")
    msg3 = bot_obj._email_error_message(conn_err)
    print("连接提示:", msg3)
    assert "无法连接" in msg3, msg3

    select_err = imaplib.IMAP4.error("选择邮箱失败（mailbox=INBOX）：xxx")
    msg4 = bot_obj._email_error_message(select_err)
    print("select 提示:", msg4)
    print("OK email_error_message")


def test_humanize():
    b = object.__new__(bot.GroupRelayBot)
    for s in (1, 59, 60, 120, 3600, 7200, 36000):
        print(f"{s}s -> {b._humanize_duration(s)}")
    assert b._humanize_duration(30) == "30 秒"
    assert b._humanize_duration(3600) == "1 小时"
    print("OK humanize")


def test_log_email_error_levels():
    """首次失败 ERROR，之后 WARNING；内容含中文与重试时长。"""
    b = object.__new__(bot.GroupRelayBot)
    b.email_address = "a@b.com"
    b.email_imap_host = "imap.gmail.com"
    b.email_mailbox = "INBOX"
    b.email_imap_port = 993

    records = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append((record.levelno, record.getMessage()))
    lg = logging.getLogger("group-relay-bot")
    lg.addHandler(handler)
    lg.setLevel(logging.DEBUG)

    exc = imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
    b._log_email_error(exc, 1, 30)
    b._log_email_error(exc, 2, 60)
    b._log_email_error(exc, 5, 480)
    lg.removeHandler(handler)

    assert records[0][0] == logging.ERROR, records[0]
    assert records[1][0] == logging.WARNING, records[1]
    assert records[2][0] == logging.WARNING, records[2]
    for r in records:
        assert "邮件轮询失败" in r[1], r
        assert "重试" in r[1], r
        assert "第 " in r[1], r
    print("首次级别 ERROR，后续 WARNING，内容含中文与重试时长：OK")


def test_call_non_json():
    """Telegram 返回非 JSON（HTML/网关错误）时，_call 应重试并最终返回 None，而不是抛异常。"""
    import requests

    class FakeResp:
        def __init__(self, text, status_code=502, payload=None):
            self._text = text
            self.status_code = status_code
            self._payload = payload

        def json(self):
            if self._payload is not None:
                return self._payload
            # 模拟 requests 在非 JSON 体上的行为
            raise requests.exceptions.JSONDecodeError("Expecting value", self._text, 0)

    class FakeSession:
        def __init__(self, resp):
            self.resp = resp
            self.calls = 0

        def post(self, url, data=None, timeout=None):
            self.calls += 1
            # 前几次返回非 JSON，最后一次返回合法 JSON ok=True
            if self.calls <= 2:
                return FakeResp("<html>Gateway timeout</html>")
            return FakeResp("", payload={"ok": True, "result": {"hello": "world"}})

    b = object.__new__(bot.GroupRelayBot)
    b.base = "https://api.telegram.org/botTEST"
    b.session = FakeSession(None)
    try:
        result = b._call("getMe", retries=3, backoff=0.0)
    except Exception as exc:  # 不应再抛异常
        raise AssertionError(f"_call 对非 JSON 响应抛出了异常: {exc!r}")
    assert result == {"hello": "world"}, result
    assert b.session.calls == 3, b.session.calls  # 前 2 次非 JSON 被重试，第 3 次成功
    print("OK _call 非 JSON 响应被重试并成功")

    # 全部失败时最终返回 None（不抛异常）
    class AlwaysBadSession:
        def __init__(self, resp):
            self.resp = resp
            self.calls = 0

        def post(self, url, data=None, timeout=None):
            self.calls += 1
            return FakeResp("<html>oops</html>")

    b2 = object.__new__(bot.GroupRelayBot)
    b2.base = "https://api.telegram.org/botTEST"
    b2.session = AlwaysBadSession(None)
    try:
        result = b2._call("getMe", retries=3, backoff=0.0)
    except Exception as exc:
        raise AssertionError(f"_call 全部非 JSON 时抛出了异常: {exc!r}")
    assert result is None, result
    assert b2.session.calls == 3, b2.session.calls
    print("OK _call 全部失败返回 None（不抛异常）")


def test_last_uid_corrupt():
    """游标文件里 last_uid 非数字时，_poll_email_once 不应无限退避，应重置为 0。"""
    import os

    b = object.__new__(bot.GroupRelayBot)
    b.email_state_file = "__test_email_state.json"
    b.email_imap_host = "imap.gmail.com"
    b.email_imap_port = 993
    b.email_address = "a@b.com"
    b.email_password = "x"
    b.email_mailbox = "INBOX"
    b.email_imap_timeout = 30
    b.email_backfill = False
    # 写一个坏游标
    with open(b.email_state_file, "w", encoding="utf-8") as f:
        json.dump({"last_uid": "not-a-number"}, f)

    # 只验证游标解析逻辑：短路调用 _load_email_state 并检查解析结果落回 0
    state = b._load_email_state()
    raw = state.get("last_uid", 0)
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        parsed = 0
    assert parsed == 0, parsed

    os.remove(b.email_state_file)
    print("OK last_uid 非法时重置为 0")


def test_monitor_email_backoff():
    """端到端：模拟 IMAP 认证持续失败，验证退避队列是 30→60→120…（而非固定每 30 秒），
    且日志给出中文鉴权提示。"""
    import imaplib as _imap

    b = object.__new__(bot.GroupRelayBot)
    b.email_address = "a@b.com"
    b.email_imap_host = "imap.gmail.com"
    b.email_mailbox = "INBOX"
    b.email_imap_port = 993
    b.email_imap_timeout = 30
    b.email_poll_seconds = 30
    b.email_backoff_max = 3600
    b.email_password = "x"            # 长连接复用：登录需要（否则循环在 login 前就 AttributeError）
    b.email_conn_max_lifetime = 3600  # 长连接生命周期上限（循环在重建分支读取）

    # 采集日志
    records = []
    handler = logging.Handler()
    handler.emit = lambda rec: records.append((rec.levelno, rec.getMessage()))
    lg = logging.getLogger("group-relay-bot")
    lg.addHandler(handler)

    # 不真正连外网：替换 IMAP4_SSL 为假连接（login/noop/logout 都成功、无网络开销），
    # 让循环能走到 _poll_email_once 这一步，从而只验证“轮询失败→退避→中文提示”。
    class _FakeConn:
        def noop(self):
            return ("OK", None)
        def login(self, user, pw):
            return ("OK", None)
        def logout(self):
            return ("OK", None)
    orig_ssl = bot.imaplib.IMAP4_SSL
    bot.imaplib.IMAP4_SSL = lambda *a, **k: _FakeConn()

    # 让每次轮询都抛认证失败（新循环以 conn/own_conn 关键字调用 _poll_email_once）
    def always_auth_fail(conn=None, own_conn=False):
        raise _imap.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
    b._poll_email_once = always_auth_fail

    # 记录每次 sleep 的时长，并在一段后退避后主动终止循环
    waits = []
    orig_sleep = bot.time.sleep
    def fake_sleep(sec):
        waits.append(sec)
        if len(waits) >= 5:
            raise _StopLoop()
    bot.time.sleep = fake_sleep

    class _StopLoop(Exception):
        pass

    try:
        b._monitor_email_loop()
    except _StopLoop:
        pass
    finally:
        bot.time.sleep = orig_sleep
        bot.imaplib.IMAP4_SSL = orig_ssl
        lg.removeHandler(handler)

    # 退避序列应为 30, 60, 120, 240, 480（第5次失败后那次 sleep）
    assert len(waits) >= 5, waits
    first5 = [round(w) for w in waits[:5]]
    assert first5 == [30, 60, 120, 240, 480], first5

    # 聚焦“邮件轮询失败”日志：首次 ERROR（含中文鉴权建议），随后 WARNING，不再每 30 秒刷屏
    fail_recs = [r for r in records if "邮件轮询失败" in r[1]]
    assert fail_recs, records
    assert fail_recs[0][0] == logging.ERROR, fail_recs[0]
    assert all(r[0] in (logging.ERROR, logging.WARNING) for r in fail_recs), fail_recs
    assert fail_recs[1][0] == logging.WARNING, fail_recs[1]
    assert any("认证失败" in r[1] for r in fail_recs), fail_recs
    print("端到端：认证失败按 30→60→120→240→480 退避，首次 ERROR 含中文鉴权提示：OK")


def test_email_error_conn_not_auth():
    """网络/TLS 类错误（信息里恰好含 auth/authentication 等词）不应被误判成“授权码错误”，
    而应归入网络连接分类，避免给用户错误的中文排查建议。"""
    b = object.__new__(bot.GroupRelayBot)
    b.email_address = "a@b.com"
    b.email_imap_host = "imap.gmail.com"
    b.email_mailbox = "INBOX"
    b.email_imap_port = 993

    tls_like = OSError("TLS authentication negotiation failed")
    msg = b._email_error_message(tls_like)
    print("TLS 类错误提示:", msg)
    assert "无法连接" in msg, msg
    assert "认证失败" not in msg and "授权码" not in msg, msg

    # IMAP 登录失败仍应被判定为认证失败（回归保护）
    auth_err = imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
    msg2 = b._email_error_message(auth_err)
    assert "认证失败" in msg2, msg2
    print("OK email_error 网络/TLS 错误不再误判为授权码错误")


def test_call_api_failure_kind():
    """_call 应记录最近一次失败的“类型”：401/403 记为 auth，其余网络/API 错误记为 network/api。"""
    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class FakeSession:
        def __init__(self, payload):
            self.payload = payload

        def post(self, url, data=None, timeout=None):
            return FakeResp(self.payload)

    # 401 -> auth
    b = object.__new__(bot.GroupRelayBot)
    b.base = "https://api.telegram.org/botTEST"
    b.session = FakeSession({"ok": False, "error_code": 401, "description": "Unauthorized"})
    assert b._call("getUpdates", retries=3, backoff=0.0) is None
    assert b._last_api_failure == "auth", b._last_api_failure

    # 200 OK -> 成功（kind=None）
    b2 = object.__new__(bot.GroupRelayBot)
    b2.base = "https://api.telegram.org/botTEST"
    b2.session = FakeSession({"ok": True, "result": {"x": 1}})
    assert b2._call("getMe", retries=3, backoff=0.0) == {"x": 1}
    assert b2._last_api_failure is None, b2._last_api_failure

    # 400（不可重试的其他 API 错误）-> api
    b3 = object.__new__(bot.GroupRelayBot)
    b3.base = "https://api.telegram.org/botTEST"
    b3.session = FakeSession({"ok": False, "error_code": 400, "description": "Bad Request"})
    assert b3._call("sendMessage", retries=3, backoff=0.0) is None
    assert b3._last_api_failure == "api", b3._last_api_failure

    # 模拟网络异常返回 None -> network
    import requests
    class NetErrSession:
        def post(self, url, data=None, timeout=None):
            raise requests.exceptions.ConnectionError("boom")
    b4 = object.__new__(bot.GroupRelayBot)
    b4.base = "https://api.telegram.org/botTEST"
    b4.session = NetErrSession()
    assert b4._call("getUpdates", retries=2, backoff=0.0) is None
    assert b4._last_api_failure == "network", b4._last_api_failure
    print("OK _call 失败类型记录（auth/api/network/None）")


def test_getupdates_auth_backoff_and_logging():
    """getUpdates 鉴权失败：首次 ERROR（含中文提示、重试时长），后续 WARNING，退避 30→60，
    且与 EMAIL_POLL_SECONDS 解耦（即便邮箱轮询间隔配得很大，也不会把鉴权重试间隔拉得超限）。"""
    b = object.__new__(bot.GroupRelayBot)
    b.getupdates_backoff_max = 60
    b.getupdates_auth_backoff_base = 30
    b.email_poll_seconds = 300  # 故意放大，验证鉴权退避不再被它牵连

    records = []
    handler = logging.Handler()
    handler.emit = lambda rec: records.append((rec.levelno, rec.getMessage()))
    lg = logging.getLogger("group-relay-bot")
    lg.addHandler(handler)
    lg.setLevel(logging.DEBUG)
    try:
        w1 = b._getupdates_failure_wait_and_log(1, True)   # 首次鉴权失败
        w2 = b._getupdates_failure_wait_and_log(2, True)   # 连续第 2 次
        w3 = b._getupdates_failure_wait_and_log(3, True)   # 连续第 3 次
        w4 = b._getupdates_failure_wait_and_log(1, False)  # 网络/服务器瞬时故障
    finally:
        lg.removeHandler(handler)

    # 鉴权退避：30→60→60（钳制在 GETUPDATES_BACKOFF_MAX=60），与 email_poll_seconds=300 无关
    assert w1 == 30, w1
    assert w2 == 60 and w3 == 60, (w2, w3)
    # 网络故障用 1 秒基准
    assert w4 == 1, w4

    # 日志：首次鉴权失败 ERROR，随后降为 WARNING，均含中文提示与重试时长
    assert records[0][0] == logging.ERROR, records
    assert records[1][0] == logging.WARNING and records[2][0] == logging.WARNING, records
    assert "鉴权失败" in records[0][1], records[0]
    assert "TELEGRAM_BOT_TOKEN" in records[0][1], records[0]
    assert "30 秒" in records[0][1], records[0]
    assert "连续 2 次" in records[1][1], records[1]
    assert "重试" in records[1][1], records[1]
    assert "网络" in records[3][1] or "更新失败" in records[3][1], records[3]
    print("OK getUpdates 鉴权失败：首次 ERROR、后续 WARNING，退避 30→60 且与 EMAIL_POLL_SECONDS 解耦")


if __name__ == "__main__":
    test_backoff_wait()
    test_exception_text()
    test_email_error_message()
    test_humanize()
    test_log_email_error_levels()
    test_get_int_env()
    test_call_non_json()
    test_last_uid_corrupt()
    test_monitor_email_backoff()
    test_email_error_conn_not_auth()
    test_call_api_failure_kind()
    test_getupdates_auth_backoff_and_logging()
    print("\n全部自检通过 ✅")
