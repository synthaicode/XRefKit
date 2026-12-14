'use strict';
const fs=require('node:fs'),path=require('node:path'),{createHash}=require('node:crypto');
const {strictJson}=require('./mcp');
const REFERENCE=Object.freeze({id:'QA-PROTOCOL',xid:'A1B2C3D4E5F6',version:'v0.7.14',sha256:'adaf4d45c749fde1774338a99039d4cee08408ce48355aebd40d62ecae71b40f',full_sha256:'511f9283d6c85959d0886883b64d77d99ecea77ce741101b3b4431c3358d7316',source:'https://raw.githubusercontent.com/synthaicode/XRefKit/v0.7.14/skills/qa_gate_review/SKILL.v1.md',lines:[[16,33],[174,189],[338,347]]});
const hash=b=>createHash('sha256').update(b).digest('hex');
function identity(file){const ids=[];for(let p=path.resolve(file);;p=path.dirname(p)){const s=fs.lstatSync(p,{bigint:true});if(s.isSymbolicLink()||fs.realpathSync(p).toLowerCase()!==p.toLowerCase())throw Error('review_context_path_refused');ids.push([p,String(s.ino)]);if(p===path.dirname(p))break;}const s=fs.statSync(file,{bigint:true});if(!s.isFile()||s.nlink!==1n||s.size>8192n)throw Error('review_context_path_refused');return JSON.stringify([ids,String(s.size),String(s.mtimeNs)]);}
function load(config){
 if(!config||Object.keys(config).sort().join(',')!=='path,reasoningEffort,sha256'||config.reasoningEffort!=='none'||typeof config.path!=='string'||!path.isAbsolute(config.path)||config.sha256!==REFERENCE.sha256)throw Error('review_context_invalid');
 const file=config.path,id=identity(file);let acquired=null;
 const verify=()=>{if(identity(file)!==id)throw Error('review_context_stale');if(acquired&&hash(fs.readFileSync(file))!==REFERENCE.sha256)throw Error('review_context_stale');};
 return {catalog:REFERENCE,verify,read(){verify();const bytes=fs.readFileSync(file);if(hash(bytes)!==REFERENCE.sha256)throw Error('review_context_stale');acquired=bytes;return {...REFERENCE,content:new TextDecoder('utf8',{fatal:true}).decode(bytes),source_kind:'public-source-cache'};}};
}
function unwrap(raw){
 let v;try{v=strictJson(raw);}catch{throw Error('review_result_invalid');}
 if(!v||Object.keys(v).sort().join(',')!=='reference_request,review_result,status')throw Error('review_result_invalid');
 if(v.status==='needs_reference'&&v.review_result===null&&v.reference_request&&typeof v.reference_request==='object')return v.reference_request;
 if(v.status==='review_result'&&v.reference_request===null&&v.review_result&&typeof v.review_result==='object')return v.review_result;
 throw Error('review_result_invalid');
}
function request(raw,{role,requestId}){
 const v=unwrap(raw);
 if(v?.status!=='needs_reference')return null;
 if(Object.keys(v).sort().join(',')!=='missing_basis,reference_id,request_id,role,status'||v.role!==role||v.request_id!==requestId||v.reference_id!==REFERENCE.id||typeof v.missing_basis!=='string'||!v.missing_basis.length||v.missing_basis.length>600||/[\x00-\x1f<>]/.test(v.missing_basis))throw Error('review_context_request_refused');
 return v;
}
module.exports={load,request,unwrap,REFERENCE};
