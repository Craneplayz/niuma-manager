"""Browser timer transitions over HTTP with a controlled clock and temporary SQLite."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import patch
import unittest

import app
import focus_history
from test_task_operations import AccountHttpFixture


MONDAY = int(datetime.fromisoformat('2026-12-07T00:00:00+08:00').timestamp() * 1000)


def running(at, duration=90, task='a', remaining=None):
    left = duration if remaining is None else remaining
    return dict(duration=duration, remaining=left, running=True, endsAt=at+left*1000, taskId=task)


class FocusHistoryTests(AccountHttpFixture, unittest.TestCase):
    def put(self, at, state, version, expected=200, user='alice'):
        with patch.object(focus_history, 'now_ms', return_value=at):
            result = self.call('/data/focus', dict(owner='alice', value=state, version=version), user, 'PUT')
        self.assertEqual(result[0], expected, result)
        if expected == 200:
            self.assertEqual(result[1], dict(version=version+1))

    def seconds(self, start=-200, end=200, now=200, user='alice'):
        with app.connection() as db:
            return sum(seconds for _, seconds in focus_history.intervals(
                db, user, MONDAY+start*1000, MONDAY+end*1000, MONDAY+now*1000))

    def test_pause_restart_resume_early_finish_and_next_round(self):
        self.assertEqual(self.write(tasks=[dict(self.task,course='数学')])[0], 200)
        start = running(MONDAY-15000)
        self.put(MONDAY-15000,start,0)
        self.put(MONDAY-12000,start,0,409)
        self.put(MONDAY-12000,start,1)
        self.assertEqual(self.seconds(now=-12),3)
        pause = dict(start, running=False, remaining=82)
        self.put(MONDAY-6500,pause,2)
        self.put(MONDAY-6000,pause,3)
        app.initialize(recover=False)
        self.assertEqual(self.call('/workspace?panel=focus')[1]['focus']['value'],pause)
        self.assertEqual(self.seconds(),8)
        resume = running(MONDAY+3000,remaining=82)
        self.put(MONDAY+3000,resume,4)
        early = dict(resume,running=False,remaining=0,elapsedSeconds=15,endsAt=MONDAY+10400)
        self.put(MONDAY+10500,early,5)
        self.put(MONDAY+10600,early,6)
        next_round = dict(running(MONDAY+12000,10,''),settledSecondsByTask={'a':15})
        self.put(MONDAY+12000,next_round,7)
        self.assertEqual((self.seconds(end=0),self.seconds(start=0),self.seconds()),(8,17,25))
        self.assertEqual(self.seconds(user='bob'),0)
        with app.connection() as db:
            self.assertEqual(focus_history.first_start(db,'alice'),MONDAY-15000)
            rows = list(db.execute('SELECT round_version,task_id,course FROM focus_segments ORDER BY state_version'))
            self.assertEqual([tuple(r) for r in rows],[(1,'a','数学'),(1,'a','数学'),(8,None,None)])

    def test_natural_end_without_settlement_refresh_or_double_count_across_week(self):
        start = running(MONDAY-5100,10,'')
        self.put(MONDAY-5000,start,0)
        self.assertEqual(self.seconds(now=-1),4)
        self.assertEqual(self.seconds(end=0),5)
        self.assertEqual(self.seconds(start=0),5)
        self.put(MONDAY+12000,start,1)
        self.put(MONDAY+14000,running(MONDAY+14000,10,''),2)
        app.initialize(recover=False)
        self.assertEqual(self.seconds(),20)
        self.assertEqual(self.seconds(),20)

    def test_resaved_running_snapshot_with_updated_countdown_preserves_elapsed_time(self):
        start = running(MONDAY,90,'')
        self.put(MONDAY,start,0)
        self.put(MONDAY+5000,dict(start,remaining=85),1)
        self.put(MONDAY+8000,dict(start,running=False,remaining=82),2)
        self.assertEqual(self.seconds(),8)
        resume = running(MONDAY+30000,90,'',remaining=82)
        self.put(MONDAY+30000,resume,3)
        self.put(MONDAY+35000,dict(resume,remaining=77),4)
        early = dict(resume,remaining=0,running=False,elapsedSeconds=20,endsAt=MONDAY+42000)
        self.put(MONDAY+42000,early,5)
        self.assertEqual(self.seconds(),20)

    def test_zero_seconds_paused_finish_and_legacy_totals_do_not_add_time(self):
        self.assertEqual(self.write()[0],200)
        old = dict(running(MONDAY-300000),settledSecondsByTask={'a':70000})
        self.put(MONDAY,old,0)
        self.put(MONDAY,dict(old,running=False,remaining=0,elapsedSeconds=30),1)
        with app.connection() as db:
            self.assertIsNone(focus_history.first_start(db,'alice'))
        start = running(MONDAY)
        self.put(MONDAY,start,2)
        self.put(MONDAY+700,dict(start,running=False,remaining=0,elapsedSeconds=0),3)
        start = running(MONDAY+1000)
        self.put(MONDAY+1000,start,4)
        self.put(MONDAY+5000,dict(start,remaining=86,running=False),5)
        self.put(MONDAY+80000,dict(start,remaining=0,running=False,elapsedSeconds=4,endsAt=MONDAY+80000),6)
        self.assertEqual(self.seconds(),4)

    def test_atomic_failure_owner_concurrency_and_permanent_delete(self):
        self.assertEqual(self.write(tasks=[dict(self.task,course='数学')])[0],200)
        start = running(MONDAY)
        self.put(MONDAY,start,0,409,user='bob')
        with app.connection() as db:
            db.execute("""CREATE TRIGGER reject_focus BEFORE INSERT ON workspace WHEN NEW.name='focus'
                          BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
        self.put(MONDAY,start,0,502)
        with app.connection() as db:
            self.assertIsNone(focus_history.first_start(db,'alice'))
            db.execute('DROP TRIGGER reject_focus')
        with patch.object(focus_history,'now_ms',return_value=MONDAY), ThreadPoolExecutor(2) as pool:
            requests = [pool.submit(self.call,'/data/focus',dict(value=start,version=0,owner='alice'),'alice','PUT')
                        for _ in range(2)]
            self.assertCountEqual([request.result()[0] for request in requests],[200,409])
        self.assertEqual(self.seconds(),90)
        self.assertEqual(self.call('/data/tasks', dict(ids=['a'],version=1),method='DELETE')[0],200)
        with app.connection() as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT task_id,course FROM focus_segments')],[(None,None)])
        self.assertEqual(self.seconds(),90)


if __name__ == '__main__':
    unittest.main()
