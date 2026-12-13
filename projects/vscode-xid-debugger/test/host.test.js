'use strict';

// Manual VS Code --extensionTestsPath entry. Keep discovery side-effect free.
exports.run = async function run() {
  const cp = require('node:child_process');
  const originalSpawn = cp.spawn;
  let stage = 'offline';
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('timeout')), 60000);
  });
  try {
    await Promise.race([smoke(), timeout]);
  } catch {
    throw new Error(`XREFKIT_HOST_FAILED stage=${stage}`);
  } finally {
    cp.spawn = originalSpawn;
    clearTimeout(timer);
    timer = null;
  }

  async function smoke() {
    const assert = require('node:assert/strict');
    const {isAbsolute} = require('node:path');
    const {readFileSync} = require('node:fs');
    const {setTimeout: delay} = require('node:timers/promises');
    const env = process.env;
    assert(env.XREFKIT_AGENT_OFFLINE === '1' && !env.AZURE_OPENAI_API_KEY);
    assert(isAbsolute(env.XREFKIT_AGENT_PROFILE) && isAbsolute(env.XREFKIT_AGENT_PYTHON));
    const profile = JSON.parse(readFileSync(env.XREFKIT_AGENT_PROFILE, 'utf8'));
    const model = 'azure-openai';
    assert(profile.enableLive === false && profile.provider === model);

    stage = 'activate';
    const vscode = require('vscode');
    const extension = vscode.extensions.getExtension('xrefkit-local.xrefkit-xid-debugger');
    assert.ok(!extension.isActive);
    const adapter = require.resolve(extension.extensionPath + '/foundry-adapter.js');
    assert.ok(!require.cache[adapter]);
    const {EventEmitter, once} = require('node:events');
    const {PassThrough} = require('node:stream');
    const child = Object.assign(new EventEmitter(), {
      stdin:new PassThrough(), stdout:new PassThrough(), stderr:new PassThrough(), kill:() => true
    });
    let launches = 0, wire = '';
    child.stdin.setEncoding('utf8').on('data', chunk => { wire += chunk; });
    cp.spawn = (file, args, options) => {
      assert.equal(++launches, 1);
      assert.equal(stage, 'progress');
      assert.equal(file, env.XREFKIT_AGENT_PYTHON);
      assert.ok(!options?.shell && args.includes('--offline'));
      assert.ok(args.includes('--config'));
      assert.equal(args[args.indexOf('--config') + 1], env.XREFKIT_AGENT_PROFILE);
      return child;
    };
    const {development, snapshot} = await extension.activate();
    if (!timer) return;
    stage = 'connect';
    development.controller.setMode('normal');
    await vscode.commands.executeCommand('xrefkitDebugger.connectRuntime');
    const state = snapshot();
    assert(state.status === 'ready' && state.selectedContext);
    assert.deepEqual(state.models.map(m => m.id), [model]);
    stage = 'webview';
    while (timer && !(development.uiEvidence().readyCount > 0)) await delay(20);
    if (!timer) return;

    stage = 'progress';
    const data = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
    const written = once(child.stdin, 'finish');
    const pending = development.controller.run({mode: 'normal', model,
      prompt: '進捗を確認してください。', images: [{mediaType: 'image/png', data}]});
    await Promise.race([written, pending]);
    if (!timer) return;
    assert.ok(child.stdin.writableFinished);
    const {requestId} = JSON.parse(wire);
    assert.match(requestId, /^[a-f0-9-]{36}$/);
    child.stdout.write(JSON.stringify({type:'progress', requestId, stage:'get_skill',
      actor:'runtime', timestamp:'2026-12-13T01:02:03Z'}) + '\n');
    function running() {
      const current = snapshot();
      const turn = current.turns.at(-1);
      const execution = current.executions.find(e => e.id === requestId);
      return current.busy && turn?.requestId === requestId && turn.status === 'running' &&
        execution?.nodes.some(n => n.parentId && n.state === 'Running' && JSON.stringify(n).includes('get_skill'));
    }
    while (timer && !running()) {
      assert.ok(snapshot().busy);
      await Promise.race([pending, delay(10)]);
    }
    if (!timer) return;
    stage = 'fixture';
    const text = '[fixture] 確認済み';
    child.stdout.end(JSON.stringify({type:'result', requestId, text, fixture:true}) + '\n');
    child.stderr.end();
    await delay(0);
    child.emit('close', 0);
    await pending;
    if (!timer) return;
    assert.equal(launches, 1);
    const final = snapshot();
    assert(final.turns.at(-1).requestId === requestId && final.status === 'result_available');
    assert.equal(final.result, text);
    console.log(`XREFKIT_HOST_OK stages=webview,progress,fixture requestId=${requestId}`);
  }
};
