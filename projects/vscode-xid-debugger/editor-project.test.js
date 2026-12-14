'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { project } = require('./editor-project');

const id = '123e4567-e89b-42d3-a456-426614174000';
const start = 1_735_689_600_000;
const now = start + 100;

function run(state = 'Running', rootFields = {}, runFields = {}) {
  return {
    id,
    mode: 'normal',
    createdAt: start,
    nodes: [{ id, state, ...rootFields }],
    events: [],
    ...runFields,
  };
}

test('完了・停止要求中・停止済み・失敗・結果不明を区別する', () => {
  const end = start + 80;
  const stop = start + 50;

  for (const [state, endedAt, stopRequestedAt] of [
    ['Completed', end, null],
    ['Running', null, stop],
    ['Cancelled', end, stop],
    ['Failed', end, null],
    ['Unknown', end, null],
  ]) {
    const input = run(state, { endedAt }, { stopRequestedAt });
    assert.deepEqual(project(input, now), {
      requestId: id,
      state,
      startedAt: start,
      updatedAt: now,
      endedAt,
      stopRequestedAt,
      waits: [],
    });
  }
});

test('子の承認待ちを反映し、理由を定型コードに変換して自由文を残さない', () => {
  const input = run('Running', { title: '認証処理の修正' }, {
    prompt: '設定ファイルを編集してください',
    events: [
      {
        state: 'AwaitingDecision',
        observedAt: start + 10,
        reason: '利用者の編集承認待ち',
        message: '設定ファイルの変更案を確認してください',
      },
      {
        state: 'AwaitingDecision',
        observedAt: start + 20,
        reason: '社内チケットの対応方針を確認してください',
      },
    ],
  });
  input.nodes.push({
    id: 'edit-step',
    state: 'AwaitingDecision',
    title: '社内設定の編集',
  });

  assert.deepEqual(project(input, now), {
    requestId: id,
    state: 'AwaitingDecision',
    startedAt: start,
    updatedAt: now,
    endedAt: null,
    stopRequestedAt: null,
    waits: [
      { at: start + 10, reason: 'edit' },
      { at: start + 20, reason: 'decision' },
    ],
  });

  input.nodes[0].state = 'Completed';
  input.nodes[0].endedAt = start + 80;
  assert.equal(project(input, now).state, 'Completed');
});

test('承認待ちが10件なら全件、11件なら直近10件を古い順で残す', () => {
  const events = Array.from({ length: 11 }, (_, i) => ({
    state: 'AwaitingDecision',
    observedAt: start + 2 * (i + 1),
    reason: '利用者のテスト実行承認待ち',
  }));
  const expected = events.map(({ observedAt }) => ({
    at: observedAt,
    reason: 'test',
  }));
  const input = run();
  input.events = events.slice(0, 10);
  assert.deepEqual(project(input, now).waits, expected.slice(0, 10));

  input.events.push({ state: 'Running', observedAt: start + 21 });
  assert.deepEqual(project(input, now).waits, expected.slice(0, 10));

  input.events.push(events[10]);
  assert.deepEqual(project(input, now).waits, expected.slice(1));
});

test('比較モードの実行は連携対象に含めない', () => {
  const input = run();
  assert.equal(project(input, now).state, 'Running');
  assert.equal(project({ ...input, mode: 'comparison' }, now), null);
});