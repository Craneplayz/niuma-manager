"""Account-local evidence and reversible action identity, within the caller's transaction."""
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import secrets

from server import same_event


CONTEXTUAL_MATCHES = frozenset(('action_overlap', 'forwarded_action', 'numbered_reminder', 'named_event',
                                'numbered_topic'))


def initialize(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS event_sources(
        user_id TEXT NOT NULL, task_id TEXT NOT NULL, fact TEXT NOT NULL,
        PRIMARY KEY(user_id,task_id));
    CREATE TABLE IF NOT EXISTS event_decisions(
        user_id TEXT NOT NULL, id TEXT NOT NULL, keeper TEXT NOT NULL, other TEXT NOT NULL,
        action TEXT NOT NULL, backup TEXT, PRIMARY KEY(user_id,id));
    CREATE INDEX IF NOT EXISTS event_children ON event_decisions(user_id,keeper);
    CREATE UNIQUE INDEX IF NOT EXISTS event_one_parent ON event_decisions(user_id,other)
        WHERE action IN ('merge','auto');
    CREATE TABLE IF NOT EXISTS event_receipts(
        user_id TEXT NOT NULL, operation_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        decision_id TEXT NOT NULL, PRIMARY KEY(user_id,operation_id));
    ''')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def active(task):
    return not task.get('recycleBin') and task.get('status') != 'cancelled'


CHANNELS = {'教学网': 'teaching_web', '微信': 'wechat', '一句话添加': 'manual', '手动添加': 'manual', '邮箱': 'email'}


def channel(task):
    # An unknown display label cannot corroborate a missing course.
    if task.get('mailOrigin'):
        return 'email'
    label = task.get('source', '手动添加')
    return CHANNELS.get(label, '') if isinstance(label, str) else ''


def activity_time(item):
    if not item.get('due'):
        value = item.get('eventAt') or item.get('valid_until')
        if value:
            return same_event.when(value)


def projection(task):
    fact = dict(title=task['title'], course=task.get('course'), due=task.get('due'),
                content_type=task.get('content_type', 'task'), source=channel(task))
    if not fact['due'] and task.get('eventAt'):
        fact['eventAt'] = task['eventAt']
    public = task.get('publicEvent')
    if isinstance(public, dict):
        fact.update(source='public', role='event_start', due=public.get('start_time'))
    return fact


def recognized(db, uid, task, card, entry, record, *, request_version=None):
    """Use only server-owned source bindings and hashes for strong evidence."""
    fact = projection(task)
    rid = entry['requestId']
    fact.update(source=card['sources'][0]['platform'], storage_id=entry['storageId'],
                request_id=rid, input_id=card['input_id'], notice_type=card['notice_type'],
                target_reference=card.get('target_reference'), role=card['deadline'].get('role', 'unknown'))
    if fact['source'] == 'teaching_web':
        # Text inputs can carry a teaching source label. Only a native capture
        # can have a campus binding. Manual reviews lack the publication context.
        if request_version is None:
            batch = db.execute('''SELECT json_extract(request,'$.contract_version')
                FROM recognition_batches WHERE user_id=? AND request_id=?''', (uid, rid)).fetchone()
            request_version = batch[0] if batch else None
        row = db.execute('''SELECT account FROM teaching_submission_requests
            WHERE user_id=? AND request_id=? AND input_id=?''',
            (uid, rid, card['input_id'])).fetchone() if request_version == '0.4' else None
        if row:
            fact['native_id'] = digest([row[0], card['input_id']])
            fields = {e.get('field') for e in card['evidence'] if e.get('input_id') == card['input_id']}
            asset = db.execute('''SELECT identity FROM teaching_asset_inputs WHERE user_id=?
                AND account=? AND request_id=?''', (uid, row[0], rid)).fetchone()
            hashes = {sha for ref, sha, _ in json.loads(asset[0]) if ref in fields} if asset else set()
            if len(hashes) == 1:
                fact['attachment_sha256'] = hashes.pop()
    elif record and record.get('attachments'):
        if task.get('source') == '一句话添加':
            fact['source'] = 'manual_file'

        used = {e.get('asset_id') for e in card['evidence'] if e.get('input_id') == card['input_id']}
        hashes = set()
        for asset in record['attachments']:
            if asset.get('asset_id') in used and asset.get('file_ref'):
                row = db.execute('SELECT sha256 FROM wechat_assets WHERE user_id=? AND ref=?',
                                 (uid, asset['file_ref'])).fetchone()
                if row:
                    hashes.add(row[0])
        if len(hashes) == 1:
            fact['attachment_sha256'] = hashes.pop()
    # An explicit user decision can recognize a replay of the same evidence,
    # without teaching a global alias from a single pair. Exclude attempt IDs.
    fact['proof'] = digest([{k: v for k, v in fact.items() if k not in ('request_id','input_id','storage_id')},
                            task.get('description'), [e.get('quote') for e in card['evidence']]])
    return fact


def remember(db, uid, task, fact):
    db.execute('INSERT OR IGNORE INTO event_sources VALUES(?,?,?)', (uid, task['id'], json.dumps(fact)))


def remember_assignment_revision(db, uid, task_id, source_draft, card, entry):
    """Use the latest verified platform facts for matching, not the student's edits.

    The original source is still shown by the duplicates API. Keep just one
    current revision and record it in the same transaction as the task update.
    """
    revision = recognized(db, uid, source_draft, dict(card, notice_type='create'), entry, None,
                          request_version='0.4')
    if revision.get('native_id'):
        db.execute("""UPDATE event_sources SET fact=json_set(fact,'$.assignment_revision',json(?))
                      WHERE user_id=? AND task_id=? AND json_extract(fact,'$.source')='teaching_web'""",
                   (json.dumps(revision), uid, task_id))


def history(task):
    return [h for h in task.get('recognitionHistory') or [] if isinstance(h, dict) and h.get('storageId')]


class PublicationCache:
    """Private to one account's import batch, never a cached decision."""
    def __init__(self):
        self.prepared = {}
        # Key on the exact persisted text. A merge or rewrite in this batch
        # must be seen immediately; never reuse a snapshot by task ID alone.
        self.decode = lru_cache(maxsize=2048)(json.loads)


class Registry:
    """Each original task keeps its own fact. Active merges group these facts by surviving ID."""
    def __init__(self, db, uid, tasks, *, publication_cache=None):
        self.tasks = {t['id']: t for t in tasks}
        self.decisions = db.execute('''SELECT id,keeper,other,action FROM event_decisions
            WHERE user_id=? ORDER BY rowid''', (uid,)).fetchall() if db is not None else []
        self.parents = {d['other']: d['keeper'] for d in self.decisions if d['action'] != 'different'}
        self.decided = {self.root(d[k]) for d in self.decisions if d['action'] != 'auto'
                        for k in ('keeper', 'other')}
        self.separate = {frozenset((self.root(d['keeper']), self.root(d['other']))) for d in self.decisions
                         if d['action'] == 'different'}
        self.facts = defaultdict(list)
        self._prepared = {}
        self._batch = publication_cache.prepared if publication_cache is not None else None
        decode = publication_cache.decode if publication_cache is not None else json.loads
        originals = {row[0]: decode(row[1]) for row in db.execute(
            'SELECT task_id,fact FROM event_sources WHERE user_id=? ORDER BY rowid', (uid,))} if db is not None else {}
        for tid, task in self.tasks.items():
            # Offline evaluations supply original facts directly.
            fact = (originals.get(tid) or projection(task)) if db is not None else task
            # Older projections called every manually saved row 'manual' and
            # omitted activity time. Keep recognized source bindings immutable.
            if db is not None and tid in originals:
                if fact.get('source') == 'manual' and not fact.get('storage_id'):
                    fact = dict(fact, source=channel(task))
                if not fact.get('due') and 'eventAt' not in fact and task.get('eventAt'):
                    fact = dict(fact, eventAt=task['eventAt'])
            self.facts[tid].append(fact)
        for tid in self.parents:
            if tid in originals:
                self.facts[self.root(tid)].append(originals[tid])

    def root(self, tid):
        while tid in self.parents:
            tid = self.parents[tid]
        return tid

    def available(self, tid):
        return tid in self.tasks and active(self.tasks[tid])

    def prepared(self, tid):
        if tid not in self._prepared:
            # Only reuse unchanged evidence within this publication. A previous
            # item may have joined another group or changed a user decision.
            facts = self.facts[tid]
            cached = self._batch.get(tid) if self._batch is not None else None
            if cached and cached[0] == facts:
                self._prepared[tid] = cached[1]
            else:
                current = (fact.get('assignment_revision', fact) for fact in facts)
                pairs = [(fact, same_event.features(fact)) for fact in current]
                self._prepared[tid] = pairs
                if self._batch is not None:
                    self._batch[tid] = (facts, pairs)
        return self._prepared[tid]

    def publication_targets(self, incoming):
        """Skip full title analysis only when no member can be an automatic match.

        Different dates can still merit a hint. Keep them in summary and detail
        reads, and always check changes, missing dates and exact evidence replays.
        """
        day = same_event.when(incoming.get('due'))[0]
        changes = same_event.CHANGES + ('uncertain',)
        if not day or incoming.get('notice_type') in changes:
            return self.tasks
        proof = incoming.get('proof')

        def possible(fact):
            fact = fact.get('assignment_revision', fact)
            if fact.get('notice_type') in changes or (proof and proof == fact.get('proof')):
                return True
            existing_day = same_event.when(fact.get('due'))[0]
            return not existing_day or existing_day == day

        return (tid for tid in self.tasks if any(map(possible, self.facts[tid])))

    def matches(self, tid, incoming, *, pairs=None, others=None, compare=None):
        """Expose the strongest evidence for each other task, never hidden children."""
        inputs = (self.prepared(tid) if self.facts.get(tid) is incoming else
                  [(fact, same_event.features(fact)) for fact in incoming])
        for other in self.tasks if others is None else others:
            if tid == other or not self.available(other) or frozenset((tid, other)) in self.separate:
                continue
            best = None
            conflict = False
            contextual = False
            incomplete = False
            same_record = False
            replay = False
            for fact, existing in self.prepared(other):
                for new, proposed in inputs:
                    # An event's display time can identify a session, never a
                    # submission deadline. Keep the drawer and publication in sync.
                    if (not existing.change and not proposed.change
                            and activity_time(fact) != activity_time(new)):
                        conflict = True
                        continue
                    if compare is None:
                        decision, reason = same_event.compare_actions(existing, proposed, fact, new)
                    else:
                        decision, reason = compare(other, existing, proposed, fact, new)
                    contextual |= reason in CONTEXTUAL_MATCHES
                    # Two undated copies may agree exactly but need a
                    # dated member of this group to identify the occurrence.
                    incomplete |= decision != 'same' and reason != 'insufficient_context'
                    if new.get('request_id') and new['request_id'] == fact.get('request_id') and (
                            new.get('input_id') == fact.get('input_id')):
                        same_record = True
                    if reason in same_event.CONFLICTS:
                        conflict = True
                    if decision == 'different':
                        continue
                    if (new.get('proof') and new['proof'] == fact.get('proof') and
                            ((other in self.decided and (proposed.day or new.get('native_id') or new.get('attachment_sha256')
                                                       or new.get('source') == 'email'))
                             or new.get('notice_type') in same_event.CHANGES)):
                        replay = True
                    if existing.change and proposed.change and not replay:
                        continue
                    relation = 'change' if existing.change or proposed.change else 'possible_duplicate'
                    if best is None or decision == 'same':
                        best = dict(task_id=other, decision=decision, reason=reason, relation=relation)
            # Thread-only replies may have no comparable title. The persisted
            # link must still be reviewable from either end, including undo.
            if tid in self.tasks and (self.tasks[tid].get('relatedTaskId') == other or
                                      self.tasks[other].get('relatedTaskId') == tid):
                if not best:
                    best = dict(task_id=other, decision='review', reason='shared_source', relation='change')
                best['relation'] = 'change'
            if best:
                if same_record:
                    best.update(decision='review', reason='same_record')
                elif replay:
                    best.update(decision='same', reason='repeated_evidence')
                # A contextual link cannot bridge a second unconfirmed
                # object in either group, in either direction.
                elif (conflict or (contextual and incomplete)) and best['decision'] == 'same':
                    best.update(decision='review', reason='conflicting_evidence')
                # Only unambiguous single-source reviews may be sent for advice.
                if (pairs is not None and best['decision'] == 'review' and
                        len(inputs) == len(self.facts[other]) == 1):
                    pairs[other] = (inputs[0][0], self.prepared(other)[0][0])
                yield best

    def summary(self):
        """Compare each possible pair once. Changes and undated facts cannot be date-blocked."""
        # A few courses can span hundreds of tasks. Do not cache user input
        # globally or carry a pair decision across versions.
        course_check = lru_cache(maxsize=512)(same_event.course_conflict)

        def compare(other, existing, proposed, fact, new):
            return same_event.compare_actions(existing, proposed, fact, new, course_check=course_check)

        seen, unrestricted = set(), set()
        # A definite single ordinal conflicts with any other definite ordinal.
        # Keep groups, relative date labels and explicit links on the full path.
        flexible, by_number = set(), defaultdict(set)
        index, counts = defaultdict(set), defaultdict(lambda: dict(possible_duplicate=0, change=0))
        for tid in self.tasks:
            if not self.available(tid):
                continue
            keys = set()
            free = False
            members = self.prepared(tid)
            for fact, action in members:
                free |= action.change or not action.day
                keys.add(('day', action.day))
                # Cross-day reviews require an attachment, native record,
                # thread or matching numbered action (see compare_actions).
                keys.update(('number', slot) for slot in action.numbers)
                keys.update((name, fact[name]) for name in ('native_id', 'thread_id', 'attachment_sha256')
                            if fact.get(name))
            action = members[0][1]
            if (len(members) == 1 and not action.change and len(action.numbers) == 1
                    and not action.date_label and not action.clock_label and not self.tasks[tid].get('relatedTaskId')):
                peers = by_number[action.numbers[0]]
                compatible = flexible | peers
                peers.add(tid)
            else:
                compatible = seen
                flexible.add(tid)
            if free:
                others = compatible
            elif compatible is seen:
                others = unrestricted.union(*(index[key] for key in keys))
            else:
                others = compatible.intersection(unrestricted)
                for key in keys:
                    others.update(compatible.intersection(index[key]))
            for item in self.matches(tid, self.facts[tid], others=others, compare=compare):
                counts[tid][item['relation']] += 1
                counts[item['task_id']][item['relation']] += 1
            if free:
                unrestricted.add(tid)
            else:
                for key in keys:
                    index[key].add(tid)
            seen.add(tid)
        return [dict(task_id=key, **counts[key]) for key in self.tasks if key in counts]


def add_decision(db, uid, action, keeper, other, backup=None):
    did = secrets.token_hex(16)
    db.execute('INSERT INTO event_decisions VALUES(?,?,?,?,?,?)',
               (uid, did, keeper, other, action, json.dumps(backup) if backup else None))
    return did


def merged_task_ids(db, uid):
    """Undo can restore both the workspace ID and a task's original backup ID."""
    rows = db.execute("""SELECT other, json_extract(backup, '$.task.backupId')
                         FROM event_decisions WHERE user_id=? AND action IN ('merge','auto')""", (uid,))
    return {key for row in rows for key in row if key is not None}


def merge(db, uid, tasks, keeper, other, *, automatic=False):
    """Only transfer source history. The user's chosen task owns all editable fields."""
    remember(db, uid, keeper, projection(keeper))
    remember(db, uid, other, projection(other))
    known = {h['storageId'] for h in history(keeper)}
    extra = [entry for entry in history(other) if entry['storageId'] not in known]
    backup = dict(task=other, index=tasks.index(other), appended=extra,
                  had_history='recognitionHistory' in keeper)
    if not automatic:
        backup['redirected'] = [t['id'] for t in tasks if t.get('relatedTaskId') == other['id']]
        for task in tasks:
            if task.get('relatedTaskId') == other['id']:
                task['relatedTaskId'] = keeper['id']
    if extra:
        keeper.setdefault('recognitionHistory', []).extend(extra)
    tasks.remove(other)
    return add_decision(db, uid, 'auto' if automatic else 'merge', keeper['id'], other['id'], backup)


def loses_deadline(existing, incoming, reason):
    """The trial and the actual write must both preserve the only reminder."""
    return (reason in ('named_event', 'attachment_action', 'native_action')
            and incoming.get('content_type', 'task') == 'task'
            and bool(incoming.get('due')) and not existing.get('due'))


def publish(db, uid, tasks, incoming, fact, *, automatic=True, select=None, publication_cache=None):
    """The new ID is provisional until a unique match has been established."""
    remember(db, uid, incoming, fact)
    if not automatic:
        tasks.append(incoming)
        return incoming
    registry = Registry(db, uid, tasks, publication_cache=publication_cache)
    matches = (select(registry, incoming['id'], fact) if select else
               list(registry.matches(incoming['id'], [fact], others=registry.publication_targets(fact))))
    tasks.append(incoming)
    strong = [item for item in matches if item['decision'] == 'same']
    replay = [item for item in strong if item['reason'] == 'repeated_evidence']
    if fact.get('notice_type') in same_event.CHANGES + ('uncertain',):
        # A prior update must not compete with the actual target. New updates
        # remain separate, non-reminding notices unless the evidence repeats.
        related = [item for item in strong if item['reason'] != 'repeated_evidence']
        if len(related) == 1:
            incoming['relatedTaskId'] = related[0]['task_id']
        targets = replay
    else:
        targets = replay or [item for item in strong if item['relation'] != 'change']
    if len(targets) != 1:
        return incoming
    existing = registry.tasks[targets[0]['task_id']]
    if existing.get('content_type', 'task') != incoming.get('content_type', 'task'):
        return incoming
    if loses_deadline(existing, incoming, targets[0]['reason']):
        # A dated task would lose its only reminder. Leave the pair visible
        # so the user can keep the dated one without editing the old task.
        return incoming
    merge(db, uid, tasks, existing, incoming, automatic=True)
    return existing


def manual_write(db, uid, before, after, ApiError):
    """Explicit creation keeps its client ID. Remember initial values across manual edits."""
    previous = {t['id']: t for t in before}
    current = {t['id']: t for t in after}
    removed = previous.keys() - current.keys()
    deleted = set()
    added = current.keys() - previous.keys()
    if removed or added:
        registry = Registry(db, uid, before)
        if added & registry.parents.keys():
            raise ApiError(409, '此编号已合并，请先撤销合并')
        if removed:
            deleted = removed | {tid for tid in registry.parents if registry.root(tid) in removed}
            ids = json.dumps(sorted(deleted))
            db.execute('DELETE FROM mail_threads WHERE user_id=? AND task_id IN (SELECT value FROM json_each(?))',
                       (uid, ids))
            db.execute('DELETE FROM event_sources WHERE user_id=? AND task_id IN (SELECT value FROM json_each(?))',
                       (uid, ids))
            db.execute('''DELETE FROM event_decisions WHERE user_id=? AND
                (keeper IN (SELECT value FROM json_each(?)) OR other IN (SELECT value FROM json_each(?)))''',
                       (uid, ids, ids))
        for task in after:
            if task.get('relatedTaskId') in removed:
                task.pop('relatedTaskId')
    for tid, task in current.items():
        old = previous.get(tid)
        if not old or any(old.get(key) != task.get(key) for key in ('title', 'course', 'due')):
            remember(db, uid, task, projection(old or task))
    # Permanent removal also retires IDs held by reversible merges.
    return deleted
