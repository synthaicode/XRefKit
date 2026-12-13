'use strict';

// Manual VS Code --extensionTestsPath only. The launcher validates endpoint and deployment.
let attempted = false;
exports.run = async function run() {
  let stage = 'gate';
  try {
    const assert = require('node:assert/strict');
    const {isAbsolute} = require('node:path');
    const {readFileSync} = require('node:fs');
    const {setTimeout: delay} = require('node:timers/promises');
    const env = process.env;
    assert(!attempted && env.XREFKIT_P33_APPROVED === 'one-trial');
    attempted = true;
    assert(env.XREFKIT_AGENT_OFFLINE === undefined && env.AZURE_OPENAI_API_KEY?.trim());
    assert(isAbsolute(env.XREFKIT_AGENT_PROFILE) && isAbsolute(env.XREFKIT_AGENT_PYTHON));
    const profile = JSON.parse(readFileSync(env.XREFKIT_AGENT_PROFILE, 'utf8'));
    const model = 'azure-openai';
    assert(profile.provider === model && profile.enableLive === true);
    assert(profile.priorMicrousd === 2217234 && profile.reserveMicrousd === 1250000);
    assert(profile.maxRounds === 3);

    stage = 'activate';
    const vscode = require('vscode');
    assert(vscode.workspace.isTrusted && vscode.env.uiKind === vscode.UIKind.Desktop);
    assert(vscode.env.remoteName === undefined);
    const extension = vscode.extensions.getExtension('xrefkit-local.xrefkit-xid-debugger');
    const {development, snapshot} = await extension.activate();
    stage = 'connect';
    development.controller.setMode('normal');
    await vscode.commands.executeCommand('xrefkitDebugger.connectRuntime');
    stage = 'webview';
    const deadline = Date.now() + 60000;
    while (!(development.uiEvidence().readyCount > 0)) {
      assert(Date.now() < deadline);
      await delay(20);
    }
    const state = snapshot();
    assert(state.status === 'ready' && state.selectedContext && state.mode === 'normal');
    assert.deepEqual(state.models.map(m => m.id), [model]);

    stage = 'run';
    const data = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
    const prompt = '画像の内容を一言で説明し、進捗を記録して次の担当者に引き継ぐ際の注意点を、進捗管理のSkill本文とそこから参照される永続化の資料を順に取得して、資料のXIDを添えて日本語で要約してください。';
    const pending = development.controller.run({mode: 'normal', model, prompt, images: [{mediaType: 'image/png', data}]});
    const requestId = snapshot().turns.at(-1)?.requestId;
    await pending;
    stage = 'result';
    assert.match(requestId, /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/);
    const final = snapshot();
    const turn = final.turns.at(-1);
    assert(turn.requestId === requestId && turn.status === 'result_available');
    assert(final.status === 'result_available' && final.result === turn.text);
    assert.match(final.result, /\b62A9D4E7B103\b/);
    stage = 'linkage';
    const execution = final.executions.find(e => e.id === requestId);
    const stages = execution.nodes.filter(n => n.parentId === requestId && n.state === 'Completed').map(n => n.name);
    const skill = stages.indexOf('runtime · get_skill');
    assert(skill >= 0 && stages.indexOf('runtime · get_document_by_xid') > skill);
    console.log(`P33_HOST_OK stages=webview,get_skill,get_document_by_xid,result_available requestId=${requestId}`);
  } catch {
    throw new Error(`P33_HOST_FAILED stage=${stage}`);
  }
};
