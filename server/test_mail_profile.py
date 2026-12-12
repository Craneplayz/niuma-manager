import json
import os
from pathlib import Path
import subprocess
import sys
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import app
import mail_profile
import mail_store
from contracts import mail_import as spec
from test_mail_import import MailCase


class ProfileTests(MailCase):
    def save(self, **values):
        return self.api("/mail/profile", dict(consent_version=spec.CONSENT, **values), "PUT")

    def test_R50_R51_R52_R53_R58_defaults_partial_updates_multiple_bindings_and_owners(self):
        untouched = self.api("/mail/profile")[1]
        self.assertEqual(untouched, dict(mail_profile.empty(), contract_version="mail-import/0.2", owner="a",
                                         updated_at=None, consent_version=None))
        types = self.api("/mail/types")[1]["types"]
        self.assertEqual(len(types), 14)
        self.assertEqual({x["id"] for x in types if not x["configurable"]}, {"blocked", "other"})
        self.assertEqual(next(x["kind"] for x in types if x["id"] == "blocked"), None)
        notes = "  保留前后空格\n分两行  "
        self.assertEqual(self.save(identity=dict(stage="phd", department="甲" * 40), notes=notes)[0], 200)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda patch: self.save(**patch)[0],
                                    [dict(types=dict(survey=True)), dict(identity=dict(entry_year=2000))]))
        self.assertEqual(results, [200, 200])
        before = self.api("/mail/profile")[1]
        self.assertEqual(before["identity"], dict(stage="phd", department="甲"*40, entry_year=2000))
        self.assertEqual(before["types"], spec.DEFAULTS | {"survey": True})
        self.assertEqual(before["notes"], notes)
        self.assertEqual(before["consent_version"], "mail-2026-12b")
        self.assertIsNotNone(before["updated_at"])
        first = self.bind()
        self.bind(address="Second@stu.pku.edu.cn")
        self.assertEqual(self.api("/mail/profile")[1], before)
        self.assertEqual(self.api("/mail/profile", user="b")[1], dict(untouched, owner="b"))
        self.assertEqual(self.api("/mail/categories")[0], 404)
        self.assertEqual(self.api(f"/mail/accounts/{first}/categories", {}, "PUT")[0], 404)
        self.assertEqual(self.save(identity=dict(stage=None, department=None, entry_year=2100), notes="")[0], 200)

    def test_R51_R52_R53_R58_validate_the_whole_patch_before_writing(self):
        before = self.api("/mail/profile")[1]
        for bad in (dict(notes="a"*301), dict(notes=None), dict(identity=dict(department="甲"*41)),
                    dict(identity=dict(entry_year=True)), dict(identity=dict(entry_year=2000.0)),
                    dict(identity=dict(entry_year=1999)), dict(identity=dict(entry_year=2101)),
                    dict(identity=dict(stage="student")), dict(identity=dict(extra=1)), dict(identity=[]),
                    dict(types=dict(talk=1)), dict(types=dict(unknown=True)), dict(types=dict(other=False)),
                    dict(types=dict(blocked=True)), dict(types=[]), dict(extra=False)):
            with self.subTest(bad=bad):
                self.assertEqual(self.save(**bad)[1]["error"]["code"], "invalid_request")
        for version in (None, "mail-2026-12"):
            response = self.api("/mail/profile", dict(notes="N", consent_version=version), "PUT")
            self.assertEqual(response[1]["error"]["code"], "consent_required")
        self.assertEqual(self.api("/mail/profile")[1], before)
        self.assertEqual(self.save(notes="a"*300)[0], 200)

    def test_R56_delayed_check_and_retry_use_arrival_profile(self):
        aid = self.bind()
        old = time.time()
        self.assertEqual(self.save(types={"course_work": False})[0], 200)
        self.box.put(100, old, "交还练习纸")
        self.box.put(101, time.time(), "另一份练习纸")
        model = self.model.side_effect
        self.model.side_effect = RuntimeError("retry")
        self.check(aid)
        self.assertEqual(self.tasks(), [])
        self.model.side_effect = model
        self.check(aid)
        self.assertEqual([t["title"] for t in self.tasks()], ["交还练习纸"])
        saved = self.tasks()
        self.assertEqual(self.save(types={"course_work": True})[0], 200)
        self.check(aid)
        self.assertEqual(self.tasks(), saved)

    def test_R57_R58_migrate_union_drop_old_column_restart_and_preserve_consent(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE mail_accounts(user_id, categories, consent_version, consented_at)")
            all_off = dict.fromkeys(("course_admin", "activity", "school_admin", "code_platform", "promotion", "security"), "ignore")
            for uid, switches, stamp in (("a", {"course_admin":"recognize","promotion":"recognize"}, 100),
                                         ("a", {"activity":"recognize","security":"recognize"}, 200),
                                         ("b", {"code_platform":"recognize"}, 300)):
                db.execute("INSERT INTO mail_accounts VALUES(?,?,?,?)",
                           (uid, json.dumps(all_off | switches), "mail-2026-12", stamp))
            mail_profile.migrate(db)
            self.assertNotIn("categories", [r[1] for r in db.execute("PRAGMA table_info(mail_accounts)")])
            p = mail_profile.get(db, "a")
            self.assertEqual(p["types"], spec.DEFAULTS | dict(admin=False, recruit=True, digest=True))
            self.assertEqual(p["consent_version"], "mail-2026-12")
            self.assertEqual(p["updated_at"], mail_store.timestamp(200))
            self.assertTrue(mail_profile.get(db, "b")["types"]["code_platform"])
            self.assertFalse(mail_profile.get(db, "b")["types"]["course_work"])
            current = mail_profile.save(db, "a", dict(types=dict(talk=False), consent_version=spec.CONSENT))
            mail_profile.migrate(db)
            self.assertEqual(mail_profile.get(db, "a"), current)
            self.assertEqual(mail_profile.get(db, "a", 100), p)

    def test_R57_package_import_can_upgrade_and_read_an_account_profile(self):
        root = Path(__file__).resolve().parents[1]
        script = """import sqlite3
from server import mail_profile, mail_store
with sqlite3.connect(':memory:') as db:
    mail_store.initialize(db)
    assert mail_profile.get(db, 'owner')['updated_at'] is None
    try:
        mail_profile.save(db, 'owner', {})
    except mail_store.MailError as error:
        assert error.payload['code'] == 'consent_required'
    else:
        raise AssertionError('consent was accepted')
"""
        subprocess.run([sys.executable, "-c", script], cwd=root, env=dict(os.environ, PYTHONPATH=str(root)), check=True)
