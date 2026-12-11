"""Import history persists grouping and archives only the owner's candidates."""
import json
import sqlite3
import unittest
from types import SimpleNamespace

import recognition
from server import text_jobs


class ImportHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        recognition.initialize(self.db)
        text_jobs.initialize(self.db)
        self.db.execute('CREATE TABLE workspace(user_id TEXT,name TEXT,value TEXT,version INTEGER)')
        self.db.execute('INSERT INTO workspace VALUES(?,?,?,?)', ('owner', 'tasks', '[{"id":"existing-task"}]', 1))
        for uid, rid in [('owner', 'first'), ('owner', 'second'), ('other', 'foreign')]:
            self.db.execute('INSERT INTO recognition_batches VALUES(?,?,?,?,?,?,NULL)',
                            (uid, rid, 'fingerprint', json.dumps({'request_id': rid, 'records': []}), '{}', 0))
            self.db.execute('INSERT INTO recognition_candidates(id,user_id,request_id,candidate) VALUES(?,?,?,?)',
                            (rid, uid, rid, '{}'))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def call(self, path, body):
        def reply(status, value):
            self.result = value
            self.db.commit()
        def error(status, message):
            return ValueError(message)
        with self.db:
            recognition.route(SimpleNamespace(command='POST', reply=reply), self.db, 'owner', path, body, error)

    def test_grouping_persists_and_archive_keeps_tasks_and_deduplication(self):
        self.call('/api/recognition/imports', dict(import_id='one-import', created_at='2026-10-09T13:00:00Z',
                  source='教学网', request_ids=['first', 'second']))
        self.assertEqual({b['importId'] for b in recognition.batches(self.db, 'owner')}, {'one-import'})
        self.call('/api/recognition/imports/archive', {'request_ids': ['first', 'second']})
        self.assertEqual(recognition.batches(self.db, 'owner'), [])
        self.assertEqual(len(recognition.batches(self.db, 'other')), 1)
        self.assertEqual(self.db.execute('SELECT value FROM workspace').fetchone()[0], '[{"id":"existing-task"}]')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM recognition_batches WHERE user_id="owner"').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM recognition_candidates WHERE user_id="owner" AND state="pending"').fetchone()[0], 0)

    def test_index_upgrade_keeps_order_and_scopes_candidates_with_shared_request_ids(self):
        self.db.execute('DROP INDEX recognition_candidates_request_owner')
        self.db.executemany('INSERT INTO recognition_candidates(id,user_id,request_id,candidate) VALUES(?,?,?,?)',
                            [('foreign-shared', 'other', 'first', '{}'), ('extra', 'owner', 'first', '{}')])
        recognition.initialize(self.db)
        history = recognition.batches(self.db, 'owner')
        self.assertEqual([batch['importId'] for batch in history], ['second', 'first'])
        self.assertEqual([item['id'] for item in history[1]['items']], ['first', 'extra'])
        columns = self.db.execute("PRAGMA index_info('recognition_candidates_request_owner')")
        self.assertEqual([row['name'] for row in columns], ['request_id', 'user_id'])

    def test_foreign_batch_cannot_be_archived_and_rolls_back_entire_request(self):
        with self.assertRaises(ValueError):
            self.call('/api/recognition/imports/archive', {'request_ids': ['first', 'foreign']})
        self.assertEqual(len(recognition.batches(self.db, 'owner')), 2)
        self.assertEqual(self.db.execute('SELECT state FROM recognition_candidates WHERE id="first"').fetchone()[0], 'pending')


    def test_active_text_job_blocks_archive_and_terminal_job_can_be_archived_without_batch(self):
        created = '2026-10-09T13:00:00Z'
        self.db.execute('INSERT INTO text_import_jobs VALUES(?,?,?,?,?,?,?,?,?,?)',
                        ('owner','job','fingerprint','{}','queued',1,None,created,created,'instance'))
        self.db.commit()
        with self.assertRaisesRegex(ValueError, '完成或停止后再归档'):
            self.call('/api/recognition/imports/archive', {'request_ids':['first','job']})
        self.assertEqual(len(recognition.batches(self.db,'owner')), 2)
        self.db.execute("UPDATE text_import_jobs SET state='stopped' WHERE request_id='job'")
        self.db.commit()
        self.call('/api/recognition/imports/archive', {'request_ids':['job']})
        self.assertEqual(text_jobs.listing(self.db,'owner')['jobs'], [])
        self.assertEqual(self.db.execute("SELECT state FROM text_import_jobs WHERE request_id='job'").fetchone()[0], 'stopped')


class TaskEvidenceTests(ImportHistoryTests):
    def test_no_history_returns_no_evidence_and_history_order_needs_one_join(self):
        self.call('/api/recognition/task-evidence', {'task_id': 'existing-task'})
        self.assertEqual(self.result, {'evidence': []})
        history = [dict(storageId=rid, action=action) for rid, action in (
            ('second', 'create'), ('foreign', 'ignore'), ('first', 'postpone'))]
        task = dict(id='task', recognitionHistory=history)
        self.db.execute('UPDATE workspace SET value=? WHERE user_id="owner"', (json.dumps([task]),))
        statements = []
        self.db.set_trace_callback(statements.append)
        self.call('/api/recognition/task-evidence', {'task_id': 'task'})
        self.assertEqual([e['action'] for e in self.result['evidence']], ['create', 'postpone'])
        self.assertTrue(all('sourceEvidence' not in e for e in self.result['evidence']))
        self.assertEqual(sum('recognition_candidates' in sql for sql in statements), 1)
        self.assertEqual(sum('recognition_batches' in sql for sql in statements), 1)

    def test_archived_evidence_remains_available_and_owned(self):
        task={'id':'task','recognitionHistory':[{'storageId':'first','action':'create'},{'storageId':'foreign','action':'create'}]}
        candidate={'input_id':'notice','evidence':[{'quote':'周五提交报告'}],'deadline':{'basis':'通知明确日期'},'sources':[]}
        record={'input_id':'notice','text':'请在周五提交报告。','source_url':'https://course.pku.edu.cn/notice/1','platform':'teaching_web'}
        self.db.execute('UPDATE workspace SET value=? WHERE user_id="owner"',(json.dumps([task]),))
        self.db.execute('UPDATE recognition_candidates SET candidate=? WHERE id="first"',(json.dumps(candidate),))
        self.db.execute('UPDATE recognition_batches SET request=? WHERE user_id="owner" AND request_id="first"',(json.dumps({'records':[record]}),))
        self.db.commit()
        self.call('/api/recognition/imports/archive',{'request_ids':['first']})
        self.call('/api/recognition/task-evidence',{'task_id':'task'})
        self.assertEqual(len(self.result['evidence']),1)
        self.assertEqual(self.result['evidence'][0]['original'],record['text'])
        self.assertEqual(self.result['evidence'][0]['sourceUrl'],record['source_url'])
        with self.assertRaises(ValueError):
            self.call('/api/recognition/task-evidence',{'task_id':'foreign-task'})
