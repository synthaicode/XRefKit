'use strict';

const {randomUUID} = require('node:crypto');

const STATES = new Set(['Pending', 'Running', 'Waiting', 'AwaitingDecision', 'Paused',
  'Completed', 'Failed', 'Cancelled', 'Unknown']);
const CLOSED = new Set(['Completed', 'Failed', 'Cancelled', 'Unknown']);
const KINDS = new Set(['agent', 'api', 'tool', 'retry']);
const isId = value => typeof value === 'string' && /^[a-zA-Z0-9_.:-]{1,200}$/.test(value);
const plain = (value, max = 500) => typeof value === 'string' ? value.trim().slice(0, max) : '';
const integer = value => Number.isSafeInteger(value) && value >= 0 ? value : null;

class ExecutionState {
  constructor(clock = Date.now) {
    this.clock = clock;
    this.runs = new Map();
  }

  begin(id, text, mode, model) {
    const observedAt = this.clock();
    const goalText = Array.from(text.trim());
    const root = {id, parentId: null, taskId: id, kind: 'agent', name: '親エージェント',
      purpose: '利用者の依頼を実行', state: 'Pending', startedAt: null, endedAt: null};
    const run = {id, model, mode, goal: goalText.slice(0, 160).join(''), goalTruncated: goalText.length > 160,
      goalSource: 'user', completionCondition: '', currentWork: '実行準備', createdAt: observedAt,
      nodes: new Map([[id, root]]), events: [], decision: null, decisions: [], stopRequestedAt: null,
      attachment: null};
    this.runs.set(id, run);
    if (this.runs.size > 24) this.runs.delete(this.runs.keys().next().value);
    this.event(run, root, 'Pending', '', observedAt);
  }

  event(run, node, state, reason, observedAt = this.clock()) {
    if (run.events.length === 500) run.events.shift();
    run.events.push({id: randomUUID(), nodeId: node.id, taskId: node.taskId, state, reason, observedAt});
  }

  trace(id, event) {
    const run = this.runs.get(id);
    if (!run || !event || typeof event !== 'object') return false;
    if (event.type === 'execution.goal') {
      if (plain(event.goal)) {run.goal = plain(event.goal); run.goalTruncated = false; run.goalSource = 'harness';}
      if (plain(event.purpose)) run.nodes.get(id).purpose = plain(event.purpose);
      if (plain(event.completionCondition)) run.completionCondition = plain(event.completionCondition);
      if (plain(event.currentWork)) run.currentWork = plain(event.currentWork);
      return true;
    }
    if (event.type === 'execution.attachment') {
      if (typeof event.name !== 'string' || !/^[\w.-]{1,120}$/.test(event.name) ||
          !Number.isSafeInteger(event.bytes) || event.bytes < 1 || !/^[a-f0-9]{64}$/.test(event.sha256)) return false;
      run.attachment = {name: event.name, bytes: event.bytes, sha256: event.sha256};
      return true;
    }
    if (event.type !== 'execution.span' || !isId(event.nodeId) || event.nodeId === id ||
        !KINDS.has(event.kind) || !STATES.has(event.state)) return false;
    const parentId = event.parentId ?? id;
    if (parentId === event.nodeId || !run.nodes.has(parentId)) return false;
    let node = run.nodes.get(event.nodeId);
    if (node && (node.parentId !== parentId || node.kind !== event.kind ||
      (CLOSED.has(node.state) && node.state !== event.state))) return false;
    if (!node) {
      if (run.nodes.size >= 150 || !plain(event.name)) return false;
      node = {id: event.nodeId, parentId, taskId: isId(event.taskId) ? event.taskId : event.nodeId,
        kind: event.kind, name: plain(event.name, 120), purpose: plain(event.purpose),
        state: 'Pending', startedAt: null, endedAt: null};
      run.nodes.set(node.id, node);
    }
    if (plain(event.currentWork)) node.currentWork = plain(event.currentWork);
    if (plain(event.providerStatus, 80)) node.providerStatus = plain(event.providerStatus, 80);
    if (typeof event.responseId === 'string' && /^resp_[a-zA-Z0-9_-]{1,195}$/.test(event.responseId))
      node.responseId = event.responseId;
    if (plain(event.result)) node.result = plain(event.result);
    if (event.usage && typeof event.usage === 'object') {
      const {inputTokens, outputTokens, costMicrousd} = event.usage;
      node.usage = {inputTokens: integer(inputTokens), outputTokens: integer(outputTokens),
        costMicrousd: integer(costMicrousd)};
    }
    this.transition(run, node, event.state, plain(event.reason), true);
    return true;
  }

  transition(run, node, state, reason, observed = true) {
    const now = this.clock();
    if (node.startedAt === null && state !== 'Pending' && observed) node.startedAt = now;
    if (CLOSED.has(state)) node.endedAt ??= now;
    if (reason) node.reason = reason;
    else if (node.state !== state) delete node.reason;
    node.state = state;
    this.event(run, node, state, reason, now);
  }

  running(id) {
    const run = this.runs.get(id);
    this.transition(run, run.nodes.get(id), 'Running', '');
  }

  request(id, decision) {
    const run = this.runs.get(id);
    if (!run || !decision || !isId(decision.id) || !plain(decision.prompt) || run.decision ||
        run.decisions.some(value => value.id === decision.id) || !Array.isArray(decision.options) ||
        decision.options.length < 2 || decision.options.length > 5 ||
        decision.options.some(option => !option || !isId(option.id) || !plain(option.label, 100)) ||
        new Set(decision.options.map(option => option.id)).size !== decision.options.length) return false;
    run.decision = {id: decision.id, prompt: plain(decision.prompt), requestedAt: this.clock(),
      options: decision.options.map(option => ({id: option.id, label: plain(option.label, 100)}))};
    this.transition(run, run.nodes.get(id), 'AwaitingDecision', run.decision.prompt);
    return true;
  }

  decide(id, decisionId, choice) {
    const run = this.runs.get(id);
    const active = run?.decision;
    if (!active || active.id !== decisionId || !active.options.some(option => option.id === choice)) return false;
    run.decisions.push({...active, choice, decidedAt: this.clock()});
    run.decision = null;
    delete run.nodes.get(id).reason;
    this.transition(run, run.nodes.get(id), 'Running', '判断を受領');
    return true;
  }

  stopRequested(id) {
    const run = this.runs.get(id);
    if (!run || run.stopRequestedAt !== null) return;
    run.stopRequestedAt = this.clock();
    const root = run.nodes.get(id);
    this.event(run, root, root.state, '停止要求を受領', run.stopRequestedAt);
  }

  finish(id, status, reason) {
    const run = this.runs.get(id);
    if (!run) return;
    const root = run.nodes.get(id);
    if (CLOSED.has(root.state)) return;
    const state = status === 'result_available' ? 'Completed' :
      ['cancel_confirmed', 'cancel_recorded', 'cancelled'].includes(status) ? 'Cancelled' :
        ['observation_interrupted', 'cancel_requested', 'cancel_unconfirmed'].includes(status) ? 'Unknown' : 'Failed';
    if (run.decision) {
      run.decisions.push({...run.decision, choice: null, decidedAt: this.clock()});
      run.decision = null;
    }
    delete root.reason;
    this.transition(run, root, state, plain(reason) || (state === 'Unknown' ? plain(status) : ''));
    for (const node of run.nodes.values()) {
      if (node !== root && !CLOSED.has(node.state)) this.transition(run, node, 'Unknown', '終了状態を未取得', false);
    }
  }

  recovery(id, responseId) {
    const run = this.runs.get(id);
    if (!run) return;
    const node = [...run.nodes.values()].find(entry => entry.kind === 'api' && entry.responseId === responseId);
    if (node) node.providerStatus = 'completed';
  }

  snapshot() {
    return [...this.runs.values()].map(({nodes, ...run}) => ({...run, nodes: [...nodes.values()]}));
  }
}

module.exports = {ExecutionState};
