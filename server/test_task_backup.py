"""Shared backup fixture and authenticated HTTP/SQLite tests with synthetic accounts only."""
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.cookiejar import CookieJar
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

import app
import backup_format
import timetable
from auth_test_support import registration_payload
from test_timetable import xls

DIRECTORY = backup_format.CONTRACTS / 'task-backup'
EXAMPLE = json.loads((DIRECTORY / 'example-v0.1.json').read_text(encoding='utf-8'))
API = json.loads((DIRECTORY / 'api-examples-v0.1.json').read_text(encoding='utf-8'))


class BackupSchemaTests(unittest.TestCase):
    def test_prepared_schema_preserves_contract_validation_and_error_locations(self):
        schema = json.loads((DIRECTORY / 'schema-v0.1.json').read_text(encoding='utf-8'))
        direct = backup_format.StrictValidator(schema, registry=backup_format.REGISTRY,
                                               format_checker=backup_format.FormatChecker())

        def failures(validator, data):
            return [(list(e.absolute_path), e.validator) for e in validator.iter_errors(data)]

        def compare(data):
            self.assertEqual(failures(direct, data), failures(backup_format.BACKUP, data))

        compare(EXAMPLE)
        for change in (
            lambda t: t.update(id='invalid id'),
            lambda t: t.update(title=' '),
            lambda t: t.update(completedAt='2026-02-30'),
            lambda t: t['due'].update(date='2026-02-30'),
            lambda t: t['plans'][0].update(endAt='no offset'),
            lambda t: t['subtasks'][1].update(estimatedMinutes=5.0, dependsOn=['bad id']),
        ):
            data = deepcopy(EXAMPLE)
            change(data['tasks'][0])
            data['timetables'][0]['meetings'][0]['weekday'] = 9
            self.assertGreaterEqual(len(failures(direct, data)), 2)
            compare(data)
        self.assertEqual(backup_format.SCHEMA, schema)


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
        for name, example in API.items():
            backup_format.validator(name).validate(example)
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

    def test_export_normalizes_only_task_completions_and_compares_the_same_dates(self):
        report, reading, notice = self.data['tasks']
        original = [report, dict(reading, completedAt='2026-12-09T21:00:00+08:00'),
                    dict(reading, id='utc', completedAt='2026-12-09T16:00:00.123Z'),
                    dict(reading, id='date'), dict(notice, completedAt='')]
        self.save(original)
        before = self.call('/workspace')[1]
        data = self.export()
        self.assertEqual(data['tasks'], [
            report, dict(reading, completionInstant=original[1]['completedAt']),
            dict(reading, id='utc', completedAt='2026-12-10', completionInstant=original[2]['completedAt']),
            dict(reading, id='date'), dict(notice, completedAt='')])
        self.assertEqual(self.preview(data)['counts'], dict(new=0, duplicate=5, conflict=0))
        self.assertEqual(self.call('/workspace')[1], before)
        self.client, self.owner = self.register('second')
        self.assertEqual(self.apply(self.preview(data), data)['imported']['tasks'], 5)
        restored = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual([row.get('completedAt') for row in restored], [row.get('completedAt') for row in original])
        self.assertFalse(any('completionInstant' in row for row in restored))
        self.assertEqual(self.export()['tasks'], data['tasks'])
        self.assertEqual(self.preview(data)['counts'], dict(new=0, duplicate=5, conflict=0))

    def test_completion_instant_must_match_the_beijing_day_and_cannot_be_injected_by_workspace(self):
        reading = self.data['tasks'][1]
        self.save([dict(reading, completionInstant='2026-12-09T01:30:00Z')])
        self.assertEqual(self.export()['tasks'], [reading])
        before = self.call('/workspace')[1]
        for invalid in ('2026-12-09T16:00:00Z', '2026-12-09T08:00:00', '9999-12-31T23:59:59Z', None):
            with self.subTest(value=invalid):
                reading['completionInstant'] = invalid
                for path, token in [('/backup/preview', None), ('/backup/apply', '0' * 64)]:
                    code, result = self.call(path, self.request(token=token))
                    self.assertEqual(code, 400)
                    self.assertIn('第 2 项任务', result['error'])
                    self.assertNotIn('completionInstant', result['error'])
        self.assertEqual(self.call('/workspace')[1], before)

    def test_legacy_offset_with_seconds_exports_an_interoperable_instant(self):
        self.save([dict(self.data['tasks'][1], completedAt='2026-12-09T16:00:01+00:00:01')])
        data = self.export()
        self.assertEqual(data['tasks'][0]['completedAt'], '2026-12-10')
        self.assertEqual(data['tasks'][0]['completionInstant'], '2026-12-10T00:00:00+08:00')
        self.assertEqual(self.preview(data)['counts']['duplicate'], 1)

    def test_legacy_backup_instant_imports_once_and_reexports_as_a_day_and_instant(self):
        stamp = '2025-12-08T16:30:01Z'
        reading = self.data['tasks'][1]
        old = dict(self.data, tasks=[dict(reading, completedAt=stamp)], timetables=[])
        self.assertEqual(self.apply(self.preview(old), old)['imported']['tasks'], 1)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'][0]['completedAt'], stamp)
        new = self.export()
        self.assertEqual(new['tasks'], [dict(reading, completedAt='2025-12-09', completionInstant=stamp)])
        for data in (old, new):
            self.assertEqual(self.preview(data)['counts'], dict(new=0, duplicate=1, conflict=0))
        ambiguous = dict(old, tasks=[dict(old['tasks'][0], completionInstant=stamp)])
        self.assertEqual(self.call('/backup/preview', self.request(ambiguous))[0], 400)

    def test_unreadable_completion_identifies_only_the_stored_task_and_keeps_it(self):
        report, reading, _ = self.data['tasks']
        for version, invalid in enumerate(('private', '2026-02-29', '2026-12-09T21:00:00',
                                           '9999-12-31T23:59:59Z', None, 123)):
            with self.subTest(value=invalid):
                tasks = [report, dict(reading, completedAt=invalid, description='private')]
                self.save(tasks, version)
                before = self.call('/workspace')[1]
                code, result = self.call('/backup/export', dict(owner=self.owner))
                self.assertEqual(code, 409)
                self.assertEqual(set(result), {'error'})
                self.assertIn(reading['title'], result['error'])
                self.assertIn('完成时间', result['error'])
                self.assertNotIn(report['title'], result['error'])
                self.assertNotIn('private', result['error'])
                self.assertEqual(self.preview()['counts'], dict(new=2, duplicate=0, conflict=2))
                self.assertEqual(self.call('/workspace')[1], before)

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
            lambda d: d['tasks'][1].update(completedAt='2026-12-09T21:00:00'),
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
                self.assertNotRegex(result['error'], r'[A-Za-z_]|字段|根对象|契约|原步骤')
                self.assertLess(len(result['error']), 220)
        for text in ('', '[]', '{', '{"a":1,"a":2}', '{"a":NaN}', '{"a":"\\ud800"}', '[' * 2000 + ']' * 2000):
            with self.subTest(prefix=text[:20]):
                code, result = self.call('/backup/preview', dict(owner=self.owner, file=text))
                self.assertEqual(code, 400)
                self.assertNotRegex(result['error'], r'[A-Za-z_]|字段|对象')
        code, result = self.call('/backup/preview', dict(owner=self.owner, file='界' * 666667))
        self.assertEqual(code, 413)
        self.assertIn('2 MB', result['error'])
        self.assertEqual(self.call('/workspace')[1], before)

    def test_restore_errors_locate_records_without_echoing_untrusted_fields_or_content(self):
        cases = [
            (lambda d: d.update(contract_version='新版本'), '牛马管理器导出的备份文件'),
            (lambda d: d['tasks'][1].update(completedAt='2026-12-09T21:00:00'), '第 2 项任务的完成时间'),
            (lambda d: d['tasks'][1].update(completedAt='9999-12-31T23:00:00Z'), '第 2 项任务的完成时间'),
            (lambda d: d['tasks'][0]['subtasks'][1].update(estimatedMinutes=False), '第 1 项任务的第 2 个步骤'),
            (lambda d: d['tasks'][0]['plans'][0].update(startAt='未公开'), '第 1 项任务的第 1 个学习安排'),
            (lambda d: d['timetables'][0]['meetings'][1].update(未公开='不要显示'), '第 1 份课表的第 2 门课程'),
        ]
        for mutate, expected in cases:
            data = deepcopy(self.data)
            data['tasks'][1]['title'] = '不要显示'
            mutate(data)
            for path, token in [('/backup/preview', None), ('/backup/apply', '0' * 64)]:
                with self.subTest(path=path, expected=expected):
                    code, result = self.call(path, self.request(data, token))
                    self.assertEqual(code, 400)
                    self.assertIn(expected, result['error'])
                    self.assertNotRegex(result['error'], r'[A-Za-z_]|未公开|不要显示')
        self.assertNotIn('tasks', self.call('/workspace')[1])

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

    def apply(self, preview, data=None):
        body = self.request(data, preview['previewToken'])
        backup_format.validator('applyRequest').validate(body)
        code, result = self.call('/backup/apply', body)
        self.assertEqual(code, 200, result)
        backup_format.validator('applyResponse').validate(result)
        return result

    def test_export_restore_round_trip_calendar_steps_and_replay(self):
        source, uid = self.register('source')
        original = self.data['tasks']
        original[0].update(source='教学网', recognitionHistory=[dict(storageId='private')], sourceRequirements=['private'])
        original[0]['subtasks'][0]['sourceBasis'] = ['source:private']
        original[0]['plans'][0]['proposalId'] = 'private'
        original.append(dict(id='trash', title='回收站', status='cancelled', due=None, plans=[], subtasks=[],
                             recycleBin=dict(status='in_progress', deletedAt='2026-12-01T12:00:00Z')))
        self.save(original, client=source)
        tables = self.save_table(source)
        data = self.export(source, uid)
        preview = self.preview(data)
        self.assertNotIn('tasks', self.call('/workspace')[1])
        self.assertEqual(preview['counts'], dict(new=5, duplicate=0, conflict=0))
        with patch.object(app.usage, 'workspace_changes', side_effect=AssertionError('false completion event')):
            result = self.apply(preview, data)
        self.assertEqual(result['imported'], dict(tasks=4, timetables=1))
        self.assertEqual((result['version'], result['timetableVersion']), (1, 1))
        workspace = self.call('/workspace')[1]
        report, reading, notice, trash = workspace['tasks']['value']
        self.assertEqual(workspace['timetable'], dict(value=tables, version=1))
        self.assertEqual(trash['recycleBin'], original[-1]['recycleBin'])
        self.assertEqual(report['dependsOn'], reading['id'])
        self.assertEqual(report['id'], result['items'][0]['localId'])
        self.assertNotEqual(report['id'], 'report')
        self.assertEqual(report['source'], '备份恢复')
        self.assertNotIn('private', json.dumps(workspace))
        self.assertNotIn('recognitionHistory', report)
        self.assertNotIn('sourceBasis', report['subtasks'][0])
        self.assertEqual(self.export()['tasks'], data['tasks'])
        self.assertEqual(self.call('/workspace', client=source)[1]['tasks']['value'], original)
        self.assertEqual(self.call('/backup/apply', self.request(data, preview['previewToken']))[0], 409)
        replay = self.preview(data)
        self.assertEqual(replay['counts'], dict(new=0, duplicate=5, conflict=0))
        self.assertEqual(self.apply(replay, data)['imported'], dict(tasks=0, timetables=0))
        self.assertEqual(self.call('/workspace')[1], workspace)
        calendar = self.call('/planning/blocks?from=2026-12-14&to=2026-12-16')[1]
        self.assertEqual(calendar['blocks'], [dict(data['tasks'][0]['plans'][0], taskId=report['id'],
                         taskStatus='in_progress', proposalId=None)])
        body = dict(owner=self.owner, generation=0, version=1, taskId=report['id'], stepId='write', status='completed')
        code, updated = self.call('/decomposition/steps/status', body)
        self.assertEqual(code, 200, updated)
        self.assertEqual(updated['value'][0]['estimatedMinutes'], 0)
        changed = self.preview(data)
        self.assertEqual(changed['counts'], dict(new=0, duplicate=4, conflict=1))
        self.assertEqual(self.apply(changed, data)['version'], 2)
        self.assertEqual(self.call('/workspace')[1]['tasks'], updated)

    def test_restore_only_new_records_and_resolve_duplicate_reference(self):
        report, reading, notice = self.data['tasks']
        original = [dict(reading, secret='kept'), dict(notice, description='本地编辑')]
        self.save(original)
        preview = self.preview()
        self.assertEqual(preview, dict(API['previewResponse'], owner=self.owner, previewToken=preview['previewToken']))
        result = self.apply(preview)
        expected = deepcopy(API['applyResponse'])
        expected['items'][0]['localId'] = result['items'][0]['localId']
        self.assertEqual(result, dict(expected, owner=self.owner))
        tasks = self.call('/workspace')[1]['tasks']['value']
        self.assertEqual(tasks[:2], original)
        self.assertEqual(tasks[-1]['dependsOn'], reading['id'])
        self.assertEqual(self.preview()['counts'], dict(new=0, duplicate=3, conflict=1))

    def test_reimport_respects_merged_local_and_portable_ids_until_undo(self):
        report, reading, notice = self.data['tasks']
        pair = dict(self.data, tasks=[dict(reading, id='keeper'), reading], timetables=[])
        saved = self.apply(self.preview(pair), pair)
        keeper, other = [item['localId'] for item in saved['items']]
        root = f'/tasks/{keeper}/duplicates/'
        choice = dict(owner=self.owner, generation=0, tasks_version=1, operation_id='merge', other_id=other)
        code, merged = self.call(root+'merge', choice)
        self.assertEqual(code, 200, merged)

        # An older file also contains a new task depending on the hidden one.
        old = dict(self.data, tasks=[report, reading, dict(reading, id=other), notice], timetables=[])
        preview = self.preview(old)
        self.assertEqual([i['status'] for i in preview['items']], ['conflict'] * 3 + ['new'])
        self.assertIn('前置', preview['items'][0]['reason'])
        self.assertIn('合并', preview['items'][1]['reason'])
        restored = self.apply(preview, old)
        self.assertEqual(restored['imported']['tasks'], 1)
        self.assertEqual([t['id'] for t in self.export()['tasks']], ['keeper', 'notice'])
        undo = dict(owner=self.owner, generation=0, tasks_version=restored['version'],
                    operation_id='undo', decision_id=merged['decision_id'])
        with patch.object(app.usage, 'workspace_changes', side_effect=AssertionError('counted old completion')):
            self.assertEqual(self.call(root+'undo', undo)[0], 200)
        self.assertEqual(self.export()['tasks'], pair['tasks'] + [notice])
        self.assertEqual(self.preview(pair)['counts'], dict(new=0, duplicate=2, conflict=0))

    def test_minutes_do_not_invalidate_a_preview_but_restore_invalidates_stale_minutes(self):
        self.save([self.data['tasks'][1]])
        preview = self.preview()
        record = self.call('/completion-minutes?taskId=reading')[1]
        code, saved = self.call('/completion-minutes', dict(record, actualMinutes=13.5), 'PUT')
        self.assertEqual((code, saved['version'], saved['feedbackVersion']), (200, 1, 1))
        self.assertEqual(self.apply(preview)['version'], 2)
        self.assertEqual(self.call('/completion-minutes', dict(saved, actualMinutes=29), 'PUT')[0], 409)
        self.assertEqual(self.call('/completion-minutes?taskId=reading')[1], dict(saved, version=2))

    def test_weekly_deadline_and_precise_completion_survive_migration(self):
        reading = self.data['tasks'][1]
        rows = [dict(reading, due='2025-12-08T16:30:00Z', completedAt='2025-12-08T16:30:01Z'),
                dict(reading, id='day', due='2025-12-09', completedAt='2025-12-09')]
        source, uid = self.register('source')
        self.save(rows, client=source)
        path = '/review/weekly?week=2025-12-09'
        before = self.call(path, client=source)[1]
        data = self.export(source, uid)
        self.assertEqual(data['tasks'][0]['completedAt'], '2025-12-09')
        self.assertEqual(data['tasks'][0]['completionInstant'], rows[0]['completedAt'])
        self.assertEqual(data['tasks'][0]['due'], dict(date='2025-12-09', precision='datetime', time='00:30'))
        self.assertEqual(data['tasks'][1]['due'], dict(date='2025-12-09', precision='date'))
        self.apply(self.preview(data), data)
        self.assertEqual(self.export()['tasks'], data['tasks'])
        after = self.call(path)[1]
        self.assertEqual(before['totals'], after['totals'])
        self.assertEqual((after['totals']['completed'], after['totals']['lateCompleted']), (2, 1))
        self.assertEqual(self.call('/workspace', client=source)[1]['tasks']['value'], rows)
        rows[0]['due'] = '2025-12-08T16:30:01Z'
        self.save(rows, 1, client=source)
        self.assertEqual(self.call('/backup/export', dict(owner=uid), client=source)[0], 409)

    def test_retired_step_and_task_scoped_ids_survive_repeated_migration(self):
        original = self.data['tasks']
        original[0]['plans'][0].update(stepId='retired')
        original.append(dict(id='unrelated', title='同编号步骤', status='completed',
                             subtasks=deepcopy(original[0]['subtasks']), plans=deepcopy(original[0]['plans'])))
        self.save(original)
        data = self.export()
        plan = data['tasks'][0]['plans'][0]
        self.assertNotIn('stepId', plan)
        self.assertEqual(plan['retiredStepId'], 'retired')
        self.client, self.owner = self.register('second')
        preview = self.preview(data)
        self.assertIn('旧步骤', preview['warnings'][-1])
        self.apply(preview, data)
        self.assertEqual(self.export()['tasks'], data['tasks'])
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'][0]['plans'][0]['stepId'], 'retired')

    def test_confirmation_binds_exact_file_session_account_and_both_versions(self):
        preview = self.preview()
        token = preview['previewToken']
        body = self.request(token=token)
        path = '/backup/apply'
        other, uid = self.register('other')
        self.assertEqual(self.call(path, body, client=build_opener())[0], 401)
        self.assertEqual(self.call(path, body, client=other)[0], 409)
        self.assertEqual(self.call(path, dict(body, owner=uid), client=other)[0], 409)
        self.assertNotIn('tasks', self.call('/workspace', client=other)[1])
        second = build_opener(HTTPCookieProcessor(CookieJar()))
        email = self.call('/auth/me')[1]['user']['email']
        self.assertEqual(self.call('/auth/login', dict(email=email, password='Synthetic-only-2026!'), client=second)[0], 200)
        self.assertEqual(self.call(path, body, client=second), (409, API['errorResponse']))
        self.assertEqual(self.call(path, self.request())[0], 400)
        self.assertEqual(self.call(path, dict(body, tasks=[]))[0], 400)
        self.assertEqual(self.call(path, dict(body, file=body['file'] + ' '))[0], 409)
        self.assertEqual(self.call(path, dict(body, previewToken='0' * 64))[0], 409)
        self.assertEqual(self.call(path, self.request(dict(self.data, credentials='private'), token))[0], 400)
        self.assertNotIn('tasks', self.call('/workspace')[1])
        self.save_table()
        self.assertEqual(self.call(path, body)[0], 409)
        next_token = self.preview()['previewToken']
        self.save([])
        self.assertEqual(self.call(path, self.request(token=next_token))[0], 409)
        last = self.preview()
        with app.connection() as db:
            app.task_operations.invalidate_pending(db, self.owner)
        self.assertEqual(self.call(path, self.request(token=last['previewToken']))[0], 409)
        self.assertEqual(self.call('/workspace')[1]['tasks'], dict(value=[], version=1))
        self.assertEqual(self.call('/timetable')[1]['version'], 1)

    def test_failure_after_both_writes_rolls_back_and_allows_retry(self):
        preview = self.preview()
        before = self.call('/workspace')[1]
        original = app.task_operations.write_tasks
        writes = []

        def fail(db, uid, tasks, version):
            original(db, uid, tasks, version)
            writes.append((timetable.read(db, uid)['version'], app.task_operations.workspace(db, uid)['version']))
            raise sqlite3.OperationalError('synthetic private failure')

        with patch.object(app.task_operations, 'write_tasks', side_effect=fail):
            code, response = self.call('/backup/apply', self.request(token=preview['previewToken']))
        self.assertEqual(writes, [(1, 1)])
        self.assertEqual(code, 502)
        self.assertNotIn('private', response['error'])
        self.assertEqual(self.call('/workspace')[1], before)
        with app.connection() as db:
            self.assertFalse(db.execute('SELECT 1 FROM event_sources WHERE user_id=?', (self.owner,)).fetchone())
        self.assertEqual(self.apply(preview)['imported'], dict(tasks=3, timetables=1))

    def test_concurrent_confirmation_commits_once(self):
        body = self.request(token=self.preview()['previewToken'])
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.call('/backup/apply', body), range(2)))
        self.assertEqual(sorted(code for code, _ in results), [200, 409])
        workspace = self.call('/workspace')[1]
        self.assertEqual(workspace['tasks']['version'], 1)
        self.assertEqual(len(workspace['tasks']['value']), 3)
        self.assertEqual(workspace['timetable'], dict(value=self.data['timetables'], version=1))

    def test_stored_fractional_json_types_cannot_produce_an_unreadable_export(self):
        task = self.data['tasks'][0]
        task['estimatedMinutes'] = 30.0
        self.save(self.data['tasks'])
        self.assertEqual(self.call('/backup/export', dict(owner=self.owner))[0], 409)
        task['estimatedMinutes'] = 30
        self.save(self.data['tasks'], 1)
        self.assertEqual(self.preview(self.export())['counts'], dict(new=0, duplicate=3, conflict=0))
        task['estimatedMinutes'] = 0
        self.assertEqual(self.preview()['counts']['conflict'], 1)
        task['completedAt'] = '2026-11-01'
        self.assertEqual(self.call('/backup/preview', self.request())[0], 400)
        task.pop('completedAt')
        task['id'] = 'invalid\n'
        self.assertEqual(self.call('/backup/preview', self.request())[0], 400)

    def test_empty_and_table_only_files_do_not_create_task_versions(self):
        empty = self.export()
        self.assertEqual(self.apply(self.preview(empty), empty)['imported'], dict(tasks=0, timetables=0))
        original = self.data['timetables'][0]
        tables = []
        for i in range(8):
            table = deepcopy(original)
            table['meetings'][0]['title'] = '示例课程' + str(i)
            table['id'] = timetable.table_id(table)
            tables.append(table)
        data = dict(empty, timetables=tables)
        result = self.apply(self.preview(data), data)
        self.assertEqual((result['version'], result['timetableVersion']), (0, 1))
        self.assertNotIn('tasks', self.call('/workspace')[1])
        self.assertEqual(self.preview(data)['counts']['duplicate'], 8)
        overflow = dict(empty, timetables=[original])
        self.assertEqual(self.preview(overflow)['items'][0]['status'], 'conflict')
        self.assertEqual(self.apply(self.preview(overflow), overflow)['timetableVersion'], 1)
        self.assertEqual(self.export()['timetables'], tables)

    def test_large_utf8_file_accounts_for_json_escaping_and_merge_limit(self):
        # The wire envelope can exceed 2 MB even when the actual file fits.
        rows = [dict(id=str(i), title='合成', description='"' * 90000, status='not_started',
                     subtasks=[], plans=[]) for i in range(6)]
        self.save(rows)
        data = self.export()
        self.assertGreater(len(json.dumps(self.request(data)).encode()), 2_000_000)
        self.assertEqual(self.preview(data)['counts']['duplicate'], 6)
        for task in data['tasks']:
            task['id'] += '-different'
        preview = self.preview(data)
        self.assertIn('超过', preview['warnings'][-1])
        self.assertEqual(self.apply(preview, data)['imported']['tasks'], 6)
        self.assertEqual(self.call('/backup/export', dict(owner=self.owner))[0], 413)
        self.assertEqual(len(self.call('/workspace')[1]['tasks']['value']), 12)

    def test_restore_after_permanent_deletion_does_not_reuse_old_id(self):
        self.save(self.data['tasks'])
        data = self.export()
        code, _ = self.call('/data/tasks', dict(ids=['report'], version=1), method='DELETE')
        self.assertEqual(code, 200)
        preview = self.preview(data)
        self.assertEqual(preview['counts'], dict(new=1, duplicate=2, conflict=0))
        result = self.apply(preview, data)
        self.assertNotEqual(result['items'][0]['localId'], 'report')
        self.assertEqual(self.preview(data)['counts'], dict(new=0, duplicate=3, conflict=0))
