import sys, io, logging
sys.argv = ["bot.py"]
import bot

# 强制 stdout/stderr 使用 UTF-8，避免 Windows 控制台(cp950/cp936)无法打印中文而崩溃
bot._force_utf8_stdio()

b = bot.GroupRelayBot()

print("=== backoff test (poll=30, cap=3600) ===")
for n in range(1, 11):
    print(f" failure {n}: wait={b._email_backoff_wait(n)}s")

print()
print("=== error messages ===")
import imaplib
cases = [
    imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)"),
    imaplib.IMAP4.error(b"[ALERT] Invalid credentials (Failure)"),
    TimeoutError("timed out"),
    ConnectionRefusedError("connection refused"),
    imaplib.IMAP4.error(b"[ALERT] Unsafe Login. Please contact kefu@188.com for help"),
    ValueError("some random thing"),
]
for c in cases:
    print(repr(str(c)))
    print("  ->", b._email_error_message(c))

print()
print("=== humanize ===")
for s in (10, 20, 30, 3600, 7200):
    print(f" {s}s -> {b._humanize_duration(s)}")
