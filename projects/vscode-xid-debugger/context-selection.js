'use strict';

const {createHash} = require('node:crypto');
const {readXid} = require('./mcp');
const xidPattern = /^[A-F0-9]{12}$/;
const hashPattern = /^[a-f0-9]{64}$/;
const sha = value => createHash('sha256').update(value).digest('hex');

function configure(value, sequenced = false) {
  if (!value || Object.keys(value).sort().join() !== 'documents,skills')
    throw Error('runtime_invalid_context_selection');
  const entries = (items, isSkill) => {
    const keys = isSkill ? 'hint,id,sha256,xid' : 'hint,sha256,xid';
    if (!Array.isArray(items) || (!items.length && (isSkill || !sequenced)) || items.length > 10 ||
        items.some(item => !item || Object.keys(item).sort().join() !== keys ||
          !xidPattern.test(item.xid) || !hashPattern.test(item.sha256) ||
          typeof item.hint !== 'string' || !item.hint.trim() || item.hint.length > 180 ||
          (isSkill && (typeof item.id !== 'string' || !/^[a-z0-9_.-]{1,100}$/.test(item.id)))))
      throw Error('runtime_invalid_context_selection');
    if (new Set(items.map(item => item.xid)).size !== items.length ||
        (isSkill && new Set(items.map(item => item.id)).size !== items.length))
      throw Error('runtime_invalid_context_selection');
    return Object.freeze(items.map(item => Object.freeze({...item})));
  };
  return Object.freeze({skills: entries(value.skills, true), documents: entries(value.documents, false)});
}

function toolFor(selection, sequenced = false) {
  if (sequenced) return {
    type: 'function', name: 'get_skill', strict: true,
    description: 'Retrieve the one XRefKit Skill best suited to the user request. Choose by the available Skill summaries.',
    parameters: {type: 'object', properties: {
      skill_id: {type: 'string', enum: selection.skills.map(skill => skill.id)}
    }, required: ['skill_id'], additionalProperties: false}
  };
  const skills = selection.skills.map(s => s.id + ' (' + s.hint + ')').join('; ');
  const docs = selection.documents.map(d => d.xid + ' (' + d.hint + ')').join('; ');
  return {
    type: 'function', name: 'select_xrefkit_context', strict: true,
    description: 'Choose one relevant XRefKit Skill and the document XIDs needed for the request. Skills: ' + skills + '. Documents: ' + docs + '.',
    parameters: {type: 'object', properties: {
      skill: {type: 'string', enum: selection.skills.map(s => s.id)},
      xids: {type: 'array', items: {type: 'string', enum: selection.documents.map(d => d.xid)}}
    }, required: ['skill', 'xids'], additionalProperties: false}
  };
}

function accept(selection, event, sequenced = false) {
  const tool = toolFor(selection, sequenced);
  const value = event.arguments;
  if (event.name !== tool.name || event.schemaSha256 !== sha(JSON.stringify(tool)) || !value)
    throw Error('runtime_tool_refused');
  if (sequenced) {
    const skill = selection.skills.find(entry => entry.id === value.skill_id);
    if (!skill || Object.keys(value).join() !== 'skill_id') throw Error('runtime_tool_refused');
    return {skill, documents: []};
  }
  if (Object.keys(value).sort().join() !== 'skill,xids' ||
      !Array.isArray(value.xids) || value.xids.length > 3 ||
      new Set(value.xids).size !== value.xids.length)
    throw Error('runtime_tool_refused');
  const skill = selection.skills.find(entry => entry.id === value.skill);
  const documents = value.xids.map(xid => selection.documents.find(entry => entry.xid === xid));
  if (!skill || documents.some(entry => !entry))
    throw Error('runtime_tool_refused');
  return {skill, documents};
}

async function load(selection, options, gate) {
  const retrieve = async entry => {
    if (!gate()) throw Error('runtime_cancelled');
    const result = await readXid({...options, xid: entry.xid, includeContent: true});
    if (!gate()) throw Error('runtime_cancelled');
    if (result.contentHash !== entry.sha256) throw Error('runtime_tool_result_mismatch');
    return {xid: result.xid, content: result.content, contentHash: result.contentHash};
  };
  const skill = {...await retrieve(selection.skill), id: selection.skill.id};
  const documents = [];
  for (const entry of selection.documents) documents.push(await retrieve(entry));
  return {skill, documents};
}

const knowledgeTool = {
  type: 'function', name: 'get_document_by_xid',
  description: 'Retrieve one needed XRefKit reference linked from the selected Skill by XID.',
  strict: true, parameters: {
    type: 'object', properties: {xid: {type: 'string', pattern: '^[A-F0-9]{12}$'}},
    required: ['xid'], additionalProperties: false
  }
};

module.exports = {configure, toolFor, accept, load, knowledgeTool};
