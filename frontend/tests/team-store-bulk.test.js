import test from 'node:test';
import assert from 'node:assert/strict';
import 'fake-indexeddb/auto';
import { taskEditSnapshot } from '../src/task-model.js';

globalThis.window = new EventTarget();
globalThis.CustomEvent = class extends Event {
  constructor(type, options = {}) { super(type); this.detail = options.detail; }
};
const clone = value => structuredClone(value);
const reply = value => ({ ok: true, json: async () => clone(value) });
let serial = 0;
const fresh = () => import('../src/team-store.js?bulk-test=' + ++serial);
const gate = () => { let release; const promise = new Promise(resolve => { release = resolve; }); return { promise, release }; };
function fixture({ block, undoBlock, rejectUndo, loseResponse = false, offline = false, taskWriteDelta = false } = {}) {
  const owner = 'bulk-owner-' + serial;
  let tasks = ['a', 'b'].map(id => ({ id, title: id, description: '', course: null, content_type: 'task',
    status: 'not_started', due: null, plans: [], subtasks: [] })), version = 1, first = true;
  const calls = [], receipts = new Set(), entered = gate();
  globalThis.fetch = async (path, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : undefined;
    if (path === '/api/auth/me') return reply({ user: { id: owner } });
    if (path === '/api/workspace') return reply({ taskWriteOwner: owner, taskWriteDelta, tasks: { value: tasks, version } });
    if (path === '/api/tasks/reconcile') return reply({ applied: body.operations.filter(op => receipts.has(op.id)).map(op => op.id),
      tasks: { value: tasks, version }, candidates: [], generation: 0,
      bulkResults: body.operations.filter(op => receipts.has(op.id) && op.intent.kind === 'bulk').map(op => ({
        operationId: op.id, undo: { kind: 'bulk', action: 'undo', undoOf: op.id, workspaceGeneration: 0 },
      })) });
    calls.push({ path, body });
    if (path === '/api/tasks/bulk') {
      assert.equal(options.headers.Prefer, 'return=minimal');
      entered.release();
      if (block) await block.promise;
      if (offline && first) { first = false; throw new TypeError('offline'); }
      assert.equal(body.version, version);
      if (body.operation.intent.action === "undo") {
        undoBlock.entered();
        await undoBlock.promise;
        if (rejectUndo) return { ok: false, status: 409, json: async () => ({ error: "内容已变化" }) };
        tasks[0].status = "not_started"; tasks[0].completedAt = "";
      } else if (body.operation.intent.action === 'deadline') {
        const { date, tasks: entries } = body.operation.intent;
        tasks[0].due = `${date}T${entries[0].expected.dueTime}:00+08:00`;
      } else if (body.operation.intent.action === 'reopen') {
        tasks[0].status = 'not_started'; tasks[0].completedAt = '';
      } else {
        tasks[0].status = 'completed'; tasks[0].completedAt = body.operation.intent.completedAt;
      }
      receipts.add(body.operation.id); version++;
      if (loseResponse && first) { first = false; throw new TypeError('response lost'); }
      return reply({ operationId: body.operation.id, value: tasks, version, candidates: [], batches: [],
        undo: { kind: 'bulk', action: 'undo', undoOf: body.operation.id, workspaceGeneration: 0 } });
    }
    if (path === '/api/data/tasks' || path === '/api/tasks/delta') {
      assert.equal(body.version, version);
      if (path === '/api/tasks/delta') {
        assert.equal(options.method, 'PUT');
        assert.equal(Object.hasOwn(body, 'value'), false);
        assert.deepEqual(body.changes.map(task => task.id), ['b']);
        tasks = tasks.map(task => clone(body.changes.find(change => change.id === task.id) || task));
      } else tasks = clone(body.value);
      version++; receipts.add(body.operation.id);
      return reply({ operationId: body.operation.id, version });
    }
    throw new Error('unexpected path: ' + path);
  };
  return { calls, entered: entered.promise, get tasks() { return tasks; } };
}

for (const action of ['deadline', 'reopen']) test(`legacy values match the bulk preview and final receipt for ${action}`, async t => {
  const store = await fresh(), block = gate(); t.after(block.release);
  const f = fixture({ block });
  f.tasks[0].due = '2031-09-01T16:05:00Z';
  if (action === 'reopen') Object.assign(f.tasks[0], { status: 'done', completedAt: '2031-09-01' });
  const state = await store.initSession();
  const saving = store.bulkStoredTasks(action, [state.tasks[0]], { date: '2031-09-03' });
  await f.entered;
  const preview = store.readProjectedStore().tasks[0];
  block.release();
  const saved = (await saving).tasks[0];
  assert.equal(preview.due, action === 'deadline' ? '2031-09-03' : '2031-09-02');
  assert.equal(preview.dueTime, '00:05');
  assert.equal(preview.status, 'todo');
  assert.deepEqual([preview.due, preview.dueTime, preview.status], [saved.due, saved.dueTime, saved.status]);
  assert.equal(f.calls[0].body.operation.intent.tasks[0].expected.status, action === 'reopen' ? 'done' : 'todo');
});

for (const taskWriteDelta of [false, true]) test(`a slow bulk acknowledgement preserves a later unrelated staged edit (delta=${taskWriteDelta})`, async t => {
  const store = await fresh(), block = gate(); t.after(block.release);
  const f = fixture({ block, taskWriteDelta }), state = await store.initSession();
  const bulk = store.bulkStoredTasks('complete', [state.tasks[0]]);
  await f.entered;
  assert.equal(store.pendingBulkTaskIds().has('a'), true);
  const b = state.tasks[1], edit = store.saveStoredTask({ ...b, title: 'later edit' }, taskEditSnapshot(b));
  await edit.staged;
  block.release();
  const result = await bulk;
  assert.equal(result.tasks.find(task => task.id === 'b').title, 'later edit');
  await edit;
  assert.equal(f.tasks[0].status, 'completed');
  assert.equal(f.tasks[1].title, 'later edit');
  assert.deepEqual(f.calls.map(call => call.path), ['/api/tasks/bulk', taskWriteDelta ? '/api/tasks/delta' : '/api/data/tasks']);
  assert.equal(f.calls[1].body.version, 2);
  assert.equal(store.pendingBulkTaskIds().size, 0);
});

test('a lost bulk response is reconciled without sending a second batch', async () => {
  const store = await fresh(), f = fixture({ loseResponse: true });
  const events = [];
  const collect = event => events.push(event.detail);
  window.addEventListener('niuma:bulk-saved', collect);
  const state = await store.initSession();
  await assert.rejects(store.bulkStoredTasks('complete', [state.tasks[0]]));
  assert.equal(store.pendingBulkTaskIds().has('a'), true);
  await store.retrySave();
  assert.equal(f.calls.length, 1);
  assert.equal(store.readProjectedStore().tasks[0].status, 'done');
  assert.equal(store.pendingBulkTaskIds().size, 0);
  assert.equal(events.at(-1).undo.undoOf, f.calls[0].body.operation.id);
  assert.ok(events.at(-1).affectedIds.includes('a'));
  window.removeEventListener('niuma:bulk-saved', collect);
});

test('a candidate change cannot queue behind a bulk write to its target', async t => {
  const store = await fresh(), block = gate(); t.after(block.release);
  const f = fixture({ block }), state = await store.initSession();
  const saving = store.bulkStoredTasks('complete', [state.tasks[0]]); await f.entered;
  await assert.rejects(store.resolveStoredCandidate({ id: 'change', version: 1 }, { action: 'postpone', target_id: 'a' }), /正在批量保存/);
  assert.equal(f.calls.length, 1);
  block.release(); await saving;
});

test('an unsent bulk operation survives a new store instance with its original identity', async () => {
  const store = await fresh(), f = fixture({ offline: true });
  const state = await store.initSession();
  await assert.rejects(store.bulkStoredTasks('complete', [state.tasks[0]]));
  const original = f.calls[0].body.operation;
  const reopened = await fresh(); await reopened.initSession(); await reopened.flushStore();
  assert.deepEqual(f.calls[1].body.operation, original);
  assert.equal(f.tasks[0].status, 'completed');
  assert.equal(reopened.pendingBulkTaskIds().size, 0);
});

test('bulk rejects change suggestions and oversized selections before staging any request', async () => {
  const store = await fresh(), f = fixture(); await store.initSession();
  await assert.rejects(store.bulkStoredTasks('complete', [{ id: 'review:x', reviewChange: true }]), /重新选择/);
  await assert.rejects(store.bulkStoredTasks('complete', Array.from({ length: 501 }, (_, i) => ({ id: String(i) }))), /500/);
  assert.equal(f.calls.length, 0);
  assert.equal(store.pendingBulkTaskIds().size, 0);
});

for (const rejectUndo of [false, true]) test(`bulk undo previews before a held receipt and follows its outcome (rejected=${rejectUndo})`, async t => {
  const store = await fresh(), undoBlock = gate(), started = gate();
  undoBlock.entered = started.release;
  t.after(undoBlock.release);
  const f = fixture({ undoBlock, rejectUndo }), state = await store.initSession();
  const batch = await store.bulkStoredTasks("complete", [state.tasks[0]]);
  const saving = store.bulkStoredTasks("undo", [batch.tasks[0]], { undo: batch.undo });
  await started.promise;
  assert.equal(store.readProjectedStore().tasks[0].status, "todo");
  assert.equal(store.readSavedTasks()[0].status, "done");
  assert.deepEqual(f.calls.at(-1).body.operation.intent, batch.undo);
  undoBlock.release();
  if (rejectUndo) await assert.rejects(saving);
  else await saving;
  assert.equal(store.readProjectedStore().tasks[0].status, rejectUndo ? "done" : "todo");
});
