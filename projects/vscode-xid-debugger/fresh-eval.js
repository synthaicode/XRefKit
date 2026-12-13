'use strict';
const {spawn} = require('node:child_process');
const {randomUUID, createHash} = require('node:crypto');
const path = require('node:path');
const {strictJson} = require('./mcp');
const TARGET = 'projects/vscode-xid-debugger/reasons.ja.json';
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const VERSION = ['-I', '-B', '-X', 'utf8', '-c',
  "from importlib.metadata import version; print(version('xrefkit'))"];
const ARGS = ['-I', '-B', '-X', 'utf8', '-m', 'xrefkit', 'gate', 'eval',
  '--diff', '-', '--scope', TARGET, '--json'];

function invoke(python, args, input, {signal, deadline, gate, spawnFn = spawn}) {
  return new Promise((resolve, reject) => {
    gate();
    if (!path.isAbsolute(python) || signal?.aborted || Date.now() >= deadline) {
      reject(Error('review_cancelled'));
      return;
    }
    let child, failure = null, finished = false, truncated = false;
    let stdout = Buffer.alloc(0), stderr = Buffer.alloc(0);
    const abort = () => {
      failure = Error('review_cancelled');
      child?.kill();
    };
    const timer = setTimeout(abort, Math.max(1, deadline - Date.now()));
    const finish = (error, value) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      if (error) reject(error); else resolve(value);
    };
    signal?.addEventListener('abort', abort, {once: true});
    try {
      child = spawnFn(python, args, {
        stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true, shell: false
      });
    } catch {
      finish(Error('review_eval_spawn_failed'));
      return;
    }
    child.on('error', () => finish(Error('review_eval_spawn_failed')));
    const append = (current, bytes, limit) => {
      const combined = Buffer.concat([current, bytes]);
      if (combined.length > limit) {
        truncated = true;
        failure = Error('review_eval_output_limit');
        child.kill();
      }
      return combined.subarray(0, limit);
    };
    child.stdout.on('data', bytes => { stdout = append(stdout, bytes, 65536); });
    child.stderr.on('data', bytes => { stderr = append(stderr, bytes, 8192); });
    child.on('close', (code, termination) => {
      const raw = {
        exit: code, termination, truncated,
        stdout_sha256: sha(stdout), stderr_sha256: sha(stderr),
        stdout_base64: stdout.toString('base64'), stderr_base64: stderr.toString('base64')
      };
      try {
        const decoder = new TextDecoder('utf-8', {fatal: true});
        raw.stdout = decoder.decode(stdout);
        raw.stderr = decoder.decode(stderr);
      } catch {
        failure ??= Error('review_eval_encoding_invalid');
      }
      if (failure) failure.raw = raw;
      finish(failure, raw);
    });
    child.stdin.on('error', () => {});
    child.stdin.end(input);
  });
}

function validateResult(receipt, packet) {
  let result;
  try { result = strictJson(receipt.stdout); }
  catch { throw Error('review_eval_result_invalid'); }
  const clean = result.eval_verdict === 'clean';
  if (receipt.stderr || receipt.termination || receipt.truncated || result.ok !== true ||
      !Array.isArray(result.errors) || result.errors.length || result.files_changed !== 1 ||
      result.scope?.length !== 1 || result.scope[0] !== TARGET ||
      !Array.isArray(result.findings) ||
      !['clean', 'needs-review', 'blocked'].includes(result.eval_verdict) ||
      receipt.exit !== (clean ? 0 : 1) ||
      (clean && result.findings.length) || (!clean && !result.findings.length)) {
    throw Error('review_eval_result_invalid');
  }
  return {
    id: 'EVAL', command: ARGS.join(' '), core_version: '0.7.14', result,
    diff_sha256: packet.diff.sha256, artifact_sha256: packet.artifact.sha256,
    requirements_revision: packet.requirements.revision
  };
}

async function execute({python, packet, signal, deadline, gate, onRecord = () => {}, spawnFn}) {
  const input = Buffer.from(packet.diff.content, 'utf8');
  if (!input.length || input.length > 64000 || sha(input) !== packet.diff.sha256) {
    throw Error('review_eval_input_invalid');
  }
  const record = {
    executionId: randomUUID(), source: 'fresh-core-eval', status: 'version_check',
    startedAt: new Date().toISOString(), coreVersion: null, command: ARGS,
    diff_sha256: packet.diff.sha256, artifact_sha256: packet.artifact.sha256,
    requirements_revision: packet.requirements.revision, result: null
  };
  gate();
  onRecord(record);
  try {
    const version = await invoke(python, VERSION, Buffer.alloc(0), {signal, deadline, gate, spawnFn});
    record.versionReceipt = version;
    onRecord(record);
    gate();
    if (version.exit !== 0 || version.stderr || version.stdout.trim() !== '0.7.14') {
      throw Error('review_eval_version_refused');
    }
    record.coreVersion = '0.7.14';
    record.status = 'running';
    gate();
    onRecord(record);
    const raw = await invoke(python, ARGS, input, {signal, deadline, gate, spawnFn});
    record.raw = raw;
    record.finishedAt = new Date().toISOString();
    record.result_sha256 = raw.stdout_sha256;
    record.status = 'received';
    onRecord(record);
    gate();
    const value = validateResult(raw, packet);
    record.result = value.result;
    record.status = 'validated';
    onRecord(record);
    return {value, receipt: record};
  } catch (error) {
    record.status = 'held';
    record.reason = error.message;
    if (error.raw) {
      if (record.coreVersion === null) record.versionReceipt = error.raw;
      else record.raw = error.raw;
    }
    record.finishedAt = new Date().toISOString();
    onRecord(record);
    throw error;
  }
}
module.exports = {execute, validateResult, ARGS, VERSION};
