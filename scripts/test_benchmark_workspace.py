"""Regression checks for the isolated workspace benchmark."""
from datetime import date
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from scripts import benchmark_workspace as bench


class BenchmarkTests(unittest.TestCase):
    def test_sizes_fit_a_real_backup_without_losing_bookings(self):
        import backup_format
        for size in bench.SIZES:
            with self.subTest(size=size):
                tasks = bench.fixture(size, date(2026, 11, 30))
                self.assertEqual(len({t['id'] for t in tasks}), size)
                slots = [p['startAt'] for t in tasks for p in t['plans']]
                self.assertEqual((len(set(slots)), len(slots)), (size, size))
                self.assertFalse(backup_format.exceeds_capacity(backup_format.portable_tasks(tasks), []))

    @unittest.skipUnless(shutil.which('node'), 'Node is required for the optional calendar benchmark')
    def test_calendar_reports_shared_and_independent_snapshots(self):
        data = dict(tasks=bench.fixture(100, date(2026, 11, 30)), repeats=2, today='2026-12-11')
        script = Path(bench.__file__).with_name('benchmark_calendar.mjs')
        report = json.loads(subprocess.check_output(['node', str(script)], text=True,
                                                    input=json.dumps(data), timeout=30))
        self.assertEqual(report['blocks'], 100)
        for key in ('studyBlocksOnce', 'studyBlocksTwice', 'studyBlocksRebuiltTwice', 'studyBlocksCached'):
            self.assertEqual(len(report[key]['samplesMs']), 2)
            self.assertGreaterEqual(report[key]['p95Ms'], report[key]['medianMs'])

    def test_report_is_json_and_never_uses_the_callers_database(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'untouched.sqlite3'
            env = dict(os.environ, NIUMA_DB=str(db), NIUMA_ENVIRONMENT='production', NIUMA_STUB_MODEL='0')
            raw = subprocess.check_output([sys.executable, bench.__file__, '--sizes', '100', '--repeats', '2'],
                                          env=env, timeout=60)
            self.assertEqual(list(Path(directory).iterdir()), [])
        report = json.loads(raw)
        self.assertEqual(report['repeats'], 2)
        row, = report['results']
        self.assertEqual((row['tasks'], row['plans']), (100, 100))
        http = row['http']
        for name in ('workspace', 'pollUnchanged', 'delta', 'pollChanged', 'weekly', 'proposalStub',
                     'backupExport', 'backupPreview', 'backupApply'):
            self.assertEqual(len(http[name]['samples']), 2)
            self.assertGreaterEqual(http[name]['p95Ms'], http[name]['medianMs'])
            self.assertGreater(http[name]['medianResponseBytes'], 0)
        self.assertLess(http['pollUnchanged']['medianResponseBytes'], 200)
        self.assertGreater(http['pollChanged']['medianResponseBytes'], 10000)
        if report['duplicateSummary'] == 'measured':
            self.assertEqual(report['summaryCacheChecks'], ['hit', 'account', 'generation'])
            self.assertGreater(row['summaryItems'], 0)
            self.assertEqual(http['summaryCold']['medianResponseBytes'], http['summaryHot']['medianResponseBytes'])
        else:
            self.assertEqual(report['summaryCacheChecks'], [])
            self.assertIn('unavailable', report['duplicateSummary'])
            self.assertIsNone(row['summaryItems'])
