'use strict';
const fs=require('node:fs'),path=require('node:path'),{createHash}=require('node:crypto');
const {strictJson}=require('./mcp');
const sha=b=>createHash('sha256').update(b).digest('hex');
const DOMAIN_SCOPE=Object.freeze({specification:'required',wording_authority:'required',runtime_behavior:'out_of_scope',implementation_code:'out_of_scope'});
function snapshot(file,hash){
 if(typeof file!=='string'||!path.isAbsolute(file)||!/^[a-f0-9]{64}$/.test(hash))throw Error('review_rework_source_invalid');
 const ids=[];for(let p=path.resolve(file);;p=path.dirname(p)){const s=fs.lstatSync(p,{bigint:true});if(s.isSymbolicLink()||fs.realpathSync(p).toLowerCase()!==p.toLowerCase())throw Error('review_rework_source_invalid');ids.push([p,String(s.ino)]);if(p===path.dirname(p))break;}
 const stat=fs.statSync(file);if(!stat.isFile()||stat.nlink!==1||stat.size>1000000)throw Error('review_rework_source_invalid');
 const bytes=fs.readFileSync(file);if(sha(bytes)!==hash)throw Error('review_rework_source_stale');return {bytes,id:JSON.stringify(ids)};
}
function load(config,parent,requirements,artifactHash){
 if(!config||Object.keys(config).sort().join(',')!=='checkpoint,finding,prior'||!requirements.classification_revision||requirements.classification_revision!=='qa-domain-v2')throw Error('review_rework_invalid');
 const sources={};for(const key of ['prior','finding','checkpoint']){const v=config[key];if(!v||Object.keys(v).sort().join(',')!=='path,sha256')throw Error('review_rework_invalid');sources[key]=snapshot(v.path,v.sha256);}
 let old,finding,checkpoint;try{old=strictJson(sources.prior.bytes.toString('utf8'));finding=strictJson(sources.finding.bytes.toString('utf8'));checkpoint=strictJson(sources.checkpoint.bytes.toString('utf8'));}catch{throw Error('review_rework_invalid');}
 const revisions=old.roles?.map(x=>x.result?.requirements_revision);
 if(!old.parent?.runId||old.parent.runId===parent.runId||old.artifactSha256!==artifactHash||old.technicalAcceptance!=='pending'||old.roles.length!==2||old.roles.some(x=>!x.received?.adopted||!x.result)||!revisions.every(x=>typeof x==='string'&&x===revisions[0])||revisions[0]===requirements.revision)throw Error('review_rework_origin_invalid');
 if(finding.schema!=='brownfield.design_finding/v1'||finding.source_run_id!==old.parent.runId||finding.cause!=='IMPLEMENTATION_DEFECT'||finding.outcome!=='IMPLEMENTATION_FIX'||finding.next_phase!=='manufacturing'||!finding.principle_refs?.length)throw Error('review_rework_finding_invalid');
 if(checkpoint.state!=='design_checkpoint_completed'||checkpoint.new_run_id!==parent.runId||checkpoint.source_run_id!==old.parent.runId||checkpoint.finding_id!==finding.finding_id||checkpoint.finding_sha256!==config.finding.sha256||checkpoint.prior_sha256!==config.prior.sha256||checkpoint.artifact_sha256!==artifactHash||checkpoint.requirements_revision!==requirements.revision||checkpoint.classification_revision!==requirements.classification_revision)throw Error('review_rework_checkpoint_invalid');
 const packet={source_run:old.parent.runId,source_request:old.outerRequestId,source_requirements_revision:revisions[0],source_classification_revision:'qa-flat-v1',prior_sha256:config.prior.sha256,artifact_sha256:artifactHash,new_run:parent.runId,requirements_revision:requirements.revision,classification_revision:requirements.classification_revision,checkpoint:'design_checkpoint_completed',finding:{id:finding.finding_id,cause:finding.cause,outcome:finding.outcome,next_phase:finding.next_phase,observation:finding.observation},disposition_scope:'Only the revised packet and returned classification are observable here. Implementation correctness belongs to external code QA and regression tests.',domain_scope:DOMAIN_SCOPE};
 return {packet,verify(){for(const key of Object.keys(sources)){const next=snapshot(config[key].path,config[key].sha256);if(next.id!==sources[key].id)throw Error('review_rework_source_stale');}}};
}
function validate(v,expected,text,strings){
 const keys=['role','request_id','artifact_sha256','requirements_revision','classification_revision','verdict','reason','evidence_refs','observations','findings','unknowns','domains',...(expected.findingId?['prior_disposition']:[]),'required_followup'];
 if(Object.keys(v).sort().join(',')!==keys.sort().join(',')||v.classification_revision!==expected.classificationRevision||!strings(v.observations)||!Array.isArray(v.domains)||v.domains.length!==4)throw Error('review_result_invalid');
 for(const [name,scope]of Object.entries(DOMAIN_SCOPE)){
  const d=v.domains.filter(x=>x?.name===name);if(d.length!==1)throw Error('review_result_invalid');const x=d[0];
  if(Object.keys(x).sort().join(',')!=='evidence_refs,name,reason,status'||!text(x.reason)||!['done','unknown','out_of_scope'].includes(x.status)||scope==='required'&&x.status==='out_of_scope'||scope==='out_of_scope'&&x.status!=='out_of_scope'||!Array.isArray(x.evidence_refs)||!x.evidence_refs.length||x.evidence_refs.length>8||x.evidence_refs.some(id=>!expected.evidenceIds.includes(id)))throw Error('review_result_invalid');
 }
 if(!expected.findingId)return;
 const p=v.prior_disposition;if(!p||Object.keys(p).sort().join(',')!=='evidence_refs,finding_id,reason,status'||p.finding_id!==expected.findingId||!['addressed','unresolved'].includes(p.status)||!text(p.reason)||!Array.isArray(p.evidence_refs)||!p.evidence_refs.length||p.evidence_refs.length>8||p.evidence_refs.some(id=>!expected.evidenceIds.includes(id)))throw Error('review_result_invalid');
}
module.exports={load,validate,DOMAIN_SCOPE};
