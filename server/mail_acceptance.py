"""Interactive, single-process acceptance of a candidate mailbox provider."""
import os
import socket
import ssl
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path

import mail_providers
from mail_probe import prompt_password


def bind_and_try(path, address, password):
    from app import ApiError, initialize_accounts
    import mail_api
    import mail_store
    import mail_trial
    import recognition
    from source_jobs import connection
    from contracts import mail_import as spec

    with connection(path) as db:
        initialize_accounts(db)
        recognition.initialize(db)
        mail_store.initialize(db)
        db.execute("INSERT INTO users(id,email,name,salt,hash) VALUES(?,?,?,?,?)",
                   ("acceptance", "acceptance@example.test", "邮箱验收", "", ""))
        db.commit()
        try:
            body = dict(address=address, password=password, consent_version=spec.CONSENT)
            account = mail_api.bind(db, "acceptance", body, path, ApiError)
        except mail_store.MailError as error:
            if error.payload["code"] == "auth_failed":
                return "失败（邮箱拒绝登录）"
            if error.payload["code"] == "imap_disabled":
                return "失败（邮箱未开启 IMAP）"
            if error.payload["code"] == "imap_unreachable":
                return "失败（绑定时 IMAP 只读检查未完成）"
            return "失败（绑定未完成）"
    aid = account["account_id"]
    mail_trial.run(path, aid, ApiError)
    with connection(path) as db:
        account = mail_store.account(db, "acceptance", aid)
        result = mail_store.trial(db, account)
        if result["state"] != "ready":
            if account["state"] == "paused_auth":
                return "失败（试跑时邮箱拒绝登录）"
            if db.execute("SELECT 1 FROM mail_trial_messages WHERE trial_id=? AND reason='failed' LIMIT 1",
                          (result["trial_id"],)).fetchone():
                return "失败（试跑识别失败）"
            return "失败（试跑读取收件箱未完成）"
        if not result["total"]:
            return "失败（收件箱没有可供验证的邮件）"
    return "成功"


def main(args):
    providers = {p.id: p for p in mail_providers.PROVIDERS}
    if len(args) != 1 or args[0] not in providers or not sys.stdin.isatty():
        print("请在交互终端运行 python server/mail_acceptance.py {" + "|".join(providers) + "}", file=sys.stderr)
        return 2
    provider = providers[args[0]]
    public_providers = mail_providers.PROVIDERS
    try:
        # Only this standalone process can bind the selected candidate. The
        # HTTP service keeps its own registry and has no override parameter.
        mail_providers.PROVIDERS = (replace(provider, always_enabled=True),)
        address, _ = mail_providers.resolve_address(input("邮箱地址：").strip())
        try:
            with socket.create_connection((provider.host, provider.port), timeout=20) as sock:
                with ssl.create_default_context().wrap_socket(sock, server_hostname=provider.host):
                    pass
        except ssl.SSLError:
            print(f"{provider.label} 失败（IMAP 的 TLS 握手或证书校验失败）")
            return 1
        except OSError:
            print(f"{provider.label} 失败（当前网络无法连接 IMAP）")
            return 1
        print("将只读试跑最近最多 30 封邮件，符合识别条件的内容会提交给已配置的模型。")
        password = prompt_password(provider.password_label)
        with tempfile.TemporaryDirectory(prefix="niuma-mail-acceptance-") as folder:
            with open(os.devnull, "w") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
                outcome = bind_and_try(Path(folder) / "acceptance.sqlite3", address, password)
    except (Exception, KeyboardInterrupt):
        # Never render exception strings, tracebacks, server replies or mail.
        outcome = "失败（请核对输入、依赖和试跑环境）"
    finally:
        mail_providers.PROVIDERS = public_providers
    print(f"{provider.label} {outcome}")
    return 0 if outcome == "成功" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
