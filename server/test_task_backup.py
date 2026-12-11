"""Shared backup fixture and authenticated HTTP/SQLite tests with synthetic accounts only."""
import hashlib
import json
import tempfile
import threading
import unittest
from copy import deepcopy
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

import app
import backup_format
import timetable
from auth_test_support import registration_payload
from test_timetable import xls

EXAMPLE = json.loads((backup_format.CONTRACTS / 'task-backup/example-v0.1.json').read_text(encoding='utf-8'))


class BackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.addClassCleanup(setattr, app, 'DB', app.DB)
        app.DB = Path(folder.name) / 'backup.sqlite3'
        app.initialize(recover=False)
        cls.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.url = f'http://127.0.0.1:{cls.server.server_port}/api'

    def setUp(self):
        self.data = deepcopy(EXAMPLE)
        self.client, self.owner = self.register('destination')

    def call(self, path, body=None, method=None, client=None, headers=None):
        raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        request = Request(self.url + path, raw, {'Content-Type': 'application/json', **(headers or {})}, method=method)
        try:
            response = (client or self.client).open(request, timeout=15)
        except HTTPError as error:
            response = error
        with response:
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            result = json.load(response)
            if path.startswith('/backup/') and response.status >= 400:
                backup_format.validator('errorResponse').validate(result)
            return response.status, result

    def register(self, name):
        client = build_opener(HTTPCookieProcessor(CookieJar()))
        email = hashlib.sha256((name + self.id()).encode()).hexdigest()[:28] + '@backup.test'
        body = registration_payload(dict(name='备份测试', email=email, password='Synthetic-only-2026!'),
                                    lambda data: self.call('/auth/email-code', data, client=client))
        status, response = self.call('/auth/register', body, client=client)
        self.assertEqual(status, 200, response)
        return client, response['user']['id']

    def save(self, tasks, version=0, client=None):
        code, result = self.call('/data/tasks', dict(value=tasks, version=version), 'PUT', client=client)
        self.assertEqual(code, 200, result)

    def save_table(self, client=None):
        file = xls()
        meetings = timetable.parse(file, app.ApiError)
        clocks = {m['id']: [m['startTime'], m['endTime']] for m in meetings}
        code, result = self.call('/timetable', dict(file=file, clocks=clocks, version=0,
            firstMonday='2026-09-07', lastDate='2026-09-27'), client=client)
        self.assertEqual(code, 200, result)
        return result['value']

    def export(self, client=None, owner=None):
        request = dict(owner=owner or self.owner)
        backup_format.validator('exportRequest').validate(request)
        code, data = self.call('/backup/export', request, client=client)
        self.assertEqual(code, 200, data)
        backup_format.BACKUP.validate(data)
        return data

    def test_export_uses_shared_example_and_allowlists_every_level(self):
        backup_format.Draft202012Validator.check_schema(backup_format.SCHEMA)
        backup_format.validate(self.data)
        other, _ = self.register('other')
        self.save([dict(id='other', title='别人的记录', status='not_started', subtasks=[], plans=[])], client=other)
        self.save_table(other)
        self.assertEqual(self.export()['tasks'], [])
        self.assertEqual(self.export()['timetables'], [])
        tasks = deepcopy(self.data['tasks'])
        tasks[0].update(source='教学网', recognitionHistory=[dict(storageId='private')],
                        sourceRequirements=['private'], sourceTimeRange={}, publicEvent={}, sourceUrl='private',
                        owner='private', password='private', session='private', code=123456, pushSubscription={},
                        modelConfig=dict(key='private'), attachments=['private'])
        tasks[0]['subtasks'][0].update(sourceBasis=['source:private'], metadata='private')
        tasks[0]['plans'][0].update(proposalId='private', taskId='private', token='private')
        tasks[0]['due']['url'] = 'private'
        self.save(tasks)
        tables = self.save_table()
        self.assertEqual(self.call('/data/materials', dict(value=[dict(token='private')], version=0), 'PUT')[0], 200)
        data = self.export()
        self.assertEqual(data, dict(self.data, exportedAt=data['exportedAt'], timetables=tables))
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], tasks)

    def test_export_enforces_session_origin_owner_and_request_shape(self):
        path = '/backup/export'
        body = dict(owner=self.owner)
        self.assertEqual(self.call(path, body, client=build_opener())[0], 401)
        self.assertEqual(self.call(path, body, headers={'Origin': 'https://other.invalid'})[0], 403)
        self.assertEqual(self.call(path, dict(owner='other'))[0], 409)
        self.assertEqual(self.call(path, dict(body, user_id='other'))[0], 400)
        self.assertEqual(self.call(path)[0], 405)

    def test_invalid_stored_task_never_yields_partial_backup(self):
        self.data['tasks'][0]['subtasks'][1]['dependsOn'] = ['missing']
        self.save(self.data['tasks'])
        status, result = self.call('/backup/export', dict(owner=self.owner))
        self.assertEqual(status, 409)
        self.assertNotIn('tasks', result)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'], self.data['tasks'])

    def request(self, data=None, token=None):
        body = dict(owner=self.owner, file=json.dumps(self.data if data is None else data, ensure_ascii=False))
        if token is not None:
            body['previewToken'] = token
        return body

    def preview(self, data=None):
        body = self.request(data)
        backup_format.validator('previewRequest').validate(body)
        status, result = self.call('/backup/preview', body)
        self.assertEqual(status, 200, result)
        backup_format.validator('previewResponse').validate(result)
        return result

    def test_preview_details_and_dependency_conflicts_do_not_write(self):
        report, reading, notice = self.data['tasks']
        self.save([dict(reading, title='本地已改'), dict(notice, source='教学网', sourceUrl='private')])
        before = self.call('/workspace')[1]
        result = self.preview()
        self.assertEqual(self.call('/workspace')[1], before)
        self.assertEqual(result['counts'], dict(new=1, duplicate=1, conflict=2))
        self.assertEqual([i['status'] for i in result['items']], ['conflict', 'conflict', 'duplicate', 'new'])
        self.assertIn('前置', result['items'][0]['reason'])
        self.assertEqual(result['items'][2]['localId'], notice['id'])
        self.assertEqual(result['items'][3]['kind'], 'timetable')
        self.assertIn('来源证据', result['warnings'][0])
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual(self.call('/backup/preview', dict(self.request(), owner='other'))[0], 409)
        self.assertEqual(self.call('/backup/preview', self.request(), client=build_opener())[0], 401)

    def test_invalid_files_rejected_as_a_whole(self):
        self.save([self.data['tasks'][1]])
        before = self.call('/workspace')[1]
        invalid = [
            lambda d: d.update(contract_version='task-backup/9'),
            lambda d: d.update(owner=self.owner),
            lambda d: d.update(warnings=['private']),
            lambda d: d['tasks'].append(deepcopy(d['tasks'][0])),
            lambda d: d['tasks'][-1].update(credential='private'),
            lambda d: d['tasks'][0].update(recognitionHistory=[dict(storageId='private')]),
            lambda d: d['tasks'][0].update(source='教学网'),
            lambda d: d['tasks'][0].update(title=' '),
            lambda d: d['tasks'][0].update(status='unknown'),
            lambda d: d['tasks'][0].update(dependsOn='unknown'),
            lambda d: d['tasks'][1].update(dependsOn='report'),
            lambda d: d['tasks'][1]['due'].update(time='12:00'),
            lambda d: d['tasks'][0]['due'].update(date='2026-02-29'),
            lambda d: d['tasks'][0]['due'].update(time='25:00'),
            lambda d: d['tasks'][0]['subtasks'][1].update(estimatedMinutes=True),
            lambda d: d['tasks'][0]['subtasks'][1].update(estimatedMinutes=5.0),
            lambda d: d['tasks'][0]['subtasks'][1].update(estimatedMinutes=-5),
            lambda d: d['tasks'][0]['subtasks'][1].update(sourceBasis=['private']),
            lambda d: d['tasks'][0]['subtasks'][1].update(dependsOn=['missing']),
            lambda d: d['tasks'][0]['subtasks'][1].update(id='chart'),
            lambda d: d['tasks'][0]['subtasks'][0].update(dependsOn=['write']),
            lambda d: d['tasks'][0]['subtasks'][1].update(dependsOn=['write']),
            lambda d: d['tasks'][0]['plans'][0].update(stepId='missing'),
            lambda d: d['tasks'][0]['plans'][0].update(proposalId='private'),
            lambda d: d['tasks'][0]['plans'][0].update(isLocked=1),
            lambda d: d['tasks'][0]['plans'][0].update(startAt='2026-12-15T19:15:00'),
            lambda d: d['tasks'][0]['plans'][0].update(endAt='2026-12-15T19:00:00+08:00'),
            lambda d: d['tasks'][0]['plans'].append(deepcopy(d['tasks'][0]['plans'][0])),
            lambda d: d['timetables'][0].update(firstMonday='2026-09-08'),
            lambda d: d['timetables'][0].update(id='a' * 24),
            lambda d: d['timetables'][0]['meetings'][0].update(endTime='05:00'),
            lambda d: d['timetables'][0]['meetings'][0].update(password='private'),
        ]
        for index, mutate in enumerate(invalid):
            with self.subTest(index=index):
                data = deepcopy(self.data)
                mutate(data)
                code, result = self.call('/backup/preview', self.request(data))
                self.assertEqual(code, 400, result)
                self.assertNotIn('private', json.dumps(result))
        for text in ('', '[]', '{', '{"a":1,"a":2}', '{"a":NaN}', '{"a":"\\ud800"}', '[' * 2000 + ']' * 2000):
            with self.subTest(prefix=text[:20]):
                self.assertEqual(self.call('/backup/preview', dict(owner=self.owner, file=text))[0], 400)
        self.assertEqual(self.call('/backup/preview', dict(owner=self.owner, file='界' * 666667))[0], 413)
        self.assertEqual(self.call('/workspace')[1], before)

    def test_running_and_future_bookings_protect_existing_calendar(self):
        self.data['timetables'] = []
        report, reading, notice = self.data['tasks']
        plan = report['plans'][0]
        plan.update(startAt='2098-01-02T08:00:00+08:00', endAt='2098-01-02T09:00:00+08:00')
        existing = dict(id='existing', title='其他课程', status='not_started', plans=[dict(plan, stepId=None)], subtasks=[])
        self.save([existing])
        self.assertEqual(self.preview()['items'][0]['status'], 'conflict')
        existing['status'] = 'completed'
        self.save([existing], 1)
        self.assertEqual(self.preview()['counts'], dict(new=3, duplicate=0, conflict=0))
        self.data['tasks'].append(dict(existing, status='not_started', id='another'))
        self.assertEqual(self.preview()['counts']['conflict'], 2)
        self.data['tasks'][-1]['plans'][0].update(startAt=plan['endAt'], endAt=None)
        self.assertEqual(self.preview()['counts']['new'], 4)

    def test_new_timetable_conflicts_with_active_study_and_exam_days_block_imports(self):
        table = self.data['timetables'][0]
        table.update(firstMonday='2098-01-06', lastDate='2098-01-24')
        table['meetings'][0].update(exam=dict(date='2098-01-30', period='上午'))
        table['id'] = timetable.table_id(table)
        slot = dict(id='lock', startAt='2098-01-06T08:00:00+08:00', isLocked=True)
        self.save([dict(id='other', title='合成任务', status='not_started', plans=[slot], subtasks=[])])
        self.assertEqual(self.preview()['items'][-1]['status'], 'conflict')
        self.save([], 1)
        plan = self.data['tasks'][0]['plans'][0]
        plan.update(startAt='2098-01-30T20:00:00+08:00', endAt=None)
        self.assertEqual(self.preview()['items'][0]['status'], 'conflict')
        plan.update(startAt='2098-01-31T00:00:00+08:00')
        self.assertEqual(self.preview()['items'][0]['status'], 'new')
