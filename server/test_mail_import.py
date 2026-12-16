import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
import mail_api
import mail_connection
import mail_filters
import mail_imap
import mail_mime
import mail_store
import mail_sync
import mail_tasks
import recognition
from contracts import mail_import as spec


class Inbox:
    def __init__(self):
        self.validity, self.next_uid = 11, 100
        self.messages, self.body_reads = {}, []

    def put(self, uid, stamp, body="提交实验报告", subject="课程通知", sender="Teacher@dept.edu.cn", mid=None, **fields):
        hdr = EmailMessage()
        hdr["From"], hdr["Subject"], hdr["Message-ID"] = sender, subject, mid or f"<m{uid}@example.test>"
        for name, value in fields.items():
            hdr[name] = value
        self.messages[uid] = stamp, hdr.as_bytes(), body

    def watermark(self):
        return self.validity, self.next_uid

    def uids(self, first=1, last=None, since=None):
        return [n for n in sorted(self.messages) if n >= first and (last is None or n <= last)]

    def header(self, uid):
        return self.messages[uid][:2]

    def read_headers(self, uids, check_binding):
        for uid in uids:
            check_binding()
            try:
                fetched = self.header(uid)
            except mail_imap.MessageVanished:
                fetched = None
            yield uid, fetched

    def text(self, uid):
        self.body_reads.append(uid)
        return self.messages[uid][2], 0

    @contextmanager
    def open(self, address, password, *, wait=False, check_binding=None):
        if check_binding:
            check_binding()
        yield self


def model_result(request, ApiError, **kw):
    if kw.get("on_admitted"):
        kw["on_admitted"]()
    r = request["records"][0]
    text = r["text"]
    typ = "update" if "延期" in text else "create"
    reasons = ["需要确认"] if "核对" in text else []
    kind = "course_change" if typ == "update" else "talk" if "通知" in text else "course_work"
    candidate = dict(type=kind, valid_until=None, candidate_id=r["input_id"] + ":1", input_id=r["input_id"], title=text.split("。")[0],
                     description=text, prerequisites=[], course_or_project=None, course_basis="unknown",
                     content_type=spec.TYPES[kind][3], notice_type=typ, target_reference=None,
                     deadline=dict(value=None, precision="unknown", timezone="Asia/Shanghai", kind="unknown",
                                   status="not_provided", raw=None, basis="邮件没有期限", alternatives=[]),
                     needs_review=bool(reasons), review_reasons=reasons,
                     sources=[dict(input_id=r["input_id"], platform="email", url=None, label="邮箱", source_item_id=r["source_item_id"])],
                     evidence=[dict(input_id=r["input_id"], field="text", quote=text, supports=["title", "notice_type"])])
    if "过期" in text:
        candidate["deadline"].update(value="2020-01-02", precision="date", status="explicit", kind="deadline", raw=text)
        candidate["evidence"][0]["supports"].append("deadline")
        candidate["valid_until"] = "2020-01-02T15:59:00Z"
    ignored_kind = "blocked" if "推广" in text else kind
    ignored = ignored_kind == "blocked" or not r["mail_profile"]["types"][kind]
    tasks = [] if ignored or "无事项" in text else [candidate]
    status = "success" if tasks else "no_tasks"
    return dict(contract_version="0.2", request_id=request["request_id"], status=status, tasks=tasks, errors=[],
                record_results=[dict(input_id=r["input_id"], status=status, task_ids=[t["candidate_id"] for t in tasks],
                                     warnings=["category_ignored", spec.IGNORED_TYPE_PREFIX + ignored_kind] if ignored else [])])


def model_failure(request, code, *, on_admitted, retryable=True, **kwargs):
    on_admitted()
    input_id = request["records"][0]["input_id"]
    return dict(contract_version="0.2", request_id=request["request_id"], status="failed", tasks=[],
                record_results=[dict(input_id=input_id, status="failed", task_ids=[], warnings=[])],
                errors=[dict(input_id=input_id, code=code, message="模拟识别失败", retryable=retryable)])


class MailCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.sqlite3"
        self.enable(patch.object(app, "DB", self.path))
        self.enable(patch.dict(os.environ, NIUMA_ENVIRONMENT="test", NIUMA_ADMIN_USER_IDS="admin",
                               NIUMA_MAIL_IMPORT_PROVIDERS=""))
        app.initialize()
        with app.connection() as db:
            for user in ("a", "b", "admin"):
                db.execute("INSERT INTO users(id,email,name,salt,hash) VALUES(?,?,?,?,?)",
                           (user, user+"@example.test", user, "", ""))
                db.execute("INSERT INTO sessions VALUES(?,?,?)", (hashlib.sha256(user.encode()).hexdigest(), user, time.time()+600))
        self.box = Inbox()
        self.verify = self.enable(patch.object(mail_connection, "verify", return_value=self.box.watermark()))
        self.enable(patch.object(mail_sync, "session", self.box.open))
        self.launch = self.enable(patch.object(mail_sync, "launch"))
        self.model = self.enable(patch.object(recognition, "recognize", side_effect=model_result))

        server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        # The handler still writes HTTP metrics after the client sees the reply.
        # Let server_close join request threads before restoring DB and deleting it.
        server.daemon_threads = False
        thread = threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.01), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}/api"

    def enable(self, mocked):
        self.addCleanup(mocked.stop)
        return mocked.start()

    def api(self, path, body=None, method=None, user="a", origin=None):
        cookie = app.runtime_environment.cookie_name() + ("_admin" if path.startswith("/admin/") else "")
        hdr = {"Cookie": cookie + "=" + user, "Content-Type": "application/json"}
        if origin:
            hdr["Origin"] = origin
        req = Request(self.base + path, None if body is None else json.dumps(body).encode(), hdr, method=method)
        try:
            response = urlopen(req, timeout=8)
        except HTTPError as error:
            response = error
        with response:
            self.response_headers = response.headers
            return response.status, json.load(response)

    def binding(self, address="Student@PKU.EDU.CN", **options):
        return dict(address=address, password="synthetic code", consent_version=spec.CONSENT, **options)

    def bind(self, user="a", **options):
        code, account = self.api("/mail/accounts", self.binding(**options), user=user)
        self.assertEqual(code, 201, account)
        return account["account_id"]

    def check(self, aid, now=None):
        mail_sync.check(self.path, aid, app.ApiError, now)

    def tasks(self, user="a"):
        with app.connection() as db:
            row = db.execute("SELECT value FROM workspace WHERE user_id=? AND name='tasks'", (user,)).fetchone()
            return json.loads(row[0]) if row else []


class MailAccountTests(MailCase):
    def test_R90_development_lists_and_binds_each_provider_through_its_first_trial(self):
        from test_mail_probe import ImapPeer
        self.verify.side_effect = REAL_VERIFY
        self.launch.side_effect = lambda path, aid, error, run: run(path, aid, error)
        with (patch.dict(os.environ, NIUMA_ENVIRONMENT="development"),
              patch.object(mail_sync, "session", mail_connection.session)):
            os.environ.pop("NIUMA_MAIL_IMPORT_PROVIDERS", None)
            providers = self.api("/mail/providers")[1]["providers"]
            self.assertEqual([p["id"] for p in providers], ["pku", "pku_stu", "qq", "163", "126", "gmail"])
            self.assertEqual([p["id"] for p in providers if p["help_url"] == ""], ["pku_stu", "qq"])
            for provider in providers[2:]:
                domain = provider["domains"][0]
                peers = [ImapPeer(count=1), ImapPeer(count=1)]
                pending = iter(peers)
                with (self.subTest(provider=provider["id"]),
                      patch.object(mail_imap.imaplib.IMAP4_SSL, "_create_socket", autospec=True,
                                   side_effect=lambda client, timeout: next(pending).connect(client, timeout))):
                    aid = self.bind(address="Reader@" + domain)
                    trial = self.api(f"/mail/accounts/{aid}/trial")[1]
                    self.assertEqual((trial["state"], trial["summary"]["scanned"]), ("ready", 1))
                    self.assertEqual([p.client.host for p in peers], ["imap." + domain] * 2)
                    self.assertIn("UID FETCH 1 (BODY.PEEK[1])", peers[1].commands)

    def test_R90_production_enables_only_configured_providers_and_can_withdraw_one(self):
        with patch.dict(os.environ, NIUMA_ENVIRONMENT="production"):
            os.environ.pop("NIUMA_MAIL_IMPORT_PROVIDERS", None)
            self.assertEqual([p["id"] for p in self.api("/mail/providers")[1]["providers"]], ["pku", "pku_stu"])
            self.assertEqual(self.api("/mail/accounts", self.binding("x@gmail.com"))[1]["error"]["code"], "unsupported_domain")
            os.environ["NIUMA_MAIL_IMPORT_PROVIDERS"] = " gmail, imap.example.test"
            listed = {p["id"]: p for p in self.api("/mail/providers")[1]["providers"]}
            self.assertEqual(set(listed), {"pku", "pku_stu", "gmail"})
            self.assertEqual(listed["gmail"]["password_label"], "应用专用密码")
            self.assertIn("support.google.com/accounts/", listed["gmail"]["help_url"])
            status, acc = self.api("/mail/accounts", self.binding("Student@GMAIL.COM"))
            self.assertEqual((status, acc["provider"], acc["address"]), (201, "gmail", "Student@gmail.com"))
            self.assertEqual(self.api("/mail/accounts", self.binding("x@126.com"))[1]["error"]["code"], "unsupported_domain")
            self.assertEqual(self.api("/mail/accounts", self.binding("x@imap.example.test"))[1]["error"]["code"], "unsupported_domain")
            del os.environ["NIUMA_MAIL_IMPORT_PROVIDERS"]
            self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["provider"], "gmail")
            with patch.object(mail_imap.imaplib, "IMAP4_SSL") as connect:
                self.verify.side_effect = REAL_VERIFY
                self.assertEqual(self.api(f"/mail/accounts/{acc['account_id']}/credentials", {"password":"new"})[1]["error"]["code"], "unsupported_domain")
                connect.assert_not_called()
            self.assertEqual(self.api(f"/mail/accounts/{acc['account_id']}/remove", {})[0], 200)

    def test_R1_R2_R4_R5_R6_R7_R8_R9_provider_binding_consent_and_owner_contract(self):
        code, result = self.api("/mail/providers")
        self.assertEqual((code, result["contract_version"], result["consent_version"]), (200, spec.VERSION, spec.CONSENT))
        self.assertEqual([p["domains"] for p in result["providers"]], [["pku.edu.cn"], ["stu.pku.edu.cn"]])
        self.assertTrue(all(set(p) == {"id","label","domains","password_label","help_url"} for p in result["providers"]))
        categories = self.api("/mail/types")[1]["types"]
        self.assertEqual({c["id"]:c["default"] for c in categories if c["configurable"]}, spec.DEFAULTS)
        self.assertTrue(all(set(c) == {"id","label","description","default","configurable","kind"} for c in categories))
        for domain in ("qq.com", "163.com", "126.com", "gmail.com"):
            self.assertEqual(self.api("/mail/accounts", self.binding("x@" + domain))[1]["error"]["code"], "unsupported_domain")
        for req, error in ((self.binding() | {"consent_version":"old"}, "consent_required"),
                           (self.binding(categories={"other":"ignore"}), "invalid_request")):
            self.assertEqual(self.api("/mail/accounts", req)[1]["error"]["code"], error)
        self.verify.assert_not_called()
        aid = self.bind()
        account = self.api("/mail/accounts")[1]["accounts"][0]
        self.assertEqual(set(account), {"account_id","address","provider","state","bound_at","last_checked_at","next_check_at",
                                        "last_error","counts","trial","last_import"})
        self.assertIsNone(account["last_import"])
        self.assertEqual(account["counts"], dict(processed=0, filtered=0, recognized=0, added_tasks=0, added_notices=0, failed=0, held=0))
        self.assertEqual(account["trial"], dict(state="running",decided=False))
        self.assertEqual(account["address"], "Student@pku.edu.cn")
        with app.connection() as db:
            acc = mail_store.account(db,"a",aid)
            self.assertEqual((acc["validity"], acc["next_uid"], acc["consent_version"]), (11, 100, spec.CONSENT))
            self.assertEqual(acc["bound_at"], acc["consented_at"])
            self.assertNotIn(b"synthetic code", acc["secret"])
            self.assertEqual(app.source_sync.cipher(self.path.parent/"credential.key",app.ApiError).decrypt(acc["secret"]), b"synthetic code")
        self.assertEqual(self.api("/mail/accounts",self.binding("Student@pku.edu.cn"))[1]["error"]["code"], "already_bound")
        self.assertEqual(self.api("/mail/accounts",user="b")[1]["accounts"], [])
        self.assertNotEqual(self.bind("b"), aid)
        for action, method in (("credentials","POST"),("categories","PUT"),("resume","POST"),("remove","POST")):
            self.assertEqual(self.api(f"/mail/accounts/{aid}/{action}", {}, method, "b")[0], 404)
        for i in range(4):
            self.bind(address=f"s{i}@pku.edu.cn")
        self.assertEqual(self.api("/mail/accounts",self.binding("last@pku.edu.cn"))[1]["error"]["code"], "limit_reached")

    def test_R7_R14_R91_failed_login_writes_nothing_and_busy_is_retryable(self):
        for code, status, retryable in (("auth_failed",401,False), ("imap_disabled",401,False),
                                       ("imap_unreachable",502,True), ("busy",503,True)):
            self.verify.side_effect = mail_store.MailError(code)
            got, result = self.api("/mail/accounts", self.binding())
            self.assertEqual((got, result["error"]["code"],result["error"]["retryable"]), (status,code,retryable))
            self.assertEqual(set(result["error"]), {"code","message","retryable"})
            if code == "busy":
                self.assertEqual(self.response_headers["Retry-After"], "1")
            with app.connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM mail_accounts").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM mail_trials").fetchone()[0], 0)
        self.assertFalse((self.path.parent/"credential.key").exists())

    def test_R91_imap_replies_and_connection_failures_reach_the_binding_page(self):
        from test_mail_probe import ImapPeer
        self.verify.side_effect = REAL_VERIFY
        cases = [
            ("LOGIN", "[AUTHENTICATIONFAILED] Invalid credentials", "auth_failed"),
            ("LOGIN", "[ALERT] IMAP access is disabled for your domain.", "imap_disabled"),
            ("LOGIN", "IMAP service is disabled or the password is incorrect", "auth_failed"),
            ("LOGIN", "Login fail. Service is not open, password is incorrect, or login is too frequent", "auth_failed"),
            ("EXAMINE", "未开启IMAP/SMTP服务，请在网页端开启。", "imap_disabled"),
            ("LOGIN", "[UNAVAILABLE] Service temporarily unavailable", "imap_unreachable"),
        ]
        for verb, diagnostic, code in cases:
            peer = ImapPeer(refuse=verb, refusal="NO " + diagnostic)
            with (self.subTest(diagnostic=diagnostic),
                  patch.object(mail_imap.imaplib.IMAP4_SSL, "_create_socket", autospec=True, side_effect=peer.connect)):
                status, result = self.api("/mail/accounts", self.binding())
                self.assertEqual((status, result["error"]["code"]), (502 if code == "imap_unreachable" else 401, code))
                self.assertNotIn(diagnostic, result["error"]["message"])
        with patch.object(mail_imap.imaplib, "IMAP4_SSL", side_effect=TimeoutError):
            status, result = self.api("/mail/accounts", self.binding())
            self.assertEqual((status, result["error"]["code"], result["error"]["retryable"]), (502, "imap_unreachable", True))
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"], [])

    def test_R91_disabled_imap_pauses_a_bound_account_during_trial_or_scheduled_check(self):
        import mail_trial
        for run in (mail_trial.run, mail_sync.check):
            aid = self.bind(address=run.__name__ + "@pku.edu.cn")
            with patch.object(mail_sync, "session", side_effect=mail_store.MailError("imap_disabled")):
                run(self.path, aid, app.ApiError)
            accounts = self.api("/mail/accounts")[1]["accounts"]
            account = next(a for a in accounts if a["account_id"] == aid)
            self.assertEqual((account["state"], account["next_check_at"]), ("paused_auth", None))
            self.assertEqual(self.api(f"/mail/accounts/{aid}/credentials", {"password": "renewed"})[1]["state"], "active")

    def test_R7_R14_deadline_and_four_connection_limit(self):
        import contextlib
        import mail_connection as mc
        with patch.object(mc, "ReadOnlyInbox") as factory, contextlib.ExitStack() as used:
            for _ in range(4):
                used.enter_context(mc.session("x@pku.edu.cn", "code"))
            with self.assertRaisesRegex(mail_store.MailError, "busy"):
                with mc.session("x@pku.edu.cn", "code"): pass
            self.assertEqual(factory.call_count, 4)
        slow = threading.Event()
        with patch.object(mc, "ReadOnlyInbox") as factory, patch.object(mc, "verify", self.verify._mock_wraps or REAL_VERIFY):
            factory.return_value.watermark.side_effect = lambda: slow.wait(1)
            try:
                start = time.monotonic()
                with self.assertRaisesRegex(mail_store.MailError, "imap_unreachable"):
                    mc.verify("x@pku.edu.cn", "code", start + .04)
                self.assertLess(time.monotonic() - start, .4)
            finally:
                slow.set()

    def test_R10_R11_R12_R13_R15_R16_R17_R42_progress_recovery_and_unbind(self):
        aid = self.bind()
        now = time.time()
        other = self.bind("b")
        with app.connection() as db:
            a = mail_store.account(db,"a",aid)
            self.assertTrue(3600 <= a["next_check"]-a["bound_at"] <= 4200)
        self.box.put(99, now)
        self.box.put(100, now-601)
        self.box.put(102, now+2)
        self.check(aid, now+3610)
        self.assertEqual(self.box.body_reads, [102])
        self.assertEqual(len(self.tasks()), 1)
        self.check(aid, now+7210)
        self.assertEqual(self.model.call_count, 1)
        self.box.validity += 1
        self.box.messages.clear()
        self.box.put(1, now+2, mid="<m102@example.test>")
        self.box.put(2, now+3, "报名讲座")
        self.check(aid, now+10810)
        self.assertEqual(len(self.tasks()), 2)
        with patch.object(mail_sync, "session", side_effect=mail_store.MailError("auth_failed")):
            self.check(aid, now+14410)
        self.box.put(3, now+14411, "填写申请表")
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["state"], "paused_auth")
        self.assertEqual(self.api("/mail/accounts",user="b")[1]["accounts"][0]["state"], "active")
        url=f"/mail/accounts/{aid}/credentials"
        self.verify.side_effect=mail_store.MailError("auth_failed")
        self.assertEqual(self.api(url,{"password":"bad"})[0],401)
        self.verify.side_effect=None
        self.assertEqual(self.api(url,{"password":"new code"})[1]["state"],"active")
        self.check(aid, now+14412)
        self.assertEqual(len(self.tasks()),3)
        with patch.object(mail_sync,"session", side_effect=mail_store.MailError("imap_unreachable")):
            for delta, persistent in ((0,False),(23*3600,False),(86400,True)):
                self.check(aid, now+20000+delta)
                account=self.api("/mail/accounts")[1]["accounts"][0]
                self.assertEqual(account["last_import"]["error_code"], "imap_unreachable")
                self.assertFalse(account["last_import"]["listed"])
                self.assertEqual((account["state"], account["last_error"]["persistent"]), ("active",persistent))
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove",{}), (200, {"removed": True, "trashed": 0}))
        self.assertEqual(len(self.tasks()),3)
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT secret FROM mail_accounts WHERE account_id=?", (aid,)).fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM recognition_batches WHERE user_id='a'").fetchone()[0],3)


REAL_VERIFY = mail_connection.verify


class MailProcessingTests(MailCase):
    def test_R65_R92_independent_items_in_one_message_with_the_same_date_survive_publication(self):
        aid = self.bind()
        self.box.put(100, time.time(), "两件分开办理的事情")
        def separate(request, error, **options):
            result = model_result(request, error, **options)
            first = result["tasks"][0]
            second = dict(first, candidate_id=first["candidate_id"] + "b", title="领取独立申请材料", type="personal")
            result["tasks"].append(second)
            result["record_results"][0]["task_ids"].append(second["candidate_id"])
            return result
        self.model.side_effect = separate
        self.check(aid)
        self.assertEqual({t["title"]: t["mailOrigin"]["type"] for t in self.tasks()},
                         {"两件分开办理的事情": "course_work", "领取独立申请材料": "personal"})
        self.check(aid)
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual(self.model.call_count, 1)

    def test_R19_R20_A3_header_rules_local_code_variants_and_education_lists(self):
        box, now = self.box, time.time()
        aid = self.bind()
        with app.connection() as db:
            db.execute("INSERT INTO mail_ignored VALUES(?,?,?,?,?)", ("a", aid, "blocked@external.test", "manual", now))
        header_cases = [
            ("答复", "x@dept.edu.cn", {"Auto-Submitted":"auto-replied"}, "auto_reply"),
            ("Automatic reply: away", "x@dept.edu.cn", {}, "auto_reply"),
            ("Out of Office", "x@dept.edu.cn", {}, "auto_reply"),
            ("自动回复", "x@dept.edu.cn", {}, "auto_reply"),
            ("课程通知", "blocked@external.test", {}, "ignored_sender"),
            ("提交讨论", "x@notify.github.com", {}, "category_ignored"),
            ("登入通知", "no-reply@provider.test", {}, "sensitive"),
        ]
        for word in ("验证码","校验码","动态码","一次性密码","verification code","one-time","OTP","重置密码","reset password"):
            header_cases.append((word,"x@example.test",{},"sensitive"))
        reasons = []
        for uid, (subject, sender, extra, expected) in enumerate(header_cases,100):
            box.put(uid, now, subject=subject, sender=sender, **extra)
            reasons.append(expected)
        for idx, word in enumerate(("验证码","动态码","校验码","code","OTP")):
            for token in ("1234","98AB01","ABCDEFGH","aBcDe"):
                box.put(100+len(reasons), now, f"{word}：{token}")
                reasons.append("sensitive")
        for sender, extra in (("news@outside.test", {"List-Unsubscribe":"<x>", "Precedence":"list"}),
                              ("system@dept.edu.cn", {"List-Unsubscribe":"<x>", "Precedence":"bulk"}),
                              ("system@dept.edu", {"List-Id":"<list>", "Auto-Submitted":"auto-generated"}),
                              ("system@example.test", {"Precedence":"list"})):
            box.put(100+len(reasons), now, "提交"+sender, sender=sender, **extra)
            reasons.append("has_items")
        self.check(aid,now)
        with app.connection() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT reason FROM mail_messages ORDER BY uid")], reasons)
            requests = [r[0] for r in db.execute("SELECT request FROM recognition_batches")]
        self.assertEqual(self.box.body_reads, list(range(100+len(header_cases),100+len(reasons))))
        self.assertEqual(len(requests),4)
        self.assertEqual(self.model.call_count,4)
        self.assertFalse(any("98AB01" in r or "aBcDe" in r for r in requests))

    def test_R96_security_events_in_subject_body_and_across_both_stop_before_admission(self):
        aid, now = self.bind(), time.time()
        rows = [
            ("个人访问令牌已签发", "私有资料", True),
            ("App access was granted", "私有资料", True),
            ("API key.", "It expires tomorrow.", True),
            ("核对记录", "两步身份验证已经停用。", True),
            ("Console activity", "You logged in from a different browser.", True),
            ("Session audit", "You granted the integration access to your account.", True),
            ("练习课安排", "请整理一页关于如何生成访问令牌的讲义。", False),
            ("Workshop notes", "Please edit the instructions on how to enable two-factor authentication.", False),
        ]
        for uid, (subject, body, _) in enumerate(rows, 100):
            self.box.put(uid, now, body, subject=subject, sender="desk@ordinary.invalid")
        self.check(aid, now)
        with app.connection() as db:
            reasons = [r[0] for r in db.execute("SELECT reason FROM mail_messages ORDER BY uid")]
        self.assertEqual(reasons, ["sensitive" if blocked else "has_items" for _, _, blocked in rows])
        self.assertEqual(self.box.body_reads, list(range(102, 108)))
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual({c.args[0]["records"][0]["text"] for c in self.model.call_args_list},
                         {body for _, body, blocked in rows if not blocked})

    def test_R20_programming_instructions_are_not_letter_only_login_codes(self):
        aid, now = self.bind(), time.time()
        work = ["Please submit your code by Friday.", "Upload the source code before class.",
                "Please finish the code review today.", "课程通知：本周五完成 code review。",
                "Please submit code by Friday.", "Your code submission is due tomorrow.",
                "Upload your code at noon.", "Submit the code via the course website.",
                "Submit your code together with a short report."]
        private = ["Code: tiger", "Your code is aBcDe", "Report due soon. OTP: 457301",
                   "Submit your code by Friday. Sign-in code: cedar",
                   "Source code review. 验证码：426823", "Please submit your code: maple",
                   "For code review, your code is ROSE", "Upload your code by Friday. Code: 384201",
                   "Code review: 791245", "ABCDEF - submit your code.", "Review your code. 45qAz2",
                   "Please submit code: maple", "Submit code is tiger", "Please enter the code by Friday.",
                   "Your code submission is due. OTP: cedar", "Upload code by noon. Code: BIRD"]
        for uid, body in enumerate(work + private, 100):
            self.box.put(uid, now, body, subject="Laboratory")
        self.check(aid, now)
        self.assertEqual(sorted(c.args[0]["records"][0]["text"] for c in self.model.call_args_list), sorted(work))
        with app.connection() as db:
            reasons = [r[0] for r in db.execute("SELECT reason FROM mail_messages ORDER BY uid")]
        self.assertEqual(reasons, ["has_items"] * len(work) + ["sensitive"] * len(private))

    def test_login_code_in_subject_never_reaches_recognition(self):
        aid, now = self.bind(), time.time()
        self.box.put(100, now, "Expires in five minutes.", subject="Your sign-in code is 123456")
        for uid, title in enumerate(("登录码 314159", "ＬＯＧＩＮ　ＣＯＤＥ：456789", "Sign‑in code: QV37NZ",
                                     "388001 is your security code", "Your 2FA code", "Authentication code"), 101):
            self.box.put(uid, now, "Valid for five minutes.", subject=title)
        self.check(aid, now)
        self.model.assert_not_called()
        self.assertEqual(self.box.body_reads, [])
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM mail_messages WHERE reason='sensitive'").fetchone()[0], 7)
            self.assertEqual(db.execute("SELECT count(*) FROM recognition_batches").fetchone()[0], 0)
            self.assertEqual([r[0] for r in db.execute("SELECT subject FROM mail_debug")], [""] * 7)

    def test_R96_distinguishes_an_account_event_from_a_teaching_topic(self):
        cases = [
            ("API 密钥原理", "报名期已经过期。请把讲义交给助教。", False),
            ("讲义", "请准备如何开启两步身份验证的教案。", False),
            ("Activity receipt", "Check your personal access token. It has just expired.", True),
            ("工作台回执", "有一项应用已经获得授权，请核查连接列表。", True),
            ("工作台回执", "你的 API 密钥在凭据页可见。该密钥明晚到期。", True),
            ("【安全提醒】请检查账户动态", "", True),
            ("服务变动记录", "两步验证发生了更改。", True),
            ("服务变动记录", "你的2FA已关闭。", True),
            ("Profile update", "Your password change was successful.", True),
            ("New OAuth authorization", "", True),
            ("账户详情", "一个应用已连接到你的账户。", True),
        ]
        for subject, body, expected in cases:
            with self.subTest(subject=subject, expected=expected):
                self.assertEqual(mail_filters.sensitive_mail({"subject":subject}, body), expected)

    def test_R3_R20_mime_fetches_only_chosen_text_section(self):
        tree = (b'1 (UID 5 BODYSTRUCTURE ((("TEXT" "HTML" ("CHARSET" "utf-8") NIL NIL "8BIT" 8 1)'
                b'("TEXT" "PLAIN" ("CHARSET" "utf-8") NIL NIL "BASE64" 8 1) "ALTERNATIVE")'
                b'("TEXT" "PLAIN" NIL NIL NIL "8BIT" 80 2 NIL ("ATTACHMENT" ("FILENAME" "a.txt")))'
                b'("IMAGE" "PNG" NIL "<image>" NIL "BASE64" 800) "MIXED"))')
        inbox=mail_imap.ReadOnlyInbox("user@pku.edu.cn")
        from unittest.mock import Mock
        inbox._client=Mock()
        inbox._client.uid.side_effect=[("OK",[tree]),("OK",[(b"1 (BODY[1.2] {8}",b"dGV4dA=="),b")"])]
        self.assertEqual(inbox.text(5), ("text",1))
        self.assertEqual([call.args for call in inbox._client.uid.call_args_list],
                         [("FETCH","5","(BODYSTRUCTURE)"),("FETCH","5","(BODY.PEEK[1.2])")])
        self.assertEqual(mail_mime.decode_part(b'<p>Hello &amp; world</p><script>inline</script>',
                                               "html","utf-8","8bit").strip(),"Hello & world")

    def test_R21_R22_R23_long_text_context_model_category_and_retained_history(self):
        for quote in ("> old", "On Monday, X wrote:", "在 2026 年某人写道：", "-----Original Message-----", "-- "):
            text, quality = mail_filters.model_text("新内容\n"+quote+"\n"+("" if quote.startswith(">") else "旧内容"))
            self.assertEqual((text,quality), ("新内容","complete"))
        text, quality = mail_filters.model_text("正"*20001)
        self.assertEqual((len(text),quality), (20000,"partial"))
        aid=self.bind()
        self.box.put(100,time.time(),"推广活动。\n-- \n私有签名",subject="活动",sender="校园 <s@dept.edu.cn>")
        self.check(aid)
        req = self.model.call_args.args[0]
        self.assertEqual(req["records"][0]["platform"],"email")
        self.assertEqual(req["records"][0]["text"],"推广活动。")
        self.assertIn("校园",req["records"][0]["context"][0]["text"])
        self.assertEqual(self.tasks(),[])
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT reason FROM mail_messages").fetchone()[0],"category_ignored")
            self.assertIn("私有签名",json.loads(db.execute("SELECT request FROM recognition_batches").fetchone()[0])["mail_original"])
            self.assertEqual(db.execute("SELECT count(*) FROM recognition_candidates").fetchone()[0],0)

    def test_R18_single_mail_failure_isolated_and_three_attempts_across_restarts(self):
        aid=self.bind()
        for n, body in ((100,"故障"),(101,"正常")): self.box.put(n,time.time(),body)
        def sometimes(request, error, **options):
            if request["records"][0]["text"]=="故障": raise error(502,"合成失败")
            return model_result(request,error,**options)
        self.model.side_effect=sometimes
        for _ in range(4): self.check(aid)
        self.assertEqual(self.model.call_count,4)
        acc=self.api("/mail/accounts")[1]["accounts"][0]
        self.assertEqual((acc["counts"]["failed"],acc["counts"]["added_tasks"]),(1,1))
        with app.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT state,attempts FROM mail_messages WHERE uid=100").fetchone()),("failed",3))

    def test_R99_scheduled_timeout_recovers_once_and_persistent_outage_spends_three_attempts(self):
        aid = self.bind()
        for uid, body in [(100, "校对清样"), (101, "收集问卷")]:
            self.box.put(uid, time.time(), body)
        calls = {}
        def model(request, error, **options):
            text = request["records"][0]["text"]
            calls[text] = calls.get(text, 0) + 1
            if text == "收集问卷" or calls[text] == 1:
                return model_failure(request, "agent_timeout", **options)
            return model_result(request, error, **options)
        self.model.side_effect = model
        self.check(aid)
        self.assertEqual(calls, {"校对清样":2, "收集问卷":2})
        self.assertEqual([t["title"] for t in self.tasks()], ["校对清样"])
        with app.connection() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT state,attempts FROM mail_messages ORDER BY uid")],
                             [("done", 2), ("pending", 2)])
        app.initialize(recover=False)
        self.check(aid)
        self.check(aid)
        self.assertEqual(calls, {"校对清样":2, "收集问卷":3})
        with app.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT state,attempts FROM mail_messages WHERE uid=101").fetchone()), ("failed", 3))
            self.assertEqual(tuple(db.execute("SELECT count(*),sum(calls) FROM mail_admissions WHERE standard=1").fetchone()), (2, 5))
        self.assertEqual(len(self.tasks()), 1)

    def test_R99_queue_and_model_share_a_deadline_across_backoff(self):
        elapsed = 0
        deadlines, delays = [], []
        def timeout(request, error, *, on_admitted, deadline):
            nonlocal elapsed
            deadlines.append(deadline)
            elapsed = deadline
            raise TimeoutError()
        def sleep(delay):
            nonlocal elapsed
            delays.append(delay)
            elapsed += delay
        self.model.side_effect = timeout
        with patch.object(mail_sync, "time") as clock:
            clock.monotonic.side_effect = lambda: elapsed
            clock.sleep.side_effect = sleep
            with self.assertRaises(TimeoutError):
                mail_sync.recognize_with_retry({}, app.ApiError, on_admitted=lambda: None)
        self.assertEqual((deadlines, delays, elapsed), ([60, 90], [.5], 90))

    def test_R24_daily_cap_applies_only_to_L3_and_resume_releases_held_rows(self):
        from datetime import datetime
        aid=self.bind()
        now=time.time()
        day=datetime.fromtimestamp(now,mail_tasks.BEIJING).date().isoformat()
        with app.connection() as db:
            db.executemany("INSERT INTO mail_admissions VALUES('a',?,?,?,1,1)",((aid,f"old{i}",day) for i in range(99)))
        for n, text in ((100,"任务甲"),(101,"任务乙"),(102,"验证码：123456")):
            self.box.put(n,now,text)
        self.check(aid,now)
        first=self.api("/mail/accounts")[1]["accounts"][0]
        self.assertEqual((first["state"],first["counts"]["held"],first["counts"]["filtered"]),("paused_volume",1,1))
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(self.api(f"/mail/accounts/{aid}/resume",{})[1]["state"],"active")
        self.check(aid,now+1)
        self.assertEqual(self.model.call_count,2)
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["counts"]["held"],0)

    def test_R25_R26_R27_R28_R29_R30_tasks_notices_duplicates_expiry_and_updates(self):
        aid=self.bind()
        now=time.time()
        self.box.put(100,now,"交报告核对")
        self.check(aid,now)
        original=self.tasks()[0]
        self.assertIs(original["reviewPending"],True)
        self.assertNotIn("reviewCandidateId",original)
        self.assertEqual(original["source"],"邮箱")
        self.assertEqual(set(original["mailOrigin"]),{"accountId","mailId","address","senderName","senderAddress","subject","receivedAt","type"})
        self.assertEqual(original["mailOrigin"]["type"], "course_work")
        self.assertEqual(set(original["recognitionHistory"][0]),{"storageId","requestId","candidateId","action"})
        self.box.put(101,now,"交 报告，核对！")
        self.box.put(102,now,"完全不同的主题",**{"In-Reply-To":"<m100@example.test>"})
        self.box.put(103,now,"本周停课通知")
        self.box.put(104,now,"过期事项")
        self.box.put(105,now,"实验延期",**{"References":"<m100@example.test>"})
        self.check(aid,now)
        tasks=self.tasks()
        existing=next(t for t in tasks if t["id"]==original["id"])
        self.assertEqual({k:v for k,v in existing.items() if k!="recognitionHistory"},
                         {k:v for k,v in original.items() if k!="recognitionHistory"})
        self.assertEqual(len(existing["recognitionHistory"]),2)
        self.assertEqual(len(tasks),4)
        self.assertIn("完全不同的主题", [t["title"] for t in tasks])
        notice=next(t for t in tasks if t["title"]=="本周停课通知")
        self.assertEqual((notice["content_type"],notice["planningExcluded"]),("notice",True))
        self.assertNotIn("reviewPending",notice)
        self.assertEqual(notice["mailOrigin"]["type"], "talk")
        # Two independent tasks now share the thread. A bare change cannot choose one.
        change=next(t for t in tasks if t["title"]=="实验延期")
        self.assertNotIn("relatedTaskId", change)
        self.assertNotIn("reviewPending", change)
        self.assertEqual(change["content_type"], "notice")
        with app.connection() as db:
            self.assertEqual(db.execute("SELECT reason FROM mail_messages WHERE uid=104").fetchone()[0],"expired")
        self.assertEqual(mail_tasks.title_score("Ａ B，C","abc"),1)

    def test_R43_reset_removes_owned_mail_tables_and_preserves_other_user(self):
        a,b=self.bind(),self.bind("b")
        self.box.put(100,time.time())
        self.check(a)
        self.check(b)
        with app.connection() as db:
            tools=app.environment_tools()
            tools.reset(db,"a",self.path,app.ApiError)
            for table in (r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'mail_%'")):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE user_id='a'").fetchone()[0],0,table)
            self.assertIsNotNone(mail_store.account(db,"b",b))

    def test_R14_R15_R42_R43_releasing_connection_and_removal_during_recognition(self):
        # The model has already started when the account is removed or reset.
        for action in ("remove", "reset"):
            with self.subTest(action=action):
                aid = self.bind(address=action + "@pku.edu.cn")
                self.box.put(100, time.time())
                closed, entered, resumed = threading.Event(), threading.Event(), threading.Event()

                @contextmanager
                def session(*args, **kwargs):
                    try:
                        yield self.box
                    finally:
                        closed.set()

                def recognize(req, error, **kwargs):
                    entered.set()
                    if not resumed.wait(5):
                        raise AssertionError("model did not resume")
                    return model_result(req, error, **kwargs)

                self.model.side_effect = recognize
                with patch.object(mail_sync, "session", session):
                    worker = threading.Thread(target=self.check, args=(aid,))
                    worker.start()
                    try:
                        self.assertTrue(entered.wait(3))
                        self.assertTrue(closed.wait(1))
                        if action == "remove":
                            self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {})[0], 200)
                        else:
                            with app.connection() as db:
                                app.environment_tools().reset(db, "a", self.path, app.ApiError)
                    finally:
                        resumed.set()
                        worker.join(5)
                self.assertFalse(worker.is_alive())
                self.assertEqual(self.tasks(), [])
                with app.connection() as db:
                    self.assertFalse(db.execute("SELECT 1 FROM recognition_batches WHERE user_id='a'").fetchone())

    def test_R10_R15_vanished_uid_does_not_block_later_mail(self):
        aid = self.bind()
        now = time.time()
        for uid in (100, 101, 102):
            self.box.put(uid, now, "收到新作业" + str(uid))
        header = self.box.header
        def read(uid):
            if uid == 101:
                raise mail_imap.MessageVanished()
            return header(uid)
        with patch.object(self.box, "header", side_effect=read):
            self.check(aid, now)
            self.check(aid, now + 3600)
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["counts"]["processed"], 2)

    def test_R21_R22_real_compiler_worker_and_non_mail_contracts(self):
        from ddl_text.config import Settings
        from ddl_text.extraction import ExtractionAdapter, OfflineDraftClient
        from ddl_text.pipeline import process_request
        description = "本周的教室改为二教。"
        mail = dict(subject="上课地点", sender_name="教务", date="Wed, 9 Dec 2026 12:00:00 +0800")
        request = mail_tasks.request_for("m_fixture", mail, description, "complete", time.time())
        record = request["records"][0]
        draft = dict(title="教室调整", description="", prerequisites=[], notice_type="create", target=None,
                     course=None, evidence=[dict(input_id=record["input_id"], quote=description)],
                     times=[], review_reasons=[])
        mail_draft = dict(draft, type="course_change", review="none", notes_match=False, no_time_reason="原文没有时间。")
        del mail_draft["review_reasons"]
        adapter = ExtractionAdapter(OfflineDraftClient([dict(record=record, response=dict(tasks=[mail_draft]))]))
        result = process_request(request, adapter, Settings(timeout_seconds=15))
        self.assertEqual(result["status"], "success", result["errors"])
        self.assertEqual(result["tasks"][0]["type"], "course_change")
        self.assertEqual(result["tasks"][0]["content_type"], "notice")
        from ddl_text.draft_schema import draft_schema
        for platform in ("wechat", "manual"):
            source = dict(record, platform=platform, input_id="standalone")
            envelope = dict(tasks=[dict(draft, evidence=[dict(input_id="standalone", quote=description)])])
            adapter = ExtractionAdapter(OfflineDraftClient([dict(record=source, response=envelope)]))
            result = process_request(dict(request, request_id="standalone", records=[source]), adapter,
                                     Settings(timeout_seconds=15))
            self.assertEqual(result["status"], "success", result["errors"])
            self.assertNotIn("mail_category", result["record_results"][0])
            self.assertNotIn("content_type", result["tasks"][0])
            self.assertNotIn("mail_category", draft_schema(source)["properties"])

    def test_R15_R25_R27_publication_and_evidence_are_atomic_and_owner_scoped(self):
        aid = self.bind()
        now = time.time()
        self.box.put(100, now, "提交作业\n-- \n签名应保留在原文中")
        with patch.object(mail_tasks.PublishPlan, "link", side_effect=RuntimeError("synthetic write failure")):
            self.check(aid, now)
        self.assertEqual(self.tasks(), [])
        with app.connection() as db:
            for table in ("recognition_candidates", "recognition_batches"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT state FROM mail_messages").fetchone()[0], "pending")
        self.check(aid, now + 3600)
        payload = {"task_id": self.tasks()[0]["id"]}
        status, receipt = self.api("/recognition/task-evidence", payload)
        self.assertEqual(status, 200)
        evidence = receipt["evidence"][0]
        self.assertEqual((evidence["platform"], evidence["original"]),
                         ("email", "提交作业\n-- \n签名应保留在原文中"))
        self.assertEqual(self.api("/recognition/task-evidence", payload, user="b")[0], 404)
        self.check(aid, now + 7200)
        self.assertEqual(self.model.call_count, 2)

    def test_R12_R13_R14_first_scheduled_tick_and_hourly_checks_with_simulated_clock(self):
        aid, other = self.bind(), self.bind("b")
        with app.connection() as db:
            db.execute("UPDATE mail_trials SET state='ready'")
            self.launch.reset_mock()
            first = mail_store.account(db, "a", aid)["next_check"]
            db.execute("UPDATE mail_accounts SET state='paused_auth' WHERE account_id=?", (other,))
        self.box.put(100, first - 3599, "第一次检查")
        with patch.object(mail_sync.time, "time", return_value=first - 1):
            mail_sync.tick(self.path, app.ApiError)
        self.launch.assert_not_called()
        with patch.object(mail_sync.time, "time", return_value=first):
            mail_sync.tick(self.path, app.ApiError)
        self.launch.assert_called_once_with(self.path, aid, app.ApiError)
        self.check(aid, first)
        self.box.put(101, first + 1, "第二次检查")
        with app.connection() as db:
            second = mail_store.account(db, "a", aid)["next_check"]
        self.assertEqual(second, first + 3600)
        self.check(aid, second)
        self.assertLessEqual(second - (first + 1), 75 * 60)
        self.assertEqual(len(self.tasks()), 2)
        self.assertEqual(self.api(f"/mail/accounts/{aid}/check", {})[0], 404)

    def test_broken_headers_do_not_block_later_mail(self):
        aid, now = self.bind(), time.time()
        self.box.messages[100] = now, b"Subject: Report\r\nMessage-ID: <>\r\n\r\n", "提交报告"
        self.box.messages[101] = now, b"bad", "不可读取"
        self.box.put(102, now, "办理校园卡")
        def parse(raw):
            if raw == b"bad":
                raise IndexError()
            return mail_filters.headers(raw)
        with patch.object(mail_sync, "headers", side_effect=parse):
            for cycle in range(3):
                self.check(aid, now + cycle * 3600)
        self.assertCountEqual([task["title"] for task in self.tasks()], ["提交报告", "办理校园卡"])
        self.assertEqual(self.box.body_reads, [100, 102])
        with app.connection() as db:
            self.assertIsNone(db.execute("SELECT message_hash FROM mail_messages WHERE uid=100").fetchone()[0])
            self.assertEqual(tuple(db.execute("SELECT state,attempts FROM mail_messages WHERE uid=101").fetchone()), ("failed", 3))

    def test_R18_R20_malformed_mime_does_not_delay_other_mail(self):
        aid = self.bind()
        now = time.time()
        self.box.put(100, now)
        self.box.put(101, now, "补交实验报告")
        read_text = self.box.text
        def read(uid):
            if uid == 100:
                raise mail_imap.InvalidMime()
            return read_text(uid)
        with patch.object(self.box, "text", side_effect=read):
            for i in range(4):
                self.check(aid, now + i * 3600)
        self.assertEqual(self.model.call_count, 1)
        with app.connection() as db:
            row = db.execute("SELECT state,attempts,reason FROM mail_messages WHERE uid=100").fetchone()
            self.assertEqual(tuple(row), ("failed", 3, "failed"))

    def test_R11_R15_rebuild_recovers_unfinished_older_mail_and_equal_date_arrival(self):
        aid = self.bind()
        now = time.time()
        def model(request, error, **options):
            if request["records"][0]["text"] == "补交作业":
                raise error(502, "临时不可用")
            return model_result(request, error, **options)
        self.model.side_effect = model
        self.box.put(100, now, "补交作业")
        self.box.put(101, now + 10, "召开会议")
        self.check(aid, now + 50)
        self.model.side_effect = model_result
        self.box.validity += 1
        self.box.messages.clear()
        self.box.put(4, now, "补交作业", mid="<m100@example.test>")
        self.box.put(5, now + 10, "召开会议", mid="<m101@example.test>")
        self.box.put(6, now + 10, "提交物资清单")
        self.box.put(7, now - 100, "更早的信")
        self.check(aid, now + 3650)
        self.check(aid, now + 7250)
        self.assertEqual(self.model.call_count, 4)
        self.assertEqual({task["title"] for task in self.tasks()}, {"补交作业", "召开会议", "提交物资清单"})
        with app.connection() as db:
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT validity,uid,attempts FROM mail_messages ORDER BY uid")],
                [(12, 4, 2), (12, 5, 1), (12, 6, 1)])

    def test_R24_admissions_use_beijing_day_even_when_a_check_crosses_midnight(self):
        from datetime import datetime, timedelta
        aid = self.bind()
        with app.connection() as db:
            bound = datetime.fromtimestamp(mail_store.account(db, "a", aid)["bound_at"], mail_tasks.BEIJING)
            midnight = (bound + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            before, after = midnight.timestamp() - 1, midnight.timestamp() + 1
            first_day, next_day = bound.date().isoformat(), midnight.date().isoformat()
            db.executemany("INSERT INTO mail_admissions VALUES('a',?,?,?,1,1)",
                           ((aid, f"previous{i}", first_day) for i in range(99)))
        self.box.put(100, before, "阶段作业")
        self.box.put(101, after, "返校登记")
        clock = [before]
        read = self.box.text
        def text(uid):
            if uid == 101:
                clock[0] = after
            return read(uid)
        with patch.object(self.box, "text", side_effect=text), patch.object(mail_sync.time, "time", side_effect=lambda: clock[0]):
            self.check(aid)
        with app.connection() as db:
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT day,count(*) FROM mail_admissions GROUP BY day ORDER BY day")],
                [(first_day, 100), (next_day, 1)])
        self.assertEqual(self.model.call_count, 2)

    def test_R4_R7_R8_domain_override_and_malformed_requests_have_contract_errors(self):
        for req in (self.binding() | {"host": "unlisted.example"}, ["invalid shape"]):
            status, error = self.api("/mail/accounts", req)
            self.assertEqual(status, 400)
            self.assertEqual(error["error"]["code"], "invalid_request")
            self.assertEqual(set(error["error"]), {"code","message","retryable"})
        self.verify.assert_not_called()

    def test_R19_R20_sensitive_codes_with_adjacent_chinese_and_english_text(self):
        aid = self.bind()
        now = time.time()
        self.box.put(100, now, "仅供当前登录使用", subject="您的OTP码")
        self.box.put(101, now, "本次code为123456，请勿告知他人。")
        self.check(aid, now)
        self.model.assert_not_called()
        self.assertEqual(self.box.body_reads, [101])
        self.assertEqual(self.api("/mail/accounts")[1]["accounts"][0]["counts"]["filtered"], 2)

    def test_R106_expired_scheduled_history_can_be_added_after_unbinding(self):
        aid = self.bind()
        self.box.put(100, time.time(), "推广活动")
        self.box.put(101, time.time(), "过期事项")
        self.check(aid)
        with app.connection() as db:
            candidates = db.execute("SELECT id,version,state FROM recognition_candidates").fetchall()
        self.assertEqual(len(candidates), 1)
        self.assertFalse(self.tasks())
        self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {})[0], 200)
        self.model.reset_mock()
        for row in candidates:
            self.assertEqual(row["state"], "ignored")
            status, _ = self.api(f"/recognition/candidates/{row['id']}/resolve",
                                 {"action":"reopen", "version":row["version"]})
            self.assertEqual(status, 200)
        task, = self.tasks()
        self.assertEqual(task["due"], dict(date="2020-01-02", precision="date"))
        self.assertEqual((task["mailOrigin"]["accountId"], task["mailOrigin"]["type"]), (aid, "course_work"))
        self.assertEqual(task["mailOrigin"]["address"], "Student@pku.edu.cn")
        self.model.assert_not_called()

    def test_R14_R42_queued_connection_does_not_login_after_unbind(self):
        aid = self.bind()
        waiting, release = threading.Event(), threading.Event()
        class OccupiedSlots:
            def acquire(self, blocking):
                waiting.set()
                return release.wait(5)
            def release(self):
                pass
        with patch.object(mail_connection, "SLOTS", OccupiedSlots()), \
             patch.object(mail_connection, "ReadOnlyInbox") as client, \
             patch.object(mail_sync, "session", mail_connection.session):
            worker = threading.Thread(target=self.check, args=(aid,))
            worker.start()
            try:
                self.assertTrue(waiting.wait(2))
                self.assertEqual(self.api(f"/mail/accounts/{aid}/remove", {}), (200, {"removed": True, "trashed": 0}))
            finally:
                release.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
            client.assert_not_called()

    def test_R3_R10_R11_wire_watermarks_uid_search_and_internaldate_after_a_literal(self):
        from unittest.mock import Mock
        inbox = mail_imap.ReadOnlyInbox("student@pku.edu.cn")
        peer = inbox._client = Mock()
        peer.select.return_value = "OK", [b"4"]
        peer.response.side_effect = [("UIDVALIDITY", [b"31"]), ("UIDNEXT", [b"101"])]
        self.assertEqual(inbox.watermark(), (31, 101))
        peer.select.assert_called_once_with("INBOX", readonly=True)
        peer.uid.return_value = "OK", [b"98 100 101 104"]
        self.assertEqual(inbox.uids(101), [101, 104])
        peer.uid.assert_called_with("SEARCH", None, "UID", "101:*")
        head = b"Subject: example\r\n\r\n"
        peer.uid.return_value = "OK", [(b"7 (BODY[HEADER.FIELDS (SUBJECT)] {20}", head),
                                       b' UID 104 INTERNALDATE " 9-Dec-2026 08:00:01 +0800")']
        stamp, data = inbox.header(104)
        self.assertEqual(mail_store.timestamp(stamp), "2026-12-09T00:00:01Z")
        self.assertEqual(data, head)
        self.assertIn("BODY.PEEK[HEADER.FIELDS", peer.uid.call_args.args[2])
        peer.uid.return_value = "OK", [None]
        with self.assertRaises(mail_imap.MessageVanished):
            inbox.header(104)

    def test_R29_R30_delayed_first_model_result_still_links_later_change_in_same_check(self):
        aid = self.bind()
        now = time.time()
        self.box.put(100, now, "提交课程报告")
        self.box.put(101, now, "调整实验延期", **{"References":"<m100@example.test>"})
        later_finished = threading.Event()
        def recognize(request, error, **options):
            if request["records"][0]["text"] == "提交课程报告":
                self.assertTrue(later_finished.wait(3))
            else:
                later_finished.set()
            return model_result(request, error, **options)
        self.model.side_effect = recognize
        self.check(aid, now)
        tasks = self.tasks()
        self.assertEqual(len(tasks), 2)
        self.assertEqual((tasks[1]["content_type"], tasks[1]["relatedTaskId"], tasks[1].get("reviewPending")),
                         ("notice", tasks[0]["id"], None))
        self.assertEqual(len(tasks[0]["recognitionHistory"]), 1)

    def test_R11_missing_id_rechecks_from_inclusive_watermark_with_R29_dedup(self):
        aid = self.bind()
        now = time.time()
        def put(uid, stamp):
            head = b"From: example@dept.edu.cn\r\nSubject: coursework\r\n\r\n"
            self.box.messages[uid] = stamp, head, "提交实验报告"
        put(100, now)
        self.check(aid, now)
        self.box.validity += 1
        self.box.messages.clear()
        put(1, now - 1)
        put(2, now)
        self.check(aid, now + 3600)
        self.assertEqual(self.box.body_reads, [100, 2])
        self.assertEqual(len(self.tasks()), 1)
        self.assertEqual(len(self.tasks()[0]["recognitionHistory"]), 2)

    def test_R5_R7_shared_session_and_origin_errors_keep_application_format(self):
        self.assertEqual(self.api("/mail/accounts", user="absent"),
                         (401, {"error": "登录已失效，请重新登录"}))
        self.assertEqual(self.api("/mail/accounts", self.binding(), origin="https://unlisted.example"),
                         (403, {"error": "不允许的请求来源"}))
        self.verify.assert_not_called()
