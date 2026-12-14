'use strict';

const fs = require('node:fs');
const path = require('node:path');
const {randomUUID} = require('node:crypto');

const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
let pinned;

function directory(name) {
  const stat = fs.lstatSync(name, {bigint:true});
  if (!stat.isDirectory() || stat.isSymbolicLink() || !stat.ino) throw Error('unsafe_directory');
  if (process.platform === 'win32' && path.relative(name, fs.realpathSync.native(name))) {
    throw Error('redirected_directory');
  }
  return stat;
}

function same(expected, actual) {
  if (expected.dev !== actual.dev || expected.ino !== actual.ino) throw Error('directory_changed');
}

// Only the dedicated process changes cwd. Absolute names are for verification only
// after entering home. Never resolve a write through the original directory tree.
function pin(home, code) {
  pinned = undefined;
  if (!path.isAbsolute(home) || home.split(/[\\/]/).includes('..') ||
      (process.platform === 'win32' && path.parse(home).root.length < 3) ||
      typeof code !== 'string' || !/^[0-9a-f]{64}$/.test(code)) throw Error('invalid_store');
  let current = path.resolve(home);
  const ancestors = [];
  for (let dir = current; ; dir = path.dirname(dir)) {
    ancestors.unshift(dir);
    if (path.dirname(dir) === dir) break;
  }
  const checked = new Map(ancestors.map(dir => [dir, directory(dir)]));
  function enter(name, before) {
    process.chdir(name);
    same(before, fs.statSync('.', {bigint:true}));
    for (const [dir, stat] of checked) same(stat, directory(dir));
  }
  enter(current, checked.get(current));
  for (const name of ['.xrefkit-vscode', code]) {
    try { fs.mkdirSync(name, {mode:0o700}); }
    catch (error) { if (error.code !== 'EEXIST') throw error; }
    const before = directory(name);
    current = path.join(current, name);
    checked.set(current, before);
    enter(name, before);
  }
  pinned = {code, stat:checked.get(current)};
}

function write(record, first) {
  if (!pinned || pinned.code !== record.code || typeof record.requestId !== 'string' ||
      !uuid.test(record.requestId)) throw Error('invalid_record');
  same(pinned.stat, fs.statSync('.', {bigint:true}));
  const file = record.requestId + '.json';
  const stat = fs.lstatSync(file, {throwIfNoEntry:false});
  if (stat && (first || stat.isSymbolicLink() || !stat.isFile())) throw Error('unsafe_target');
  const temp = '.' + randomUUID() + '.tmp';
  const fd = fs.openSync(temp, 'wx', 0o600);
  let renamed = false;
  try {
    try { fs.writeFileSync(fd, JSON.stringify(record)); }
    finally { fs.closeSync(fd); }
    try {
      // Exclusive publication prevents two first writers racing past lstat.
      if (first) fs.linkSync(temp, file);
      else {
        fs.renameSync(temp, file);
        renamed = true;
      }
      return true;
    } catch (error) {
      if (['EPERM', 'EACCES', 'EBUSY'].includes(error.code)) return false;
      throw error;
    }
  } finally {
    if (!renamed) {
      try { fs.unlinkSync(temp); } catch {}
    }
  }
}

if (require.main === module && process.send) {
  let id;
  let first = true;
  process.on('disconnect', () => process.exit());
  process.on('message', ({home, record}) => {
    try {
      if (!id) {
        pin(home, record.code);
        id = record.requestId;
      }
      if (id !== record.requestId) throw Error('request_changed');
      const saved = write(record, first);
      if (saved) first = false;
      process.send(saved ? 'saved' : 'busy');
    } catch {
      process.exit(1);
    }
  });
}

module.exports = {pin, write};
