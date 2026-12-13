'use strict';

const {test, beforeEach} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const Module = require('node:module');
const cp = require('node:child_process');
const {EventEmitter, once} = require('node:events');
const {PassThrough} = require('node:stream');
const {createHash} = require('node:crypto');
const {setImmediate: tick} = require('node:timers/promises');
const {Controller} = require('./controller');
const {readImages} = require('./clipboard-images');

const provider = 'azure-openai';
const prompt = '進捗を確認 P26_PRIVATE';
const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
const jpeg = Buffer.from('ffd8ffdb004300' + '01'.repeat(64) + 'ffc0000b080001000101011100' +
  'ffc400260001' + '00'.repeat(16) + '1001' + '00'.repeat(16) + 'ffda0008010100003f003fffd9', 'hex').toString('base64');
const images = () => [{mediaType:'image/png', data:png}, {mediaType:'image/jpeg', data:jpeg}];
const sha = data => createHash('sha256').update(data).digest('hex');
const line = event => JSON.stringify(event) + '\n';

beforeEach(t => {
  const cwd = process.cwd(), env = process.env;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'P26 agent '));
  const python = path.join(dir, 'python.exe'), profile = path.join(dir, 'agent profile.json');
  t.config = {python, profile, provider, offline:true};
  t.profile = {provider, endpoint:'https://example-test.services.ai.azure.com/openai/v1',
    deployment:'test-deployment', skills:['work_progress_coordination'], root:path.resolve(__dirname,'../..'),
    ledger:path.join(dir,'usage.sqlite'), priorMicrousd:0, reserveMicrousd:3000000, maxRounds:3, enableLive:true};
  fs.writeFileSync(profile, JSON.stringify(t.profile));
  fs.writeFileSync(python, '');
  process.env = {HOME:dir, USERPROFILE:dir, TMPDIR:dir, TMP:dir, TEMP:dir, PYTHONDONTWRITEBYTECODE:'1',
    XREFKIT_AGENT_PROFILE:profile, XREFKIT_AGENT_PYTHON:python, XREFKIT_AGENT_OFFLINE:'1'};
  process.chdir(dir);
  const unexpected = [];
  t.after(() => {
    process.chdir(cwd);
    process.env = env;
    fs.rmSync(dir, {recursive:true, force:true});
    assert.deepEqual(unexpected, []);
  });
  for (const [target, names] of [
    [cp, ['exec','execSync','execFile','execFileSync','fork','spawnSync']],
    [require('node:net').Socket.prototype, ['connect']],
    [require('node:dns'), ['lookup','resolve']],
    [require('node:dns/promises'), ['lookup','resolve']],
  ]) for (const name of names) t.mock.method(target, name, () => {
    unexpected.push(name);
    throw Error('Unexpected ' + name);
  });
  t.launches = [];
  t.mock.method(cp, 'spawn', (file, args, options) => {
    if (!t.child || t.launches.length) {
      unexpected.push('spawn');
      throw Error('Unexpected spawn');
    }
    t.launches.push({file, args, options});
    return t.child;
  });
  for (const name of ['./extension','./foundry-adapter']) delete require.cache[path.join(__dirname,name+'.js')];
});

function activate(t) {
  const commands = {}, errors = [], legacy = [], configs = [];
  const override = {python:'evil.exe', endpoint:'https://other.invalid'};
  const vscode = {
    UIKind:{Desktop:1, Web:2}, ExtensionMode:{Test:3, Development:2}, ViewColumn:{One:1},
    env:{uiKind:1}, workspace:{isTrusted:true, textDocuments:[],
      getConfiguration:() => ({inspect:() => ({workspaceValue:override}), get:() => override})},
    commands:{registerCommand:(name, fn) => { commands[name] = fn; }},
    window:{createOutputChannel:() => ({appendLine(){}}), showErrorMessage:e => errors.push(e),
      createWebviewPanel:() => ({onDidDispose(){}, dispose(){}, reveal(){},
        webview:{onDidReceiveMessage(){}, postMessage(){}}})}
  };
  const bridge = {
    userConfig() { legacy.push('userConfig'); return {corePython:'legacy',runLog:'log',bindingRequest:'binding'}; },
    create() { legacy.push('create'); return {hello:() => ({version:1,
      capabilities:['raw-input','cancel','capture','no-autonomous-tools']}),
      models:() => [{id:'legacy',label:'legacy'}]}; }
  };
  const load = Module._load;
  t.mock.method(Module, '_load', function(name, ...args) {
    if (name === 'vscode') return vscode;
    if (name === './runtime-adapter') return bridge;
    if (name === './foundry-adapter') return {create(config) {
      configs.push(config);
      return load.call(Module, name, ...args).create(config);
    }};
    return load.call(this, name, ...args);
  });
  const api = require('./extension').activate({extensionMode:3, subscriptions:[]});
  const controller = api.development.controller;
  t.mock.method(controller, 'linkRun', async () => { legacy.push('linkRun'); });
  t.after(() => controller.dispose());
  return {vscode, errors, legacy, configs, controller, connect:commands['xrefkitDebugger.connectRuntime']};
}

test('trusted desktop uses only the user profile and Python', async t => {
  const {connect, errors, legacy, configs, controller} = activate(t);
  await connect();
  assert.deepEqual(errors, []);
  assert.deepEqual(configs, [t.config]);
  assert.deepEqual(legacy, []);
  assert.equal(controller.snapshot().status, 'ready');
});

test('live Foundry connects with comparison selected', async t => {
  delete process.env.XREFKIT_AGENT_OFFLINE;
  const {connect, errors, legacy, controller} = activate(t);
  controller.setMode('comparison');
  await connect();
  assert.deepEqual(errors, []);
  assert.deepEqual(legacy, []);
  assert.equal(controller.snapshot().status, 'ready');
  assert.equal(controller.snapshot().mode, 'comparison');
  assert.deepEqual(controller.snapshot().models.map(m=>m.id), [provider]);
});

test('absent profile retains legacy run binding', async t => {
  delete process.env.XREFKIT_AGENT_PROFILE;
  const {connect, errors, legacy, configs} = activate(t);
  await connect();
  assert.deepEqual(errors, []);
  assert.deepEqual(configs, []);
  assert.deepEqual(legacy, ['userConfig','linkRun','create']);
});

for (const [name, change] of Object.entries({
  untrusted:({vscode}) => { vscode.workspace.isTrusted = false; },
  remote:({vscode}) => { vscode.env.remoteName = 'ssh-remote'; },
  web:({vscode}) => { vscode.env.uiKind = vscode.UIKind.Web; },
  'relative profile':() => { process.env.XREFKIT_AGENT_PROFILE = 'agent profile.json'; },
  'relative Python':() => { process.env.XREFKIT_AGENT_PYTHON = 'python.exe'; },
  unreadable:(_, t) => fs.unlinkSync(t.config.profile),
  provider:(_, t) => fs.writeFileSync(t.config.profile, JSON.stringify({...t.profile,provider:'openai'})),
})) test('rejects ' + name + ' without fallback', async t => {
  const route = activate(t);
  change(route, t);
  await route.connect();
  assert.ok(route.errors.length);
  assert.deepEqual(route.legacy, []);
  assert.equal(route.controller.snapshot().status, 'disconnected');
});

async function session(t, offline = true) {
  if (!offline) delete process.env.XREFKIT_AGENT_OFFLINE;
  process.env.AZURE_OPENAI_API_KEY = 'KEY_CANARY_26';
  const child = t.child = Object.assign(new EventEmitter(), {
    stdin:new PassThrough(), stdout:new PassThrough(), stderr:new PassThrough(), kill:t.mock.fn(() => true)
  });
  const chunks = [], logs = [], traces = [], events = [];
  child.stdin.on('data', chunk => chunks.push(chunk));
  const adapter = require('./foundry-adapter').create({...t.config, offline});
  const controller = new Controller({log:msg => logs.push(msg)});
  t.after(() => controller.dispose());
  const observed = Object.create(adapter);
  let request;
  Object.defineProperty(observed, 'run', {value(input, hooks) {
    request = input;
    return adapter.run(input, {...hooks,
      trace:e => { traces.push(e); return hooks.trace(e); },
      emit:e => { events.push(e); return hooks.emit(e); }});
  }});
  await controller.connect(observed);
  controller.setAgents(Buffer.from('AGENTS_CANARY'));
  controller.setMode('normal');
  const state = controller.snapshot();
  assert.ok(state.selectedContext && !state.workspaceTools && !state.responseRecovery);
  assert.deepEqual(state.models.map(m => m.id), [provider]);
  async function start() {
    const written = once(child.stdin, 'finish', {signal:AbortSignal.timeout(2000)});
    const done = controller.run({prompt, model:provider, mode:'normal', images:images()});
    await Promise.race([written, done]);
    assert.equal(t.launches.length, 1);
    const [{file,args,options}] = t.launches;
    assert.equal(file, t.config.python);
    assert.ok(!options.shell);
    assert.ok(args.some(a => path.isAbsolute(a) && path.basename(a) === 'agent.py'));
    assert.ok(args.includes('--config'));
    assert.equal(args[args.indexOf('--config') + 1], t.config.profile);
    assert.equal(args.includes('--offline'), offline);
    if (offline) assert.equal((options.env ?? process.env).AZURE_OPENAI_API_KEY, undefined);
    assert.ok(child.stdin.writableFinished);
    const wire = Buffer.concat(chunks).toString('utf8');
    assert.match(wire, /^[^\r\n]+\r?\n$/);
    const {requestId} = request;
    assert.ok(requestId);
    assert.deepEqual(JSON.parse(wire), {requestId, model:provider, prompt, images:images()});
    assert.doesNotMatch(JSON.stringify(request), /AGENTS_CANARY/);
    const result = {type:'result', requestId, text:'[fixture] 確認済み', fixture:true};
    const progress = {type:'progress', requestId, stage:'get_skill', timestamp:'2026-12-13T01:02:03Z', actor:'runtime'};
    async function close(code = 0) {
      child.stdout.end();
      child.stderr.end();
      await tick();
      child.emit('close', code);
      await done;
      assert.equal(t.launches.length, 1);
      const snapshot = controller.snapshot();
      const evidence = JSON.stringify([traces,events,logs,snapshot.captures,snapshot.executions,snapshot.turns]);
      for (const value of [png,jpeg,'KEY_CANARY_26','data:image/']) assert.ok(!evidence.includes(value));
      assert.doesNotMatch(evidence, /"providerStatus":"completed"|"costMicrousd":\d|"contextTrace":/);
      return snapshot;
    }
    return {request, result, progress, close};
  }
  return {controller, child, start, traces, events};
}

for (const terminal of ['result','held']) test('streams progress before ' + terminal, {timeout:3000}, async t => {
  const {controller, child, start, traces, events} = await session(t);
  const {request, progress, result, close} = await start();
  const {requestId} = request;
  child.stdout.write(line(progress));
  await tick();
  const visible = controller.chatSnapshot();
  assert.ok(visible.busy);
  assert.equal(visible.result, '');
  assert.ok(traces.some(e => e.type === 'execution.span'));
  assert.match(JSON.stringify(visible.executions.find(run => run.id === requestId).nodes), /get_skill/);
  const sent = events.filter(e => e.type === 'sent');
  assert.equal(sent.length, 1);
  assert.equal(sent[0].requestId, requestId);
  assert.equal(sent[0].sha256, sha(JSON.stringify(request)));

  if (terminal === 'result') {
    const bytes = Buffer.from(line(result));
    const split = bytes.indexOf('確') + 1;
    child.stdout.write(bytes.subarray(0, split));
    child.stdout.write(bytes.subarray(split));
    const state = await close();
    assert.equal(state.status, 'result_available');
    assert.equal(state.result, result.text);
  } else {
    const hold = {type:'held', requestId, reason:'budget_exceeded',
      actor:'budget_guard', timestamp:'2026-12-13T01:02:04Z'};
    child.stdout.write(line(hold));
    const state = await close();
    assert.equal(state.result, '');
    assert.notEqual(state.status, 'result_available');
    const shown = controller.chatSnapshot();
    const turn = shown.turns.find(t => t.requestId === requestId);
    const run = shown.executions.find(r => r.id === requestId);
    assert.ok([turn, ...run.nodes, ...run.events].some(item => {
      const detail = JSON.stringify(item);
      return detail.includes(hold.reason) && detail.includes(hold.actor);
    }), 'the same hold must show its reason and actor');
  }
});

for (const [name, output] of Object.entries({
  'wrong request':r => line({...r,requestId:'wrong'}),
  'malformed JSON':r => '{\n' + line(r),
  'missing terminal':() => '',
  'duplicate terminals':r => line(r) + line(r),
  'spawn error':null
})) test('no success or retry on ' + name, {timeout:3000}, async t => {
  const {child, start} = await session(t);
  const {progress, result, close} = await start();
  if (output) child.stdout.write(line(progress) + output(result));
  else child.emit('error', Error('spawn failed'));
  const state = await close(output ? 0 : -1);
  assert.notEqual(state.status, 'result_available');
  assert.equal(state.result, '');
  assert.equal(state.turns[0].text, '');
});

test('live comparison sends only user text and images and preserves mode', {timeout:3000}, async t => {
  const {controller, child, traces, events} = await session(t, false);
  controller.setMode('comparison');
  const chunks = [];
  child.stdin.on('data', chunk => chunks.push(chunk));
  const done = controller.run({prompt, model:provider, mode:'comparison', images:images()});
  await Promise.race([done, tick()]);
  assert.equal(t.launches.length, 1);
  const [{args}] = t.launches;
  assert.ok(args.includes('--comparison') && !args.includes('--workspace'));
  const wire = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  const {requestId} = wire;
  assert.ok(requestId);
  assert.deepEqual(wire, {requestId, model:provider, prompt, images:images()});
  child.stdout.end(line({type:'result', requestId, text:'comparison reply'}));
  child.emit('close', 0);
  await done;
  const state = controller.snapshot();
  assert.equal(state.status, 'result_available');
  assert.equal(state.mode, 'comparison');
  assert.equal(state.result, 'comparison reply');
  assert.equal(state.turns[0].requestId, requestId);
  assert.doesNotMatch(JSON.stringify([traces, events]), /AGENTS_CANARY|KEY_CANARY_26|data:image/);
});

test('mocked live local cancellation leaves outcome unknown', {timeout:3000}, async t => {
  const {controller, child, start} = await session(t, false);
  const {progress, result, close} = await start();
  child.stdout.write(line(progress));
  await tick();
  controller.cancel();
  assert.ok(child.kill.mock.callCount());
  child.stdout.write(line(result));
  const state = await close();
  assert.equal(state.result, '');
  const run = state.executions.find(r => r.id === result.requestId);
  assert.equal(run.nodes.find(n => n.id === run.id).state, 'Unknown');
});

test('PNG and JPEG retain bytes and metadata, invalid input never launches Python', async t => {
  const {controller} = await session(t);
  const limits = controller.snapshot().imageInput;
  const metadata = images().map(({mediaType,data}) => {
    const bytes = Buffer.from(data,'base64');
    return {mediaType, bytes:bytes.length, width:1, height:1, sha256:sha(bytes)};
  });
  assert.deepEqual(readImages(images(), limits, 'normal', provider), {images:images(), metadata});
  const oversized = Buffer.from(png,'base64');
  const large = Buffer.concat([oversized.subarray(0,-12), Buffer.alloc(limits.maxBytes), oversized.subarray(-12)]);
  for (const [model, input] of [
    ['gpt-6.2-sol', images()],
    [provider, images().concat(images())],
    [provider, [{mediaType:'image/png',data:jpeg}]],
    [provider, [{mediaType:'image/png',data:large.toString('base64')}]]
  ]) {
    assert.throws(() => readImages(input, limits, 'normal', model));
    await assert.rejects(controller.run({prompt,model,mode:'normal',images:input}));
  }
  assert.deepEqual(t.launches, []);
});

test('legacy image capability remains scoped to its own model', () => {
  const limits = {model:'gpt-6.2-sol', maxBytes:49152, maxSide:1024, maxCount:3};
  assert.deepEqual(readImages(images(), limits, 'normal', limits.model).images, images());
  assert.throws(() => readImages(images(), limits, 'normal', provider));
});
