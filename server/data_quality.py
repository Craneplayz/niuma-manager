"""Daily teaching data-quality counters independent of the detailed event ring."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

BEIJING = timezone(timedelta(hours=8))
STAGES = ('collection', 'attachment_read', 'recognition', 'validation')
RECENT_DAYS = 3
BASELINE_DAYS = 7
MIN_OBSERVATIONS = 20
MIN_RECENT_FAILURES = 5
MIN_INCREASE_POINTS = 10
RETENTION_DAYS = 30
DETAIL_LIMIT = 50_000


def observation(prefix=''):
    return f"""{prefix}result IN ('ok', 'failed') AND
        (({prefix}operation = 'sync' AND {prefix}stage = 'collection') OR
         ({prefix}operation = 'sync.record' AND {prefix}stage IN ('attachment_read', 'recognition', 'validation')))"""


def day_index(timestamp):
    return int((timestamp + 28800) // 86400)


def retained_start(db, max_events):
    first, count = db.execute('SELECT MIN(at), COUNT(*) FROM events').fetchone()
    if first is None:
        return None
    return first + (1 if count >= max_events else 0)


def initialize_rollup(db, now, max_events):
    """Install the insert trigger and backfill retained events in a single transaction."""
    db.execute('BEGIN IMMEDIATE')
    db.execute("""CREATE TABLE IF NOT EXISTS data_quality_daily (
        day INTEGER NOT NULL, stage TEXT NOT NULL, total INTEGER NOT NULL, failed INTEGER NOT NULL,
        PRIMARY KEY(day, stage))""")
    db.execute("""CREATE TABLE IF NOT EXISTS data_quality_coverage (
        id INTEGER PRIMARY KEY CHECK(id=1), started_at REAL NOT NULL)""")
    if not db.execute('SELECT 1 FROM data_quality_coverage WHERE id=1').fetchone():
        retained = retained_start(db, max_events)
        coverage_start = now if retained is None else retained
        db.execute('INSERT INTO data_quality_coverage VALUES(1,?)', (coverage_start,))
        db.execute(f"""INSERT INTO data_quality_daily
            SELECT CAST((at + 28800) / 86400 AS INTEGER), stage, count(*), sum(result = 'failed')
            FROM events WHERE {observation()} GROUP BY 1,2""")
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS data_quality_after_event AFTER INSERT ON events
        WHEN {observation('NEW.')}
        BEGIN
            INSERT INTO data_quality_daily VALUES
                (CAST((NEW.at + 28800) / 86400 AS INTEGER), NEW.stage, 1, NEW.result = 'failed')
            ON CONFLICT(day, stage) DO UPDATE SET total=total+1, failed=failed+excluded.failed;
        END""")


def prune_rollup(db, now):
    db.execute('DELETE FROM data_quality_daily WHERE day < ?', (day_index(now) - RETENTION_DAYS,))


def teaching_trend(db, now, max_events=DETAIL_LIMIT):
    end = datetime.fromtimestamp(now, BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
    split = end - timedelta(days=RECENT_DAYS)
    start = split - timedelta(days=BASELINE_DAYS)
    counts = {stage: {'baseline': [0, 0], 'recent': [0, 0]} for stage in STAGES}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='data_quality_coverage'").fetchone():
        coverage_start = db.execute('SELECT started_at FROM data_quality_coverage WHERE id=1').fetchone()[0]
        observations = db.execute("""SELECT stage, CASE WHEN day < ? THEN 'baseline' ELSE 'recent' END AS period,
             sum(total), sum(failed) FROM data_quality_daily WHERE day >= ? AND day < ? GROUP BY stage, period""",
            [day_index(point.timestamp()) for point in (split, start, end)])
    else:
        # Read-only diagnostics can also inspect a pre-rollup production snapshot.
        coverage_start = retained_start(db, max_events)
        observations = db.execute(f"""SELECT stage, CASE WHEN at < ? THEN 'baseline' ELSE 'recent' END AS period,
             count(*), sum(result = 'failed') FROM events WHERE at >= ? AND at < ? AND {observation()}
             GROUP BY stage, period""", (split.timestamp(), start.timestamp(), end.timestamp()))
    for stage, window, total, failed in observations:
        counts[stage][window] = total, failed
    covered = coverage_start is not None and coverage_start <= start.timestamp()

    def window(values):
        total, failed = values
        return {'total': total, 'failed': failed, 'failureRate': round(100 * failed / total, 2) if total else None}

    rows = []
    for stage, values in counts.items():
        baseline_total, baseline_failed = values['baseline']
        recent_total, recent_failed = values['recent']
        status = 'insufficient'
        delta = None
        if covered and min(baseline_total, recent_total) >= MIN_OBSERVATIONS:
            delta = 100 * (recent_failed / recent_total - baseline_failed / baseline_total)
            # Compare integer counts so exactly 10 percentage points meets the threshold.
            increase = 100 * (recent_failed * baseline_total - baseline_failed * recent_total)
            flagged = increase >= MIN_INCREASE_POINTS * recent_total * baseline_total and recent_failed >= MIN_RECENT_FAILURES
            status = 'investigate' if flagged else 'below_threshold'
        rows.append({'stage': stage, 'baseline': window(values['baseline']), 'recent': window(values['recent']),
                     'changePoints': round(delta, 2) if delta is not None else None, 'status': status})
    return {
        'baselineStart': start.date().isoformat(), 'recentStart': split.date().isoformat(), 'endExclusive': end.date().isoformat(),
        'minimumObservations': MIN_OBSERVATIONS, 'minimumRecentFailures': MIN_RECENT_FAILURES,
        'thresholdPoints': MIN_INCREASE_POINTS, 'baselineCoverageComplete': covered, 'rows': rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operations_db', type=Path)
    path = parser.parse_args().operations_db
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2) as db:
        print(json.dumps(teaching_trend(db, datetime.now(timezone.utc).timestamp()), indent=2))


if __name__ == '__main__':
    main()
