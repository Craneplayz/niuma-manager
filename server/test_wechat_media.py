import copy
import hashlib
import json
import tempfile
import time
import threading
import subprocess
import socket
import sys
from types import ModuleType
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, RemoteDisconnected
import unittest
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener
from unittest.mock import patch

import app
from auth_test_support import registration_payload
import wechat_media
from contracts.check_v031_examples import check_pair, json_bytes


class WechatMediaTests(unittest.TestCase):
    def test_context_mapping_does_not_erase_primary_message_attachment_names(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        original=request['records'][0]
        following=copy.deepcopy(original)
        following.update(input_id='following-message',attachments=[],source_label='后续消息')
        context=copy.deepcopy(original['context'][0])
        context.update(input_id=original['input_id'],source_label='引用中的群名')
        following['context']=[context]
        for records in ([original,following],[following,original]):
            with self.subTest(order=[record['input_id'] for record in records]):
                mapped=wechat_media._sources(dict(request,records=records))
                self.assertEqual(mapped[original['input_id']]['label'],original['source_label'])
                self.assertEqual(mapped[original['input_id']]['assets'],
                    {asset['asset_id']:asset['file_name'] for asset in original['attachments']})

    def test_failed_port_binding_and_seeding_do_not_restart_an_existing_job(self):
        client=self.client('wechat-startup-ownership@test.local')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['request_id']='existing-running-job'
        with app.connection() as db:
            uid=db.execute('SELECT id FROM users WHERE email=?',('wechat-startup-ownership@test.local',)).fetchone()['id']
            db.execute('INSERT INTO wechat_jobs VALUES(?,?,?,?,?,?,?,?,?,0)',
                ('job-existing-running',uid,request['request_id'],wechat_media._fingerprint(request),json.dumps(request),'running',None,None,None))
        script='''
import http.server,os,runpy,sys
os.environ['NIUMA_DB']=sys.argv[1]
original=http.server.ThreadingHTTPServer
class BoundServer(original):
    def __init__(self,address,handler):
        super().__init__(('127.0.0.1',int(sys.argv[2])),handler)
http.server.ThreadingHTTPServer=BoundServer
import app
import wechat_media
wechat_media.recognize_v03=lambda body,*args,**kwargs:wechat_media._failed_result(body)
try:runpy.run_module('app',run_name='__main__')
except OSError:sys.exit(26)
'''
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1',0));occupied.listen()
            process=subprocess.run([sys.executable,'-X','utf8','-c',script,str(app.DB),str(occupied.getsockname()[1])],
                cwd=Path(__file__).parent,capture_output=True,timeout=15)
        self.assertEqual(process.returncode,26,process.stderr.decode('utf-8',errors='replace'))
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT status FROM wechat_jobs WHERE id="job-existing-running"').fetchone()['status'],'running')
        with patch.object(wechat_media,'resume') as resume:
            app.seed()
            resume.assert_not_called()
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT status FROM wechat_jobs WHERE id="job-existing-running"').fetchone()['status'],'running')
            db.execute('DELETE FROM wechat_job_assets WHERE job_id="job-existing-running"')
            db.execute('DELETE FROM wechat_jobs WHERE id="job-existing-running"')

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        app.DB = Path(cls.tmp.name) / 'wechat.sqlite3'
        app.initialize()
        cls.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = 'http://127.0.0.1:' + str(cls.server.server_port) + '/api'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()
        if not wechat_media.wait_for_jobs(app.DB):
            raise AssertionError('WeChat workers did not stop before database cleanup')
        cls.tmp.cleanup()

    def setUp(self):
        # Tests never inherit a developer's private model configuration.
        self.options = patch('ddl_text.codex_client.live_options', side_effect=ValueError('test model not configured'))
        self.options.start()

    def tearDown(self):
        try:
            self.assertTrue(wechat_media.wait_for_jobs(app.DB), 'WeChat workers still running')
        finally:
            self.options.stop()

    def poll(self):
        # Windows spawn and CI scheduling are not bounded by a fixed poll count.
        expires = time.monotonic() + 30
        while time.monotonic() < expires:
            yield

    def test_worker_drain_waits_for_the_active_database(self):
        started, release = threading.Event(), threading.Event()
        def blocked(*args):
            started.set()
            release.wait(30)
        with patch.object(wechat_media, '_process', side_effect=blocked):
            try:
                wechat_media._start_job(app.DB, 'synthetic-drain')
                self.assertTrue(started.wait(30))
                self.assertTrue(wechat_media.wait_for_jobs('different-database', timeout=.01))
                self.assertFalse(wechat_media.wait_for_jobs(app.DB, timeout=.01))
            finally:
                release.set()
            self.assertTrue(wechat_media.wait_for_jobs(app.DB))

    def test_slow_worker_start_finishes_before_fixture_cleanup(self):
        client = self.client('wechat-slow-start@test.local')
        request = json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['request_id'] = 'synthetic-slow-start'
        _, ack = self.call(client, '/sources/wechat/assets', 'POST', b'\x89PNG\r\n\x1a\nslow', multipart=True)
        request['records'][0]['attachments'][0].update({key:ack[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        original = wechat_media._process
        def delayed(*args):
            time.sleep(2.2)  # Exceeds the former two-second test polling window.
            original(*args)
        with patch.object(wechat_media, '_process', side_effect=delayed):
            _, ack = self.call(client, '/sources/wechat/imports', 'POST', request)
            for _ in self.poll():
                _, job = self.call(client, '/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued', 'running'):
                    break
                time.sleep(.02)
            self.assertEqual(job['status'], 'failed')
            self.assertTrue(wechat_media.wait_for_jobs(app.DB))

    def test_docx_cache_versions_reader_and_xml_image_runtime(self):
        request = json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        options = dict(provider='qiniu',key='synthetic-key',model='test',endpoint='https://example.invalid/v1')
        with patch('ddl_text.codex_client.live_options', return_value=options), \
                patch.object(wechat_media, 'version', side_effect=lambda name: 'version-1'):
            first = wechat_media._content_key(request)
            self.assertIsNotNone(first)
            original = Path.read_bytes
            def changed(path):
                data = original(path)
                return data+b'changed' if path.name == 'docx_reader.py' else data
            with patch.object(Path, 'read_bytes', changed):
                self.assertNotEqual(first, wechat_media._content_key(request))
            with patch.object(wechat_media, 'version', side_effect=lambda name: 'version-2'):
                self.assertNotEqual(first, wechat_media._content_key(request))
            with patch.object(wechat_media, 'version', side_effect=wechat_media.PackageNotFoundError):
                self.assertIsNone(wechat_media._content_key(request))

    def test_asset_loader_closes_sqlite_on_success_and_failure(self):
        client = self.client('wechat-loader-close@test.local')
        raw = b'\x89PNG\r\n\x1a\nclose-sqlite'
        _, ack = self.call(client, '/sources/wechat/assets', 'POST', raw, multipart=True)
        with app.connection() as db:
            uid = db.execute('SELECT id FROM users WHERE email=?', ('wechat-loader-close@test.local',)).fetchone()['id']
        original = wechat_media.sqlite3.connect
        connections = []
        def connect(*args, **kwargs):
            db = original(*args, **kwargs)
            connections.append(db)
            return db
        loader = wechat_media.account_asset_loader(app.DB, uid)
        with patch.object(wechat_media.sqlite3, 'connect', side_effect=connect):
            self.assertEqual(loader(ack['file_ref'], max_bytes=100, timeout_seconds=1), raw)
            with self.assertRaises(FileNotFoundError):
                loader('asset:missing', max_bytes=100, timeout_seconds=1)
        self.assertEqual(len(connections), 2)
        for db in connections:
            with self.assertRaises(wechat_media.sqlite3.ProgrammingError):
                db.execute('SELECT 1')

    def client(self, email):
        client = build_opener(HTTPCookieProcessor(CookieJar()))
        account = registration_payload(dict(name='Test', email=email, password='Test-password-2026'),
                                       lambda body: self.call(client, '/auth/email-code', 'POST', body))
        self.assertEqual(self.call(client, '/auth/register', 'POST', account)[0], 200)
        return client

    def call(self, client, path, method='GET', body=None, token=None, multipart=False, fields=None):
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        if multipart:
            boundary = 'niuma-test-boundary'
            prefix = b''.join((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n').encode('utf-8') for key,value in (fields or {}).items())
            data = prefix + b'--' + boundary.encode() + b'\r\nContent-Disposition: form-data; name="file"; filename="work.png"\r\nContent-Type: image/png\r\n\r\n' + body + b'\r\n--' + boundary.encode() + b'--\r\n'
            headers['Content-Type'] = 'multipart/form-data; boundary=' + boundary
        else:
            data = json.dumps(body).encode() if body is not None else None
            if data is not None: headers['Content-Type'] = 'application/json'
        try:
            response = client.open(Request(self.base + path, data, headers, method=method))
        except HTTPError as error:
            response = error
        raw=response.read()
        return response.status, json.loads(raw) if raw else {}

    def test_upload_scope_import_idempotency_and_failure_is_not_no_tasks(self):
        a, b = self.client('wechat-a@test.local'), self.client('wechat-b@test.local')
        status, credential = self.call(a, '/sources/wechat/credential', 'POST', {})
        self.assertEqual(status, 200)
        token = credential['token']
        self.assertEqual(self.call(b, '/sources/wechat/assets', 'POST', b'\x89PNG\r\n\x1a\nabc', token=token, multipart=True)[0], 201)
        raw = b'\x89PNG\r\n\x1a\nabc'
        status, ack = self.call(a, '/sources/wechat/assets', 'POST', raw, token=token, multipart=True)
        self.assertEqual(status, 200)
        request = json.loads((Path(__file__).parent.parent / 'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        asset = request['records'][0]['attachments'][0]
        asset.update({key:ack[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        self.assertEqual(self.call(b, '/sources/wechat/imports', 'POST', request)[0], 404)
        status, submitted = self.call(a, '/sources/wechat/imports', 'POST', request)
        self.assertEqual(status, 202)
        self.assertEqual(self.call(a, '/sources/wechat/imports', 'POST', request)[0], 200)
        same = copy.deepcopy(request); same['request_id'] = 'another-collection'; same['records'][0]['collected_at'] = '2026-10-02T20:05:00+08:00'
        self.assertNotEqual(self.call(a, '/sources/wechat/imports', 'POST', same)[1]['job_id'], submitted['job_id'])
        changed = copy.deepcopy(request); changed['records'][0]['source_label'] = 'different'
        self.assertEqual(self.call(a, '/sources/wechat/imports', 'POST', changed)[0], 409)
        changed = copy.deepcopy(request); changed['records'][0]['collected_at'] = '2026-10-02T20:05:00+08:00'
        self.assertEqual(self.call(a, '/sources/wechat/imports', 'POST', changed)[0], 409)
        self.assertEqual(self.call(b, '/sources/wechat/imports/' + submitted['job_id'])[0], 404)
        for _ in self.poll():
            status, job = self.call(a, '/sources/wechat/imports/' + submitted['job_id'])
            if job['status'] == 'failed': break
            time.sleep(.02)
        self.assertEqual(status, 200)
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(job['result']['status'], 'failed')
        self.assertNotEqual(job['result']['status'], 'no_tasks')
        check_pair(request, job['result'])
        status, retry = self.call(a, '/sources/wechat/imports/' + submitted['job_id'] + '/retry', 'POST', dict(retry_id='retry-once'))
        self.assertEqual(status, 202)
        for _ in self.poll():
            _, job = self.call(a, '/sources/wechat/imports/' + submitted['job_id'])
            if job['status'] == 'failed': break
            time.sleep(.02)
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(self.call(a, '/sources/wechat/credential/revoke', 'POST', {})[0], 200)
        self.assertEqual(self.call(a, '/sources/wechat/imports/' + submitted['job_id'], token=token)[0], 401)

    def test_asset_loader_rechecks_ownership_bytes_and_deleted_handles(self):
        client = self.client('wechat-loader@test.local')
        raw = b'\x89PNG\r\n\x1a\nloader'
        _, ack = self.call(client,'/sources/wechat/assets','POST',raw,multipart=True)
        with app.connection() as db:
            uid = db.execute('SELECT id FROM users WHERE email=?',('wechat-loader@test.local',)).fetchone()['id']
            path = Path(db.execute('SELECT path FROM wechat_assets WHERE ref=?',(ack['file_ref'],)).fetchone()['path'])
        loader = wechat_media.account_asset_loader(app.DB,uid)
        self.assertEqual(loader(ack['file_ref'],max_bytes=100,timeout_seconds=1),raw)
        with self.assertRaises(FileNotFoundError):
            wechat_media.account_asset_loader(app.DB,'other-account')(ack['file_ref'],max_bytes=100,timeout_seconds=1)
        with self.assertRaises(ValueError):
            loader(ack['file_ref'],max_bytes=2,timeout_seconds=1)
        with self.assertRaises(TimeoutError), patch.object(wechat_media.time,'monotonic',side_effect=[0,2]):
            loader(ack['file_ref'],max_bytes=100,timeout_seconds=1)
        # Simulate a corrupt storage object without changing the persisted receipt.
        with path.open('ab') as target:
            target.write(b'changed')
        with self.assertRaises(ValueError):
            loader(ack['file_ref'],max_bytes=100,timeout_seconds=1)
        with app.connection() as db:
            db.execute('DELETE FROM wechat_assets WHERE ref=?',(ack['file_ref'],))
        with self.assertRaises(FileNotFoundError):
            loader(ack['file_ref'],max_bytes=100,timeout_seconds=1)

    def test_collector_multipart_accepts_only_one_file_part(self):
        client = self.client('wechat-multipart@test.local')
        raw = b'\x89PNG\r\n\x1a\ncollector-body'
        status, ack = self.call(client,'/sources/wechat/assets','POST',raw,multipart=True)
        self.assertEqual(status,201)
        self.assertEqual(ack['sha256'],hashlib.sha256(raw).hexdigest())
        self.assertEqual(ack['size_bytes'],len(raw))
        self.assertEqual(self.call(client,'/sources/wechat/assets','POST',raw,multipart=True)[0],200)
        for key in ('contract_version','file_name','mime_type','size_bytes','sha256','user_id','file'):
            status, response = self.call(client,'/sources/wechat/assets','POST',raw,multipart=True,fields={key:'extra'})
            self.assertEqual(status,400)
            self.assertEqual(response['error']['code'],'invalid_request')
    def test_shared_reader_receives_only_the_bound_loader_and_model_configuration(self):
        try:
            from ddl_text.media_pipeline import process_media_request
        except ImportError:
            self.skipTest('image runtime requires Python 3.10+ and media dependencies')
        request = {'request_id':'adapter-wiring'}
        loader = lambda *args,**kwargs:b'account-scoped-bytes'
        options = dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options), patch('ddl_text.media_pipeline.process_media_request',return_value={'status':'success'}) as adapter:
            self.assertEqual(wechat_media.recognize_v03(request,loader),{'status':'success'})
            arguments = adapter.call_args.args
            self.assertIs(arguments[1],loader)
            self.assertEqual(arguments[3].model,'test-image-model')
            self.assertEqual(arguments[3].max_retries,0)

    def test_expiration_removes_only_unreferenced_uploads_and_retains_job_files(self):
        client = self.client('wechat-ttl@test.local')
        _, loose = self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\nloose',multipart=True)
        _, held = self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\nheld',multipart=True)
        with app.connection() as db:
            paths = {row['ref']:Path(row['path']) for row in db.execute('SELECT * FROM wechat_assets WHERE ref IN (?,?)',(loose['file_ref'],held['file_ref']))}
            db.execute('UPDATE wechat_asset_lifetime SET uploaded_at=0 WHERE ref IN (?,?)',(loose['file_ref'],held['file_ref']))
            wechat_media._retain_assets(db,'retained-ttl-job',{'records':[{'attachments':[{'file_ref':held['file_ref']}]}]})
            wechat_media._expire_unreferenced(db,now=100000)
            self.assertIsNone(db.execute('SELECT 1 FROM wechat_assets WHERE ref=?',(loose['file_ref'],)).fetchone())
            self.assertIsNotNone(db.execute('SELECT 1 FROM wechat_assets WHERE ref=?',(held['file_ref'],)).fetchone())
        self.assertFalse(paths[loose['file_ref']].exists())
        self.assertTrue(paths[held['file_ref']].exists())

    def seed_legacy_ignore(self, item):
        with app.connection() as db:
            row = db.execute('SELECT user_id FROM recognition_candidates WHERE id=?', (item['id'],)).fetchone()
            db.execute('UPDATE workspace SET value=? WHERE user_id=? AND name="tasks"', ('[]', row[0]))
            db.execute("UPDATE recognition_candidates SET state='ignored',resolution=? WHERE id=?",
                       (json.dumps(dict(action='ignore',version=1)), item['id']))

    def test_uploaded_pixels_run_through_shared_reader_and_publish_task(self):
        try:
            from ddl_text.tests.media_cases import FakeMediaClient, image_bytes, request_for
        except ImportError:
            self.skipTest('image runtime dependencies unavailable')
        client = self.client('wechat-pixel-pipeline@test.local')
        pixels = image_bytes()
        request, _ = request_for(pixels)
        request['request_id'] = 'uploaded-pixel-pipeline'
        _, receipt = self.call(client,'/sources/wechat/assets','POST',pixels,multipart=True)
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        options = dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options), patch('ddl_text.chat_client.ChatClient',return_value=FakeMediaClient()):
            status, ack = self.call(client,'/sources/wechat/imports','POST',request)
            self.assertEqual(status,202)
            for _ in self.poll():
                _, job = self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued','running'): break
                time.sleep(.05)
        self.assertEqual(job['status'],'succeeded',job)
        check_pair(request,job['result'])
        summary = job['result']['record_results'][0]['attachments'][0]
        self.assertEqual(summary['coverage_basis'],'adapter_confirmed')
        self.assertTrue(job['result']['tasks'][0]['needs_review'])
        batch = self.call(client,'/recognition/batches')[1][0]
        self.assertEqual(batch['items'][0]['state'],'applied')
        self.assertEqual(len(self.call(client,'/workspace')[1]['tasks']['value']),1)
        self.assertNotIn(receipt['file_ref'],json.dumps(job['result']))

    def test_model_reported_candidates_are_saved_once_and_stay_owned(self):
        a, b = self.client('wechat-success@test.local'), self.client('wechat-success-other@test.local')
        raw = b'\x89PNG\r\n\x1a\nnew-image'
        _, ack = self.call(a, '/sources/wechat/assets', 'POST', raw, multipart=True)
        request = json.loads((Path(__file__).parent.parent / 'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['request_id'] = 'wechat-success-test'
        asset = request['records'][0]['attachments'][0]
        asset.update({key:ack[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        result = json.loads((Path(__file__).parent.parent / 'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        result['request_id'] = request['request_id']
        with patch.object(wechat_media, 'recognize_v03', return_value=result):
            status, submitted = self.call(a, '/sources/wechat/imports', 'POST', request)
            self.assertEqual(status, 202)
            for _ in self.poll():
                _, job = self.call(a, '/sources/wechat/imports/' + submitted['job_id'])
                if job['status'] == 'succeeded': break
                time.sleep(.02)
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(len(self.call(a, '/workspace')[1].get('tasks',{}).get('value',[])), 1)
        batch = self.call(a, '/recognition/batches')[1][0]
        candidate = batch['items'][0]
        self.assertTrue(candidate['candidate']['needs_review'])
        self.assertEqual(candidate['state'], 'applied')
        resolution = dict(action='create',version=candidate['version'],tasks_version=0,reviewed=True,
                          draft=dict(title='提交实验报告',description='已核对附件',course='计算机系统导论',
                                     due=dict(date='2026-10-05',time='09:00',precision='datetime')))
        self.assertEqual(self.call(b, '/recognition/candidates/'+candidate['id']+'/resolve', 'POST',resolution)[0],404)
        self.assertEqual(self.call(a, '/recognition/candidates/'+candidate['id']+'/resolve', 'POST',resolution)[0],409)
        self.assertEqual(len(self.call(b, '/workspace')[1].get('tasks', {}).get('value', [])), 0)
        self.assertEqual(self.call(a, '/sources/wechat/imports', 'POST', request)[0], 200)
        self.assertEqual(len(self.call(a, '/workspace')[1]['tasks']['value']), 1)
        self.assertEqual(len(self.call(a, '/sources/wechat/imports')[1]['jobs']), 1)

    def test_failed_retry_envelope_preserves_candidates_and_retry_history(self):
        client = self.client('wechat-retry-history@test.local')
        cases = json.loads((Path(__file__).parent.parent / 'contracts/examples/text-attachments-v031-cases.json').read_text(encoding='utf-8'))
        case = next(item for item in cases if item['name'] == 'recognition-timeout-preserves-first-task')
        request, result = copy.deepcopy(case['request']), copy.deepcopy(case['expected'])
        request['request_id'] = 'retry-history'
        result['request_id'] = request['request_id']
        def finished(job_id):
            for _ in self.poll():
                _, job = self.call(client, '/sources/wechat/imports/'+job_id)
                if job['status'] not in ('queued','running'): return job
                time.sleep(.02)
            self.fail('job did not finish')
        with patch.object(wechat_media, 'recognize_v03', return_value=result):
            _, ack = self.call(client, '/sources/wechat/imports', 'POST', request)
            original = finished(ack['job_id'])
        batch = self.call(client, '/recognition/batches')[1][0]
        item = batch['items'][0]
        self.seed_legacy_ignore(item)
        with patch.object(wechat_media, 'recognize_v03', side_effect=lambda body,assets,**kwargs:wechat_media._failed_result(body)) as model:
            for retry_id in ['retry-A','retry-B']:
                self.assertEqual(self.call(client, '/sources/wechat/imports/'+ack['job_id']+'/retry','POST',dict(retry_id=retry_id))[0],202)
                after = finished(ack['job_id'])
                self.assertEqual(after['result']['tasks'],original['result']['tasks'])
            self.assertEqual(self.call(client, '/sources/wechat/imports/'+ack['job_id']+'/retry','POST',dict(retry_id='retry-A'))[0],200)
            self.assertEqual(model.call_count,2)
        self.assertEqual(self.call(client, '/recognition/batches')[1][0]['items'][0]['state'],'ignored')
        self.assertEqual(self.call(client, '/sources/wechat/imports')[1]['jobs'][0]['last_attempt_errors'][0]['code'],'agent_unavailable')
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT attempts FROM wechat_jobs WHERE id=?',(ack['job_id'],)).fetchone()['attempts'],2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_retries WHERE job_id=?',(ack['job_id'],)).fetchone()[0],2)

    def test_synthetic_file_rejects_spoofed_metadata_and_missing_reference(self):
        client = self.client('wechat-invalid@test.local')
        self.assertEqual(self.call(client, '/sources/wechat/assets', 'POST', b'not-a-png', multipart=True)[0], 400)
        _, ack = self.call(client, '/sources/wechat/assets', 'POST', b'\x89PNG\r\n\x1a\nsynthetic', multipart=True)
        request = json.loads((Path(__file__).parent.parent / 'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        asset = request['records'][0]['attachments'][0]
        asset.update({key: ack[key] for key in ('file_ref', 'file_name', 'mime_type', 'size_bytes', 'sha256')})
        altered = copy.deepcopy(request)
        altered['records'][0]['attachments'][0]['sha256'] = '0' * 64
        self.assertEqual(self.call(client, '/sources/wechat/imports', 'POST', altered)[0], 400)
        missing = copy.deepcopy(request)
        missing['records'][0]['attachments'][0]['file_ref'] = 'asset:' + 'A' * 32
        self.assertEqual(self.call(client, '/sources/wechat/imports', 'POST', missing)[0], 404)

    def test_parallel_retry_replays_accept_one_attempt_and_keep_prior_decisions(self):
        client=self.client('wechat-parallel-retry@test.local')
        other=self.client('wechat-parallel-retry-other@test.local')
        _,credential=self.call(client,'/sources/wechat/credential','POST',{})
        token=credential['token']
        cases=json.loads((Path(__file__).parent.parent/'contracts/examples/text-attachments-v031-cases.json').read_text(encoding='utf-8'))
        case=next(item for item in cases if item['name']=='recognition-timeout-preserves-first-task')
        request,result=copy.deepcopy(case['request']),copy.deepcopy(case['expected'])
        request['request_id']='parallel-retry';result['request_id']=request['request_id']
        def finished(job_id):
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+job_id)
                if job['status'] not in ('queued','running'):return job
                time.sleep(.02)
            self.fail('job did not finish')
        with patch.object(wechat_media,'recognize_v03',return_value=result):
            _,ack=self.call(client,'/sources/wechat/imports','POST',request)
            original=finished(ack['job_id'])
        item=self.call(client,'/recognition/batches')[1][0]['items'][0]
        self.seed_legacy_ignore(item)
        path='/sources/wechat/imports/'+ack['job_id']+'/retry'
        self.assertEqual(self.call(other,path,'POST',dict(retry_id='parallel-A'))[0],404)
        started,release=threading.Event(),threading.Event()
        def model(body,*args,**kwargs):
            started.set()
            if not release.wait(30):raise TimeoutError('test release timeout')
            return wechat_media._failed_result(body)
        with patch.object(wechat_media,'recognize_v03',side_effect=model) as adapter:
            try:
                with ThreadPoolExecutor(max_workers=6) as pool:
                    replies=list(pool.map(lambda _:self.call(build_opener(),path,'POST',dict(retry_id='parallel-A'),token=token),range(6)))
                self.assertTrue(started.wait(30))
                self.assertEqual(sum(status==202 for status,_ in replies),1)
                self.assertTrue(all(status in (200,202) for status,_ in replies))
                self.assertEqual(self.call(client,path,'POST',dict(retry_id='parallel-B'))[0],409)
            finally:release.set()
            after=finished(ack['job_id'])
            self.assertEqual(after['result']['tasks'],original['result']['tasks'])
            self.assertEqual(self.call(client,path,'POST',dict(retry_id='parallel-B'))[0],202)
            finished(ack['job_id'])
            with ThreadPoolExecutor(max_workers=6) as pool:
                replays=list(pool.map(lambda _:self.call(build_opener(),path,'POST',dict(retry_id='parallel-A'),token=token),range(6)))
            self.assertTrue(all(status==200 for status,_ in replays))
            self.assertEqual(adapter.call_count,2)
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT attempts FROM wechat_jobs WHERE id=?',(ack['job_id'],)).fetchone()['attempts'],2)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_retries WHERE job_id=?',(ack['job_id'],)).fetchone()[0],2)
        items=self.call(client,'/recognition/batches')[1][0]['items']
        self.assertEqual([(row['id'],row['state']) for row in items],[(item['id'],'ignored')])

    def test_restart_recovers_a_running_job_without_losing_it(self):
        a = self.client('wechat-recover@test.local')
        request = json.loads((Path(__file__).parent.parent / 'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['request_id'] = 'recover-synthetic'
        with app.connection() as db:
            uid = db.execute('SELECT id FROM users WHERE email=?', ('wechat-recover@test.local',)).fetchone()['id']
            db.execute('INSERT INTO wechat_jobs VALUES(?,?,?,?,?,?,?,?,?,?)', ('job-recover',uid,request['request_id'],'fingerprint',json.dumps(request),'running',None,None,None,0))
        app.initialize()
        for _ in self.poll():
            _, job = self.call(a, '/sources/wechat/imports/job-recover')
            if job['status'] == 'failed': break
            time.sleep(.02)
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(job['progress']['finished_records'], 1)

    def test_partial_retry_keeps_candidate_and_only_retries_failed_record(self):
        a = self.client('wechat-partial@test.local')
        cases = json.loads((Path(__file__).parent.parent / 'contracts/examples/text-attachments-v031-cases.json').read_text(encoding='utf-8'))
        case = next(item for item in cases if item['name'] == 'recognition-timeout-preserves-first-task')
        request, partial = case['request'], case['expected']
        complete = copy.deepcopy(partial)
        complete['status'] = 'success'; complete['errors'] = []
        complete['record_results'][0]['status'] = 'success'
        complete['record_results'][0]['coverage']['complete'] = True
        check_pair(request, complete)
        with patch.object(wechat_media, 'recognize_v03', return_value=partial):
            status, submitted = self.call(a, '/sources/wechat/imports', 'POST', request)
            self.assertEqual(status, 202)
            for _ in self.poll():
                _, job = self.call(a, '/sources/wechat/imports/' + submitted['job_id'])
                if job['status'] == 'partial_failed': break
                time.sleep(.02)
        self.assertEqual(job['status'], 'partial_failed')
        self.assertEqual(job['result']['tasks'][0]['candidate_id'], partial['tasks'][0]['candidate_id'])
        with patch.object(wechat_media, 'recognize_v03', return_value=complete) as model:
            self.assertEqual(self.call(a, '/sources/wechat/imports/' + submitted['job_id'] + '/retry', 'POST', dict(retry_id='partial-retry'))[0], 202)
            for _ in self.poll():
                _, job = self.call(a, '/sources/wechat/imports/' + submitted['job_id'])
                if job['status'] == 'succeeded': break
                time.sleep(.02)
            self.assertEqual(model.call_count, 1)
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(len(job['result']['tasks']), 1)
        self.assertEqual(job['result']['tasks'][0]['candidate_id'], partial['tasks'][0]['candidate_id'])


    def test_content_cache_keeps_new_request_identity_and_old_user_decisions(self):
        client = self.client('wechat-content-cache@test.local')
        _, receipt = self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\ncache',multipart=True)
        root = Path(__file__).parent.parent
        request = json.loads((root/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['request_id'] = 'content-cache-first'
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        result = json.loads((root/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        def model(body,loader,**kwargs):
            return dict(result,request_id=body['request_id'])
        def finish(job_id):
            for _ in self.poll():
                _, job = self.call(client,'/sources/wechat/imports/'+job_id)
                if job['status'] not in ('queued','running'): return job
                time.sleep(.02)
            self.fail('cache job did not finish')
        options = dict(provider='qiniu',key='synthetic-key',model='cache-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options),patch.object(wechat_media,'recognize_v03',side_effect=model) as adapter:
            _, first = self.call(client,'/sources/wechat/imports','POST',request)
            self.assertEqual(finish(first['job_id'])['status'],'succeeded')
            item = self.call(client,'/recognition/batches')[1][0]['items'][0]
            self.seed_legacy_ignore(item)
            recollected = copy.deepcopy(request)
            recollected['request_id'] = 'content-cache-recollected'
            recollected['records'][0]['collected_at'] = '2026-10-07T10:00:00+08:00'
            _, second = self.call(client,'/sources/wechat/imports','POST',recollected)
            cached = finish(second['job_id'])
            self.assertNotEqual(first['job_id'],second['job_id'])
            self.assertEqual(second['request_id'],recollected['request_id'])
            self.assertEqual(cached['result']['request_id'],recollected['request_id'])
            check_pair(recollected,cached['result'])
            self.assertEqual(adapter.call_count,1)
            jobs = self.call(client,'/sources/wechat/imports')[1]['jobs']
            self.assertEqual(jobs[0]['items'][0]['id'],item['id'])
            self.assertEqual(jobs[0]['items'][0]['state'],'ignored')
            batches=self.call(client,'/recognition/batches')[1]
            self.assertEqual(len(batches),2)
            self.assertEqual(sum(len(batch['items']) for batch in batches),1)
            options['model'] = 'new-cache-model'
            upgraded = dict(recollected,request_id='content-cache-new-policy')
            _, third = self.call(client,'/sources/wechat/imports','POST',upgraded)
            self.assertEqual(finish(third['job_id'])['status'],'succeeded')
            self.assertEqual(adapter.call_count,2)

    def test_content_key_includes_message_context_publication_and_policy_but_not_handles(self):
        request = json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        options = dict(provider='qiniu',key='synthetic-key',model='key-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options):
            key = wechat_media._content_key(request)
            changed = copy.deepcopy(request);changed['request_id']='other-id'
            changed['records'][0]['collected_at']='2026-10-07T10:00:00+08:00'
            changed['records'][0]['attachments'][0]['file_ref']='asset:resigned_handle_1234567890'
            self.assertEqual(wechat_media._content_key(changed),key)
            for field in ('input_id','source_item_id','text','source_label'):
                changed = copy.deepcopy(request);changed['records'][0][field]='different-value'
                self.assertNotEqual(wechat_media._content_key(changed),key)
            changed = copy.deepcopy(request);changed['records'][0]['context'][0]['text']='different-context'
            self.assertNotEqual(wechat_media._content_key(changed),key)
            changed = copy.deepcopy(request);changed['records'][0]['attachments'][0]['sha256']='0'*64
            self.assertNotEqual(wechat_media._content_key(changed),key)
            options['key']='rotated-secret'
            self.assertEqual(wechat_media._content_key(request),key)

    def test_content_cache_versions_optional_pdf_reader_limits_and_actual_pdfium_runtime(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        options=dict(provider='qiniu',key='synthetic-key',model='key-model',endpoint='https://example.invalid/v1/chat/completions')
        pdf_path=Path(__file__).parent.parent/'ddl_text/pdf_reader.py'
        original_is_file,original_read_bytes=Path.is_file,Path.read_bytes
        runtime=ModuleType('pypdfium2.version')
        runtime.PYPDFIUM_INFO='synthetic-bindings-1';runtime.PDFIUM_INFO='synthetic-pdfium-1'
        reader=[b'synthetic PDF reader and limits version 1']
        with patch('ddl_text.codex_client.live_options',return_value=options):
            with patch.object(Path,'is_file',lambda path: False if path==pdf_path else original_is_file(path)):
                image_only=wechat_media._content_key(request)
            self.assertIsNotNone(image_only)
            with patch.object(Path,'is_file',lambda path: True if path==pdf_path else original_is_file(path)), \
                    patch.object(Path,'read_bytes',lambda path: reader[0] if path==pdf_path else original_read_bytes(path)), \
                    patch.dict(sys.modules,{'pypdfium2.version':runtime}):
                key=wechat_media._content_key(request)
                self.assertIsNotNone(key);self.assertNotEqual(key,image_only)
                reader[0]=b'synthetic PDF reader and limits version 2'
                updated_reader=wechat_media._content_key(request)
                self.assertNotEqual(updated_reader,key)
                runtime.PYPDFIUM_INFO='synthetic-bindings-2'
                updated_bindings=wechat_media._content_key(request)
                self.assertNotEqual(updated_bindings,updated_reader)
                runtime.PDFIUM_INFO='synthetic-pdfium-2'
                self.assertNotEqual(wechat_media._content_key(request),updated_bindings)
                with patch.dict(sys.modules,{'pypdfium2.version':None}):
                    self.assertIsNone(wechat_media._content_key(request))

    def test_source_removal_invalidates_handles_and_cannot_revive_a_late_result(self):
        client = self.client('wechat-source-remove@test.local')
        other = self.client('wechat-source-keep@test.local')
        raw = b'\x89PNG\r\n\x1a\nremove-source'
        _, receipt = self.call(client,'/sources/wechat/assets','POST',raw,multipart=True)
        _, other_receipt = self.call(other,'/sources/wechat/assets','POST',raw,multipart=True)
        _, credential = self.call(client,'/sources/wechat/credential','POST',{})
        root = Path(__file__).parent.parent
        request = json.loads((root/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['request_id']='remove-running-source'
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        result = json.loads((root/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        result['request_id']=request['request_id']
        started, release, finished = threading.Event(),threading.Event(),threading.Event()
        def model(body,loader,**kwargs):
            started.set();release.wait(30)
            return result
        original_process=wechat_media._process
        def worker(*args):
            try: original_process(*args)
            finally: finished.set()
        with app.connection() as db:
            uid=db.execute('SELECT id FROM users WHERE email=?',('wechat-source-remove@test.local',)).fetchone()['id']
            path=Path(db.execute('SELECT path FROM wechat_assets WHERE ref=?',(receipt['file_ref'],)).fetchone()['path'])
            db.execute('INSERT INTO workspace VALUES(?,?,?,?)',(uid,'tasks',json.dumps([dict(id='keep-user-task',title='已确认任务')]),1))
        with patch.object(wechat_media,'recognize_v03',side_effect=model),patch.object(wechat_media,'_process',side_effect=worker):
            _, ack=self.call(client,'/sources/wechat/imports','POST',request)
            self.assertTrue(started.wait(30))
            self.assertEqual(self.call(client,'/sources/wechat/remove','POST',{})[0],400)
            self.assertEqual(self.call(client,'/sources/wechat/remove','POST',dict(confirmed=True),token=credential['token'])[0],403)
            status,deleted=self.call(client,'/sources/wechat/remove','POST',dict(confirmed=True))
            self.assertEqual(status,200)
            self.assertEqual(deleted['cleanup_pending'],0)
            release.set();self.assertTrue(finished.wait(30))
        self.assertFalse(path.exists())
        self.assertEqual(self.call(client,'/sources/wechat/imports/'+ack['job_id'])[0],404)
        self.assertEqual(self.call(client,'/sources/wechat/imports')[1]['jobs'],[])
        self.assertEqual(self.call(client,'/recognition/batches')[1],[])
        self.assertEqual(self.call(client,'/workspace')[1]['tasks']['value'][0]['id'],'keep-user-task')
        self.assertEqual(self.call(client,'/sources/wechat/imports',token=credential['token'])[0],401)
        with self.assertRaises(FileNotFoundError):
            wechat_media.account_asset_loader(app.DB,uid)(receipt['file_ref'],max_bytes=100,timeout_seconds=1)
        with app.connection() as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM wechat_assets WHERE ref=?',(other_receipt['file_ref'],)).fetchone())

    def test_deleted_account_and_locked_file_cleanup_are_recovered_on_startup(self):
        client = self.client('wechat-deleted-account@test.local')
        _,receipt=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\naccount-cleanup',multipart=True)
        _,credential=self.call(client,'/sources/wechat/credential','POST',{})
        with app.connection() as db:
            uid=db.execute('SELECT id FROM users WHERE email=?',('wechat-deleted-account@test.local',)).fetchone()['id']
            path=Path(db.execute('SELECT path FROM wechat_assets WHERE ref=?',(receipt['file_ref'],)).fetchone()['path'])
            db.execute('DELETE FROM users WHERE id=?',(uid,))
            with patch.object(Path,'unlink',side_effect=PermissionError('synthetic locked file')):
                wechat_media.initialize(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_pending_deletes WHERE user_id=?',(uid,)).fetchone()[0],1)
        self.assertEqual(self.call(client,'/sources/wechat/imports',token=credential['token'])[0],401)
        with app.connection() as db:
            wechat_media.initialize(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_pending_deletes WHERE user_id=?',(uid,)).fetchone()[0],0)
        self.assertFalse(path.exists())

    def test_asset_revocation_is_owner_idempotent_and_reupload_signs_a_new_handle(self):
        client=self.client('wechat-revoke-asset@test.local')
        other=self.client('wechat-revoke-other@test.local')
        raw=b'\x89PNG\r\n\x1a\nrevoke-one-file'
        _,receipt=self.call(client,'/sources/wechat/assets','POST',raw,multipart=True)
        path='/sources/wechat/assets/'+receipt['file_ref']
        _,credential=self.call(client,'/sources/wechat/credential','POST',{})
        self.assertEqual(self.call(client,path,'DELETE',token=credential['token'])[0],403)
        self.assertEqual(self.call(other,path,'DELETE')[0],404)
        self.assertEqual(self.call(client,path,'DELETE')[0],204)
        self.assertEqual(self.call(client,path,'DELETE')[0],204)
        status,reuploaded=self.call(client,'/sources/wechat/assets','POST',raw,multipart=True)
        self.assertEqual(status,201)
        self.assertNotEqual(receipt['file_ref'],reuploaded['file_ref'])
        self.assertEqual(self.call(client,path,'DELETE')[0],204)
        root=Path(__file__).parent.parent
        request=json.loads((root/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        self.assertEqual(self.call(client,'/sources/wechat/imports','POST',request)[0],404)

    def test_crashed_upload_orphan_recovers_without_deleting_registered_files(self):
        client=self.client('wechat-crashed-upload@test.local')
        _,receipt=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\nregistered',multipart=True)
        with app.connection() as db:
            uid=db.execute('SELECT id FROM users WHERE email=?',('wechat-crashed-upload@test.local',)).fetchone()['id']
            registered=Path(db.execute('SELECT path FROM wechat_assets WHERE ref=?',(receipt['file_ref'],)).fetchone()['path'])
        script='''
import io,os,socket,sqlite3,sys
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
import app
import wechat_media
db=sqlite3.connect(sys.argv[1]);db.row_factory=sqlite3.Row
class CrashConnection:
    def execute(self,sql,args=()):
        if sql.startswith('INSERT INTO wechat_assets '):os._exit(24)
        return db.execute(sql,args)
raw=b'--crash-boundary\\r\\nContent-Disposition: form-data; name="file"; filename="orphan.png"\\r\\nContent-Type: image/png\\r\\n\\r\\n\\x89PNG\\r\\n\\x1a\\norphan\\r\\n--crash-boundary--\\r\\n'
headers=Message();headers['Content-Type']='multipart/form-data; boundary=crash-boundary';headers['Content-Length']=str(len(raw))
handler=SimpleNamespace(headers=headers,rfile=io.BytesIO(raw),connection=socket.socket(),media_db_path=Path(sys.argv[1]),reply=lambda *args:os._exit(25))
wechat_media._upload(handler,CrashConnection(),sys.argv[2],Path(sys.argv[1]).parent)
'''
        process=subprocess.run([sys.executable,'-X','utf8','-c',script,str(app.DB),uid],
            cwd=Path(__file__).parent,capture_output=True,timeout=15)
        self.assertEqual(process.returncode,24,process.stderr.decode('utf-8',errors='replace'))
        orphans=[path for path in registered.parent.iterdir() if path!=registered]
        self.assertEqual(len(orphans),1)
        orphan=orphans[0]
        note=registered.parent/'notes.txt';note.write_text('synthetic unmanaged note',encoding='utf-8')
        if wechat_media.os.name=='posix':
            external=Path(self.tmp.name)/('external-'+uid);external.mkdir()
            outside=external/('A'*32);outside.write_bytes(b'synthetic outside file')
            link=registered.parent/('B'*32);link.symlink_to(outside)
            linked_folder=registered.parent.parent/('0'*32);linked_folder.symlink_to(external,target_is_directory=True)
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_assets WHERE user_id=?',(uid,)).fetchone()[0],1)
            with patch.object(Path,'unlink',side_effect=PermissionError('synthetic locked orphan')):
                wechat_media.initialize(db)
            pending=db.execute('SELECT * FROM wechat_pending_deletes WHERE user_id=?',(uid,)).fetchall()
            self.assertEqual([Path(row['path']).resolve() for row in pending],[orphan.resolve()])
        with orphan.open('r+b') as target:target.truncate(200*1024*1024)
        with patch.object(Path,'unlink',side_effect=PermissionError('synthetic locked orphan')):
            status,error=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\nquota',multipart=True)
        self.assertEqual(status,413)
        self.assertEqual(error['error']['code'],'limit_exceeded')
        with app.connection() as db:
            wechat_media.initialize(db)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_pending_deletes WHERE user_id=?',(uid,)).fetchone()[0],0)
        self.assertFalse(orphan.exists())
        self.assertTrue(registered.exists())
        self.assertEqual(note.read_text(encoding='utf-8'),'synthetic unmanaged note')
        if wechat_media.os.name=='posix':
            self.assertTrue(link.is_symlink());self.assertTrue(linked_folder.is_symlink())
            self.assertEqual(outside.read_bytes(),b'synthetic outside file')

    def test_http_errors_and_limits_use_the_formal_envelope(self):
        client=self.client('wechat-http-limits@test.local')
        _,credential=self.call(client,'/sources/wechat/credential','POST',{})
        token=credential['token']
        status,error=self.call(build_opener(),'/sources/wechat/imports')
        self.assertEqual(status,401)
        self.assertEqual(error['error']['code'],'unauthorized')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        cases=[]
        many=copy.deepcopy(request);many['records']=[dict(many['records'][0],input_id='limit-'+str(i)) for i in range(21)];cases.append(many)
        label=copy.deepcopy(request);label['records'][0]['source_label']='中'*513;cases.append(label)
        hints=copy.deepcopy(request);hints['records'][0]['upstream_hints']={'text':'x'*4097};cases.append(hints)
        for body in cases:
            status,error=self.call(client,'/sources/wechat/imports','POST',body)
            self.assertEqual(status,413,error)
            self.assertEqual(error['error']['code'],'limit_exceeded')
        self.assertEqual(self.call(client,'/sources/wechat/imports','POST',[])[1]['error']['code'],'invalid_request')
        for length in ('-1','not-a-length','999999999999999999999999'):
            connection=HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
            try:
                connection.request('POST','/api/sources/wechat/imports',body=b'',headers={'Authorization':'Bearer '+token,'Content-Length':length})
                response=connection.getresponse();error=json.loads(response.read())
                self.assertEqual(response.status,413 if length.isdigit() else 400)
                self.assertEqual(error['error']['code'],'limit_exceeded' if length.isdigit() else 'invalid_request')
            finally:connection.close()
        connection=HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
        try:
            connection.putrequest('POST','/api/sources/wechat/imports')
            connection.putheader('Authorization','Bearer '+token)
            connection.putheader('Content-Length','2')
            connection.putheader('Content-Length','2')
            connection.endheaders(b'{}')
            response=connection.getresponse()
            self.assertEqual(response.status,400)
            self.assertEqual(json.loads(response.read())['error']['code'],'invalid_request')
        finally:connection.close()
        with patch.dict(wechat_media.os.environ,{'WECHAT_UNREFERENCED_TTL_SECONDS':'600'}):
            limits=self.call(client,'/sources/wechat/credential')[1]['limits']
        self.assertEqual(limits,dict(asset_bytes=20*1048576,account_bytes=200*1048576,queued_jobs=120,unreferenced_ttl_seconds=600))

    def test_actual_file_size_boundary_matches_receipt_and_rejects_empty_or_oversized_files(self):
        client=self.client('wechat-file-byte-boundary@test.local')
        raw=b'\x89PNG\r\n\x1a\n'+b'x'*(wechat_media.MAX_ASSET-8)
        status,receipt=self.call(client,'/sources/wechat/assets','POST',raw,multipart=True)
        self.assertEqual(status,201)
        self.assertEqual(receipt['size_bytes'],20*1024*1024)
        self.assertEqual(receipt['sha256'],hashlib.sha256(raw).hexdigest())
        with app.connection() as db:
            path=Path(db.execute('SELECT path FROM wechat_assets WHERE ref=?',(receipt['file_ref'],)).fetchone()['path'])
            self.assertEqual(path.stat().st_size,receipt['size_bytes'])
        for invalid in (b'',raw+b'x'):
            with self.subTest(size=len(invalid)):
                status,error=self.call(client,'/sources/wechat/assets','POST',invalid,multipart=True)
                self.assertEqual(status,413)
                self.assertEqual(error['error']['code'],'limit_exceeded')
        with app.connection() as db:
            uid=db.execute('SELECT id FROM users WHERE email=?',('wechat-file-byte-boundary@test.local',)).fetchone()['id']
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_assets WHERE user_id=?',(uid,)).fetchone()[0],1)
        self.assertEqual(len(list(path.parent.iterdir())),1)

    def test_concurrent_uploads_and_import_replays_create_one_file_and_job(self):
        client=self.client('wechat-parallel-replays@test.local')
        _,credential=self.call(client,'/sources/wechat/credential','POST',{})
        token=credential['token'];raw=b'\x89PNG\r\n\x1a\nparallel-file'
        with ThreadPoolExecutor(max_workers=6) as pool:
            uploads=list(pool.map(lambda _:self.call(build_opener(),'/sources/wechat/assets','POST',raw,token=token,multipart=True),range(6)))
        self.assertEqual(sum(status==201 for status,_ in uploads),1)
        self.assertTrue(all(status in (200,201) for status,_ in uploads))
        self.assertEqual(len({receipt['file_ref'] for _,receipt in uploads}),1)
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        request['request_id']='parallel-import'
        request['records'][0]['attachments'][0].update({key:uploads[0][1][key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        result['request_id']=request['request_id']
        started,release=threading.Event(),threading.Event()
        def model(*args,**kwargs):
            started.set();release.wait(30);return result
        with patch.object(wechat_media,'recognize_v03',side_effect=model) as adapter:
            try:
                with ThreadPoolExecutor(max_workers=6) as pool:
                    replies=list(pool.map(lambda _:self.call(build_opener(),'/sources/wechat/imports','POST',request,token=token),range(6)))
                self.assertTrue(started.wait(30))
                self.assertEqual(sum(status==202 for status,_ in replies),1)
                self.assertTrue(all(status in (200,202) for status,_ in replies))
                self.assertEqual(len({reply['job_id'] for _,reply in replies}),1)
            finally:release.set()
            job_id=replies[0][1]['job_id']
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+job_id)
                if job['status'] not in ('queued','running'):break
                time.sleep(.02)
            self.assertEqual(job['status'],'succeeded',job)
            self.assertEqual(adapter.call_count,1)
        with app.connection() as db:
            uid=db.execute('SELECT id FROM users WHERE email=?',('wechat-parallel-replays@test.local',)).fetchone()['id']
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_assets WHERE user_id=?',(uid,)).fetchone()[0],1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_jobs WHERE user_id=?',(uid,)).fetchone()[0],1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recognition_candidates WHERE user_id=?',(uid,)).fetchone()[0],1)

    def test_lost_import_and_retry_acknowledgments_do_not_leave_jobs_unstarted(self):
        client=self.client('wechat-lost-ack@test.local')
        cases=json.loads((Path(__file__).parent.parent/'contracts/examples/text-attachments-v031-cases.json').read_text(encoding='utf-8'))
        case=next(item for item in cases if item['name']=='recognition-timeout-preserves-first-task')
        request,result=copy.deepcopy(case['request']),copy.deepcopy(case['expected'])
        request['request_id']='lost-ack';result['request_id']=request['request_id']
        original_reply=app.Handler.reply
        def lose_accepted_reply(handler,status,value,cookie=None):
            if status==202:
                handler.db.commit()
                handler.connection.shutdown(socket.SHUT_RDWR)
                raise ConnectionResetError('synthetic lost acknowledgment')
            return original_reply(handler,status,value,cookie)
        def finished(job_id):
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+job_id)
                if job['status'] not in ('queued','running'):return job
                time.sleep(.02)
            self.fail('accepted job was not started after lost acknowledgment')
        def model(body,*args,**kwargs):
            return result if len(body['records'])==len(request['records']) else wechat_media._failed_result(body)
        with patch.object(wechat_media,'recognize_v03',side_effect=model) as adapter, \
                patch.object(self.server,'handle_error'):
            with patch.object(app.Handler,'reply',lose_accepted_reply):
                with self.assertRaises(RemoteDisconnected):
                    self.call(client,'/sources/wechat/imports','POST',request)
            status,ack=self.call(client,'/sources/wechat/imports','POST',request)
            self.assertEqual(status,200)
            original=finished(ack['job_id'])
            path='/sources/wechat/imports/'+ack['job_id']+'/retry'
            retry=dict(retry_id='lost-retry-ack')
            with patch.object(app.Handler,'reply',lose_accepted_reply):
                with self.assertRaises(RemoteDisconnected):self.call(client,path,'POST',retry)
            self.assertEqual(self.call(client,path,'POST',retry)[0],200)
            recovered=finished(ack['job_id'])
            self.assertEqual(recovered['result']['tasks'],original['result']['tasks'])
            self.assertEqual(adapter.call_count,2)
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT attempts FROM wechat_jobs WHERE id=?',(ack['job_id'],)).fetchone()['attempts'],1)

    def test_incomplete_upload_and_slow_json_body_are_rejected_without_saving_data(self):
        client=self.client('wechat-body-budget@test.local')
        _,credential=self.call(client,'/sources/wechat/credential','POST',{})
        token=credential['token']
        incomplete=b'--broken\r\nContent-Disposition: form-data; name="file"; filename="work.png"\r\nContent-Type: image/png\r\n\r\n\x89PNG\r\n\x1a\npixels'
        connection=HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
        try:
            connection.request('POST','/api/sources/wechat/assets',body=incomplete,
                headers={'Authorization':'Bearer '+token,'Content-Type':'multipart/form-data; boundary=broken'})
            response=connection.getresponse()
            self.assertEqual(response.status,400)
            self.assertEqual(json.loads(response.read())['error']['code'],'invalid_request')
        finally:connection.close()
        connection=HTTPConnection('127.0.0.1',self.server.server_port,timeout=3)
        try:
            with patch.object(wechat_media,'BODY_SECONDS',.05):
                connection.putrequest('POST','/api/sources/wechat/imports')
                connection.putheader('Authorization','Bearer '+token)
                connection.putheader('Content-Length','100')
                connection.endheaders(b'{')
                response=connection.getresponse()
                self.assertEqual(response.status,400)
                self.assertEqual(json.loads(response.read())['error']['code'],'invalid_request')
        finally:connection.close()
        with app.connection() as db:
            uid=db.execute('SELECT id FROM users WHERE email=?',('wechat-body-budget@test.local',)).fetchone()['id']
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_assets WHERE user_id=?',(uid,)).fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_jobs WHERE user_id=?',(uid,)).fetchone()[0],0)

    def test_full_queue_rejects_new_jobs_but_still_accepts_idempotent_replays(self):
        client=self.client('wechat-full-queue@test.local')
        cases=json.loads((Path(__file__).parent.parent/'contracts/examples/text-attachments-v031-cases.json').read_text(encoding='utf-8'))
        case=next(item for item in cases if item['name']=='recognition-timeout-preserves-first-task')
        with patch.object(wechat_media,'recognize_v03',return_value=case['expected']):
            _,failed_ack=self.call(client,'/sources/wechat/imports','POST',case['request'])
            for _ in self.poll():
                _,failed_job=self.call(client,'/sources/wechat/imports/'+failed_ack['job_id'])
                if failed_job['status'] not in ('queued','running'):break
                time.sleep(.02)
            self.assertEqual(failed_job['status'],'partial_failed')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        record=copy.deepcopy(request['records'][0]);record.update(text='课程说明。',text_quality='complete',attachments=[],context=[])
        request['records']=[record]
        with patch.object(wechat_media,'_process'):
            for i in range(wechat_media.MAX_JOBS):
                request['request_id']='queue-'+str(i)
                self.assertEqual(self.call(client,'/sources/wechat/imports','POST',request)[0],202)
            request['request_id']='queue-extra'
            status,error=self.call(client,'/sources/wechat/imports','POST',request)
            self.assertEqual(status,503)
            self.assertEqual(error['error'],dict(code='queue_busy',message='导入队列已满，请稍后重试',retryable=True))
            status,error=self.call(client,'/sources/wechat/imports/'+failed_ack['job_id']+'/retry','POST',dict(retry_id='full-queue-retry'))
            self.assertEqual(status,503)
            self.assertEqual(error['error']['code'],'queue_busy')
            with app.connection() as db:
                self.assertEqual(db.execute('SELECT attempts,status FROM wechat_jobs WHERE id=?',(failed_ack['job_id'],)).fetchone()['attempts'],0)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_retries WHERE job_id=?',(failed_ack['job_id'],)).fetchone()[0],0)
            request['request_id']='queue-0'
            self.assertEqual(self.call(client,'/sources/wechat/imports','POST',request)[0],200)
            self.assertEqual(self.call(client,'/sources/wechat/remove','POST',dict(confirmed=True))[0],200)

    def test_record_progress_is_persisted_before_the_next_record_finishes(self):
        client=self.client('wechat-record-progress@test.local')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        record=copy.deepcopy(request['records'][0])
        record.update(text='课程介绍材料。',text_quality='complete',attachments=[],context=[])
        request.update(request_id='record-progress',records=[dict(record,input_id='progress-1'),dict(record,input_id='progress-2')])
        started,release=threading.Event(),threading.Event()
        calls=[]
        def adapter(body,loader,model,settings,limits,**kwargs):
            rid=body['records'][0]['input_id'];calls.append(rid)
            self.assertLessEqual(limits.batch_seconds,180)
            self.assertLessEqual(limits.record_seconds,70)
            if rid=='progress-2':
                started.set();release.wait(30)
            return dict(contract_version='0.3.1',request_id=body['request_id'],status='no_tasks',tasks=[],errors=[],
                record_results=[dict(input_id=rid,status='no_tasks',task_ids=[],warnings=[],coverage=dict(complete=True,uncertain=False),attachments=[])])
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options),patch('ddl_text.media_pipeline.process_media_request',side_effect=adapter):
            _,ack=self.call(client,'/sources/wechat/imports','POST',request)
            try:
                self.assertTrue(started.wait(30))
                _,running=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                self.assertEqual(running['status'],'running')
                self.assertEqual(running['progress'],dict(total_records=2,finished_records=1,failed_records=0))
                with app.connection() as db:
                    saved=db.execute('SELECT result FROM wechat_record_runs WHERE job_id=? AND input_id=?',(ack['job_id'],'progress-1')).fetchone()
                    self.assertEqual(json.loads(saved['result'])['status'],'no_tasks')
                self.assertIsNone(running['result'])
            finally:
                release.set()
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued','running'):break
                time.sleep(.02)
        self.assertEqual(job['status'],'succeeded')
        self.assertEqual(job['progress']['finished_records'],2)
        self.assertEqual(calls,['progress-1','progress-2'])
        check_pair(request,job['result'])

    def test_restart_preserves_completed_records_and_does_not_repeat_an_inflight_call(self):
        client=self.client('wechat-checkpoint-recovery@test.local')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        record=copy.deepcopy(request['records'][0]);record.update(text='课程说明。',text_quality='complete',attachments=[],context=[])
        request.update(request_id='checkpoint-recovery',records=[dict(record,input_id='saved-1'),dict(record,input_id='inflight-2'),dict(record,input_id='unstarted-3')])
        def result(body):
            rid=body['records'][0]['input_id']
            return dict(contract_version='0.3.1',request_id=body['request_id'],status='no_tasks',tasks=[],errors=[],
                record_results=[dict(input_id=rid,status='no_tasks',task_ids=[],warnings=[],coverage=dict(complete=True,uncertain=False),attachments=[])])
        with patch.object(wechat_media,'_process'):
            _,ack=self.call(client,'/sources/wechat/imports','POST',request)
        saved=result(dict(request,records=[request['records'][0]]))
        child = '''
import json, os, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path.cwd()/'server'))
import wechat_media
def adapter(body,*args,**kwargs):
    rid=body['records'][0]['input_id']
    if rid=='inflight-2': os._exit(23)
    return dict(contract_version='0.3.1',request_id=body['request_id'],status='no_tasks',tasks=[],errors=[],
        record_results=[dict(input_id=rid,status='no_tasks',task_ids=[],warnings=[],coverage=dict(complete=True,uncertain=False),attachments=[])])
options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
with patch('ddl_text.codex_client.live_options',return_value=options),patch('ddl_text.media_pipeline.process_media_request',side_effect=adapter):
    wechat_media._process(Path(sys.argv[1]),sys.argv[2])
'''
        crashed=subprocess.run([sys.executable,'-c',child,str(app.DB),ack['job_id']],cwd=Path(__file__).parent.parent,
            timeout=15,capture_output=True)
        self.assertEqual(crashed.returncode,23,crashed.stderr.decode('utf-8',errors='replace'))
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT status FROM wechat_jobs WHERE id=?',(ack['job_id'],)).fetchone()['status'],'running')
            markers={row['input_id']:row['result'] for row in db.execute('SELECT input_id,result FROM wechat_record_runs WHERE job_id=?',(ack['job_id'],))}
            self.assertEqual(json.loads(markers['saved-1']),saved)
            self.assertIsNone(markers['inflight-2'])
            wechat_media.initialize(db)
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options),patch('ddl_text.media_pipeline.process_media_request',side_effect=lambda body,*args,**kwargs:result(body)) as adapter:
            wechat_media._process(app.DB,ack['job_id'])
            self.assertEqual([call.args[0]['records'][0]['input_id'] for call in adapter.call_args_list],['unstarted-3'])
            wechat_media._process(app.DB,ack['job_id'])
            self.assertEqual(adapter.call_count,1)
            _,job=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
            self.assertEqual(job['status'],'partial_failed')
            self.assertEqual(job['progress'],dict(total_records=3,finished_records=3,failed_records=1))
            self.assertEqual(job['result']['record_results'][0],saved['record_results'][0])
            self.assertEqual(wechat_media.retryable_records(job['result']),{'inflight-2'})
            check_pair(request,job['result'])
            status,_=self.call(client,'/sources/wechat/imports/'+ack['job_id']+'/retry','POST',dict(retry_id='retry-interrupted-only'))
            self.assertEqual(status,202)
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued','running'):break
                time.sleep(.02)
            self.assertEqual(job['status'],'succeeded')
            self.assertEqual([call.args[0]['records'][0]['input_id'] for call in adapter.call_args_list],['unstarted-3','inflight-2'])

    def test_interrupted_file_results_pass_the_formal_contract(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        interrupted=wechat_media._interrupted_record(request,request['records'][0])
        check_pair(request,interrupted)
        self.assertEqual(interrupted['status'],'failed')
        self.assertEqual(interrupted['record_results'][0]['attachments'][0]['coverage_basis'],'unverified')
        self.assertEqual(wechat_media.retryable_records(interrupted),{request['records'][0]['input_id']})

    def test_all_saved_record_results_recover_without_model_configuration(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        completed={request['records'][0]['input_id']:result}
        with patch('ddl_text.codex_client.live_options',side_effect=ValueError('not configured')) as options:
            recovered=wechat_media.recognize_v03(request,lambda *args,**kwargs:None,checkpoint=lambda *args:None,completed=completed)
        self.assertEqual(recovered,result)
        options.assert_not_called()

    def test_partial_saved_results_survive_unavailable_model_configuration(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        saved_record=request['records'][0]
        request['records'] += [dict(copy.deepcopy(saved_record),input_id='interrupted-config'),
                               dict(copy.deepcopy(saved_record),input_id='unstarted-config')]
        completed={saved_record['input_id']:result,'interrupted-config':None}
        for options in (ValueError('not configured'),dict(provider='codex',key='synthetic',model='test'),
                        dict(provider='qiniu',key='',model='test')):
            with self.subTest(options=type(options).__name__), \
                    patch('ddl_text.codex_client.live_options',side_effect=options if isinstance(options,Exception) else None,
                          return_value=options), \
                    patch('ddl_text.media_pipeline.process_media_request') as adapter, \
                    patch('ddl_text.chat_client.ChatClient') as client:
                checkpoints=[]
                recovered=wechat_media.recognize_v03(request,lambda *args,**kwargs:None,
                    checkpoint=lambda record,part:checkpoints.append((record['input_id'],part)),completed=completed)
                check_pair(request,recovered)
                self.assertEqual(recovered['status'],'partial_success')
                self.assertEqual(recovered['tasks'],result['tasks'])
                self.assertEqual(recovered['record_results'][0],result['record_results'][0])
                self.assertEqual(wechat_media.retryable_records(recovered),{'interrupted-config','unstarted-config'})
                self.assertEqual([item[0] for item in checkpoints],['interrupted-config','unstarted-config'])
                self.assertTrue(all('模型配置不可用' in item[1]['record_results'][0]['warnings'][0] for item in checkpoints))
                adapter.assert_not_called();client.assert_not_called()

    def test_record_adapter_failure_preserves_completed_candidates(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        request['records'].append(dict(copy.deepcopy(request['records'][0]),input_id='adapter-failed'))
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        for failure,code in ((RuntimeError('synthetic adapter failure'),'agent_unavailable'),
                             ({'status':'success'},'invalid_agent_output')):
            with self.subTest(code=code),patch('ddl_text.codex_client.live_options',return_value=options), \
                    patch('ddl_text.media_pipeline.process_media_request',side_effect=[result,failure]) as adapter:
                checkpoints=[]
                recovered=wechat_media.recognize_v03(request,lambda *args,**kwargs:None,
                    checkpoint=lambda record,part:checkpoints.append((record['input_id'],part)))
                check_pair(request,recovered)
                self.assertEqual(recovered['status'],'partial_success')
                self.assertEqual(recovered['tasks'],result['tasks'])
                self.assertEqual(recovered['record_results'][0],result['record_results'][0])
                self.assertEqual(recovered['record_results'][1]['status'],'failed')
                self.assertEqual(recovered['errors'][-1]['code'],code)
                self.assertEqual(adapter.call_count,2)
                self.assertEqual(len(checkpoints),4)
                self.assertEqual(checkpoints[-1][1]['record_results'][0]['input_id'],'adapter-failed')

    def test_partial_adapter_failure_persists_candidates_and_retry_targets(self):
        client=self.client('wechat-partial-adapter@test.local')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        _,receipt=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\nsynthetic',multipart=True)
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        request['records'].append(dict(copy.deepcopy(request['records'][0]),input_id='adapter-failed'))
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options), \
                patch('ddl_text.media_pipeline.process_media_request',side_effect=[result,RuntimeError('synthetic failure')]) as adapter:
            _,ack=self.call(client,'/sources/wechat/imports','POST',request)
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued','running'):break
                time.sleep(.02)
            self.assertEqual(job['status'],'partial_failed')
            self.assertEqual(job['result']['tasks'],result['tasks'])
            self.assertEqual(wechat_media.retryable_records(job['result']),{'adapter-failed'})
            self.assertEqual(adapter.call_count,2)
        with app.connection() as db:
            uid=db.execute('SELECT user_id FROM wechat_jobs WHERE id=?',(ack['job_id'],)).fetchone()['user_id']
            candidates=db.execute('SELECT candidate,state FROM recognition_candidates WHERE user_id=? AND request_id=?',(uid,request['request_id'])).fetchall()
            self.assertEqual(len(candidates),1)
            self.assertEqual(json.loads(candidates[0]['candidate']),result['tasks'][0])
            self.assertEqual(candidates[0]['state'],'applied')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM wechat_record_runs WHERE job_id=? AND result IS NOT NULL',(ack['job_id'],)).fetchone()[0],2)

    def test_aggregate_result_limit_preserves_earlier_valid_candidates(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        original=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        first_id=request['records'][0]['input_id']
        request['records'].append(dict(copy.deepcopy(request['records'][0]),input_id='large-second'))
        parts=[]
        for record in request['records']:
            part=copy.deepcopy(original);rid=record['input_id']
            part['record_results'][0]['input_id']=rid
            task=part['tasks'][0];task.update(input_id=rid,candidate_id=rid+':large',description='x'*1100000)
            part['record_results'][0]['task_ids']=[task['candidate_id']]
            for source in task['sources']+task['evidence']:
                if source['input_id']==first_id:source['input_id']=rid
            check_pair(dict(request,records=[record]),part)
            parts.append(part)
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        for reserve,kept in ((False,0),(True,1)):
            current=copy.deepcopy(parts)
            if reserve:
                current[0]['tasks'][0]['description']=''
                current[0]['tasks'][0]['description']='x'*(2000000-len(json_bytes(current[0]))-10)
                check_pair(dict(request,records=[request['records'][0]]),current[0])
            with self.subTest(reserve=reserve),patch('ddl_text.codex_client.live_options',return_value=options), \
                    patch('ddl_text.media_pipeline.process_media_request',side_effect=current) as adapter:
                checkpoints=[]
                result=wechat_media.recognize_v03(request,lambda *args,**kwargs:None,
                    checkpoint=lambda record,part:checkpoints.append((record['input_id'],part)))
                check_pair(request,result)
                self.assertEqual(result['status'],'partial_success')
                self.assertEqual(result['tasks'],current[kept]['tasks'])
                self.assertEqual(result['record_results'][1-kept]['status'],'failed')
                self.assertEqual(result['errors'][-1]['code'],'limit_exceeded')
                self.assertFalse(wechat_media.retryable_records(result))
                self.assertEqual(checkpoints[(1-kept)*2+1][1]['tasks'],[])
                self.assertEqual(adapter.call_count,2)
        client=self.client('wechat-aggregate-retry@test.local')
        _,receipt=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\nsynthetic',multipart=True)
        for record in request['records']:
            record['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        def finished(job_id):
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+job_id)
                if job['status'] not in ('queued','running'):
                    # Diagnostics are saved when the capture exits, just after the
                    # terminal status is committed. Compare two finalized HTTP
                    # results, including the optional diagnostics preview.
                    self.assertTrue(wechat_media.wait_for_jobs(app.DB))
                    status, complete = self.call(client,'/sources/wechat/imports/'+job_id)
                    self.assertEqual(status,200)
                    self.assertEqual(complete['status'],job['status'])
                    return complete
                time.sleep(.02)
            self.fail('job did not finish')
        with patch('ddl_text.codex_client.live_options',return_value=options), \
                patch('ddl_text.media_pipeline.process_media_request',side_effect=[parts[0],RuntimeError('synthetic failure'),parts[1]]) as adapter:
            _,ack=self.call(client,'/sources/wechat/imports','POST',request)
            initial=finished(ack['job_id'])
            self.assertEqual(initial['status'],'partial_failed')
            self.assertEqual(initial['result']['tasks'],parts[0]['tasks'])
            self.assertEqual(self.call(client,'/sources/wechat/imports/'+ack['job_id']+'/retry','POST',dict(retry_id='large-merge'))[0],202)
            retried=finished(ack['job_id'])
            self.assertEqual(retried['result'],initial['result'])
            _,listing=self.call(client,'/sources/wechat/imports')
            listed=next(item for item in listing['jobs'] if item['job_id']==ack['job_id'])
            self.assertEqual(listed['last_attempt_errors'][0]['code'],'limit_exceeded')
            self.assertEqual(adapter.call_count,3)

    def test_first_import_without_model_configuration_can_retry_after_configuration(self):
        client=self.client('wechat-config-retry@test.local')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        _,receipt=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\nsynthetic',multipart=True)
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        def finished(job_id):
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+job_id)
                if job['status'] not in ('queued','running'):return job
                time.sleep(.02)
            self.fail('job did not finish')
        with patch('ddl_text.codex_client.live_options',side_effect=ValueError('not configured')), \
                patch('ddl_text.media_pipeline.process_media_request') as adapter:
            _,ack=self.call(client,'/sources/wechat/imports','POST',request)
            failed=finished(ack['job_id'])
            self.assertEqual(failed['status'],'failed')
            self.assertEqual(wechat_media.retryable_records(failed['result']),{request['records'][0]['input_id']})
            adapter.assert_not_called()
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options), \
                patch('ddl_text.media_pipeline.process_media_request',return_value=result) as adapter:
            self.assertEqual(self.call(client,'/sources/wechat/imports/'+ack['job_id']+'/retry','POST',dict(retry_id='configured-now'))[0],202)
            recovered=finished(ack['job_id'])
            self.assertEqual(recovered['status'],'succeeded')
            self.assertEqual(recovered['result']['tasks'],result['tasks'])
            self.assertEqual(adapter.call_count,1)

    def test_checkpoint_failure_stops_further_adapter_calls(self):
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        request['records'].append(dict(copy.deepcopy(request['records'][0]),input_id='must-not-start'))
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        def checkpoint(record,part):
            if part is not None:raise RuntimeError('synthetic checkpoint failure')
        with patch('ddl_text.codex_client.live_options',return_value=options), \
                patch('ddl_text.media_pipeline.process_media_request',return_value=result) as adapter:
            with self.assertRaisesRegex(RuntimeError,'synthetic checkpoint failure'):
                wechat_media.recognize_v03(request,lambda *args,**kwargs:None,checkpoint=checkpoint)
            self.assertEqual(adapter.call_count,1)

    def test_revoked_file_cannot_be_retried_after_a_recoverable_model_failure(self):
        try:
            from ddl_text.tests.media_cases import FakeMediaClient,image_bytes,request_for
        except ImportError:
            self.skipTest('image runtime dependencies unavailable')
        client=self.client('wechat-revoked-retry@test.local')
        pixels=image_bytes();request,_=request_for(pixels)
        request['request_id']='revoked-file-retry'
        _,receipt=self.call(client,'/sources/wechat/assets','POST',pixels,multipart=True)
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        options=dict(provider='qiniu',key='synthetic-key',model='test-image-model',endpoint='https://example.invalid/v1/chat/completions')
        with patch('ddl_text.codex_client.live_options',return_value=options),patch('ddl_text.chat_client.ChatClient',return_value=FakeMediaClient(behavior='failure')):
            _,ack=self.call(client,'/sources/wechat/imports','POST',request)
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued','running'):break
                time.sleep(.02)
        self.assertEqual(job['status'],'failed')
        self.assertTrue(wechat_media.retryable_records(job['result']))
        self.assertEqual(self.call(client,'/sources/wechat/assets/'+receipt['file_ref'],'DELETE')[0],204)
        self.assertEqual(self.call(client,'/sources/wechat/imports/'+ack['job_id']+'/retry','POST',dict(retry_id='after-revocation'))[0],404)

    def test_revocation_while_model_is_running_does_not_publish_new_candidates(self):
        client=self.client('wechat-revoked-inflight@test.local')
        _,receipt=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\ninflight',multipart=True)
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        request['request_id']='revoked-inflight';result['request_id']=request['request_id']
        request['records'][0]['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        started,release=threading.Event(),threading.Event()
        def model(*args,**kwargs):
            started.set()
            if not release.wait(30):raise TimeoutError('test release timeout')
            return result
        with patch.object(wechat_media,'recognize_v03',side_effect=model):
            try:
                _,ack=self.call(client,'/sources/wechat/imports','POST',request)
                self.assertTrue(started.wait(30))
                self.assertEqual(self.call(client,'/sources/wechat/assets/'+receipt['file_ref'],'DELETE')[0],204)
            finally:release.set()
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued','running'):break
                time.sleep(.02)
        check_pair(request,job['result'])
        self.assertEqual(job['status'],'failed')
        self.assertEqual(job['result']['tasks'],[])
        self.assertTrue(any(error['code']=='file_ref_unavailable' for error in job['result']['errors']))
        with app.connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM recognition_candidates WHERE request_id=?',(request['request_id'],)).fetchone()[0],0)

    def test_one_revoked_record_keeps_other_records_in_the_same_job(self):
        client=self.client('wechat-partial-revocation@test.local')
        request=json.loads((Path(__file__).parent.parent/'contracts/source-to-text/text-attachments-v031-request.json').read_text(encoding='utf-8'))
        result=json.loads((Path(__file__).parent.parent/'contracts/text-to-app/text-attachments-v031-output.json').read_text(encoding='utf-8'))
        request['request_id']='partial-revocation';result['request_id']=request['request_id']
        kept=copy.deepcopy(request['records'][0]);kept['input_id']='unrevoked-record'
        request['records'].append(kept)
        kept_result=copy.deepcopy(result['record_results'][0]);kept_result['input_id']=kept['input_id']
        extra=copy.deepcopy(result['tasks'])
        for task in extra:
            task['input_id']=kept['input_id'];task['candidate_id']+=':kept'
            for source in task['sources']+task['evidence']:
                if source['input_id']==request['records'][0]['input_id']:
                    source['input_id']=kept['input_id']
        kept_result['task_ids']=[task['candidate_id'] for task in extra]
        result['record_results'].append(kept_result);result['tasks']+=extra
        refs=[]
        for index,record in enumerate(request['records']):
            _,receipt=self.call(client,'/sources/wechat/assets','POST',b'\x89PNG\r\n\x1a\n'+str(index).encode(),multipart=True)
            refs.append(receipt['file_ref'])
            record['attachments'][0].update({key:receipt[key] for key in ('file_ref','file_name','mime_type','size_bytes','sha256')})
        check_pair(request,result)
        started,release=threading.Event(),threading.Event()
        def model(*args,**kwargs):
            started.set()
            if not release.wait(30):raise TimeoutError('test release timeout')
            return result
        with patch.object(wechat_media,'recognize_v03',side_effect=model):
            try:
                _,ack=self.call(client,'/sources/wechat/imports','POST',request)
                self.assertTrue(started.wait(30))
                self.assertEqual(self.call(client,'/sources/wechat/assets/'+refs[0],'DELETE')[0],204)
            finally:release.set()
            for _ in self.poll():
                _,job=self.call(client,'/sources/wechat/imports/'+ack['job_id'])
                if job['status'] not in ('queued','running'):break
                time.sleep(.02)
        check_pair(request,job['result'])
        self.assertEqual(job['status'],'partial_failed')
        self.assertEqual(job['result']['tasks'],extra)
        self.assertEqual(job['result']['record_results'][1],kept_result)
        self.assertEqual(job['progress'],dict(total_records=2,finished_records=2,failed_records=1))


if __name__ == '__main__': unittest.main()
