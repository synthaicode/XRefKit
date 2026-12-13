'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { execFile } = require('node:child_process');
const { createHash } = require('node:crypto');
const { compileEditResponse, writePreparedEdit } = require('./edit-response');

const TEST_ID = 'chat_keyboard_valid';
const KEYBOARD_REGION = {
  startMarker: "  prompt.addEventListener('keydown',event=>{",
  endMarker: '\n  mode.addEventListener'
};
const SHA256 = /^[a-f0-9]{64}$/;
const MAX_FILE_BYTES = 1024 * 1024;
const MAX_READ_BYTES = 16 * 1024;
const MAX_READ_LINES = 160;
const MAX_DIAGNOSTIC = 2048;
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const isSha256 = value => typeof value === 'string' && SHA256.test(value);

function absolute(value) {
  return typeof value === 'string' && path.isAbsolute(value) && !value.includes('\0');
}

function samePath(left, right) {
  return process.platform === 'win32' ? left.toLowerCase() === right.toLowerCase() : left === right;
}

function fileIdentity(stat) {
  return stat.dev.toString() + ':' + stat.ino.toString();
}

function checkedAncestry(file, directory = false) {
  const identities = [];
  for (let entry = file; ; entry = path.dirname(entry)) {
    const stat = fs.lstatSync(entry, { bigint: true });
    if (stat.isSymbolicLink() || !samePath(fs.realpathSync.native(entry), entry) ||
        ((directory || entry !== file) && !stat.isDirectory())) {
      throw Error('workspace_tool_path_refused');
    }
    identities.push(fileIdentity(stat));
    if (path.dirname(entry) === entry) break;
  }
  return identities.join('/');
}

function snapshot(file) {
  const identity = checkedAncestry(file);
  const stat = fs.lstatSync(file, { bigint: true });
  if (!stat.isFile() || stat.nlink !== 1n || stat.size > BigInt(MAX_FILE_BYTES) ||
      !identity.startsWith(fileIdentity(stat) + '/')) {
    throw Error('workspace_tool_path_refused');
  }
  const fd = fs.openSync(file, 'r');
  try {
    const opened = fs.fstatSync(fd, { bigint: true });
    // Windows path-based stats can omit the volume ID that fstat provides.
    if (!opened.isFile() || opened.nlink !== 1n || opened.ino !== stat.ino ||
        (stat.dev !== 0n && opened.dev !== stat.dev) ||
        opened.size > BigInt(MAX_FILE_BYTES)) {
      throw Error('workspace_tool_path_refused');
    }
    const buffer = Buffer.alloc(Number(opened.size));
    const length = fs.readSync(fd, buffer);
    const after = fs.fstatSync(fd, { bigint: true });
    if (length !== buffer.length || after.size !== opened.size ||
        after.mtimeNs !== opened.mtimeNs || after.ctimeNs !== opened.ctimeNs ||
        checkedAncestry(file) !== identity) {
      throw Error('workspace_tool_revision_conflict');
    }
    return { identity, bytes: buffer, sha256: digest(buffer) };
  } finally {
    fs.closeSync(fd);
  }
}

function matches(actual, expected) {
  return actual.identity === expected.identity && actual.sha256 === expected.sha256;
}

function tool(name, description, properties) {
  return {
    type: 'function',
    name,
    description,
    strict: true,
    parameters: { type: 'object', properties, required: Object.keys(properties), additionalProperties: false }
  };
}

function readLines(bytes, start, end) {
  const source = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  const lines = source.split(/\r?\n/);
  if (start > lines.length) throw Error('workspace_tool_invalid_range');
  const last = Math.min(end, start + MAX_READ_LINES - 1, lines.length);
  let size = 0;
  const selected = [];
  for (let n = start; n <= last; n++) {
    const line = lines[n - 1];
    size += Buffer.byteLength(line) + Number(selected.length > 0);
    if (size > MAX_READ_BYTES) break;
    selected.push(line);
  }
  if (!selected.length) throw Error('workspace_tool_invalid_range');
  return {
    content: selected.join('\n'),
    start_line: start,
    end_line: start + selected.length - 1,
    total_lines: lines.length,
    truncated: start + selected.length - 1 < Math.min(end, lines.length)
  };
}

function runChecker(checker, target, sha256, root, signal) {
  const env = { ELECTRON_RUN_AS_NODE: '1' };
  if (process.platform === 'win32') env.SystemRoot = process.env.SystemRoot || 'C:\\Windows';
  return new Promise(resolve => {
    execFile(process.execPath, [checker, target, sha256], {
      cwd: root, shell: false, windowsHide: true, timeout: 10000, maxBuffer: 8192, env, signal
    }, (error, stdout, stderr) => {
      const passed = !error && stdout.trim() === TEST_ID;
      const exitCode = !error ? 0 : Number.isInteger(error.code) ? error.code : null;
      const overflow = error?.code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER';
      const outcome = passed ? 'passed' : exitCode !== null && exitCode !== 0 ? 'failed' :
        error?.killed && !overflow ? 'timeout' : 'unavailable';
      const output = (passed ? stdout : [stdout, stderr].filter(Boolean).join('\n'))
        .replaceAll(checker, path.basename(checker))
        .replaceAll(target, path.basename(target))
        .replaceAll(root + path.sep, '')
        .trim();
      const diagnostic = outcome === 'failed'
        ? 'Keyboard assertions measure (10 * sends) + preventDefault calls. A score of 11 means one send and one preventDefault call. A score of 0 means neither.\n' + output
        : output;
      return resolve({
        status: passed ? 'ok' : 'error',
        outcome,
        exit_code: exitCode,
        diagnostic: diagnostic.slice(0, MAX_DIAGNOSTIC),
        truncated: diagnostic.length > MAX_DIAGNOSTIC || overflow
      });
    });
  });
}

function create(options, { recoveryOnlyIfTargetChanged = false } = {}) {
  if (!options || Object.keys(options).sort().join(',') !== 'beforeSha256,checker,checkerSha256,root,target' ||
      ![options.root, options.target, options.checker].every(absolute) ||
      !isSha256(options.beforeSha256) || !isSha256(options.checkerSha256)) {
    throw Error('workspace_tool_invalid_config');
  }
  const root = path.resolve(options.root);
  const target = path.resolve(options.target);
  const checker = path.resolve(options.checker);
  const relative = path.relative(root, target);
  if (!relative || path.isAbsolute(relative) || relative === '..' || relative.startsWith('..' + path.sep) ||
      path.basename(target) !== 'chat-view.js' || samePath(target, checker)) {
    throw Error('workspace_tool_path_refused');
  }
  const rootIdentity = checkedAncestry(root, true);
  const checkerPin = snapshot(checker);
  const hasApprovedBaseline = snapshot(target).sha256 === options.beforeSha256;
  if (checkerPin.sha256 !== options.checkerSha256 || (!hasApprovedBaseline && !recoveryOnlyIfTargetChanged)) {
    throw Error('workspace_tool_revision_conflict');
  }
  const origin = Object.freeze({
    root: fs.realpathSync.native(root), target: fs.realpathSync.native(target),
    beforeSha256: options.beforeSha256, checkerSha256: options.checkerSha256
  });

  function assertActive(resolveRoot) {
    const activeRoot = resolveRoot(origin.target);
    if (!absolute(activeRoot) || !samePath(fs.realpathSync.native(activeRoot), origin.root) ||
        checkedAncestry(root, true) !== rootIdentity ||
        !samePath(fs.realpathSync.native(target), origin.target)) {
      throw Error('runtime_workspace_origin_unverified');
    }
  }

  function verifyOrigin(resolveRoot, isDirty) {
    assertActive(resolveRoot);
    snapshot(target);
    if (isDirty(target)) throw Error('workspace_tool_unsaved_buffer');
    if (!matches(snapshot(checker), checkerPin)) throw Error('workspace_tool_checker_changed');
    return origin;
  }

  function assertRunnable() {
    if (!hasApprovedBaseline) throw Error('workspace_tool_revision_conflict');
  }
  const relativePath = relative.split(path.sep).join('/');
  const namedPath = { type: 'string', enum: [relativePath] };
  const revision = { type: 'string', description: 'Use the SHA-256 returned by the workspace tool for this target version.' };
  const definitions = [
    tool('read_workspace_file', 'Read a line range of the authorized file. Use returned SHA-256 and exact text when editing or testing.', {
      path: namedPath, start_line: { type: 'integer' }, end_line: { type: 'integer' }
    }),
    tool('apply_workspace_edits', 'Apply exact, unique text replacements within the existing keyboard listener of the authorized file. Read the target before editing.', {
      path: namedPath, sha256: revision,
      edits: {
        type: 'array',
        items: {
          type: 'object',
          properties: { find: { type: 'string' }, replace: { type: 'string' } },
          required: ['find', 'replace'],
          additionalProperties: false
        }
      }
    }),
    tool('run_workspace_test', 'Run the registered Ctrl+Enter regression checker against the given target SHA-256. Failure is returned with its diagnostic.', {
      test_id: { type: 'string', enum: [TEST_ID] }, sha256: revision
    })
  ];

  function begin({ gate, signal, isDirty, requestId, onEvent = () => {} }) {
    assertRunnable();
    function guard() {
      if (signal?.aborted || gate() === false) throw Error('workspace_tool_cancelled');
      if (checkedAncestry(root, true) !== rootIdentity) throw Error('workspace_tool_path_refused');
    }

    const operations = [];
    let baseline;
    let lastRead;
    let lastPass;
    let busy = false;
    let finished = false;

    function checkRevision(args, current) {
      if (!isSha256(args.sha256) || args.sha256 !== current.sha256) throw Error('workspace_tool_revision_conflict');
      if (isDirty(target)) throw Error('workspace_tool_unsaved_buffer');
    }

    async function perform(name, args) {
      guard();
      const definition = definitions.find(entry => entry.name === name);
      if (!definition || !args || typeof args !== 'object' || Array.isArray(args) ||
          Object.keys(args).length !== definition.parameters.required.length ||
          !definition.parameters.required.every(key => Object.hasOwn(args, key))) {
        throw Error('workspace_tool_invalid_arguments');
      }
      if (Object.hasOwn(args, 'path') && args.path !== relativePath) throw Error('workspace_tool_path_refused');
      const current = snapshot(target);
      baseline ??= current;
      const version = { path: relativePath, sha256: current.sha256 };

      if (name === 'read_workspace_file') {
        const { start_line: start, end_line: end } = args;
        if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 1 || end < start) {
          throw Error('workspace_tool_invalid_range');
        }
        const result = readLines(current.bytes, start, end);
        lastRead = current;
        return { status: 'ok', ...version, ...result };
      }

      checkRevision(args, current);
      if (name === 'apply_workspace_edits') {
        if (!lastRead || !matches(current, lastRead)) throw Error('workspace_tool_read_required');
        const bytes = compileEditResponse(current.bytes, JSON.stringify({ edits: args.edits }), KEYBOARD_REGION);
        let applied;
        await writePreparedEdit({
          target, bytes,
          permitApply: () => {
            guard();
            if (isDirty(target)) throw Error('workspace_tool_unsaved_buffer');
            if (!matches(snapshot(target), current)) throw Error('workspace_tool_revision_conflict');
          },
          onApplied: () => {
            lastRead = undefined;
            lastPass = undefined;
            applied = snapshot(target);
          }
        });
        if (applied.sha256 !== digest(bytes)) throw Error('workspace_tool_revision_conflict');
        return { status: 'ok', path: relativePath, sha256: applied.sha256, outcome: 'applied_unverified' };
      }

      if (args.test_id !== TEST_ID) throw Error('workspace_tool_test_refused');
      if (!matches(snapshot(checker), checkerPin)) throw Error('workspace_tool_checker_changed');
      const result = await runChecker(checker, target, current.sha256, root, signal);
      guard();
      if (!matches(snapshot(target), current) || !matches(snapshot(checker), checkerPin) || isDirty(target)) {
        throw Error('workspace_tool_revision_conflict');
      }
      lastPass = result.outcome === 'passed' ? current : undefined;
      return { ...result, ...version, test_id: TEST_ID };
    }

    async function invoke(name, args) {
      if (busy || finished) return { status: 'error', code: 'workspace_tool_inactive' };
      busy = true;
      let result;
      try {
        result = await perform(name, args);
      } catch (error) {
        const code = /^(workspace_tool|bounded_work)_[a-z_]+$/.test(error.message) ?
          error.message : 'workspace_tool_operation_failed';
        result = { status: 'error', code };
      } finally {
        busy = false;
      }
      const { content, ...metadata } = result;
      const event = { name, ...metadata };
      operations.push(event);
      onEvent({ ...event });
      return result;
    }

    function finish() {
      if (busy || finished) throw Error('workspace_tool_inactive');
      guard();
      const current = snapshot(target);
      finished = true;
      return {
        requestId, path: relativePath,
        baselineSha256: (baseline || current).sha256,
        currentSha256: current.sha256,
        checkerSha256: checkerPin.sha256,
        verified: Boolean(lastPass && matches(current, lastPass) && !isDirty(target) &&
          matches(snapshot(checker), checkerPin)),
        operations: operations.map(event => ({ ...event }))
      };
    }

    return { definitions, invoke, finish };
  }

  return { assertActive, assertRunnable, verifyOrigin, begin };
}

module.exports = { create };

