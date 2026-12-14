'use strict';

const {test, beforeEach} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const cp = require('node:child_process');
const {promisify} = require('node:util');
const os = require('node:os');
const temp = fs.realpathSync.native(os.tmpdir());
const {createHash} = require('node:crypto');
const sha = data => createHash('sha256').update(data).digest('hex');
const read = 'read_workspace_file', edit = 'apply_workspace_edits', run = 'run_workspace_test';
const range = path => ({path, start_line:1, end_line:1});
const before = 'one\n東京 .*\none\nlast';
const change = {path:'note.txt', sha256:sha(before), find:'東京', replace:'大阪'};
const sanitized = e => e instanceof Error && !/CANARY|session-root-/i.test(e.message);
const refused = promise => assert.rejects(promise, sanitized);

// Observe the public process boundary, including destructured child_process imports.
const gitSetup = cp.execFileSync;
const launches = [];
for (const method of ['spawn', 'spawnSync', 'exec', 'execSync', 'execFile', 'execFileSync']) {
  const original = cp[method];
  const observe = fn => function(file, argv, options) {
    launches.push(file);
    assert.ok(Array.isArray(argv) && !options?.shell && (file === process.execPath || /^git(\.exe)?$/i.test(path.basename(file))));
    assert.ok(!JSON.stringify(options?.env || process.env).includes('TOKEN_CANARY'));
    return fn.apply(this, arguments);
  };
  cp[method] = observe(original);
  if (original[promisify.custom]) cp[method][promisify.custom] = observe(promisify(original));
  test.after(() => { cp[method] = original; });
}
beforeEach(t => {
  launches.length = 0;
  const env = process.env;
  process.env = {PATH:env.PATH, SystemRoot:env.SystemRoot, TEMP:temp, TMP:temp, GITHUB_TOKEN:'TOKEN_CANARY',
    GIT_CONFIG_NOSYSTEM:'1', GIT_CONFIG_GLOBAL:'/dev/null'};
  t.after(() => { process.env = env; });
  t.mock.method(require('node:net').Socket.prototype, 'connect', () => assert.fail('offline'));
});
const {create} = require('./workspace-session');

function fixture(t, options = {}) {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(temp, 'session-root-')));
  t.after(() => fs.rmSync(base, {recursive:true, force:true}));
  const root = path.join(base, 'repo'), file = name => path.join(root, name);
  function put(name, data = 'CANARY .*') {
    fs.mkdirSync(path.dirname(file(name)), {recursive:true});
    fs.writeFileSync(file(name), data);
  }
  put('note.txt', before);
  const approvals = [], controller = new AbortController();
  const session = () => create({root, allowed:() => true, isDirty:() => false, ...options,
    approve:async request => { approvals.push(request); return options.approve ? options.approve(request) : true; }});
  const current = session();
  const call = (name, args) => current.perform(name, args, controller.signal);
  const ok = async (name, args) => checked(await call(name, args));
  return {root, file, put, approvals, controller, session, call, ok, ids:current.testIds};
}
function checked(result) {
  assert.equal(result.status, 'ok');
  return result;
}

test('direct listing, inclusive lines, whole digest and literal recursive search exclude unsafe files', async t => {
  const {file, put, call, ok, ids} = fixture(t);
  assert.deepEqual(ids, []);
  put('src/a.txt', 'first\nmatch .*');
  put('.gitignore', 'ignored/\n');
  const blocked = ['../outside.txt', '.hidden', '.env', 'private.key', 'credentials.json',
    'ignored/a.txt', 'node_modules/a.txt', 'build/a.txt', '../external/a.txt'];
  blocked.forEach(name => put(name));
  put('binary.dat', '\0CANARY .*');
  fs.linkSync(file('../outside.txt'), file('hard.txt'));
  fs.symlinkSync(file('../external'), file('alias'), process.platform === 'win32' ? 'junction' : 'dir');
  try {
    fs.symlinkSync(file('../outside.txt'), file('soft.txt'), 'file');
    blocked.push('soft.txt');
  } catch (e) { if (e.code !== 'EPERM') throw e; t.diagnostic('File symlinks unavailable'); }
  for (const name of [...blocked, 'binary.dat', 'alias/a.txt', 'hard.txt', file('note.txt').replaceAll('\\', '/')])
    await refused(call(read, range(name)));
  assert.deepEqual((await ok('list_workspace_files', {path:'.'})).entries.sort(), ['note.txt', 'src']);
  const result = await ok(read, {path:'note.txt', start_line:2, end_line:3});
  assert.equal(result.text, '東京 .*\none');
  assert.equal(result.sha256, sha(before));
  const {matches} = await ok('search_workspace', {query:'.*'});
  assert.deepEqual(matches.sort((a,b) => a.path.localeCompare(b.path)), [
    {path:'note.txt', line:2, text:'東京 .*'}, {path:'src/a.txt', line:2, text:'match .*'}]);
});

test('guard failures and malformed calls fail closed, large results are bounded or refused', async t => {
  let allowed = false;
  const {put, call, controller, approvals} = fixture(t, {allowed:() => allowed});
  await refused(call(read, range('note.txt')));
  allowed = true;
  await refused(call('unknown_CANARY', {}));
  await refused(call(read, {...range('note.txt'), start_line:0}));
  for (let i = 0; i < 2048; i++) put('many/' + i + '.txt', 'small');
  put('big.txt', 'x'.repeat(4 * 1024 * 1024));
  for (const [name, args, field, size] of [[read, range('big.txt'), 'text', 4194304],
    ['list_workspace_files', {path:'many'}, 'entries', 2048]]) {
    await call(name, args).then(r => assert.ok(checked(r)[field].length < size), e => assert.ok(sanitized(e)));
  }
  controller.abort();
  await refused(call(read, range('note.txt')));
  assert.deepEqual(approvals, []);
  assert.deepEqual(launches, []);
});

test('only an exact unique edit with a local read and full approval changes bytes', async t => {
  const {file, call, ok, session, approvals, controller} = fixture(t);
  await ok(read, range(change.path));
  await refused(session().perform(edit, change, controller.signal));
  for (const patch of [{path:'missing.txt'}, {sha256:sha('other')}, {find:'absent'}, {find:'one'}])
    await refused(call(edit, {...change, ...patch}));
  assert.equal(fs.existsSync(file('missing.txt')), false);
  const after = before.replace(change.find, change.replace);
  assert.equal((await ok(edit, change)).sha256, sha(after));
  assert.deepEqual(approvals, [{kind:'edit', path:change.path, before, after}]);
  assert.equal(fs.readFileSync(file(change.path), 'utf8'), after);
});

for (const event of ['deny', 'abort', 'revoke', 'dirty', 'swap', 'rewrite']) {
  test('edit rechecks after approval: ' + event, async t => {
    let allowed = true, dirty;
    const {file, put, ok, call, controller, approvals} = fixture(t, {
      allowed:() => allowed, isDirty:p => p === dirty,
      approve:async () => {
        if (event === 'abort') controller.abort();
        if (event === 'revoke') allowed = false;
        if (event === 'dirty') dirty = file(change.path);
        if (event === 'rewrite') put(change.path, 'latest');
        if (event === 'swap') {
          put('../outside.txt', before);
          fs.unlinkSync(file(change.path));
          fs.linkSync(file('../outside.txt'), file(change.path));
        }
        return event !== 'deny';
      }
    });
    await ok(read, range(change.path));
    await refused(call(edit, change));
    assert.equal(approvals.length, 1);
    assert.equal(fs.readFileSync(file(change.path), 'utf8'), event === 'rewrite' ? 'latest' : before);
    if (event === 'swap') assert.equal(fs.readFileSync(file('../outside.txt'), 'utf8'), before);
  });
}

test('Git scopes output and disables external diff and textconv', async t => {
  const {root, file, put, ok, call} = fixture(t);
  const git = (...args) => gitSetup('git', args, {cwd:root, windowsHide:true});
  git('init', '-q');
  put('.env', 'CANARY');
  put('.gitattributes', 'note.txt diff=trap\n');
  git('add', '.');
  git('-c', 'user.name=Fixture', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'baseline');
  for (const key of ['diff.external', 'diff.trap.command', 'diff.trap.textconv'])
    git('config', key, 'echo CANARY > invoked; echo CANARY');
  put('note.txt', 'updated\n');
  put('.env', 'changed CANARY');
  for (const [operation, pattern] of [['status', /note\.txt/], ['diff', /\+updated/], ['log', /baseline/]]) {
    const result = await ok('git_workspace', {operation, path:operation === 'status' ? '.' : 'note.txt'});
    assert.match(result.text, pattern);
    assert.doesNotMatch(JSON.stringify(result), /CANARY|\.env/);
  }
  assert.equal(fs.existsSync(file('invoked')), false);
  assert.ok(launches.length > 0);
  for (const [operation, path] of [['diff','.'], ['diff',':(glob)**'], ['reset','.']])
    await refused(call('git_workspace', {operation, path}));
});

for (const exitCode of [0, 7]) test('fixed smoke command requires approval, exit ' + exitCode, async t => {
  const smoke = {executable:process.execPath, args:['-e', `console.log("CANARY");process.exit(${exitCode})`]};
  let consent = false;
  const {ids, approvals, call, ok} = fixture(t, {tests:{smoke}, approve:async () => consent});
  assert.deepEqual(ids, ['smoke']);
  const args = {test_id:'smoke'};
  await refused(call(run, args));
  consent = true;
  await refused(call(run, {test_id:'unknown'}));
  await refused(call(run, {...args, args:['-v']}));
  assert.deepEqual(launches, []);
  assert.deepEqual(await ok(run, args), {status:'ok', passed:exitCode === 0, exitCode});
  assert.deepEqual(approvals, Array(2).fill({kind:'test', ...args, ...smoke}));
  assert.deepEqual(launches, [process.execPath]);
});

test('missing Git metadata allows another inspection without command execution',async t=>{
  const {call,put}=fixture(t,{enableInspection:true});
  const status={operation:'status',path:'.'};
  assert.deepEqual(await call('git_workspace',status),
    {status:'ok',text:'Git metadata unavailable in selected folder.'});
  const result=await call('inspect_environment',{names:['node']});
  assert.equal(result.programs[0].name,'node');
  await refused(call('run_command',{executable:'node',args:['--version']}));
  put('.git','invalid');
  await refused(call('git_workspace',status));
});
