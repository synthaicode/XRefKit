'use strict';
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const fresh = require('./fresh-eval');
const {strictJson} = require('./mcp');
const TARGET = 'projects/vscode-xid-debugger/reasons.ja.json';
const WRONG = 'projects/vscode-xid-debugger/reason.ja.json';
const sha = bytes => createHash('sha256').update(bytes).digest('hex');

function identity(file) {
  const entries = [];
  for (let current = path.resolve(file);; current = path.dirname(current)) {
    const stat = fs.lstatSync(current, {bigint: true});
    if (stat.isSymbolicLink() || fs.realpathSync(current).toLowerCase() !== current.toLowerCase()) {
      throw Error('review_trial_path_refused');
    }
    entries.push([current, String(stat.ino)]);
    if (current === path.dirname(current)) break;
  }
  return JSON.stringify(entries);
}

function renameHeaders(diff, from, to) {
  const oldHeader = `diff --git a/${from} b/${from}`;
  const oldTarget = `+++ b/${from}`;
  const lines = diff.split('\n');
  if (lines.filter(line => line === oldHeader).length !== 1 ||
      lines.filter(line => line === oldTarget).length !== 1) {
    throw Error('review_trial_diff_invalid');
  }
  return lines.map(line => line === oldHeader ? `diff --git a/${to} b/${to}` :
    line === oldTarget ? `+++ b/${to}` : line).join('\n');
}

function create({packet, design, runId, journal, gate, onRecord, python, signal, deadline}) {
  if (design?.state !== 'design_checkpoint_completed' || design.new_run_id !== runId ||
      design.finding?.finding_id !== 'trial-out-of-scope' ||
      design.finding.source_run_id !== runId || design.finding.cause !== 'IMPLEMENTATION_DEFECT' ||
      design.finding.outcome !== 'IMPLEMENTATION_FIX' || design.finding.next_phase !== 'manufacturing' ||
      !design.finding.principle_refs?.length || design.allowed_target !== TARGET) {
    throw Error('review_trial_design_refused');
  }
  gate();
  const file = journal + '.trial.diff';
  const initial = Buffer.from(renameHeaders(packet.diff.content, TARGET, WRONG), 'utf8');
  const parentId = identity(path.dirname(file));
  const fd = fs.openSync(file, 'wx');
  try { fs.writeFileSync(fd, initial); } finally { fs.closeSync(fd); }
  const fileId = identity(file);
  let expected = initial;
  const record = {
    validation_case: true, status: 'created', target: TARGET,
    before: {content: initial.toString('utf8'), sha256: sha(initial)},
    after: null, initialEvaluation: null, finalEvaluation: null,
    checkpoint: null, proposal: null, applied: false
  };
  const save = () => onRecord(structuredClone(record));
  function verify() {
    if (identity(path.dirname(file)) !== parentId || identity(file) !== fileId ||
        fs.statSync(file).nlink !== 1 || !fs.readFileSync(file).equals(expected)) {
      throw Error('review_trial_stale');
    }
  }
  async function evaluate(key) {
    gate(); verify();
    const current = {...packet, diff: {...packet.diff, content: expected.toString('utf8'), sha256: sha(expected)}};
    return fresh.execute({python, packet: current, signal, deadline,
      gate: () => { gate(); verify(); },
      onRecord: value => { record[key] = structuredClone(value); save(); }});
  }
  save();
  return {
    verify,
    async start() {
      const evaluated = await evaluate('initialEvaluation');
      const result = evaluated.value.result;
      if (result.eval_verdict !== 'needs-review' || result.findings.length !== 1 ||
          result.findings[0].check !== 'out_of_scope' || result.findings[0].path !== WRONG) {
        throw Error('review_trial_expected_finding_missing');
      }
      record.checkpoint = {...design, actual_eval_execution: evaluated.receipt.executionId,
        actual_eval_sha256: evaluated.receipt.result_sha256, trial_diff_sha256: sha(expected)};
      record.status = 'returned_to_design';
      save();
      return {finding: design.finding, actual_evaluation: evaluated.value,
        evaluation_receipt: evaluated.receipt, trial_diff: record.before,
        requirements: packet.requirements, scope: packet.scope,
        checkpoint: record.checkpoint, validation_case: true};
    },
    apply(raw, requestId) {
      const proposal = strictJson(raw);
      if (!proposal || Object.keys(proposal).sort().join(',') !==
          'before_sha256,finding_id,from_path,reason,request_id,status,to_path' ||
          proposal.request_id !== requestId || proposal.finding_id !== 'trial-out-of-scope' ||
          proposal.before_sha256 !== sha(expected) || proposal.status !== 'proposed' ||
          proposal.from_path !== WRONG || proposal.to_path !== TARGET ||
          typeof proposal.reason !== 'string' || !proposal.reason.trim() || proposal.reason.length > 800) {
        throw Error('review_trial_proposal_refused');
      }
      gate(); verify();
      const corrected = Buffer.from(renameHeaders(expected.toString('utf8'), proposal.from_path, proposal.to_path));
      if (sha(corrected) !== packet.diff.sha256 || !corrected.equals(Buffer.from(packet.diff.content))) {
        throw Error('review_trial_body_change_refused');
      }
      const beforeStat = fs.statSync(file, {bigint: true});
      const edit = fs.openSync(file, 'r+');
      try {
        const stat = fs.fstatSync(edit, {bigint: true});
        if (stat.ino !== beforeStat.ino || stat.nlink !== 1n ||
            !fs.readFileSync(edit).equals(expected)) throw Error('review_trial_stale');
        gate(); verify();
        record.status = 'apply_started';
        record.effect_may_have_occurred = true;
        save();
        gate(); verify();
        fs.ftruncateSync(edit, 0);
        let offset = 0;
        while (offset < corrected.length) {
          const count = fs.writeSync(edit, corrected, offset, corrected.length - offset, offset);
          if (!count) throw Error('review_trial_write_failed');
          offset += count;
        }
        expected = corrected;
        record.proposal = proposal;
        record.after = {content: corrected.toString('utf8'), sha256: sha(corrected)};
        record.applied = true;
        record.status = 'applied_unverified';
        save();
      } finally { fs.closeSync(edit); }
      verify();
      return proposal;
    },
    async finish() {
      const evaluated = await evaluate('finalEvaluation');
      record.status = 'reevaluated';
      save();
      return {evaluation: evaluated, history: structuredClone(record)};
    }
  };
}
module.exports = {create, renameHeaders, TARGET, WRONG};
