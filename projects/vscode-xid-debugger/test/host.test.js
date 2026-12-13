'use strict';

// Manual VS Code --extensionTestsPath entry. Keep discovery side-effect free.
exports.run = async function run() {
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
    const {development, snapshot} = await extension.activate();
    stage = 'connect';
    require.resolve(extension.extensionPath + '/foundry-adapter.js');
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
    const pending = development.controller.run({mode: 'normal', model,
      prompt: '進捗を確認してください。', images: [{mediaType: 'image/png', data}]});
    let requestId;
    while (timer) {
      const current = snapshot();
      if (!current.busy) break;
      const turn = current.turns.at(-1);
      const execution = current.executions.find(e => e.id === turn.requestId);
      if (turn.status === 'running' && execution.nodes.some(n => n.parentId && n.state === 'Running')) {
        requestId = turn.requestId;
        break;
      }
      await Promise.race([pending, delay(5)]);
    }
    await pending;
    assert(timer && requestId && /^[a-f0-9-]{36}$/.test(requestId));
    stage = 'fixture';
    const final = snapshot();
    assert(final.turns.at(-1).requestId === requestId && final.status === 'result_available');
    assert(/\bfixture\b/i.test(final.result));
    console.log(`XREFKIT_HOST_OK stages=webview,progress,fixture requestId=${requestId}`);
  }
};
