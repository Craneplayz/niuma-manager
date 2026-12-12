import ast
import getpass
import io
import os
import re
import ssl
import tempfile
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import mail_acceptance
import mail_imap
import mail_probe
import mail_providers


PASSWORD = "synthetic-app-password"
HEADER = b"From: private@example.test\r\nSubject: synthetic private subject\r\n\r\n"
FIELDS = ("FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES LIST-ID LIST-UNSUBSCRIBE "
          "PRECEDENCE AUTO-SUBMITTED CONTENT-TYPE")


class ImapPeer:
    """In-memory IMAP responses below imaplib's command encoder and literal parser."""

    def __init__(self, count=8, supports_id=True, refuse=None, omit_last=False, refusal=None):
        self.count, self.supports_id = count, supports_id
        self.refuse, self.omit_last = refuse, omit_last
        self.refusal = refusal
        self.authenticated = False
        self.commands = []
        self.stream = io.BytesIO(b"* OK synthetic inbox\r\n")
        self.sock = Mock()
        self.sock.makefile.return_value = self.stream
        self.sock.recv.side_effect = self.stream.read
        self.sock.sendall.side_effect = self.reply

    def connect(self, client, timeout):
        self.client, self.timeout = client, timeout
        return self.sock

    def reply(self, wire):
        tag, command = wire.decode("ascii").rstrip("\r\n").split(" ", 1)
        self.commands.append(command)
        verb = command.split()[0]
        data, status = b"", "OK done"
        if verb == self.refuse:
            status = self.refusal or f"NO {PASSWORD} private@example.test synthetic private subject"
        elif verb == "CAPABILITY":
            # The greeting and the authenticated session deliberately disagree on ID.
            has_id = self.supports_id if self.authenticated else not self.supports_id
            data = b"* CAPABILITY IMAP4rev1 IDLE" + (b" id" if has_id else b"") + b"\r\n"
        elif verb == "LOGIN":
            self.authenticated = True
        elif verb == "ID":
            data = b"* ID NIL\r\n"
        elif verb == "EXAMINE":
            data = f"* {self.count} EXISTS\r\n".encode()
            data += f"* OK [UIDVALIDITY 7] Valid\r\n* OK [UIDNEXT {self.count + 1}] Next\r\n".encode()
        elif command.startswith("UID SEARCH "):
            data = b"* SEARCH 1\r\n"
        elif verb == "UID" and "BODY.PEEK[HEADER.FIELDS" in command:
            data = b'* 1 FETCH (UID 1 INTERNALDATE "09-Dec-2026 10:00:00 +0800" BODY[HEADER.FIELDS (SUBJECT)] '
            data += f"{{{len(HEADER)}}}\r\n".encode() + HEADER + b")\r\n"
        elif command == "UID FETCH 1 (BODYSTRUCTURE)":
            data = b'* 1 FETCH (UID 1 BODYSTRUCTURE ("TEXT" "PLAIN" NIL NIL NIL "7BIT" 8 1))\r\n'
        elif command == "UID FETCH 1 (BODY.PEEK[1])":
            data = b"* 1 FETCH (UID 1 BODY[1] {8}\r\nnew task)\r\n"
        elif verb == "FETCH":
            first, last = map(int, command.split()[1].split(":"))
            for seq in range(first, last + 1 - self.omit_last):
                data += f"* {seq} FETCH (BODY[HEADER.FIELDS ({FIELDS})] {{{len(HEADER)}}}\r\n".encode()
                data += HEADER + b")\r\n"
        elif verb == "LOGOUT":
            data = b"* BYE done\r\n"
        else:
            status = "BAD unexpected command"
        pos = self.stream.tell()
        self.stream.seek(0, io.SEEK_END)
        self.stream.write(data + f"{tag} {status}\r\n".encode())
        self.stream.seek(pos)


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, NIUMA_ENVIRONMENT="production", NIUMA_MAIL_IMPORT_PROVIDERS=""))
        self.private_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.private_dir)))
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.output))
        self.tty = self.enterContext(patch.object(mail_acceptance.sys.stdin, "isatty", return_value=True))
        self.address = self.enterContext(patch("builtins.input"))
        self.prompt = self.enterContext(patch.object(getpass, "getpass", return_value=PASSWORD))
        self.network = self.enterContext(patch.object(mail_acceptance.socket, "create_connection"))
        self.enterContext(patch.object(ssl.SSLContext, "wrap_socket", return_value=MagicMock()))

    def attempt(self, provider, domain, peers):
        self.address.return_value = "Reader@" + domain
        self.output.seek(0)
        self.output.truncate()
        pending = iter(peers)
        with patch.object(mail_imap.imaplib.IMAP4_SSL, "_create_socket", autospec=True,
                          side_effect=lambda client, timeout: next(pending).connect(client, timeout)):
            code = mail_acceptance.main([provider])
        self.assertEqual(list(self.private_dir.iterdir()), [])
        output = self.output.getvalue()
        for private in (PASSWORD, self.address.return_value, "synthetic private subject", "private@example.test", "new task"):
            self.assertNotIn(private, output)
        return code, output.splitlines()[-1]

    def test_candidates_bind_then_reopen_and_complete_a_nonempty_trial(self):
        from test_mail_import import model_result
        with patch("recognition.recognize", side_effect=model_result) as recognize:
            for provider, domain in (("qq", "qq.com"), ("163", "163.com"), ("126", "126.com"), ("gmail", "gmail.com")):
                with self.subTest(provider=provider):
                    bind, trial = ImapPeer(count=1), ImapPeer(count=1)
                    code, conclusion = self.attempt(provider, domain, [bind, trial])
                    self.assertEqual(code, 0, conclusion)
                    self.assertTrue(conclusion.endswith(" 成功"))
                    self.assertEqual([p.client.host for p in (bind, trial)], ["imap." + domain] * 2)
                    for peer in (bind, trial):
                        self.assertIn("EXAMINE INBOX", peer.commands)
                        self.assertIn(f'LOGIN "Reader@{domain}" "{PASSWORD}"', peer.commands)
                    self.assertIn("UID FETCH 1 (BODY.PEEK[1])", trial.commands)
                    with self.assertRaisesRegex(ValueError, "unsupported_domain"):
                        mail_providers.resolve_address(self.address.return_value)
            self.assertEqual(recognize.call_count, 4)

    def test_rejected_login_failed_or_empty_trial_do_not_pass(self):
        for peers, reason in (([ImapPeer(refuse="LOGIN")], "邮箱拒绝登录"),
                              ([ImapPeer(), ImapPeer(refuse="LOGIN")], "试跑时邮箱拒绝登录"),
                              ([ImapPeer(), ImapPeer(refuse="EXAMINE")], "试跑读取收件箱未完成"),
                              ([ImapPeer(count=0), ImapPeer(count=0)], "收件箱没有可供验证的邮件")):
            self.assertEqual(self.attempt("gmail", "gmail.com", peers), (1, f"Gmail 失败（{reason}）"))
        with patch("recognition.recognize", side_effect=ValueError(PASSWORD)):
            self.assertEqual(self.attempt("gmail", "gmail.com", [ImapPeer(), ImapPeer()]),
                             (1, "Gmail 失败（试跑识别失败）"))

    def test_unknown_address_network_failure_and_noninteractive_input(self):
        self.assertEqual(self.attempt("gmail", "gmail.com.example", [])[0], 1)
        self.network.assert_not_called()
        self.network.side_effect = TimeoutError(PASSWORD)
        self.assertEqual(self.attempt("gmail", "gmail.com", []), (1, "Gmail 失败（当前网络无法连接 IMAP）"))
        self.tty.return_value = False
        self.assertEqual(mail_acceptance.main(["gmail"]), 2)
        self.assertEqual(mail_acceptance.main(["gmail", PASSWORD]), 2)
        self.assertNotIn(PASSWORD, self.output.getvalue())
        self.prompt.assert_not_called()


class HeaderBatchTests(unittest.TestCase):
    def setUp(self):
        self.inbox = mail_imap.ReadOnlyInbox("reader@stu.pku.edu.cn")
        self.peer = self.inbox._client = Mock()
        self.guard = Mock()

    def test_R3_R10_R15_R32_uid_order_dates_literals_and_vanished_mail(self):
        def reply(command, uid_set, fields):
            self.assertEqual(command, "FETCH")
            self.assertIn("BODY.PEEK[HEADER.FIELDS", fields)
            response = []
            for uid in reversed(list(map(int, uid_set.split(",")))):
                if uid == 33:
                    continue
                head = f"Subject: {uid}\r\nX-Test: UID 888\r\n\r\n".encode()
                attrs = f'UID {uid} INTERNALDATE "09-Dec-2026 00:00:{uid % 60:02d} +0000"'.encode()
                section = f"BODY[HEADER.FIELDS (SUBJECT)] {{{len(head)}}}".encode()
                if uid % 2:
                    response.extend([(b"7 (" + attrs + b" " + section, head), b")"])
                else:
                    response.extend([(b"7 (" + section, head), b" " + attrs + b")"])
            return "OK", response
        self.peer.uid.side_effect = reply
        uids = list(range(65, 0, -1))
        records = list(self.inbox.read_headers(uids, self.guard))
        self.assertEqual([uid for uid, _ in records], uids)
        for uid, entry in records:
            if uid == 33:
                self.assertIsNone(entry)
            else:
                self.assertEqual(entry[0] % 60, uid % 60)
                self.assertTrue(entry[1].startswith(f"Subject: {uid}\r\n".encode()))
        self.assertEqual([len(c.args[1].split(",")) for c in self.peer.uid.call_args_list], [30, 30, 5])
        self.assertEqual(self.guard.call_count, 3)
        self.assertEqual(list(self.inbox.read_headers([], self.guard)), [])
        self.assertEqual(self.peer.uid.call_count, 3)

    def test_R3_R15_group_refusal_or_ambiguous_uid_retries_safely_in_order(self):
        literal = (b'3 (INTERNALDATE "09-Dec-2026 00:00:00 +0000" BODY[HEADER.FIELDS (SUBJECT)] {2}', b"ok")
        tagged = (literal[0].replace(b"3 (", b"3 (UID 18 "), literal[1])
        failures = {"refused": ("NO", [b"refused"]), "missing UID": ("OK", [literal, b")"]),
                    "duplicate UID": ("OK", [tagged, b")", tagged, b")"])}
        for cause, ambiguous in failures.items():
            with self.subTest(cause=cause):
                self.peer.reset_mock()
                self.peer.uid.side_effect = [ambiguous, ("OK", [literal, b")"]), ("OK", [None])]
                first, second = self.inbox.read_headers([18, 4], self.guard)
                self.assertEqual((first[0], first[1][1], second), (18, b"ok", (4, None)))
                self.assertEqual([c.args[1] for c in self.peer.uid.call_args_list], ["18,4", "18", "4"])
        self.peer.reset_mock()
        self.peer.uid.side_effect = mail_imap.imaplib.IMAP4.abort("disconnected")
        with self.assertRaises(mail_imap.imaplib.IMAP4.abort):
            list(self.inbox.read_headers([18, 4], self.guard))
        self.assertEqual(self.peer.uid.call_count, 1)


class MailProbeTests(unittest.TestCase):
    def probe(self, peer, address="Case.Tag@PKU.EDU.CN"):
        out, err = io.StringIO(), io.StringIO()
        with (patch.object(mail_imap.imaplib.IMAP4_SSL, "_create_socket", autospec=True,
                           side_effect=peer.connect),
              patch.object(getpass, "getpass", return_value=PASSWORD),
              redirect_stdout(out), redirect_stderr(err)):
            code = mail_probe.main([address])
        self.assertEqual(err.getvalue(), "")
        rows = []
        for line in out.getvalue().splitlines():
            self.assertRegex(line, r"^.+ (成功|失败|跳过) [0-9]+\.[0-9]{3}s$")
            rows.append(line.rsplit(" ", 1)[0])
        return code, rows

    def test_R1_R2_provider_table(self):
        by_domain = {d: (p.host, p.always_enabled) for p in mail_providers.PROVIDERS for d in p.domains}
        self.assertEqual(by_domain, {
            "pku.edu.cn": ("imap.pku.edu.cn", True),
            "stu.pku.edu.cn": ("imaphz.qiye.163.com", True),
            "qq.com": ("imap.qq.com", False), "163.com": ("imap.163.com", False),
            "126.com": ("imap.126.com", False),
            "gmail.com": ("imap.gmail.com", False),
        })
        for p in mail_providers.PROVIDERS:
            self.assertEqual(p.port, 993)
            self.assertTrue(p.password_label and p.label and p.id)
            if p.id in ("qq", "pku_stu"):
                self.assertEqual(p.help_url, "")
            else:
                self.assertTrue(p.help_url.startswith("https://"))
        pku = mail_providers.resolve_address("student@pku.edu.cn")[1]
        self.assertEqual((pku.id, pku.label, pku.password_label), ("pku", "北大邮箱", "客户端授权密码"))

    def test_R1_R4_R6_adding_a_row_supports_its_domains_and_preserves_local_case(self):
        p = mail_providers.Provider("test", "合成邮箱", ("xn--bcher-kva.example", "alias.example"),
                                    "imap.example", True, "https://example.test/help")
        with patch.object(mail_providers, "PROVIDERS", (p,)):
            for domain, normalized in (("BÜCHER.example", "xn--bcher-kva.example"), ("ALIAS.EXAMPLE", "alias.example")):
                inbox = mail_imap.ReadOnlyInbox(f"Case+Tag@{domain}")
                self.assertEqual(inbox.provider, p)
                self.assertEqual(inbox.address, "Case+Tag@" + normalized)

    def test_R2_R4_disabled_unknown_and_invalid_addresses_never_prompt_or_connect(self):
        with (patch.dict(os.environ, NIUMA_ENVIRONMENT="production", NIUMA_MAIL_IMPORT_PROVIDERS=""),
              patch.object(getpass, "getpass") as prompt,
              patch.object(mail_imap.imaplib, "IMAP4_SSL") as connect):
            for domain in ("qq.com", "126.com", "163.com", "gmail.com", "pku.edu.cn.example",
                           "127.0.0.1", "pku.edu.cn:993", "pku.edu.cn\r\n"):
                out = io.StringIO()
                with self.subTest(domain=domain), redirect_stdout(out):
                    self.assertEqual(mail_probe.main(["user@" + domain]), 1)
                    self.assertRegex(out.getvalue(), r"^地址校验 失败 [0-9.]+s\n$")
            prompt.assert_not_called()
            connect.assert_not_called()

    def test_R3_R5_tls_and_exact_read_only_wire_commands_and_output(self):
        peer = ImapPeer()
        self.assertEqual(self.probe(peer), (0, ["登录 成功", "ID 成功", "EXAMINE INBOX 成功", "读取邮件头 成功"]))
        self.assertEqual((peer.client.host, peer.client.port, peer.timeout), ("imap.pku.edu.cn", 993, 20))
        self.assertTrue(peer.client.ssl_context.check_hostname)
        self.assertEqual(peer.client.ssl_context.verify_mode, ssl.CERT_REQUIRED)
        commands = [c for c in peer.commands if c != "CAPABILITY"]
        self.assertEqual(commands, [
            f'LOGIN "Case.Tag@pku.edu.cn" "{PASSWORD}"', 'ID ("name" "niuma-manager" "version" "1")',
            "EXAMINE INBOX", f"FETCH 4:8 (BODY.PEEK[HEADER.FIELDS ({FIELDS})])", "LOGOUT",
        ])
        login, identify = (peer.commands.index(c) for c in commands[:2])
        self.assertIn("CAPABILITY", peer.commands[login + 1:identify])
        self.assertNotIn(PASSWORD, str(peer.client._cmd_log))
        peer.sock.close.assert_called_once()

    def test_R2_R3_student_host_short_inbox_and_no_id_after_login(self):
        peer = ImapPeer(count=2, supports_id=False)
        self.assertEqual(self.probe(peer, "user@stu.pku.edu.cn"),
                         (0, ["登录 成功", "ID 跳过", "EXAMINE INBOX 成功", "读取邮件头 成功"]))
        self.assertEqual(peer.client.host, "imaphz.qiye.163.com")
        self.assertFalse(any(c.startswith("ID ") for c in peer.commands))
        self.assertIn(f"FETCH 1:2 (BODY.PEEK[HEADER.FIELDS ({FIELDS})])", peer.commands)

    def test_R3_empty_inbox_skips_fetch_and_incomplete_literals_fail(self):
        empty = ImapPeer(count=0)
        code, rows = self.probe(empty)
        self.assertEqual((code, rows[-1]), (1, "读取邮件头 跳过"))
        self.assertFalse(any(c.startswith("FETCH ") for c in empty.commands))
        code, rows = self.probe(ImapPeer(omit_last=True))
        self.assertEqual((code, rows[-1]), (1, "读取邮件头 失败"))

    def test_R3_R5_refusals_stop_at_the_failed_step_and_redact_server_text(self):
        steps = ["登录", "ID", "EXAMINE INBOX", "读取邮件头"]
        for i, verb in enumerate(("LOGIN", "ID", "EXAMINE", "FETCH")):
            with self.subTest(verb=verb):
                peer = ImapPeer(refuse=verb)
                self.assertEqual(self.probe(peer), (1, [s + " 成功" for s in steps[:i]] + [steps[i] + " 失败"]))
                self.assertEqual(peer.commands[-1], "LOGOUT")
                peer.sock.close.assert_called_once()

    def test_R5_probe_aborts_if_password_cannot_be_hidden(self):
        with (patch.object(getpass, "getpass", side_effect=lambda _: warnings.warn("echo", getpass.GetPassWarning)),
              patch.object(mail_imap.imaplib, "IMAP4_SSL") as connect, redirect_stdout(io.StringIO()) as out):
            self.assertEqual(mail_probe.main(["user@pku.edu.cn"]), 1)
            self.assertRegex(out.getvalue(), r"^授权码输入 失败 [0-9.]+s\n$")
            connect.assert_not_called()

    def test_R3_R5_tls_failure_stops_before_login_without_exposing_exception_text(self):
        peer = ImapPeer()
        peer.connect = Mock(side_effect=ssl.SSLCertVerificationError("synthetic private details"))
        self.assertEqual(self.probe(peer), (1, ["登录 失败"]))
        self.assertEqual(peer.commands, [])

    def test_R3_static_scan_forbidden_mailbox_commands_and_smtp(self):
        tree = ast.parse(Path(mail_imap.__file__).read_text(encoding="utf-8"))
        forbidden = {"SELECT", "STORE", "COPY", "MOVE", "EXPUNGE", "APPEND", "SMTP", "SMTP_SSL", "SMTPLIB"}
        words = re.compile(r"\b(?:" + "|".join(forbidden) + r")\b", re.I)
        readonly_calls = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "select":
                self.assertEqual([ast.literal_eval(arg) for arg in node.args], ["INBOX"])
                self.assertEqual([(k.arg, ast.literal_eval(k.value)) for k in node.keywords], [("readonly", True)])
                readonly_calls.add(node.func)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node not in readonly_calls:
                self.assertNotIn(node.attr.upper(), forbidden)
            if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
                self.assertNotRegex(str(node.value), words)
            if isinstance(node, ast.alias):
                self.assertNotRegex(node.name, words)
            if isinstance(node, ast.ImportFrom):
                self.assertNotRegex(node.module or "", words)
