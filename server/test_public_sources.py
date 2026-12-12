import json
import time
import unittest
from http.cookiejar import CookieJar
from urllib.request import build_opener, HTTPCookieProcessor, Request
from pathlib import Path
from unittest.mock import patch
import test_teaching
import public_sources
from contracts import public_import as contract


def capture():
    return json.loads((Path(__file__).parents[1]/'contracts/examples/public-import-v01.json').read_text(encoding='utf-8'))['capture']


class PublicSourcesAPI(test_teaching.TeachingIntegrationTests):
    def test_public_preview_import_is_explicit_idempotent_and_not_a_deadline(self):
        body=dict(contract_version=contract.VERSION,source_id='cs',operation_id='synthetic-public')
        with patch.object(public_sources,'collect',return_value=capture()) as collect:
            status,run=self.call('/sources/public/runs',body);self.assertEqual(status,202,run)
            for _ in range(100):
                runs=self.call('/sources/public/runs')[1]['runs']
                if runs[0]['state']!='running':break
                time.sleep(.01)
            contract.check('run',runs[0]);self.assertEqual(runs[0]['state'],'succeeded');self.assertEqual(collect.call_count,1)
            self.assertEqual(self.call('/sources/public/runs',body)[1]['run_id'],run['run_id'])
        state_path = '/sources/public/runs/'+run['run_id']+'/status'
        with patch.object(public_sources, 'view', side_effect=AssertionError('status must not project activity lists')):
            code, state = self.call(state_path)
        self.assertEqual(code,200)
        contract.check('status',state)
        self.assertEqual(state,{key:value for key,value in runs[0].items() if key!='result'})
        self.assertFalse(self.call('/workspace')[1].get('tasks',{}).get('value'))
        empty_history = dict(contract_version='import-history/0.1', imports=[])
        self.assertEqual(self.call('/sources/public/imports'), (200, empty_history))
        route='/sources/public/runs/'+run['run_id']+'/import'
        choice=dict(contract_version=contract.VERSION,event_ids=['evt_synthetic'],tasks_version=0)
        status,out=self.call(route,choice);self.assertEqual(status,200,out);self.assertEqual(len(out['added']),1)
        task=self.call('/workspace')[1]['tasks']['value'][0]
        history=self.call('/sources/public/imports')[1]
        receipt, = history['imports']
        self.assertEqual(history['contract_version'],'import-history/0.1')
        self.assertEqual(set(receipt),{'import_id','imported_at','source_label','added'})
        self.assertTrue(receipt['import_id'].startswith('pi_'))
        self.assertTrue(receipt['imported_at'].endswith('Z'))
        self.assertEqual(receipt['source_label'],contract.SOURCES['cs'])
        self.assertEqual(receipt['added'],[dict(task_id=task['id'],title=task['title'])])
        self.assertEqual(task['content_type'],'notice');self.assertIsNone(task['due']);self.assertIn('2099-10-20',task['description'])
        choice['tasks_version']=1;self.assertEqual(self.call(route,choice)[1]['already_imported'],1)
        self.assertEqual(self.call(route,dict(choice,event_ids=['forged']))[0],400)
        self.assertEqual(self.call('/sources/public/runs',dict(body,source_id='bio'))[0],409)
        # Deletion must not remove the persistent import marker.
        with self.client.open(Request(self.base+'/data/tasks',data=json.dumps(dict(value=[],version=1)).encode(),headers={'Content-Type':'application/json'},method='PUT')) as response:
            self.assertEqual(response.status,200)
        choice['tasks_version']=2
        self.assertEqual(self.call(route,choice)[1]['already_imported'],1)
        self.assertEqual(self.call('/workspace')[1]['tasks']['value'],[])
        self.assertEqual(self.call('/sources/public/imports')[1],history)
        self.client=build_opener(HTTPCookieProcessor(CookieJar()))
        self.assertEqual(self.call('/auth/register',dict(name='Other',email='public-other@example.test',password='Synthetic-Test-2026!'))[0],200)
        self.assertEqual(self.call('/sources/public/runs')[1]['runs'],[])
        self.assertEqual(self.call('/sources/public/imports'),(200,empty_history))
        self.assertEqual(self.call(route,choice)[0],404)
        self.assertEqual(self.call(state_path)[0],404)

    def test_public_invalid_arbitrary_urls_and_failed_collections_are_visible(self):
        self.assertEqual(self.call('/sources/public/runs',dict(contract_version=contract.VERSION,source_id='http://127.0.0.1',operation_id='bad'))[0],400)
        with patch.object(public_sources,'collect',side_effect=RuntimeError('synthetic')):
            self.assertEqual(self.call('/sources/public/runs',dict(contract_version=contract.VERSION,source_id='bio',operation_id='failure'))[0],202)
            for _ in range(100):
                row=self.call('/sources/public/runs')[1]['runs'][0]
                if row['state']!='running':break
                time.sleep(.01)
        self.assertEqual(row['state'],'failed');self.assertIsNone(row['result']);self.assertIn('未完成',row['error'])

    def test_public_history_one_receipt_per_confirmation_order_and_owner_limit(self):
        data = capture()
        template = data['events'][0]
        data['events'] = [dict(template,id=f'evt_{i}',title=f'讲座 {i}') for i in range(54)]
        with patch.object(public_sources,'collect',return_value=data):
            _, run = self.call('/sources/public/runs', dict(contract_version=contract.VERSION,source_id='cs',operation_id='history'))
            for _ in range(100):
                if self.call('/sources/public/runs/'+run['run_id']+'/status')[1]['state']=='succeeded':
                    break
                time.sleep(.01)
        url = '/sources/public/runs/'+run['run_id']+'/import'
        def confirm(version, ids):
            status, res = self.call(url,dict(contract_version=contract.VERSION,event_ids=ids,tasks_version=version))
            self.assertEqual(status,200,res)
            return res['added']
        first = confirm(0,['evt_0','evt_1'])
        second = confirm(1,['evt_1','evt_2','evt_3'])
        rows = self.call('/sources/public/imports')[1]['imports']
        self.assertEqual([[item['task_id'] for item in row['added']] for row in rows],[second,first])
        self.assertEqual([item['title'] for item in rows[0]['added']],['讲座 2','讲座 3'])
        self.assertNotEqual(rows[0]['import_id'], rows[1]['import_id'])
        self.assertGreaterEqual(rows[0]['imported_at'], rows[1]['imported_at'])
        for i in range(4,54):
            confirm(i-2,[f'evt_{i}'])
        rows = self.call('/sources/public/imports')[1]['imports']
        self.assertEqual([r['added'][0]['title'] for r in rows],[f'讲座 {i}' for i in range(53,3,-1)])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(PublicSourcesAPI(name) for name in loader.getTestCaseNames(PublicSourcesAPI) if name.startswith('test_public_'))
