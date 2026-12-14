'use strict';

const {fork} = require('node:child_process');
const os = require('node:os');

const {project} = require('./editor-project');

const validCode = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const connected = state => state.status !== 'disconnected' && state.models?.length > 0 &&
  (state.mode === 'normal' || state.mode === null);

function worker() {
  const env = {ELECTRON_RUN_AS_NODE:'1'};
  if (process.platform === 'win32') {
    for (const key of ['SystemRoot', 'WINDIR']) if (process.env[key]) env[key] = process.env[key];
  }
  return fork(require.resolve('./editor-store'), [], {execArgv:[], windowsHide:true, silent:true, env});
}

function createLink({home = os.homedir(), notify = () => {}} = {}) {
  let link;
  function settle(request) {
    clearTimeout(request.timer);
    request.resolve?.();
    request.resolve = undefined;
  }
  function stop(request, error = false) {
    if (request.stopped) return;
    request.stopped = true;
    if (link === request) link = undefined;
    settle(request);
    request.child?.kill();
    if (error) {
      try { notify('Core計画への進捗の記録を中止しました。チャットは引き続き利用できます。'); } catch {}
    }
  }
  function clear() {
    if (link) stop(link);
  }
  function start(request) {
    const child = request.child = worker();
    const fail = () => stop(request, true);
    child.on('error', fail);
    child.once('exit', fail);
    child.once('disconnect', fail);
    child.on('message', status => {
      if (request.stopped) return;
      clearTimeout(request.timer);
      const sent = request.sent;
      request.sent = undefined;
      if (status === 'busy') {
        if (sent.endedAt === null && request.latest.endedAt !== null) return flush(request);
        if (request.attempt >= 6) return fail();
        request.timer = setTimeout(() => flush(request), 20 * 2 ** request.attempt++);
      } else if (status !== 'saved') {
        fail();
      } else if (sent !== request.latest) {
        request.attempt = 0;
        flush(request);
      } else if (sent.endedAt !== null) {
        stop(request);
      } else {
        settle(request);
      }
    });
    // An idle recorder must not keep its host alive. Pending writes have a watchdog.
    child.unref();
    child.channel?.unref();
    for (const stream of child.stdio) stream?.destroy();
  }
  function flush(request) {
    if (request.stopped) return;
    clearTimeout(request.timer);
    const fail = () => stop(request, true);
    request.timer = setTimeout(fail, 5000);
    request.sent = request.latest;
    try {
      request.child.send({home, record:request.sent}, error => { if (error) fail(); });
    } catch { fail(); }
  }
  function arm(code, state) {
    clear();
    if (!validCode(code) || !connected(state) || state.busy || !Array.isArray(state.executions)) return false;
    link = {code, existing:new Set(state.executions.map(run => run.id))};
    return true;
  }
  async function observe(state) {
    if (!link) return;
    try {
      if (!connected(state)) return clear();
      if (!link.id) {
        const fresh = state.executions.filter(run => !link.existing.has(run.id));
        if (!fresh.length) return;
        const [run] = fresh;
        if (fresh.length !== 1 || run.mode !== 'normal' || typeof run.id !== 'string' ||
            !uuid.test(run.id)) return clear();
        link.id = run.id;
      }
      const run = state.executions.find(entry => entry.id === link.id);
      if (!run || run.mode !== 'normal') return clear();
      const observation = project(run, Date.now());
      if (!observation) throw Error('invalid_observation');
      const record = {code:link.code, ...observation};
      const request = link;
      const previous = request.latest;
      if (previous && JSON.stringify({...record, updatedAt:previous.updatedAt}) === JSON.stringify(previous)) {
        return request.pending;
      }
      request.latest = record;
      if (!request.child) start(request);
      const terminal = record.endedAt !== null;
      if (terminal) link = undefined; // A new arm cannot cancel this final flush.
      if (!request.resolve) {
        request.pending = new Promise(resolve => { request.resolve = resolve; });
        request.attempt = 0;
        flush(request);
      } else if (terminal) {
        request.attempt = 0;
        if (!request.sent) flush(request);
      }
      return request.pending;
    } catch {
      if (link) stop(link, true);
    }
  }
  return {arm, observe, clear, get armed() { return Boolean(link && !link.id); }};
}

module.exports = {createLink, validCode};
