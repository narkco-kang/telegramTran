#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram 群聊转播机器人（增强版 + 邮件转发）
=========================================

功能：
  1. 自动登记机器人所在的每个群组 / 超级群 / 频道的 chat_id（事件驱动，无需手动填写）。
  2. 【邮件转发】通过 IMAP 轮询邮箱，把收到的每一封新邮件转发到目标群组（正文 + 可选附件）。
  3. 也可选择继续转发私聊消息（RELAY_MODE 控制），并支持白名单、按群开关、管理权限、群发测试。

工作机制：
  - Telegram 不允许机器人主动列出自己加入的群组，只能被动收到群组事件。因此用两类事件自动登记：
      * my_chat_member —— 机器人被拉入 / 移出群组时收到（最可靠，无论隐私模式都会收到）。
      * message / channel_post —— 群组、超级群、频道里的任意消息（兜底）。
  - 邮件转发：后台线程用 IMAP4_SSL 轮询邮箱，按 UID 去重，把新邮件转为文本（HTML 转纯文本）发送到各群组。

配置（.env）：
  TELEGRAM_BOT_TOKEN       机器人 Token（必须）
  RELAY_MODE               转发模式：email=只转发邮件；dm=只转发私聊；both=都转发（默认 email）
  EMAIL_IMAP_HOST          邮箱 IMAP 服务器，如 imap.gmail.com / imap.qq.com / imap.163.com
  EMAIL_IMAP_PORT          端口（默认 993）
  EMAIL_ADDRESS            邮箱账号（IMAP 登录名）
  EMAIL_PASSWORD           邮箱密码/应用专用密码/授权码
  EMAIL_MAILBOX            邮箱（默认 INBOX）
  EMAIL_POLL_SECONDS       轮询间隔秒（默认 30）
  EMAIL_BACKOFF_MAX        连续失败后退避重试的最大等待秒数（默认 3600，即最多 1 小时）
  EMAIL_IMAP_TIMEOUT       IMAP 连接/读写超时秒（默认 30；防止服务器挂起时线程卡死）
  GETUPDATES_BACKOFF_MAX   getUpdates 长轮询连续失败后的最大退避秒数（默认 60）
  GETUPDATES_AUTH_BACKOFF_BASE  getUpdates Token 鉴权失败时的退避初始基准秒数（默认 30，与 EMAIL_POLL_SECONDS 解耦）
  EMAIL_BACKFILL           是否转发启动前已存在的邮件（默认 false）
  EMAIL_FORWARD_ATTACHMENTS  是否转发附件（默认 false）
  EMAIL_STATE_FILE         邮件游标持久化文件（默认 email.json）
  CONFIRM_FORWARD          转发后是否发确认回执（true/false，默认 true）
  IGNORE_COMMANDS_IN_PRIVATE  私聊里的 /xxx 命令是否不转发（默认 true）
  FORWARD_PREFIX           转播前缀文本（可选，发在每条转发之前）
  FORWARD_TARGETS          只转发到这些 chat_id（逗号分隔，可选；留空则转发到所有启用群组）
  ADMIN_IDS                允许操控/触发转播的 Telegram 用户 ID（逗号分隔，可选；留空则任何私聊都触发）
  LOG_LEVEL                日志级别（默认 INFO）
  LOG_FILE                 日志文件（默认 bot.log）
  PID_FILE                 PID 文件（默认 bot.pid）
  LOCK_FILE                单实例互斥锁文件（默认 bot.lock）

后台运行：
  - 用 start.bat 通过 pythonw 在后台启动（无控制台窗口，日志写入 bot.log）。
  - 停止：运行 stop.bat（读取 bot.pid 后用 taskkill 结束）。
  - 前台调试：python bot.py
  - 只校验 Telegram 配置/token：python bot.py --check
  - 校验 IMAP 邮箱连通性：python bot.py --check-email

私聊命令：
  /help            帮助
  /groups          列出所有已登记群组及 chat_id、开关状态
  /on <chat_id>    启用某个群组（加入转发目标）
  /off <chat_id>   停用某个群组（不转发）
  /clear_groups    清空登记
  /broadcast <文本> 向所有目标群组(启用/白名单)发送一条测试消息并统计结果
  /list_targets    列出当前目标群组
"""

import os
import re
import sys
import json
import html
import time
import imaplib
import email
import email.header
import email.utils
import threading
import atexit
import logging

import requests
from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger("group-relay-bot")

# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def parse_bool(value, default=False):
    if value is None:
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


def parse_id_list(value):
    """把 "123, 456" 或 "123 456" 之类的字符串解析成 int 列表。"""
    if value is None:
        return []
    result = []
    for part in re.split(r"[\s,]+", str(value).strip()):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            result.append(int(cleaned))
        except ValueError:
            log.warning("忽略无效的 ID: %s", cleaned)
    return result


def _get_int_env(name, default):
    """安全读取整数型环境变量：缺失/非法时回退到默认值并给出中文警告。

    避免 .env 里把 EMAIL_POLL_SECONDS 之类误配成非数字（如 "30秒"）时，
    机器人在启动阶段就因 int() 抛异常而崩溃。
    """
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        log.warning("配置项 %s=%r 不是合法整数，已回退到默认值 %d。", name, raw, default)
        return default


# --------------------------------------------------------------------------- #
# 邮件辅助函数
# --------------------------------------------------------------------------- #
def decode_mime_header(value, default="utf-8"):
    """解码 MIME 编码的邮件头（Subject/From 等）。"""
    if not value:
        return ""
    try:
        parts = email.header.decode_header(value)
    except Exception:
        return value
    out = []
    for part, charset in parts:
        if isinstance(part, bytes):
            try:
                out.append(part.decode(charset or default, errors="replace"))
            except (LookupError, TypeError):
                out.append(part.decode(default, errors="replace"))
        else:
            out.append(part)
    return "".join(out)


def parse_email_address(value):
    """解析邮件 From 字段，返回 (显示名, 邮箱地址)。"""
    if not value:
        return "", ""
    try:
        name, addr = email.utils.parseaddr(value)
    except Exception:
        return "", value
    return name, addr


def html_to_text(html_str):
    """把 HTML 正文粗略转成纯文本。"""
    if not html_str:
        return ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html_str)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|tr|li|h[1-6])>", "\n", text)
    text = re.sub(r"(?i)<[^>]+>", "", text)
    return html.unescape(text)


# 邮件正文在 Telegram 消息里的最大字符数（Telegram 单条上限约 4096）
EMAIL_BODY_MAX = 3800


def _exception_text(exc):
    """把异常转成可读文本。

    imaplib 常在异常里以字节串携带错误信息（如 b'[AUTHENTICATIONFAILED] ...'），
    str(exc) 会保留 b'...' 的 repr，日志里很难看。这里优先取原始 bytes 并解码，
    让最终落到日志的中文提示更干净可读。
    """
    # 优先直接解码 imaplib 抛出的 bytes 参数
    if getattr(exc, "args", None) and isinstance(exc.args[0], bytes):
        try:
            return exc.args[0].decode("utf-8", errors="replace")
        except Exception:
            pass
    try:
        text = str(exc)
    except Exception:
        text = ""
    text = (text or exc.__class__.__name__).strip()
    # 兜底：如果仍是以 b'...' 形式出现的 bytes repr，去掉包装
    if text.startswith("b'") and text.endswith("'"):
        try:
            return text[2:-1].encode().decode("unicode_escape", errors="replace")
        except Exception:
            return text
    return text


# --------------------------------------------------------------------------- #
# 机器人主体
# --------------------------------------------------------------------------- #
class GroupRelayBot:
    def __init__(self):
        self.token = os.getenv("TELEGRAM_BOT_TOKEN")
        if not self.token:
            raise SystemExit("未找到 TELEGRAM_BOT_TOKEN，请在 .env 文件中设置。")

        self.base = f"https://api.telegram.org/bot{self.token}"
        self.session = requests.Session()  # 复用连接，避免每次重建

        # 最近一次 Telegram API 调用的失败类型，取值：
        #   None      —— 成功
        #   "auth"    —— 401/403 鉴权失败（Token 无效/被删除/权限不足）
        #   "network" —— 网络/超时/非 JSON 等可重试故障
        #   "api"     —— 其他 API 错误（不可重试）
        # 供 getUpdates 主循环据此给出更明确的日志提示与退避策略。
        self._last_api_failure = None

        # 行为配置
        self.confirm_forward = parse_bool(os.getenv("CONFIRM_FORWARD"), True)
        self.ignore_commands = parse_bool(os.getenv("IGNORE_COMMANDS_IN_PRIVATE"), True)
        self.prefix = os.getenv("FORWARD_PREFIX", "")
        self.admin_ids = parse_id_list(os.getenv("ADMIN_IDS"))       # 空 = 允许任何私聊触发
        self.targets = set(parse_id_list(os.getenv("FORWARD_TARGETS")))  # 空 = 转发到所有启用群组

        # 转发模式：email=只转发邮件；dm=只转发私聊；both=都转发
        self.relay_mode = os.getenv("RELAY_MODE", "email").strip().lower()

        # 邮件（IMAP）配置
        self.email_imap_host = os.getenv("EMAIL_IMAP_HOST", "").strip()
        self.email_imap_port = _get_int_env("EMAIL_IMAP_PORT", 993)
        self.email_address = os.getenv("EMAIL_ADDRESS", "").strip()
        self.email_password = os.getenv("EMAIL_PASSWORD", "")
        self.email_mailbox = os.getenv("EMAIL_MAILBOX", "INBOX").strip()
        self.email_poll_seconds = _get_int_env("EMAIL_POLL_SECONDS", 30)
        # 连续失败时的指数退避上限（秒）。认证/网络失败后逐次加倍等待，避免每 30 秒刷屏报错。
        self.email_backoff_max = _get_int_env("EMAIL_BACKOFF_MAX", 3600)
        # IMAP 连接/读写超时（秒）。防止邮件服务器挂起时线程一直卡住。
        self.email_imap_timeout = _get_int_env("EMAIL_IMAP_TIMEOUT", 30)
        self.email_backfill = parse_bool(os.getenv("EMAIL_BACKFILL"), False)
        self.email_forward_attachments = parse_bool(os.getenv("EMAIL_FORWARD_ATTACHMENTS"), False)
        self._email_enabled = bool(
            self.email_imap_host and self.email_address and self.email_password
        )
        # getUpdates 长轮询连续失败时的指数退避上限（秒）。断网 / Token 失效等情况下，
        # 避免长轮询每 1 秒就刷屏报错。
        self.getupdates_backoff_max = _get_int_env("GETUPDATES_BACKOFF_MAX", 60)
        # getUpdates 在「Token 鉴权失败(401/403)」时的退避初始基准（秒）。
        # 与 EMAIL_POLL_SECONDS 逻辑解耦：鉴权失败属配置性错误，用明显大于网络瞬时故障
        # (1 秒)的初始退避；同时钳制到 GETUPDATES_BACKOFF_MAX 以内，避免 EMAIL_POLL_SECONDS
        # 配置得很大时，连带把鉴权失败的重试间隔也拉得远超退避上限（_backoff_wait 会把 cap
        # 抬到 base，若 base 过大则 GETUPDATES_BACKOFF_MAX 形同虚设）。
        self.getupdates_auth_backoff_base = min(
            max(1, _get_int_env("GETUPDATES_AUTH_BACKOFF_BASE", 30)),
            self.getupdates_backoff_max,
        )

        # —— 反封锁 / 降低登录频率相关配置 ——
        # 每次对 IMAP 服务器“连接+登录”都可能触发 Gmail/163/QQ 的多端登录风控或临时封锁。
        # 因此默认让邮件线程尽量保持一条长连接复用（见 _monitor_email_loop），连续失败时
        # 退避到底（上限 EMAIL_BACKOFF_MAX，默认 1 小时），而不是每 30 秒重登录刷屏。
        # 注：Python 3.10 的 imaplib 无内建 IDLE，这里用“长连接复用 + NOOP 保活”实现同样的
        # 降登录效果。此配置控制单条长连接的最大生命周期，超过后主动重建。
        self.email_conn_max_lifetime = _get_int_env("EMAIL_CONN_MAX_LIFETIME", 3600)   # 单条长连接最大使用时长，超过后主动重建

        # 共享状态锁（getUpdates 线程与邮件线程都会访问 self.groups）
        self._lock = threading.Lock()

        # 持久化文件
        self.group_file = os.getenv("GROUPS_FILE", "groups.json")
        self.offset_file = os.getenv("OFFSET_FILE", "offset.json")
        self.log_file = os.getenv("LOG_FILE", "bot.log")
        self.pid_file = os.getenv("PID_FILE", "bot.pid")
        self.lock_file = os.getenv("LOCK_FILE", "bot.lock")
        self.email_state_file = os.getenv("EMAIL_STATE_FILE", "email.json")

        # pythonw.exe（无控制台）启动时，不挂控制台日志，只写文件
        self._under_pythonw = sys.executable.lower().endswith("pythonw.exe")

        self.groups = {}    # {chat_id(str): {title, type, registered_at, enabled}}
        self.offset = 0     # getUpdates 游标
        self.bot_info = None

        self._setup_logging()

    def _setup_logging(self):
        """设置日志：始终写文件；仅当有真实控制台时才输出到 stderr。"""
        log = logging.getLogger("group-relay-bot")
        # 清空已有 handler，避免多次实例化重复
        for h in list(log.handlers):
            log.removeHandler(h)
        log.setLevel(getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO))
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

        fh = logging.FileHandler(self.log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)

        if not self._under_pythonw:
            sh = logging.StreamHandler(sys.stderr)
            sh.setFormatter(fmt)
            log.addHandler(sh)

        log.propagate = False

    # ---------------- 进程文件 ---------------- #
    def _write_pid(self):
        try:
            with open(self.pid_file, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except OSError as exc:
            log.warning("写入 %s 失败: %s", self.pid_file, exc)

    def _remove_pid(self):
        try:
            if os.path.exists(self.pid_file):
                os.remove(self.pid_file)
        except OSError as exc:
            log.warning("删除 %s 失败: %s", self.pid_file, exc)

    def _acquire_single_instance(self):
        """用排他锁文件保证单实例（Windows 友好，跨进程互斥）。返回是否取得锁。"""
        if os.name != "nt":
            return True
        try:
            import msvcrt
        except ImportError:
            return True
        try:
            fh = open(self.lock_file, "a+", encoding="utf-8")
            fh.write("0")
            fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            self._lock_handle = fh
            return True
        except OSError:
            log.error("检测到已有机器人实例在运行（锁文件 %s 被占用），本实例退出。", self.lock_file)
            return False

    # ---------------- Telegram API ---------------- #
    def _call(self, method, retries=3, backoff=2.0, **params):
        """调用 Telegram API，网络/5xx 错误时退避重试。返回 result 或 None。

        健壮性：对"非 JSON 响应"（如网关/代理返回 HTML 错误页、上游超时的纯文本）
        也按网络异常处理并重试，而不是让 resp.json() 抛 ValueError 直接击穿主循环。
        返回 None 时由调用方（getUpdates 主循环）按连续失败做指数退避。
        """
        url = f"{self.base}/{method}"
        last = None
        for attempt in range(1, retries + 1):
            try:
                resp = self.session.post(url, data=params, timeout=70)
            except requests.exceptions.RequestException as exc:
                last = exc
                self._last_api_failure = "network"
                log.warning("请求 %s 网络异常(第%d次): %s", method, attempt, exc)
                time.sleep(backoff * attempt)
                continue

            # 解析响应体；非 JSON 时按网络异常对待并重试
            try:
                data = resp.json()
            except (ValueError, requests.exceptions.RequestException) as exc:
                last = exc
                self._last_api_failure = "network"
                log.warning("请求 %s 返回非 JSON 响应(第%d次, HTTP %s): %s",
                            method, attempt, getattr(resp, "status_code", "?"), exc)
                time.sleep(backoff * attempt)
                continue

            if data.get("ok"):
                self._last_api_failure = None
                return data.get("result")

            code = data.get("error_code")
            desc = data.get("description")
            # 429 限流 / 5xx 可重试，其余直接放弃
            if code in (429, 500, 502, 503, 504):
                retry_after = data.get("parameters", {}).get("retry_after", backoff * attempt)
                log.warning("%s 返回 %s，%ss 后重试(第%d次): %s", method, code, retry_after, attempt, desc)
                time.sleep(max(retry_after, 1))
                continue
            # 鉴权失败(401/403)：给明确中文提示，而不是只让用户看到英文错误号。
            if code in (401, 403):
                self._last_api_failure = "auth"
                log.error("%s 鉴权失败(code=%s): %s。请检查 TELEGRAM_BOT_TOKEN 是否有效、"
                          "机器人是否被 @BotFather 删除，或发送方是否已把机器人拉黑。",
                          method, code, desc)
                return None
            self._last_api_failure = "api"
            log.warning("%s 失败(code=%s): %s", method, code, desc)
            return None
        self._last_api_failure = "network"
        log.error("%s 重试 %d 次后仍失败: %s", method, retries, last)
        return None

    def send_message(self, chat_id, text, **extra):
        return self._call("sendMessage", chat_id=chat_id, text=text, **extra)

    def forward_message(self, chat_id, from_chat_id, message_id):
        return self._call(
            "forwardMessage",
            chat_id=chat_id,
            from_chat_id=from_chat_id,
            message_id=message_id,
        )

    # ---------------- 持久化 ---------------- #
    def load_groups(self):
        try:
            with open(self.group_file, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            data = {}
        # 兼容旧数据：补上 enabled 字段
        for cid, info in data.items():
            if isinstance(info, dict):
                info.setdefault("enabled", True)
        # 关键：更新 self.groups，让持久化的群组在启动时被加载
        with self._lock:
            self.groups = data
        return data

    def save_groups(self):
        try:
            with open(self.group_file, "w", encoding="utf-8") as f:
                json.dump(self.groups, f, ensure_ascii=False, indent=2)
        except OSError as exc:
            log.error("写入 %s 失败: %s", self.group_file, exc)

    def load_offset(self):
        try:
            with open(self.offset_file, encoding="utf-8") as f:
                return int(json.load(f).get("offset", 0))
        except (OSError, json.JSONDecodeError, ValueError):
            return 0

    def save_offset(self):
        try:
            with open(self.offset_file, "w", encoding="utf-8") as f:
                json.dump({"offset": self.offset}, f)
        except OSError as exc:
            log.error("写入 %s 失败: %s", self.offset_file, exc)

    # ---------------- 群组登记 ---------------- #
    def register_group(self, chat, enabled=True):
        chat_type = chat.get("type")
        if chat_type not in ("group", "supergroup", "channel"):
            return False

        cid = str(chat["id"])
        with self._lock:
            if cid in self.groups:
                # 更新标题
                title = chat.get("title", self.groups[cid].get("title", "(未命名)"))
                if title != self.groups[cid].get("title"):
                    self.groups[cid]["title"] = title
                    self.save_groups()
                return False

            self.groups[cid] = {
                "title": chat.get("title", "(未命名)"),
                "type": chat_type,
                "registered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "enabled": enabled,
            }
            self.save_groups()
        log.info("已自动登记群组：%s（chat_id=%s）", self.groups[cid]["title"], cid)
        return True

    def unregister_group(self, chat_id):
        cid = str(chat_id)
        with self._lock:
            removed = self.groups.pop(cid, None)
            if removed is not None:
                self.save_groups()
        if removed is not None:
            log.info("已移除群组登记：%s（chat_id=%s）", removed["title"], cid)
        return removed is not None

    def set_group_enabled(self, chat_id, enabled):
        cid = str(chat_id)
        with self._lock:
            if cid not in self.groups:
                return False
            self.groups[cid]["enabled"] = bool(enabled)
            self.save_groups()
        log.info("群组 %s 已%s", cid, "启用" if enabled else "停用")
        return True

    # ---------------- 目标群组解析 ---------------- #
    def resolve_targets(self):
        """返回本轮要转发到的目标 chat_id 列表（去重）。"""
        with self._lock:
            if self.targets:
                # 白名单模式：只转发白名单里、且已登记并启用的群组
                ids = [str(t) for t in self.targets if str(t) in self.groups and self.groups[str(t)].get("enabled", True)]
            else:
                # 全部启用群组
                ids = [cid for cid, info in self.groups.items() if info.get("enabled", True)]
            return list(dict.fromkeys(ids))  # 去重并保持顺序

    # ---------------- 权限 ---------------- #
    def is_admin(self, user_id):
        if not self.admin_ids:
            return True  # 未配置，默认放行任何私聊
        return user_id in self.admin_ids

    # ---------------- 转发 ---------------- #
    def forward_to_groups(self, message):
        targets = self.resolve_targets()
        if not targets:
            return 0, 0, "无可用目标群组。请先把机器人拉进群组，或用 /on 启用。"

        src_chat = message.get("chat", {})
        msg_id = message.get("message_id")
        ok = 0
        failed = []

        if self.prefix:
            for cid in targets:
                self.send_message(cid, self.prefix)

        for cid in targets:
            result = self.forward_message(cid, src_chat["id"], msg_id)
            if result:
                ok += 1
            else:
                failed.append(cid)
                self.set_group_enabled(cid, False)  # 持续失败视为该群不可用，自动停用

        note = ""
        if failed:
            note = f"，{len(failed)} 个失败已停用"
        return ok, len(targets) - ok, note

    # ---------------- 邮件转发 ---------------- #
    def _send_file(self, method, chat_id, field, filename, payload, caption=None):
        """用 multipart 上传附件（sendPhoto / sendDocument）。"""
        url = f"{self.base}/{method}"
        data = {"chat_id": chat_id}
        if caption:
            data["caption"] = caption[:1024]
        files = {field: (filename, payload)}
        try:
            resp = self.session.post(url, data=data, files=files, timeout=70)
        except requests.exceptions.RequestException as exc:
            log.error("%s 网络异常: %s", method, exc)
            return None
        # 非 JSON 响应（网关/代理错误页）不要用 resp.json() 击穿调用线程
        try:
            result = resp.json()
        except (ValueError, requests.exceptions.RequestException) as exc:
            log.warning("%s 返回非 JSON 响应(HTTP %s): %s", method,
                        getattr(resp, "status_code", "?"), exc)
            return None
        if result.get("ok"):
            return result.get("result")
        log.warning("%s 失败(code=%s): %s", method, result.get("error_code"), result.get("description"))
        return None

    def _email_attachments(self, msg):
        """收集邮件附件，返回 [(filename, bytes, content_type), ...]。"""
        atts = []
        for idx, part in enumerate(msg.walk()):
            if part.is_multipart():
                continue
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html"):
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            filename = part.get_filename()
            if not filename:
                filename = f"Attachment_{idx}"
            atts.append((filename, payload, ctype))
        return atts

    def _decode_part(self, part):
        payload = part.get_payload(decode=True)
        if payload is None:
            return part.get_payload() or ""
        charset = part.get_content_charset() or "utf-8"
        if isinstance(payload, bytes):
            try:
                return payload.decode(charset, errors="replace")
            except (LookupError, TypeError):
                return payload.decode("utf-8", errors="replace")
        return str(payload)

    def _email_body_text(self, msg):
        """返回邮件正文纯文本：优先 text/plain，否则剥离 HTML，最后兜底原始 payload。"""
        plain = None
        html_part = None
        for part in msg.walk():
            if part.is_multipart():
                continue
            ctype = part.get_content_type()
            if ctype == "text/plain" and plain is None:
                plain = self._decode_part(part)
            elif ctype == "text/html" and html_part is None:
                html_part = self._decode_part(part)
        if plain is not None:
            return plain.strip()
        if html_part is not None:
            return html_to_text(html_part).strip()
        return (msg.get_payload() or "").strip()

    def _format_email_date(self, raw_date):
        """把邮件 Date 头转成易读字符串；解析失败则保留原始值。"""
        if not raw_date:
            return ""
        try:
            dt = email.utils.parsedate_to_datetime(raw_date)
            return dt.strftime("%Y-%m-%d %H:%M:%S %Z")
        except Exception:
            return raw_date

    def _build_email_text(self, msg):
        subject = decode_mime_header(msg.get("Subject", "")) or "(无主题)"
        name, addr = parse_email_address(msg.get("From", ""))
        sender = f"{name} <{addr}>" if name else (addr or "(未知发件人)")
        body = self._email_body_text(msg)
        lines = ["📧 收到新邮件"]
        lines.append(f"发件人：{sender}")
        lines.append(f"主题：{subject}")
        date = self._format_email_date(msg.get("Date", ""))
        if date:
            lines.append(f"时间：{date}")
        lines.append("")
        body = body or "(无正文)"
        if len(body) > EMAIL_BODY_MAX:
            body = body[:EMAIL_BODY_MAX] + "\n…（正文过长已截断）"
        lines.append(body)
        return "\n".join(lines)

    def _post_email_message(self, chat_id, text, attachments):
        """把一封邮件投递到某个群：先发文本消息，再逐个发附件。"""
        if text:
            self.send_message(chat_id, text)
        for filename, payload, ctype in attachments:
            if ctype.startswith("image/"):
                self._send_file("sendPhoto", chat_id, "photo", filename, payload)
            else:
                self._send_file("sendDocument", chat_id, "document", filename, payload)

    def _forward_email_to_groups(self, msg):
        targets = self.resolve_targets()
        if not targets:
            log.warning("收到邮件，但没有可转发的群组（请先把机器人拉进群组）。 subject=%s",
                        decode_mime_header(msg.get("Subject", "")))
            return
        text = self._build_email_text(msg)
        attachments = self._email_attachments(msg) if self.email_forward_attachments else []
        for cid in targets:
            try:
                self._post_email_message(cid, text, attachments)
            except Exception as exc:
                log.exception("向群组 %s 投递邮件出错: %s", cid, exc)
        log.info("已转发邮件到 %d 个群组（附件 %d 个）。", len(targets), len(attachments))

    def _load_email_state(self):
        try:
            with open(self.email_state_file, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_email_state(self, last_uid):
        try:
            with open(self.email_state_file, "w", encoding="utf-8") as f:
                json.dump({"last_uid": last_uid}, f)
        except OSError as exc:
            log.error("写入 %s 失败: %s", self.email_state_file, exc)

    def _poll_email_once(self, conn=None, own_conn=False):
        """拉取一次新邮件并转发。

        conn：可传入一个已登录的 IMAP 连接以复用（长连接模式）；为 None 时新建。
        own_conn：True 表示本方法是连接的创建者（退出时需要负责 logout/关闭）。
        返回：成功返回 None（或非空表示需刷新游标）；失败抛异常交由外层退避。
        """
        state = self._load_email_state()
        try:
            last_uid = int(state.get("last_uid", 0))
        except (TypeError, ValueError):
            # 游标文件被写坏（如 last_uid 非数字）时重置为 0，而不是让异常把
            # 整个邮件线程带进无限退避——否则即使服务器正常也永远无法恢复。
            last_uid = 0
            log.warning("邮件游标文件 %s 中的 last_uid=%r 无效，已重置为 0。",
                        self.email_state_file, state.get("last_uid"))
        conn = conn or imaplib.IMAP4_SSL(
            self.email_imap_host, self.email_imap_port, timeout=self.email_imap_timeout
        )
        if not self._imap_logged_in(conn):
            conn.login(self.email_address, self.email_password)
        try:
            typ, select_data = conn.select(self.email_mailbox, readonly=True)
            if typ != "OK":
                # 订阅/选择邮箱失败（如 mailbox 不存在、权限不足或协议异常）。
                # 不能用 log.error + return：那会被外层当成“本轮成功”从而跳过退避，
                # 造成每 30 秒刷屏。改为抛异常，交给外层按退避重试。
                detail = _exception_text(select_data) if select_data else typ
                raise imaplib.IMAP4.error(
                    "选择邮箱失败（mailbox=%s）：%s" % (self.email_mailbox, detail)
                )

            typ, data = conn.uid("search", None, "ALL")
            if typ != "OK" or not data[0]:
                return
            uids = [int(x) for x in data[0].split()]

            if not state and uids:
                # 首次运行默认跳过已存在邮件，只转发之后新到的；BACKFILL=true 则把已有邮件也转发
                last_uid = 0 if self.email_backfill else max(uids)
                self._save_email_state(last_uid)
                if not self.email_backfill:
                    return

            for uid in uids:
                if uid <= last_uid:
                    continue
                try:
                    # 关键：uid 必须是字节/字符串，不能是 int，否则 imaplib 报
                    # "can't concat int to bytes"
                    typ, msg_data = conn.uid("fetch", str(uid), "(RFC822)")
                    if typ == "OK" and msg_data and msg_data[0] and msg_data[0][1]:
                        raw = msg_data[0][1]
                        msg = email.message_from_bytes(raw)
                        self._forward_email_to_groups(msg)
                except Exception as exc:
                    log.exception("处理邮件 uid=%s 出错，下一轮将重试: %s", uid, exc)
                    break  # 出错则停止本轮，保留游标，下一轮重试（避免丢失邮件）
                last_uid = max(last_uid, uid)

            if uids:
                self._save_email_state(last_uid)
        finally:
            if own_conn:
                try:
                    conn.logout()
                except Exception:
                    pass

    def _imap_logged_in(self, conn):
        """判断一个 IMAP 连接是否仍处于已登录状态（用 NOOP 探活，不重登录）。"""
        try:
            typ, _ = conn.noop()
            return typ == "OK"
        except Exception:
            return False

    def _humanize_duration(self, seconds):
        """把秒数格式化为易读的中文时长（用于日志提示）。"""
        seconds = int(seconds)
        if seconds < 60:
            return f"{seconds} 秒"
        minutes = round(seconds / 60)
        if minutes < 60:
            return f"{minutes} 分钟"
        return f"{round(seconds / 3600)} 小时"

    def _backoff_wait(self, failures, base, cap):
        """通用指数退避：连续失败 failures 次后，等待 base * 2^(failures-1) 秒，上限 cap。

        对超大失败次数做指数钳制，避免 2**n 算出天文数字；同时防御 base/cap/failures 的
        非法取值（负数、0、非数字），保证返回始终是 >=1 的合理秒数。
        """
        failures = max(1, int(failures))
        base = max(1, int(base))
        cap = max(base, max(1, int(cap)))
        exponent = min(failures - 1, 31)  # 2^31 秒(约 68 年)远超任何合理上限
        return min(base * (2 ** exponent), cap)

    def _email_backoff_wait(self, failures):
        """连续失败次数 -> 下次重试等待秒数（指数退避，带上限）。

        第 n 次失败后等待 EMAIL_POLL_SECONDS * 2^(n-1) 秒，但不超过 EMAIL_BACKOFF_MAX，
        从而认证失败/断网时不会固定每 EMAIL_POLL_SECONDS 秒刷屏报错。
        """
        return self._backoff_wait(failures, self.email_poll_seconds, self.email_backoff_max)

    def _email_error_message(self, exc):
        """把邮件轮询异常转成清晰、可操作的中文提示，用于日志。

        重点：对“认证失败”给出明确的中文排查建议，而不是只打印原始英文异常。
        """
        text = _exception_text(exc)
        low = text.lower()

        # —— 登录被服务器安全拦截（如 163 的 “Unsafe Login” IP 风控）——
        # 出现在认证成功前，本质是“账号/授权码正确但当前网络 IP 不被信任”。
        # 注意：只用精确短语匹配，避免“ip”这类过泛的子串把普通网络错误误判成风控。
        if any(k in low for k in (
            "unsafe login", "unsafe_login", "please contact kefu",
            "not allowed from", "from this ip", "ip is not allowed", "untrusted",
        )):
            return (
                "邮箱登录被服务器安全拦截（常见为 163 的“Unsafe Login”IP 风控）："
                "这通常说明账号/授权码正确，但当前网络 IP 不被服务器信任（多见于数据中心/境外/代理 IP）。"
                "请改用常用网络环境（家用/办公本机）运行；若仍被拦，请到邮箱网页版确认安全提醒。原始错误：%s" % text
            )

        # —— 认证相关（登录失败 / 授权码错误 / 风控拦截）——
        # 只匹配明确的鉴权失败短语，避免把 TLS/网络类错误（信息里恰好含 auth/password
        # 等词）误判成“授权码错误”而误导用户去改授权码。
        if any(k in low for k in (
            "authenticationfailed", "authorizationfailed",
            "authentication failed", "authorization failed",
            "login failed", "loginfailed",
            "invalid credentials", "invalid login", "invalid password",
        )):
            return (
                "邮件账号认证失败（请检查 EMAIL_ADDRESS / EMAIL_PASSWORD）："
                "163 / QQ 邮箱必须使用“授权码”而不是登录密码，Gmail 需开启两步验证并使用“应用专用密码”；"
                "同时请确认账号未被临时锁定或触发安全风控。原始错误：%s" % text
            )
        # 兜底：仅当确实是在 IMAP 登录/授权阶段抛出的 IMAP4.error（而非网络/SSL 错误），
        # 且出现“incorrect/password/username/auth”等宽泛词时才判定为认证失败；
        # 否则交由下面的连接/网络分类，避免把 TLS 握手、代理拦截等误报成授权码错误。
        if isinstance(exc, imaplib.IMAP4.error) and any(k in low for k in (
            "incorrect", "password", "username", "auth",
        )):
            return (
                "邮件账号认证失败（请检查 EMAIL_ADDRESS / EMAIL_PASSWORD）："
                "163 / QQ 邮箱必须使用“授权码”而不是登录密码，Gmail 需开启两步验证并使用“应用专用密码”；"
                "同时请确认账号未被临时锁定或触发安全风控。原始错误：%s" % text
            )

        # —— 连接 / 网络 / TLS 相关 ——
        if isinstance(exc, OSError) or any(k in low for k in (
            "timed out", "timeout", "getaddrinfo", "name or service",
            "connection refused", "connection reset", "connection",
            "unable to connect", "ssl", "certificate", "handshake",
        )):
            return (
                "无法连接邮件服务器（请检查网络、EMAIL_IMAP_HOST / EMAIL_IMAP_PORT，"
                "并确认防火墙/代理未拦截、服务器当前可达）：%s" % text
            )

        # —— 其他 IMAP 协议 / 邮箱选择等问题 ——
        if isinstance(exc, imaplib.IMAP4.error):
            return (
                "邮件 IMAP 操作失败（请确认用户名/邮箱、EMAIL_MAILBOX 是否正确，"
                "以及该邮箱是否已开启 IMAP 服务）：%s" % text
            )

        return "邮件轮询出错：%s" % text

    def _log_email_error(self, exc, failures, wait):
        """记录一次邮件轮询失败。

        首次失败用 ERROR 级别（含完整中文排查建议），后续连续失败用 WARNING 并随退避
        逐次拉长重试间隔，避免认证失败/断网时每 30 秒刷屏报错。
        """
        message = self._email_error_message(exc)
        level = log.error if failures == 1 else log.warning
        level("邮件轮询失败（第 %d 次）：%s。将在 %s后重试。",
              failures, message, self._humanize_duration(wait))

    def _getupdates_failure_wait_and_log(self, failures, is_auth):
        """getUpdates 连续失败时：计算退避秒数、记录日志，并返回下次重试的等待秒数。

        鉴权失败(401/403)属配置性错误：用较大的初始退避并给出明确中文排查提示，且仅在
        首次失败记 ERROR（完整提示），随后连续失败降为 WARNING 并随退避逐次拉长间隔，
        避免 Token 无效等情况下反复报错刷屏。网络/服务器瞬时故障用较小基准(1 秒)，
        以便恢复后尽快拉取更新。退避值钳制到 GETUPDATES_BACKOFF_MAX 以内。
        """
        base = self.getupdates_auth_backoff_base if is_auth else 1
        wait = self._backoff_wait(
            failures, min(base, self.getupdates_backoff_max), self.getupdates_backoff_max
        )
        if is_auth:
            if failures == 1:
                log.error(
                    "Telegram 鉴权失败：Token 无效，或机器人已被 @BotFather 删除/停用，"
                    "或发送方已把机器人拉黑。请检查 .env 中的 TELEGRAM_BOT_TOKEN；%s后重试。",
                    self._humanize_duration(wait),
                )
            else:
                log.warning(
                    "Telegram 鉴权仍未恢复（连续 %d 次），%s后重试。请检查 TELEGRAM_BOT_TOKEN 是否有效。",
                    failures, self._humanize_duration(wait),
                )
        else:
            log.warning(
                "获取 Telegram 更新失败（连续 %d 次，可能是网络或服务器暂时故障），%s后重试。",
                failures, self._humanize_duration(wait),
            )
        return wait

    def _monitor_email_loop(self):
        """后台线程：邮件转发（长连接复用 + NOOP 保活，降低登录频率、防封号）。

        反封锁设计：
          * 尽量维护一条 IMAP 长连接复用，而不是每轮 poll 都“连接+登录”。
            Gmail/163/QQ 都把过高频率的“连接+登录”视为异常（多端登录风控/临时封锁）。
          * 连接保持登录状态，无新邮件时用 NOOP 保活避免被服务器断开；登录频率从
            “每几秒一次”降到“每条连接生命周期一次”，极大降低风控/封锁概率。
          * 连接被服务器断开/降级时自动重建；认证/网络失败按连续失败次数指数退避
            （上限 EMAIL_BACKOFF_MAX），避免每 30 秒刷屏报错。
          * 连接使用超过 EMAIL_CONN_MAX_LIFETIME 后主动重建，避免长期驻留被服务器降级。
        """
        log.info("邮件监控已启动（%s，每 %s 秒 poll，长连接复用，连接 %s:%s，超时 %s 秒）。",
                 self.email_address, self.email_poll_seconds,
                 self.email_imap_host, self.email_imap_port, self.email_imap_timeout)
        conn = None
        conn_born = 0.0
        consecutive_failures = 0
        try:
            while True:
                try:
                    # 连接不存在、已超寿命或未登录时，先建立/重建一条长连接
                    conn_too_old = conn is not None and conn_born and \
                        (time.time() - conn_born) > self.email_conn_max_lifetime
                    if conn is None or conn_too_old or not self._imap_logged_in(conn):
                        if conn is not None:
                            try:
                                conn.logout()
                            except Exception:
                                pass
                        conn = imaplib.IMAP4_SSL(
                            self.email_imap_host, self.email_imap_port,
                            timeout=self.email_imap_timeout
                        )
                        conn.login(self.email_address, self.email_password)
                        conn_born = time.time()
                        log.info("IMAP 邮件连接已建立（%s，超时 %s 秒）。",
                                 self.email_address, self.email_imap_timeout)

                    # 已登录状态下 poll 一次（复用 conn，不重新登录）
                    self._poll_email_once(conn=conn, own_conn=False)

                    # 成功：若之前一直失败，说明服务已恢复，重置退避并提示
                    if consecutive_failures:
                        log.info("邮件轮询已恢复正常（此前连续失败 %d 次，现恢复每 %s 秒）。",
                                 consecutive_failures, self.email_poll_seconds)
                        consecutive_failures = 0

                    # 决定本轮等待方式：NOOP 保活 + 间隔轮询（连接保持登录，不重登录）
                    self._imap_wait(conn)
                except Exception as exc:
                    consecutive_failures += 1
                    if conn is not None:
                        try:
                            conn.logout()
                        except Exception:
                            pass
                        conn = None
                    wait = self._email_backoff_wait(consecutive_failures)
                    self._log_email_error(exc, consecutive_failures, wait)
                    time.sleep(wait)
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass

    def _imap_wait(self, conn):
        """在长连接上等待新邮件，尽量降低登录/轮询频率。

        imaplib 在 Python 3.10 没有内建 idle()，因此这里采用“长连接复用 + NOOP 保活”
        思路：连接保持登录状态（不每轮重登录），在无新邮件时用 NOOP 保活连接避免被
        服务器断开，并按 EMAIL_POLL_SECONDS 间隔做一次轻量搜索。相比旧版“每轮新建
        连接+登录”，登录频率从“每几秒一次”降到“每条连接生命周期一次”，极大降低
        Gmail/163/QQ 的多端登录风控与临时封锁概率。
        """
        # 连接若已失效，抛出异常让外层重建（同时触发退避）。
        if not self._imap_logged_in(conn):
            raise imaplib.IMAP4.error("IMAP 连接已失效（NOOP 探活失败）")
        time.sleep(max(1, self.email_poll_seconds))

    # ---------------- 事件处理 ---------------- #
    def handle_message(self, message):
        chat = message.get("chat", {})
        ctype = chat.get("type")
        user = message.get("from", {})

        # 群组 / 超级群 / 频道消息：仅用于自动登记 chat_id，不触发转发
        if ctype in ("group", "supergroup", "channel"):
            self.register_group(chat)
            return

        if ctype != "private":
            return

        if not self.is_admin(user.get("id")):
            log.info("忽略非管理员 %s 的私聊消息", user.get("id"))
            return

        text = message.get("text", "")
        if self.ignore_commands and text.startswith("/"):
            if self.handle_command(text, message):
                return

        # 仅在 RELAY_MODE=dm/both 时才把私聊消息转发到群组
        if self.relay_mode not in ("dm", "both"):
            return

        ok, fail, note = self.forward_to_groups(message)
        if self.confirm_forward:
            if ok:
                self.send_message(chat["id"], f"✅ 已转发到 {ok} 个群组{note}。")
            else:
                self.send_message(chat["id"], f"⚠️ {note}")

    def handle_my_chat_member(self, update):
        chat = update.get("chat", {})
        new_member = update.get("new_chat_member", {})
        status = new_member.get("status")

        if chat.get("type") in ("group", "supergroup", "channel"):
            if status in ("member", "administrator"):
                self.register_group(chat)
            elif status in ("left", "kicked"):
                self.unregister_group(chat["id"])

    # ---------------- 命令 ---------------- #
    def handle_command(self, text, message):
        chat = message["chat"]
        user = message.get("from", {})
        if not self.is_admin(user.get("id")):
            self.send_message(chat["id"], "你没有权限执行命令。")
            return True

        parts = text.split()
        cmd = parts[0].split("@")[0].lower()  # 兼容 /cmd@BotName

        if cmd in ("/start", "/help"):
            self.send_message(
                chat["id"],
                "我是邮件/消息转播机器人。\n\n"
                "· 把我拉进群组，我会自动记住每个群组的 chat_id。\n"
                f"· 当前模式：{'邮件转发' if self.relay_mode=='email' else ('私聊转发' if self.relay_mode=='dm' else '邮件+私聊')}。\n\n"
                "命令：\n"
                "/groups         查看已登记群组及状态\n"
                "/on <chat_id>   启用某个群组\n"
                "/off <chat_id>  停用某个群组\n"
                "/list_targets   查看当前转发目标\n"
                "/broadcast <文本>  向所有目标群组发测试消息\n"
                "/clear_groups   清空登记",
            )
            return True

        if cmd == "/groups":
            if not self.groups:
                self.send_message(chat["id"], "还没有登记任何群组。请先把我拉进群组。")
                return True
            lines = [f"已登记群组（共 {len(self.groups)} 个）："]
            for cid, info in self.groups.items():
                status = "🟢启用" if info.get("enabled", True) else "⚪停用"
                title = info.get("title", "(未命名)")
                lines.append(f"  {status}  {title}  →  {cid}")
            self.send_message(chat["id"], "\n".join(lines))  # 纯文本，避免标题里的 _ * [ ] 等破坏 MarkdownV2
            return True

        if cmd == "/on" and len(parts) >= 2:
            cid = str(pbx_id(parts[1]))
            ok = self.set_group_enabled(cid, True)
            self.send_message(chat["id"], f"已启用 {cid}" if ok else f"未找到群组登记 {cid}（请先用 /groups 查看）")
            return True

        if cmd == "/off" and len(parts) >= 2:
            cid = str(pbx_id(parts[1]))
            ok = self.set_group_enabled(cid, False)
            self.send_message(chat["id"], f"已停用 {cid}" if ok else f"未找到群组登记 {cid}")
            return True

        if cmd == "/list_targets":
            targets = self.resolve_targets()
            if not targets:
                self.send_message(chat["id"], "当前没有目标群组。")
                return True
            label = "白名单模式" if self.targets else "全部启用群组"
            lines = [f"当前目标（{label}，共 {len(targets)} 个）："]
            for cid in targets:
                lines.append(f"  • {self.groups[cid]['title']}  →  {cid}")
            self.send_message(chat["id"], "\n".join(lines))  # 纯文本
            return True

        if cmd == "/broadcast":
            body = text[len(parts[0]):].strip()
            targets = self.resolve_targets()
            if not targets:
                self.send_message(chat["id"], "没有目标群组可发送。")
                return True
            ok = 0
            for cid in targets:
                if self.send_message(cid, body or "【测试消息】来自群聊转播机器人"):
                    ok += 1
            self.send_message(chat["id"], f"广播完成：成功 {ok}/{len(targets)}。")
            return True

        if cmd == "/clear_groups":
            count = len(self.groups)
            self.groups.clear()
            self.save_groups()
            self.send_message(chat["id"], f"已清空 {count} 个群组登记。")
            return True

        return False

    # ---------------- 更新分发 ---------------- #
    def process_update(self, update):
        if "message" in update:
            self.handle_message(update["message"])
        elif "channel_post" in update:
            self.handle_message(update["channel_post"])
        elif "my_chat_member" in update:
            self.handle_my_chat_member(update["my_chat_member"])

    # ---------------- 自检 ---------------- #
    def check(self):
        me = self._call("getMe")
        if not me:
            print("❌ 无法连接到 Telegram，或 Token 无效。请检查 .env 中的 TELEGRAM_BOT_TOKEN。")
            return False
        self.bot_info = me
        print(f"✅ 连接成功：@{me.get('username')}（id={me.get('id')}）")
        print(f"   已登记群组：{len(self.groups)}")
        print(f"   转播目标：{len(self.resolve_targets())}")
        print(f"   管理账号：{'未限制(任何私聊)' if not self.admin_ids else self.admin_ids}")
        print(f"   转发模式：{self.relay_mode}")
        if self._email_enabled:
            print(f"   邮件：已启用（{self.email_address} @ {self.email_imap_host}:{self.email_imap_port}，每 {self.email_poll_seconds}s）")
        else:
            print(f"   邮件：未配置（设置 EMAIL_IMAP_HOST/EMAIL_ADDRESS/EMAIL_PASSWORD 后启用）")
        return True

    def _email_login_tip(self, msg):
        print("   └─ 可能原因与处理：")
        print("      1) 用的是“登录密码”而不是“客户端授权码”：163 / QQ 邮箱必须用授权码。")
        print("         · 163邮箱：设置 → POP3/SMTP/IMAP → 开启IMAP/SMTP → 生成授权码")
        print("         · QQ邮箱：设置 → 账户 → 开启IMAP服务 → 生成授权码")
        print("         · Gmail：开启两步验证后，用“应用专用密码”")
        print("      2) EMAIL_ADDRESS / EMAIL_PASSWORD 填错：请核对。")
        print("      3) 账户被临时锁定或风控：到邮箱网页版确认安全提醒后再试。")

    def _email_select_tip(self, msg):
        low = str(msg).lower()
        if "unsafe" in low or "safe" in low:
            print("   └─ 这是邮箱服务商的 IP 安全拦截（163 很常见）。")
            print("       · 说明账号/授权码正确，但当前网络 IP 不被信任（数据机房/境外 IP 常被拦）。")
            print("       · 请在本机（常用网络 IP / 家用办公电脑）上运行本机器人。")
            print("       · 若仍被拦：先登录 163 网页版确认安全提醒，或联系客服 kefu@188.com。")
        else:
            print(f"   └─ 无法订阅邮箱 {self.email_mailbox}。请确认 EMAIL_MAILBOX 正确（一般是 INBOX），")
            print("       且邮箱里 IMAP/SMTP 已开启、授权码权限足够。")

    def check_email(self):
        """IMAP 邮箱连通自检：连接->登录->订阅->统计，并给出中文诊断。"""
        print("=== 邮箱连通自检（IMAP） ===")
        if not self._email_enabled:
            print("❌ 邮件功能未配置。请在 .env 设置 EMAIL_IMAP_HOST / EMAIL_ADDRESS / EMAIL_PASSWORD。")
            return False
        print(f"目标邮箱：{self.email_address} @ {self.email_imap_host}:{self.email_imap_port}（{self.email_mailbox}）")
        print(f"转发目标群组数：{len(self.resolve_targets())}（新邮件会转发到这些群组）")
        print("正在连接邮箱服务器...")

        try:
            conn = imaplib.IMAP4_SSL(
                self.email_imap_host, self.email_imap_port, timeout=self.email_imap_timeout
            )
        except Exception as exc:
            print(f"❌ 无法连接到邮箱服务器：{exc}")
            print("   └─ 请检查 EMAIL_IMAP_HOST / EMAIL_IMAP_PORT 是否正确、网络能否访问该邮箱、防火墙/代理是否拦截。")
            return False

        try:
            # 登录
            try:
                typ, data = conn.login(self.email_address, self.email_password)
            except imaplib.IMAP4.error as exc:
                print(f"❌ 登录失败：{exc}")
                self._email_login_tip(exc)
                return False
            if str(typ).upper() != "OK":
                print(f"❌ 登录失败：{data}")
                self._email_login_tip(f"{typ} {data}")
                return False
            print("✅ 登录成功（账号/授权码正确）。")

            # 订阅邮箱
            try:
                typ, data = conn.select(self.email_mailbox, readonly=True)
            except imaplib.IMAP4.error as exc:
                print(f"❌ 选择邮箱（{self.email_mailbox}）失败：{exc}")
                self._email_select_tip(exc)
                return False
            if str(typ).upper() != "OK":
                print(f"❌ 选择邮箱（{self.email_mailbox}）失败：{data}")
                self._email_select_tip(f"{typ} {data}")
                return False
            print(f"✅ 已成功订阅邮箱 {self.email_mailbox}。")

            # 统计邮件数
            count = 0
            try:
                typ, data = conn.uid("search", None, "ALL")
                if typ == "OK" and data and data[0]:
                    count = len(data[0].split())
            except Exception:
                count = 0
            print(f"✅ 当前邮箱邮件总数：{count}")
            print("✅ 邮件转发功能就绪：新到的邮件会自动转发到上面的目标群组。")
            return True
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    # ---------------- 主循环 ---------------- #
    def run(self):
        self.load_groups()
        self.offset = self.load_offset()

        if not self.check():
            return 1

        if not self._acquire_single_instance():
            return 2

        self._write_pid()
        atexit.register(self._remove_pid)

        if self._email_enabled and self.relay_mode in ("email", "both"):
            threading.Thread(target=self._monitor_email_loop, daemon=True).start()
        else:
            log.info("邮件转发未启用（如需要，请在 .env 配置 EMAIL_* 并将 RELAY_MODE 设为 email/both）。")

        log.info("机器人启动。已登记 %d 个群组，目标 %d 个。", len(self.groups), len(self.resolve_targets()))

        getupdates_failures = 0
        while True:
            updates = self._call("getUpdates", offset=self.offset, timeout=60)
            if updates is None:
                # 出错返回 None：按连续失败次数退避，避免刷屏报错。
                # 鉴权失败（Token 无效/被删除/权限不足）属配置性错误，用较大的基准退避，
                # 并给出明确的中文排查提示；网络/服务器瞬时故障则用较小基准，以便恢复后尽快拉取。
                getupdates_failures += 1
                wait = self._getupdates_failure_wait_and_log(
                    getupdates_failures, self._last_api_failure == "auth"
                )
                time.sleep(wait)
                continue

            # 本轮成功：若之前一直失败，说明服务已恢复，提示并重置退避计数
            if getupdates_failures:
                log.info("获取 Telegram 更新已恢复正常（此前连续失败 %d 次）。", getupdates_failures)
                getupdates_failures = 0

            if not updates:
                # 无新更新（长轮询返回空列表）：稍等再轮询
                time.sleep(1)
                continue

            for update in updates:
                # 防御：update_id 缺失/非法时不能击穿主循环。这里仍然推进 offset，
                # 避免某条坏消息被无限重放；处理失败只记录日志，不影响后续更新。
                uid = update.get("update_id")
                if uid is not None:
                    try:
                        new_offset = int(uid) + 1
                    except (TypeError, ValueError):
                        new_offset = None
                    if new_offset is not None and new_offset > self.offset:
                        self.offset = new_offset
                try:
                    self.process_update(update)
                except Exception as exc:  # 单条更新出错不影响主循环
                    log.exception("处理 update=%s 出错: %s", uid, exc)
            self.save_offset()


def pbx_id(value):
    """把命令参数里的数字字符串转成 int；失败返回原字符串。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def _force_utf8_stdio():
    """把 stdout/stderr 强制设为 UTF-8，避免 Windows 控制台(cp950/cp936 等)
    无法编码中文/emoji 而抛出 UnicodeEncodeError。pythonw(无控制台)下流为 None，
    会安全跳过。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv):
    _force_utf8_stdio()
    bot = GroupRelayBot()
    if "--check" in argv:
        bot.load_groups()
        return 0 if bot.check() else 1
    if "--check-email" in argv:
        bot.load_groups()
        return 0 if bot.check_email() else 1
    try:
        return bot.run()
    except KeyboardInterrupt:
        log.info("已通过 Ctrl+C 停止。")
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
