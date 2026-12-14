'use strict';

const {test} = require('node:test');
const childProcess = require('node:child_process');
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {createLink} = require('./editor-link');

const code = 'ab01'.repeat(16);
const idle = {mode:'normal', status:'ready', busy:false, models:[{id:'azure-openai'}], executions:[]};
const start = 1700000000000;

function fixture(t, create = createLink) {
  const home = fs.mkdtempSync(path.join(fs.realpathSync.native(os.tmpdir()), 'editor-link-'));
  const store = path.join(home, '.xrefkit-vscode');
  const directory = path.join(store, code);
  const file = id => path.join(directory, id + '.json');
  const notices = [];
  const link = create({home, notify:message => notices.push(message)});
  t.after(async () => {
    await link.clear();
    await fs.promises.rm(home, {recursive:true, force:true, maxRetries:5});
  });
  return {home, store, directory, file, notices, link,
    read:id => JSON.parse(fs.readFileSync(file(id), 'utf8'))};
}

function run(id, state = 'Running', endedAt = null) {
  return {id, mode:'normal', model:'azure-openai', createdAt:start, goal:'PRIVATE goal',
    stopRequestedAt:null, decision:null, decisions:[], events:[],
    nodes:[{id, parentId:null, kind:'agent', state, startedAt:start, endedAt, reason:'PRIVATE log'},
      {id:'child', parentId:id, kind:'tool', state:'Failed', result:'PRIVATE path'}]};
}

function active(...executions) {
  return {...idle, status:'running', busy:true, executions};
}

test('only the next new normal request is linked, and rearming preserves earlier files', async t => {
  const {link, directory, read} = fixture(t);
  const old = run(randomUUID(), 'Completed', start + 1);
  const first = run(randomUUID());
  const second = run(randomUUID());
  await link.observe(active(old));
  const ready = {...idle, executions:[old]};
  await link.arm(code, ready);
  await link.observe(ready);
  await link.observe(active(old, first));
  assert.equal(read(first.id).state, 'Running');
  const done = run(first.id, 'Completed', start + 20);
  const finished = {...idle, status:'result_available', executions:[old, done]};
  await link.observe(finished);
  const saved = read(first.id);
  assert.equal(saved.state, 'Completed');
  assert.equal(saved.endedAt, start + 20);
  await link.observe(active(old, done, second));
  assert.deepEqual(fs.readdirSync(directory), [first.id + '.json']);
  const third = run(randomUUID());
  await link.arm(code, {...idle, executions:[old, done, run(second.id, 'Failed', start + 30)]});
  await link.observe(active(old, done, run(second.id, 'Failed', start + 30), third));
  assert.equal(read(third.id).requestId, third.id);
  assert.deepEqual(read(first.id), saved);
});

test('decision, stop request and cancellation expose only typed observation fields', async t => {
  const {link, read, file} = fixture(t);
  const id = randomUUID();
  await link.arm(code, idle);
  await link.observe(active(run(id)));
  const initial = read(id);
  assert.ok(Number.isSafeInteger(initial.updatedAt) && initial.updatedAt >= start);
  assert.deepEqual(initial, {code, requestId:id, state:'Running', startedAt:start,
    updatedAt:initial.updatedAt, endedAt:null, stopRequestedAt:null, waits:[]});

  const waiting = run(id, 'AwaitingDecision');
  waiting.decision = {id:'d1', prompt:'PRIVATE prompt', requestedAt:start + 5};
  waiting.events.push({nodeId:id, state:'AwaitingDecision', observedAt:start + 5, reason:'PRIVATE prompt'});
  const fd = fs.openSync(file(id), 'r');
  let pending;
  try {
    pending = link.observe(active(waiting));
    assert.equal(typeof pending.then, 'function');
    assert.deepEqual(JSON.parse(fs.readFileSync(fd, 'utf8')), initial);
  } finally {
    fs.closeSync(fd);
  }
  await pending;
  const decision = read(id);
  assert.equal(decision.state, 'AwaitingDecision');
  assert.deepEqual(decision.waits, [{at:start + 5, reason:'decision'}]);
  assert.ok(!JSON.stringify(decision).includes('PRIVATE'));
  const stopping = {...waiting, stopRequestedAt:start + 10};
  await link.observe(active(stopping));
  const stopped = read(id);
  assert.equal(stopped.stopRequestedAt, start + 10);
  assert.equal(stopped.endedAt, null);
  assert.deepEqual(stopped.waits, decision.waits);
  const cancelled = run(id, 'Cancelled', start + 20);
  cancelled.stopRequestedAt = stopping.stopRequestedAt;
  cancelled.decisions = [{...waiting.decision, choice:null, decidedAt:start + 20}];
  cancelled.events = waiting.events;
  await link.observe({...idle, status:'cancel_confirmed', executions:[cancelled]});
  const final = read(id);
  assert.ok(Number.isSafeInteger(final.updatedAt) && final.updatedAt >= initial.updatedAt);
  assert.deepEqual(final, {...initial, state:'Cancelled', updatedAt:final.updatedAt,
    endedAt:start + 20, stopRequestedAt:start + 10, waits:decision.waits});
});

test('a busy worker flushes the latest terminal record across rearming', {timeout:15000}, async t => {
  const fork = childProcess.fork;
  const workers = [];
  t.after(() => {
    for (const {child} of workers) {
      if (child.exitCode === null && child.signalCode === null) child.kill();
    }
  });
  const preload = `
    import fs from 'node:fs';
    const rename = fs.renameSync;
    const busy = new Set(['Paused', 'Completed']);
    fs.renameSync = (from, to) => {
      const state = JSON.parse(fs.readFileSync(from)).state;
      if (busy.delete(state)) {
        throw Object.assign(new Error('sharing violation'), {code:'EPERM'});
      }
      return rename(from, to);
    };`;
  t.mock.method(childProcess, 'fork', (file, args, options) => {
    if (!Array.isArray(args)) { options = args; args = []; }
    const execArgv = ['--import', 'data:text/javascript,' + encodeURIComponent(preload)];
    const child = fork(file, args, {...options, execArgv});
    workers.push({child, options, exited:new Promise(resolve => child.once('exit', resolve))});
    return child;
  });
  // Capture fork even when the module destructures its imports.
  const key = require.resolve('./editor-link');
  const cached = require.cache[key];
  delete require.cache[key];
  const {link, read, directory} = fixture(t, require(key).createLink);
  require.cache[key] = cached;
  const id = randomUUID();
  await link.observe(active(run(randomUUID())));
  await link.arm(code, idle);
  assert.equal(workers.length, 0);
  await link.observe(active(run(id)));
  assert.equal(workers.length, 1);
  const {child, options, exited} = workers[0];
  assert.deepEqual(options.execArgv, []);
  assert.equal(options.windowsHide, true);
  assert.equal(options.silent, true);
  assert.equal(options.env.ELECTRON_RUN_AS_NODE, '1');
  assert.ok(Object.keys(options.env).every(name => /^(ELECTRON_RUN_AS_NODE|SystemRoot|WINDIR)$/i.test(name)));
  child.ref(); // Keep the test alive until the detached worker exits.
  const messages = [];
  child.on('message', message => messages.push(message));
  const busy = new Promise(resolve => child.once('message', resolve));
  const paused = link.observe(active(run(id, 'Paused')));
  assert.equal(String(await busy), 'busy');
  const done = run(id, 'Completed', start + 20);
  const finished = {...idle, status:'result_available', executions:[done]};
  const terminal = link.observe(finished);
  await link.arm(code, finished);
  const next = run(randomUUID());
  await Promise.all([paused, terminal, link.observe(active(done, next))]);
  await exited;
  assert.deepEqual(messages, ['busy', 'busy', 'saved']);
  assert.equal(workers.length, 2);
  assert.equal(read(id).state, 'Completed');
  assert.equal(read(id).endedAt, start + 20);
  assert.equal(read(next.id).state, 'Running');
  assert.deepEqual(fs.readdirSync(directory).sort(), [id + '.json', next.id + '.json'].sort());
  workers[1].child.ref();
  await link.clear();
  await workers[1].exited;
});

for (const action of ['unarmed', 'clear', 'disconnect', 'comparison']) {
  test(action + ' leaves subsequent requests unlinked', async t => {
    const {link, directory} = fixture(t);
    if (action !== 'unarmed') await link.arm(code, idle);
    if (action === 'clear') await link.clear();
    if (action === 'disconnect') await link.observe({...idle, status:'disconnected', models:[]});
    if (action === 'comparison') {
      await link.observe({...idle, mode:'comparison'});
      await link.observe({...active({...run(randomUUID()), mode:'comparison'}), mode:'comparison'});
    }
    await link.observe(idle);
    await link.observe(active(run(randomUUID())));
    assert.deepEqual(fs.existsSync(directory) ? fs.readdirSync(directory) : [], []);
  });
}

test('invalid codes and non-v4 request IDs never produce records', async t => {
  const {home, link} = fixture(t);
  for (const invalid of [code.toUpperCase(), code.slice(1), 'g'.repeat(64), '../other']) {
    try {
      await link.arm(invalid, idle);
    } catch (error) {
      // arm may report invalid input by throwing. observe must remain safe.
      assert.ok(error instanceof Error);
    }
    await link.observe(active(run(randomUUID())));
  }
  for (const id of ['aaaaaaaa-aaaa-1aaa-8aaa-aaaaaaaaaaaa', 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA',
    'aaaaaaaa-aaaa-4aaa-0aaa-aaaaaaaaaaaa', '../other']) {
    await link.arm(code, idle);
    await link.observe(active(run(id)));
  }
  assert.deepEqual(fs.readdirSync(home, {recursive:true}).filter(name => name.endsWith('.json')), []);
});

test('unavailable storage reports an error without interrupting observation', async t => {
  const {home, link, store, notices} = fixture(t);
  await link.arm(code, idle);
  if (fs.existsSync(store)) fs.renameSync(store, path.join(home, 'offline'));
  fs.writeFileSync(store, 'unchanged');
  await link.observe(active(run(randomUUID())));
  assert.ok(notices.length > 0);
  assert.equal(fs.readFileSync(store, 'utf8'), 'unchanged');
});

test('waits cannot occur after the terminal timestamp', () => {
  const {project} = require('./editor-project');
  const done = run(randomUUID(), 'Completed', start + 20);
  done.events.push({nodeId:done.id, state:'AwaitingDecision', observedAt:start + 20});
  assert.deepEqual(project(done, start + 30).waits, [{at:start + 20, reason:'decision'}]);
  done.events[0].observedAt++;
  assert.equal(project(done, start + 30), null);
});

test('a first observation preserves an existing request file', async t => {
  const {link, directory, file, notices} = fixture(t);
  const id = randomUUID();
  fs.mkdirSync(directory, {recursive:true});
  fs.writeFileSync(file(id), 'original');
  await link.arm(code, idle);
  await link.observe(active(run(id)));
  assert.ok(notices.length);
  assert.equal(fs.readFileSync(file(id), 'utf8'), 'original');
  assert.deepEqual(fs.readdirSync(directory), [id + '.json']);
});

test('replacing the store after pin cannot redirect a write', t => {
  const {home, store} = fixture(t);
  const target = path.join(home, 'redirect');
  const moved = path.join(home, 'original');
  const record = {code, requestId:randomUUID(), state:'Running', startedAt:start,
    updatedAt:start, endedAt:null, stopRequestedAt:null, waits:[]};
  fs.mkdirSync(path.join(target, code), {recursive:true});
  const script = `
    const fs = require('node:fs');
    const path = require('node:path');
    const assert = require('node:assert/strict');
    const [home, store, moved, target, json] = process.argv.slice(1);
    const record = JSON.parse(json);
    const {pin, write} = require('./editor-store');
    pin(home, record.code);
    const expected = fs.statSync(path.join(store, record.code));
    const cwd = fs.statSync('.');
    assert.deepEqual([cwd.dev, cwd.ino], [expected.dev, expected.ino]);
    try {
      fs.renameSync(store, moved);
    } catch (error) {
      // Windows may lock the ancestor while the worker holds its cwd.
      if (process.platform !== 'win32' || !['EPERM','EBUSY','EACCES'].includes(error.code)) throw error;
    }
    if (fs.existsSync(moved))
      fs.symlinkSync(target, store, process.platform === 'win32' ? 'junction' : 'dir');
    const open = fs.openSync, rename = fs.renameSync;
    fs.openSync = (name, flags, mode) => {
      assert.equal(name, path.basename(name));
      assert.equal(flags, 'wx');
      return open(name, flags, mode);
    };
    fs.renameSync = (from, to) => {
      assert.equal(from, path.basename(from));
      assert.equal(to, record.requestId + '.json');
      return rename(from, to);
    };
    assert.equal(write(record, true), true);
    assert.equal(write({...record,state:'Completed',endedAt:record.updatedAt}, false), true);
  `;
  childProcess.execFileSync(process.execPath,
    ['-e', script, home, store, moved, target, JSON.stringify(record)],
    {cwd:__dirname, windowsHide:true, timeout:10000});
  assert.deepEqual(fs.readdirSync(target), [code]);
  assert.deepEqual(fs.readdirSync(path.join(target, code)), []);
  const original = path.join(fs.existsSync(moved) ? moved : store, code);
  assert.deepEqual(fs.readdirSync(original), [record.requestId + '.json']);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(original, record.requestId + '.json'))),
    {...record,state:'Completed',endedAt:record.updatedAt});
});

test('refuses a redirected ancestor of home', async t => {
  const {home} = fixture(t);
  const target = path.join(home, 'parent');
  const alias = path.join(home, 'alias');
  fs.mkdirSync(path.join(target, 'user'), {recursive:true});
  fs.symlinkSync(target, alias, process.platform === 'win32' ? 'junction' : 'dir');
  const link = createLink({home:path.join(alias, 'user')});
  try {
    await link.arm(code, idle);
    await link.observe(active(run(randomUUID())));
    assert.deepEqual(fs.readdirSync(path.join(target, 'user')), []);
  } finally {
    await link.clear();
  }
});

for (const component of ['store', 'code']) {
  test('refuses redirected ' + component + ' directory', async t => {
    const {home, link, store, directory} = fixture(t);
    const target = path.join(home, 'elsewhere');
    fs.mkdirSync(target);
    if (component === 'code') fs.mkdirSync(store);
    fs.symlinkSync(target, component === 'code' ? directory : store,
      process.platform === 'win32' ? 'junction' : 'dir');
    await link.arm(code, idle);
    await link.observe(active(run(randomUUID())));
    assert.deepEqual(fs.readdirSync(target), []);
  });
}
