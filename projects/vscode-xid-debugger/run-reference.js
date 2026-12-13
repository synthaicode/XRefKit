'use strict';
const fs=require('node:fs'),path=require('node:path');
const {execFile}=require('node:child_process');
const {createHash}=require('node:crypto');
const {strictJson}=require('./mcp');
const refs=new WeakMap();
const sha=b=>createHash('sha256').update(b).digest('hex');
const uuid=s=>typeof s==='string'&&/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(s);
function snapshot(file){try{const stat=fs.statSync(file);if(!stat.isFile()||stat.size>1048576)throw Error('run_reference_invalid_file');const bytes=fs.readFileSync(file);if(bytes.length>1048576)throw Error('run_reference_invalid_file');return {hash:sha(bytes),real:fs.realpathSync(file),dev:stat.dev,ino:stat.ino};}catch{throw Error('run_reference_invalid_file');}}
function same(a,b){return ['hash','real','dev','ino'].every(k=>a[k]===b[k]);}
function verify(ref){const data=refs.get(ref);if(!data)throw Error('run_reference_untrusted');try{if(!same(data.log,snapshot(data.config.log))||!same(data.request,snapshot(data.config.request)))throw Error();}catch{throw Error('run_reference_stale');}return data.identity;}
async function load(config,signal){
  if(!config||Object.keys(config).sort().join(',')!=='log,python,request'||Object.values(config).some(v=>typeof v!=='string'||!path.isAbsolute(v)||v.includes('\0')))throw Error('run_reference_invalid_config');
  config=Object.freeze({...config});if(signal?.aborted)throw Error('run_reference_cancelled');
  const log=snapshot(config.log),request=snapshot(config.request);
  // Explicit trusted host input only. Core owns parsing and validation; no shell or model-selected arguments.
  let output;try{output=await new Promise((resolve,reject)=>execFile(config.python,['-I','-m','xrefkit','workflow','bind-execution','--log',config.log,'--request',config.request,'--json'],{windowsHide:true,shell:false,timeout:20000,maxBuffer:1048576,encoding:'utf8',signal},(e,stdout)=>e?reject(e):resolve(stdout)));}catch{throw Error(signal?.aborted?'run_reference_cancelled':'run_reference_core_rejected');}
  let binding;try{binding=strictJson(output);}catch{throw Error('run_reference_invalid_binding');}
  const fields=binding.run_snapshot?.fields,item=binding.run_snapshot?.work_item;
  if(binding.binding_origin!=='workflow_builder'||binding.schema_version!==1||!fields||!uuid(binding.run_id)||fields.run_id!==binding.run_id||typeof fields.skill_id!=='string'||!/^[A-Za-z0-9._:-]{1,100}$/.test(fields.skill_id)||!item||item.item_id!==binding.work_item_id||!['pending','in_progress'].includes(item.status))throw Error('run_reference_invalid_binding');
  if(!same(log,snapshot(config.log))||!same(request,snapshot(config.request)))throw Error('run_reference_stale');
  const identity=Object.freeze({skillId:fields.skill_id,runId:binding.run_id,workItemId:binding.work_item_id,workItemRole:item.role,runSha256:log.hash,bindingSha256:sha(Buffer.from(output)),association:'linked_run',scopeIn:Object.freeze([...(binding.scope_in||[])]),scopeOut:Object.freeze([...(binding.scope_out||[])])});
  const ref=Object.freeze({});refs.set(ref,{config,log,request,identity});return ref;
}
module.exports={load,verify};
