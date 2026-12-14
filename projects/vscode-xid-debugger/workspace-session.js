'use strict';

const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { createHash, randomUUID } = require('node:crypto');
const { execFile } = require('node:child_process');

const windows = process.platform === 'win32';
const maxFile = 1024 * 1024;
const maxOutput = 64 * 1024;
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const canonical = value => windows ? value.toLowerCase() : value;
const absolute = value => typeof value === 'string' && !value.includes('\0') &&
  path.isAbsolute(value) && (!windows || /^[a-z]:[\\/]/i.test(value));
const record = value => value && typeof value === 'object' && !Array.isArray(value);
const failure = () => Error('workspace_operation_refused');

function check(condition) {
  if (!condition) throw failure();
}

function fields(value, keys) {
  check(record(value) && Object.keys(value).length === keys.length &&
    keys.every(key => Object.hasOwn(value, key)));
}

function decode(bytes) {
  const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
  check(!/[\x00-\x08\x0e-\x1f\x7f]/.test(text));
  return text;
}

function workspaceRoot(root) {
  root = path.resolve(root);
  if (!windows) return root;
  // TEMP can contain 8.3 names. Check each original prefix before resolving it.
  let current = path.parse(root).root;
  for (const part of root.slice(current.length).split(path.sep).filter(Boolean)) {
    const original = path.join(current, part);
    const stat = fs.lstatSync(original, { bigint: true });
    check(stat.isDirectory() && !stat.isSymbolicLink());
    const resolved = fs.realpathSync.native(original);
    if (canonical(original) !== canonical(resolved)) {
      check(/~\d+(\.[^.]{1,3})?$/.test(part) && canonical(path.dirname(resolved)) === canonical(current));
      const actual = fs.lstatSync(resolved, { bigint: true });
      check(stat.ino === actual.ino && stat.dev === actual.dev);
    }
    current = resolved;
  }
  return current;
}

function ancestry(file, directory = true) {
  const ids = [];
  for (let current = file; ; current = path.dirname(current)) {
    const stat = fs.lstatSync(current, { bigint: true });
    check(!stat.isSymbolicLink() && canonical(fs.realpathSync.native(current)) === canonical(current));
    const folder = directory || current !== file;
    check(folder ? stat.isDirectory() : stat.isFile() && stat.nlink === 1n);
    ids.push(stat.dev + ':' + stat.ino);
    if (path.dirname(current) === current) return ids.join('/');
  }
}

function snapshot(file) {
  const identity = ancestry(file, false);
  const stat = fs.lstatSync(file, { bigint: true });
  check(identity.startsWith(stat.dev + ':' + stat.ino + '/'));
  const fd = fs.openSync(file, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW || 0));
  try {
    const opened = fs.fstatSync(fd, { bigint: true });
    // On Windows only the descriptor may supply the volume ID.
    check(opened.isFile() && opened.nlink === 1n && opened.ino === stat.ino &&
      (!stat.dev || opened.dev === stat.dev) && opened.size <= maxFile);
    const bytes = Buffer.alloc(Number(opened.size));
    check(fs.readSync(fd, bytes) === bytes.length);
    const after = fs.fstatSync(fd, { bigint: true });
    check(after.size === opened.size && after.mtimeNs === opened.mtimeNs &&
      after.ctimeNs === opened.ctimeNs && ancestry(file, false) === identity);
    const sha256 = digest(bytes);
    return { text: decode(bytes), sha256, mode: Number(opened.mode & 0o777n),
      revision: [identity, opened.mtimeNs, opened.ctimeNs, sha256].join(':') };
  } finally {
    fs.closeSync(fd);
  }
}

function safePart(part) {
  return part && !part.startsWith('.') && !/[. ]$|[\\:*?"<>|\x00-\x1f\x7f]/.test(part) &&
    !/^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(part) &&
    !/^(node_modules|build|dist|out|target|coverage|vendor|__pycache__|venv|bin|obj)$/i.test(part) &&
    !/(secret|credential|password|passwd|token|private[-_]?key|api[-_]?key|^id_(rsa|dsa|ecdsa|ed25519))/i.test(part) &&
    !/(^|[._-])(env|keys?|pem|pfx|p12|crt|cer|jks|keystore|kdbx|gpg|asc)([._-]|$)/i.test(part);
}

function optionalText(file) {
  return fs.lstatSync(file, { throwIfNoEntry: false }) ? snapshot(file).text : '';
}

// Conservative exclusion: an exception never grants access to a previously denied path.
function ignoreRules(directory, root) {
  let source = optionalText(path.join(directory, '.gitignore'));
  if (directory === root) {
    const git = path.join(root, '.git');
    const stat = fs.lstatSync(git, { throwIfNoEntry: false });
    if (stat && !stat.isFile()) {
      ancestry(git);
      const info = path.join(git, 'info');
      if (fs.lstatSync(info, { throwIfNoEntry: false })) {
        ancestry(info);
        source += '\n' + optionalText(path.join(info, 'exclude'));
      }
    }
  }
  check(source.length <= maxOutput);
  return source.replace(/^\uFEFF/, '').split(/\r?\n/).filter(line => line && !/^[#!]/.test(line)).map(line => {
    const pattern = line.trimEnd().replace(/\/$/, '');
    return { pattern: canonical(pattern.replace(/^\//, '')), anchored: pattern.includes('/'),
      directory, folder: line.trimEnd().endsWith('/') };
  });
}

function resolveEntry(root, relative, cache = new Map()) {
  if (relative === '.') return { file: root, directory: true };
  check(typeof relative === 'string' && relative.length <= 1024);
  const parts = relative.split('/');
  check(parts.length <= 64 && parts.every(safePart));
  const rules = [];
  let file = root;
  for (const part of parts) {
    if (!cache.has(file)) cache.set(file, ignoreRules(file, root));
    rules.push(...cache.get(file));
    file = path.join(file, part);
    const stat = fs.lstatSync(file);
    check(stat.isDirectory() || (stat.isFile() && stat.nlink === 1 && stat.size <= maxFile));
    check(canonical(fs.realpathSync.native(file)) === canonical(file));
    for (const rule of rules) {
      if (rule.folder && !stat.isDirectory()) continue;
      const name = rule.anchored ? path.relative(rule.directory, file).split(path.sep).join('/') : part;
      const candidate = canonical(name);
      if (/[*?[\]]/.test(rule.pattern)) check(!path.matchesGlob(candidate, rule.pattern));
      else check(candidate !== rule.pattern);
    }
    if (!stat.isDirectory()) {
      check(file === path.join(root, relative));
      return { file, directory: false };
    }
  }
  return { file, directory: true };
}

function scan(root, relative, query, guard) {
  const cache = new Map();
  const results = [];
  let remaining = 2048, bytes = 16 * maxFile, output = maxOutput;
  function add(item) {
    output -= Buffer.byteLength(JSON.stringify(item)) + 1;
    check(output > 0 && results.length < 256);
    results.push(item);
  }
  function visit(parent) {
    guard();
    const { file, directory } = resolveEntry(root, parent, cache);
    check(directory);
    const dir = fs.opendirSync(file);
    try {
      for (let entry; (entry = dir.readSync());) {
        check(--remaining >= 0);
        const child = parent === '.' ? entry.name : parent + '/' + entry.name;
        let target, text;
        try {
          target = resolveEntry(root, child, cache);
          if (!target.directory) text = snapshot(target.file).text;
        } catch { continue; }
        if (text !== undefined) {
          bytes -= Buffer.byteLength(text);
          check(bytes >= 0);
        }
        if (!query) add(child);
        else if (target.directory) visit(child);
        else if (text.includes(query)) {
          text.split(/\r?\n/).forEach((line, index) => {
            if (line.includes(query)) add({ path: child, line: index + 1, text: line });
          });
        }
      }
    } finally {
      dir.closeSync();
    }
  }
  visit(relative);
  return results;
}

function replaceFile(file, after, mode, recheck, markEffect) {
  const staged = path.join(path.dirname(file), '.' + randomUUID() + '.tmp');
  const fd = fs.openSync(staged, 'wx', mode);
  let renamed = false;
  try {
    try { fs.writeFileSync(fd, after); } finally { fs.closeSync(fd); }
    check(snapshot(staged).text === after);
    recheck();
    fs.renameSync(staged, file);
    renamed = true;
    markEffect();
    check(snapshot(file).sha256 === digest(after));
  } finally {
    if (!renamed) fs.unlinkSync(staged);
  }
}

function execute(executable, args, cwd, signal, env = {}, markStarted) {
  if (windows) env.SystemRoot = process.env.SystemRoot || 'C:\\Windows';
  if (executable === process.execPath) env.ELECTRON_RUN_AS_NODE = '1';
  return new Promise((resolve, reject) => {
    const child = execFile(executable, args, {
      cwd, signal, env, windowsHide: true, shell: false, encoding: 'buffer',
      timeout: 15000, killSignal: 'SIGKILL', maxBuffer: maxOutput
    }, (error, stdout) => {
      if (error && (error.killed || !Number.isInteger(error.code) || error.code < 1)) reject(failure());
      else resolve({ exitCode: error ? error.code : 0, stdout });
    });
    if (markStarted) child.once('spawn', markStarted);
    child.stdin?.end();
  });
}

function outside(root, file) {
  const relative = path.relative(root, file);
  return path.isAbsolute(relative) || relative === '..' || relative.startsWith('..' + path.sep);
}

function gitExecutable(root) {
  // Never resolve a bare executable against the selected workspace on Windows.
  const candidates = windows ? [
    path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Git/cmd/git.exe'),
    ...Object.entries(process.env).filter(([key]) => /^path$/i.test(key))
      .flatMap(([, value]) => value.split(';')).filter(dir => absolute(dir) &&
        /[\\/]Git[\\/](cmd|bin|mingw64[\\/]bin)[\\/]?$/i.test(dir))
      .map(dir => path.join(dir, 'git.exe'))
  ] : ['/usr/bin/git', '/usr/local/bin/git', '/opt/homebrew/bin/git'];
  for (const candidate of candidates) {
    if (!absolute(candidate) || !outside(root, candidate) || !fs.existsSync(candidate)) continue;
    const file = fs.realpathSync.native(candidate);
    if (outside(root, file) && fs.statSync(file).isFile()) return file;
  }
  throw failure();
}

function headRevision(git) {
  const head = snapshot(path.join(git, 'HEAD')).text.trim();
  if (/^[a-f0-9]{40}$/.test(head)) return head;
  check(head.startsWith('ref: refs/heads/'));
  const ref = head.slice(5);
  check(ref.split('/').every(part => part && !part.startsWith('.') && !/[\\:\s]/.test(part)));
  const loose = optionalText(path.join(git, ref)).trim();
  const packed = loose ? '' : optionalText(path.join(git, 'packed-refs'))
    .split(/\r?\n/).find(line => line.slice(41) === ref);
  const revision = loose || packed?.slice(0, 40);
  check(!revision || /^[a-f0-9]{40}$/.test(revision));
  return revision || 'ref: refs/heads/unborn';
}

function statusText(root, bytes, relative) {
  const rows = new TextDecoder('utf-8', { fatal: true }).decode(bytes).split('\0');
  const cache = new Map();
  check(rows.pop() === '' && rows.length <= 512);
  return rows.filter(row => {
    const name = row.slice(3);
    if (relative !== '.' && canonical(name) !== canonical(relative) &&
        !canonical(name).startsWith(canonical(relative) + '/')) return false;
    try {
      const entry = resolveEntry(root, name, cache);
      snapshot(entry.file);
      return true;
    } catch { return false; }
  }).join('\n');
}

async function gitWorkspace(root, operation, relative, signal, guard) {
  check(['status', 'diff', 'log'].includes(operation));
  const target = resolveEntry(root, relative);
  if (!target.directory) snapshot(target.file);
  check(operation !== 'diff' || !target.directory);
  const git = path.join(root, '.git');
  // A missing .git is a usable observation. Do not treat inaccessible or
  // malformed metadata as absence, or search any parent directory.
  if (!fs.lstatSync(git, {throwIfNoEntry: false})) {
    guard();
    return 'Git metadata unavailable in selected folder.';
  }
  ancestry(git);
  const objects = path.join(git, 'objects');
  const index = path.join(git, 'index');
  ancestry(objects);
  ancestry(path.join(git, 'refs'));
  if (fs.existsSync(index)) ancestry(index, false);
  check(!fs.existsSync(path.join(objects, 'info/alternates')));
  const executable = gitExecutable(root);
  const head = headRevision(git);
  // Use a private Git directory so repository config, includes, filters, hooks,
  // remotes and diff drivers cannot supply commands to the Git process.
  const temp = fs.realpathSync.native(os.tmpdir());
  check(outside(root, temp));
  const scratch = fs.mkdtempSync(path.join(temp, 'workspace-git-'));
  try {
    fs.mkdirSync(path.join(scratch, 'refs'));
    fs.mkdirSync(path.join(scratch, 'objects'));
    fs.writeFileSync(path.join(scratch, 'HEAD'), head + '\n', { flag: 'wx' });
    const env = {
      GIT_DIR: scratch, GIT_WORK_TREE: root, GIT_OBJECT_DIRECTORY: objects, GIT_INDEX_FILE: index,
      GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: '/dev/null', GIT_ATTR_NOSYSTEM: '1',
      GIT_OPTIONAL_LOCKS: '0', GIT_TERMINAL_PROMPT: '0', GIT_NO_LAZY_FETCH: '1',
      GIT_ALLOW_PROTOCOL: '', GIT_LITERAL_PATHSPECS: '1'
    };
    const commands = {
      status: ['status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all', '--ignore-submodules=all'],
      diff: ['diff', '--no-ext-diff', '--no-textconv', '--no-renames', '--ignore-submodules=all', '--no-color'],
      log: ['log', '-10', '--no-patch', '--no-decorate', '--no-show-signature', '--format=%h %cs %s']
    };
    guard();
    const { exitCode, stdout } = await execute(executable, [
      '--no-pager', '-C', root, '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
      '-c', 'core.ignoreCase=' + windows,
      ...commands[operation], '--', relative
    ], scratch, signal, env);
    guard();
    check(exitCode === 0);
    if (operation === 'status') return statusText(root, stdout, relative);
    if (operation === 'diff') snapshot(resolveEntry(root, relative).file);
    return decode(stdout);
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
}

function testExecutable(root, executable) {
  check(absolute(executable) && outside(root, executable));
  const file = fs.realpathSync.native(executable);
  check(outside(root, file));
  for (const name of [executable, file]) {
    if (windows) check(path.extname(name).toLowerCase() === '.exe');
    check(!/^(cmd|powershell|pwsh|sh|bash|dash|zsh|ksh|fish)(\.exe)?$/i.test(path.basename(name)));
  }
  const stat = fs.statSync(file, { bigint: true });
  check(stat.isFile());
  return { file, identity: [stat.dev, stat.ino, stat.size, stat.mtimeNs].join(':') };
}

function register(root, tests) {
  check(record(tests));
  const commands = new Map();
  for (const [id, spec] of Object.entries(tests)) {
    check(/^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,63}$/.test(id));
    fields(spec, ['executable', 'args']);
    const { executable, args } = spec;
    check(Array.isArray(args) &&
      args.every(arg => typeof arg === 'string' && !arg.includes('\0')));
    commands.set(id, { executable, args: [...args], ...testExecutable(root, executable) });
  }
  return commands;
}

function session({ root, tests = {}, enableCommands = false, enableInspection = false, allowed, isDirty, approve }) {
  check(absolute(root));
  root = workspaceRoot(root);
  const origin = ancestry(root);
  const commands = register(root, tests);
  const reads = new Map();

  async function dispatch(name, args, signal, markEffect) {
    function guard() {
      check(!signal?.aborted && allowed() === true && ancestry(root) === origin);
    }
    guard();
    const relative = args.path;
    switch (name) {
      case 'list_workspace_files':
        fields(args, ['path']);
        return { entries: scan(root, relative, null, guard) };
      case 'search_workspace':
        fields(args, ['query']);
        check(typeof args.query === 'string' && args.query.length && args.query.length <= 1024);
        return { matches: scan(root, '.', args.query, guard) };
      case 'read_workspace_file': {
        fields(args, ['path', 'start_line', 'end_line']);
        const { start_line: start, end_line: end } = args;
        check(Number.isSafeInteger(start) && Number.isSafeInteger(end) && start > 0 && end >= start);
        const current = snapshot(resolveEntry(root, relative).file);
        const lines = current.text.split(/\r?\n/);
        check(start <= lines.length);
        const text = lines.slice(start - 1, end).join('\n');
        check(Buffer.byteLength(text) <= maxOutput);
        reads.set(relative, current.revision);
        return { text, sha256: current.sha256 };
      }
      case 'apply_workspace_edits': {
        fields(args, ['path', 'sha256', 'find', 'replace']);
        const { find, replace, sha256 } = args;
        check(reads.has(relative) && typeof find === 'string' && find.length &&
          typeof replace === 'string' && replace.length <= maxFile);
        const file = resolveEntry(root, relative).file;
        const current = snapshot(file);
        check(current.revision === reads.get(relative) && current.sha256 === sha256 && isDirty(file) === false);
        const before = current.text;
        const offset = before.indexOf(find);
        check(offset >= 0 && offset === before.lastIndexOf(find));
        const after = before.slice(0, offset) + replace + before.slice(offset + find.length);
        check(Buffer.byteLength(after) <= maxFile && decode(Buffer.from(after)) === after);
        check(await approve({ kind: 'edit', path: relative, before, after }) === true);
        function recheck() {
          guard();
          check(isDirty(file) === false && reads.get(relative) === current.revision &&
            snapshot(resolveEntry(root, relative).file).revision === current.revision);
        }
        recheck();
        replaceFile(file, after, current.mode, recheck, markEffect);
        reads.delete(relative);
        return { sha256: digest(after) };
      }
      case 'inspect_environment': {
        check(enableCommands === true || enableInspection === true);
        fields(args, ['names']);
        const result = require('../../packages/xrefkit-agent-runtime/command-runner.cjs')
          .inspect(root, args.names);
        guard();
        return result;
      }
      case 'run_command': {
        check(enableCommands === true);
        fields(args, ['executable', 'args']);
        const result = await require('../../packages/xrefkit-agent-runtime/command-runner.cjs')
          .run({root, request:args, approve, guard, signal, markEffect});
        guard();
        return result;
      }
      case 'git_workspace':
        fields(args, ['operation', 'path']);
        return { text: await gitWorkspace(root, args.operation, relative, signal, guard) };
      case 'run_workspace_test': {
        fields(args, ['test_id']);
        const test_id = args.test_id;
        check(commands.has(test_id));
        const command = commands.get(test_id);
        check(await approve({ kind: 'test', test_id, executable: command.executable, args: [...command.args] }) === true);
        guard();
        const current = testExecutable(root, command.executable);
        check(current.file === command.file && current.identity === command.identity);
        const { exitCode } = await execute(command.file, command.args, root, signal, {}, markEffect);
        guard();
        return { passed: exitCode === 0, exitCode };
      }
      default:
        throw failure();
    }
  }

  async function perform(name, args, signal, onUnverified) {
    let effect = false;
    try {
      return { status: 'ok', ...await dispatch(name, args, signal, () => { effect = true; }) };
    } catch {
      if (effect) onUnverified?.();
      throw failure();
    }
  }
  return { testIds: [...commands.keys()], perform };
}

function create(options) {
  try { return session(options); } catch { throw failure(); }
}

module.exports = { create };
