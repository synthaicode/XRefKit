'use strict';

const terminal = new Set(['Completed', 'Failed', 'Cancelled', 'Unknown']);
const states = new Set([
  'Pending', 'Running', 'Waiting', 'AwaitingDecision', 'Paused', ...terminal,
]);

const reasons = new Map([
  ['利用者の結果送信承認待ち', 'share'],
  ['利用者のコマンド実行承認待ち', 'command'],
  ['利用者の編集承認待ち', 'edit'],
  ['利用者のテスト実行承認待ち', 'test'],
  ['利用者のプレビュー確認待ち', 'preview'],
]);

const uuidV4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function project(run, now) {
  if (run?.mode !== 'normal') return null;

  const { id: requestId, createdAt: startedAt, nodes, events } = run;
  if (typeof requestId !== 'string' || requestId.length !== 36 ||
      !uuidV4.test(requestId) || !Array.isArray(nodes) ||
      !Array.isArray(events) || !Number.isSafeInteger(startedAt) ||
      !Number.isSafeInteger(now) || now < startedAt) return null;

  const inRange = (at, min = startedAt, max = now) =>
    Number.isSafeInteger(at) && at >= min && at <= max;

  let root;
  let childAwaitsDecision = false;
  for (const node of nodes) {
    if (!node || !states.has(node.state)) return null;
    if (node.id === requestId) {
      if (root) return null;
      root = node;
    } else if (node.state === 'AwaitingDecision') {
      childAwaitsDecision = true;
    }
  }
  if (!root) return null;

  const endedAt = root.endedAt ?? null;
  const stopRequestedAt = run.stopRequestedAt ?? null;
  const closed = terminal.has(root.state);
  if (closed !== (endedAt !== null) ||
      (endedAt !== null && !inRange(endedAt)) ||
      (root.startedAt != null && !inRange(root.startedAt, startedAt, endedAt ?? now)) ||
      (stopRequestedAt !== null && !inRange(stopRequestedAt, startedAt, endedAt ?? now))) {
    return null;
  }

  const waits = [];
  let previousAt = startedAt;
  for (const event of events) {
    if (!event || !states.has(event.state) ||
        !inRange(event.observedAt, previousAt)) return null;

    previousAt = event.observedAt;
    if (event.state === 'AwaitingDecision') {
      if (closed && previousAt > endedAt) return null;
      if (waits.length === 10) waits.shift();
      waits.push({ at: previousAt, reason: reasons.get(event.reason) ?? 'decision' });
    }
  }

  const state = !closed && childAwaitsDecision ? 'AwaitingDecision' : root.state;
  return { requestId, state, startedAt, updatedAt: now, endedAt, stopRequestedAt, waits };
}

module.exports = { project };
