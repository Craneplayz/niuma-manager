"""Run the M0 read-only probe from an interactive terminal."""
import getpass
import sys
import time
import warnings

from mail_imap import ReadOnlyInbox


def _step(name, action, *args, quiet_success=False):
    start = time.monotonic()
    status = "失败"
    try:
        result = action(*args)
        status = "跳过" if result is False else "成功"
        return result
    finally:
        if not quiet_success or status == "失败":
            print(f"{name} {status} {time.monotonic() - start:.3f}s", flush=True)


def prompt_password(label):
    with warnings.catch_warnings():
        # getpass otherwise falls back to echoed input on a non-interactive terminal.
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(f"{label}（隐藏输入）：")


def main(args):
    if len(args) != 1:
        print("用法：python server/mail_probe.py <邮箱地址>", file=sys.stderr)
        return 2
    try:
        inbox = _step("地址校验", ReadOnlyInbox, args[0], quiet_success=True)
        password = _step("授权码输入", prompt_password, inbox.provider.password_label, quiet_success=True)
        try:
            _step("登录", inbox.login, password)
            _step("ID", inbox.identify)
            count = _step("EXAMINE INBOX", inbox.examine_inbox)
            read_headers = _step("读取邮件头", inbox.peek_recent_headers, count)
            return 0 if read_headers else 1
        finally:
            inbox.logout()
    except (Exception, KeyboardInterrupt):
        # Server errors may echo credentials or mail. Only the measured step is reported.
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
