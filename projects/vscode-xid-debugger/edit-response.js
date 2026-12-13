'use strict';

const fs = require('node:fs');
const { randomUUID } = require('node:crypto');
const { strictJson } = require('./mcp');

function uniqueOffset(text, needle, from = 0) {
  const offset = text.indexOf(needle, from);
  if (offset < 0 || text.indexOf(needle, offset + 1) >= 0) {
    throw Error('bounded_work_invalid_data');
  }
  return offset;
}

function compileEditResponse(original, response, { startMarker, endMarker }) {
  if (typeof response !== 'string' || Buffer.byteLength(response) > 20000) {
    throw Error('bounded_work_invalid_data');
  }
  let packet;
  try {
    packet = strictJson(response);
  } catch {
    throw Error('bounded_work_invalid_data');
  }
  if (!packet || Object.keys(packet).join() !== 'edits' ||
      !Array.isArray(packet.edits) || packet.edits.length < 1 || packet.edits.length > 10) {
    throw Error('bounded_work_invalid_data');
  }

  const source = original.toString('utf8');
  const start = uniqueOffset(source, startMarker);
  const end = uniqueOffset(source, endMarker, start + startMarker.length);
  const originalRegion = source.slice(start, end);
  let region = originalRegion;
  for (const edit of packet.edits) {
    if (!edit || Object.keys(edit).sort().join() !== 'find,replace' ||
        typeof edit.find !== 'string' || edit.find.length < 12 ||
        typeof edit.replace !== 'string' || edit.replace.length > 4500) {
      throw Error('bounded_work_invalid_data');
    }
    const offset = uniqueOffset(region, edit.find);
    region = region.slice(0, offset) + edit.replace + region.slice(offset + edit.find.length);
  }
  if (region === originalRegion || Buffer.byteLength(region) > 19000 || /<\/script/i.test(region) ||
      /\b(?:require|process|eval|Function|fetch|XMLHttpRequest|WebSocket)\b/.test(region)) {
    throw Error('bounded_work_invalid_data');
  }
  return Buffer.from(source.slice(0, start) + region + source.slice(end), 'utf8');
}

async function writePreparedEdit({ target, bytes, checkStaged, permitApply, onApplied }) {
  const staged = `${target}.${randomUUID()}.tmp`;
  const handle = fs.openSync(staged, 'wx');
  let renamed = false;
  try {
    try {
      fs.writeFileSync(handle, bytes);
    } finally {
      fs.closeSync(handle);
    }
    if (checkStaged) await checkStaged(staged);
    permitApply();
    if (!fs.readFileSync(staged).equals(bytes)) throw Error('bounded_work_staged_changed');
    fs.renameSync(staged, target);
    renamed = true;
    onApplied();
  } finally {
    if (!renamed && fs.existsSync(staged)) fs.unlinkSync(staged);
  }

}

async function applyPreparedEdit({ target, bytes, precheck, check, permitApply, readApplied, onApplied }) {
  await writePreparedEdit({ target, bytes, checkStaged: precheck ? check : undefined, permitApply, onApplied });
  const result = await check(target);
  if (!readApplied().equals(bytes)) throw Error('bounded_work_postwrite_changed');
  return result;
}

module.exports = { compileEditResponse, writePreparedEdit, applyPreparedEdit };
