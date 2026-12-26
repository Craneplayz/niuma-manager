"""Upgrade from both versions of teaching titles without losing source or user decisions."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import app
import teaching


class RetiredTitleMigrationTests(unittest.TestCase):
    uid = 'student'
    account = teaching.account('campus')

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db_path = patch.object(app, 'DB', Path(temp.name) / 'legacy.sqlite3')
        db_path.start()
        self.addCleanup(db_path.stop)
        app.initialize(recover=False)
        with app.connection() as db:
            db.execute("DELETE FROM teaching_migrations WHERE name='teaching-title-display-only-v1'")
            db.execute("INSERT INTO source_credentials VALUES(?, 'campus', ?)", (self.uid, b'dummy'))
            db.execute("CREATE TABLE teaching_title_jobs(user_id, account, prompt, result)")
            db.execute("INSERT INTO teaching_title_jobs VALUES(?,?,?,NULL)", (self.uid, self.account, 'pending'))
            db.execute("CREATE TABLE teaching_title_preferences(user_id, account)")
            db.execute("INSERT INTO teaching_title_preferences VALUES(?,?)", (self.uid, self.account))

    def add_legacy_item(self, db, cid, *, status='not_started', title='旧标题', recycled=False,
                        state='active', review=False, account=None, automatic=True):
        acct = self.account if account is None else account
        source = dict(platform_item=dict(kind='native_assignment'), source=dict(label='教师原题'),
                      record=dict(input_id=cid, text='教师原文'))
        card = dict(candidate_id='platform-assignment', input_id=cid, title='旧标题')
        resolution = dict(auto_apply=automatic, draft=dict(title='教师原题'),
                          source_draft=dict(title='旧标题'), short_title='仅供显示的旧建议')
        db.execute('INSERT INTO teaching_sources VALUES(?,?,?,?,?,?)',
                   (self.uid, acct, cid, 'digest', cid, json.dumps(dict(records=[source]))))
        db.execute('INSERT INTO teaching_submission_sources VALUES(?,?,?,?,?,?)',
                   (self.uid, acct, cid, state, '2026-10-01', int(review)))
        db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate,state,version,resolution) VALUES(?,?,?,?,?,?,?)',
                   (cid, self.uid, cid, json.dumps(card), 'applied', 2, json.dumps(resolution)))
        return dict(id=cid, title=title, source='教学网', status=status, recycleBin=recycled,
                    recognitionHistory=[dict(storageId=cid, requestId=cid)])

    def snapshot(self):
        with app.connection() as db:
            tasks, version = teaching.submission.controls.workspace(db, self.uid)
            cards = {cid: (json.loads(card), json.loads(res)) for cid, card, res in
                     db.execute('SELECT id,candidate,resolution FROM recognition_candidates')}
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'teaching_title_%'")]
            return tasks, version, cards, tables

    def test_direct_upgrade_restores_only_a_current_source_owned_heading(self):
        with app.connection() as db:
            tasks = [self.add_legacy_item(db, cid, **options) for cid, options in [
                ('original', {}), ('edited', dict(title='我的标题')), ('done', dict(status='completed')),
                ('cancelled', dict(status='cancelled')), ('trash', dict(recycled=True)),
                ('submitted', dict(state='submitted')), ('review', dict(review=True)),
                ('other-account', dict(account='other')), ('manual', dict(automatic=False)), ('ambiguous', {}),
            ]]
            db.execute("""INSERT INTO recognition_candidates(id,user_id,request_id,candidate,state,version,resolution)
                          SELECT 'second',user_id,request_id,candidate,state,version,resolution
                          FROM recognition_candidates WHERE id='ambiguous'""")
            db.execute("INSERT INTO workspace VALUES(?, 'tasks', ?, 7)", (self.uid, json.dumps(tasks)))
        _, _, previous, _ = self.snapshot()
        app.initialize(recover=False)
        stored, version, cards, tables = self.snapshot()
        expected = [dict(tasks[0], title='教师原题'), *tasks[1:]]
        self.assertEqual((stored, version, tables), (expected, 8, []))
        for cid, (card, resolution) in previous.items():
            resolution.pop('short_title')
            if cid == 'original':
                card['title'] = resolution['source_draft']['title'] = '教师原题'
            self.assertEqual(cards[cid], (card, resolution))
        app.initialize(recover=False)
        self.assertEqual(self.snapshot(), (stored, version, cards, tables))

    def test_upgrade_from_display_only_discards_hints_and_pending_jobs_without_rewriting_tasks(self):
        with app.connection() as db:
            task = self.add_legacy_item(db, 'current', title='已由用户保留的标题')
            db.execute("INSERT INTO workspace VALUES(?, 'tasks', ?, 4)", (self.uid, json.dumps([task])))
            db.execute("INSERT INTO teaching_migrations VALUES('teaching-title-display-only-v1')")
        app.initialize(recover=False)
        tasks, version, cards, tables = self.snapshot()
        self.assertEqual((tasks, version, tables), ([task], 4, []))
        self.assertNotIn('short_title', cards['current'][1])
