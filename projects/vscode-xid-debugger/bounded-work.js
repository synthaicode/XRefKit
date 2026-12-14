'use strict';
const fs=require('node:fs'),path=require('node:path'),{execFile}=require('node:child_process');
const {createHash}=require('node:crypto');
const {verify}=require('./run-reference'),{validate}=require('./reason-map');
const {compileEditResponse,applyPreparedEdit}=require('./edit-response');
const sha=b=>createHash('sha256').update(b).digest('hex');
const TARGET=path.join(__dirname,'reasons.ja.json'),CHECK=path.join(__dirname,'reason-check.js');
const KEYBOARD_CHECK='2026-11-28_check_chat_keyboard.cjs';
const KEYBOARD_SCOPE='bounded-chat-keyboard';
const KEYBOARD_REGION={startMarker:"  prompt.addEventListener('keydown',event=>{",endMarker:'\n  mode.addEventListener'};
const CHAT_REGION={startMarker:'function chatClient(){',endMarker:'\nfunction html(){'};
function ancestry(file){
  const parts=[];for(let p=path.resolve(file);;p=path.dirname(p)){
    const s=fs.lstatSync(p);if(s.isSymbolicLink()||fs.realpathSync(p).toLowerCase()!==p.toLowerCase())throw Error('bounded_work_path_refused');
    parts.push([p,s.dev,s.ino]);if(path.dirname(p)===p)break;
  }return JSON.stringify(parts);
}
function snapshot(file){const identity=ancestry(file),s=fs.statSync(file);if(!s.isFile()||s.nlink!==1||s.size>1048576)throw Error('bounded_work_path_refused');return {identity,bytes:fs.readFileSync(file)};}
function wrap(adapter,options,{runReference,allowed=()=>true,log=()=>{},onOutcome=()=>{},journal,selectedContext=false}){
  const keys=Object.keys(options||{}).sort().join(',');
  const legacy=['agents,beforeSha256,prompt','agents,beforeSha256,inspectPinnedFiles,prompt','agents,beforeSha256,inspectPinnedFiles,prompt,sourceTrial'];
  const validShape=selectedContext
    ? keys==='beforeSha256,checkerSha256,inspectPinnedFiles,prompt,sourceTrial'&&options.sourceTrial===true&&/^[a-f0-9]{64}$/.test(options.checkerSha256)
    : legacy.includes(keys)&&typeof options.agents==='string'&&options.agents.length<=12000;
  if(!validShape||(options.inspectPinnedFiles!==undefined&&options.inspectPinnedFiles!==true)||(options.sourceTrial!==undefined&&(options.sourceTrial!==true||options.inspectPinnedFiles!==true))||typeof options.prompt!=='string'||options.prompt.length>4000||!/^[a-f0-9]{64}$/.test(options.beforeSha256))throw Error('bounded_work_invalid_config');
  options=Object.freeze({...options});
  const target=options.sourceTrial?path.join(__dirname,'chat-view.js'):TARGET;
  const checker=options.sourceTrial?path.join(path.dirname(journal),selectedContext?KEYBOARD_CHECK:'2026-11-28_check_retry_button.cjs'):CHECK;
  const scope=selectedContext?KEYBOARD_SCOPE:options.sourceTrial?'bounded-chat-retry':'bounded-reason-map';
  const original=snapshot(target),checks=(options.sourceTrial?[checker]:[checker,path.join(__dirname,'reason-map.js'),path.join(__dirname,'mcp.js')]).map(file=>[file,snapshot(file)]);if(original.bytes.length>(options.sourceTrial?20000:4096)||(!options.sourceTrial&&original.bytes.includes(13))||original.bytes.subarray(0,3).equals(Buffer.from([239,187,191]))||!Buffer.from(new TextDecoder('utf-8',{fatal:true}).decode(original.bytes)).equals(original.bytes))throw Error('bounded_work_encoding_refused');const parent=ancestry(path.dirname(journal));const ledger=journal+(options.sourceTrial?'.source-edit.json':'.bounded-work.json');
  if(sha(original.bytes)!==options.beforeSha256)throw Error('bounded_work_stale_target');
  if(selectedContext&&sha(checks[0][1].bytes)!==options.checkerSha256)throw Error('bounded_work_check_changed');
  let consumed=false;
  return {hello:()=>adapter.hello(),models:()=>adapter.models(),sessionEvidence:adapter.sessionEvidence,dispose:adapter.dispose,async run(request,hooks){
    if(request.mode!=='normal')throw Error('comparison_effect_denied');
    let applied=false,record,ledgerIdentity;
    const gate=()=>{
      if(hooks.signal?.aborted||!allowed())throw Error('bounded_work_cancelled');
      const identity=verify(runReference);
      if(!identity.scopeIn.includes(scope)||identity.scopeOut.includes(scope))throw Error('bounded_work_scope_refused');
      if(ancestry(path.dirname(journal))!==parent)throw Error('bounded_work_path_refused');
      return identity;
    };
    const unchanged=()=>{const now=snapshot(target);if(now.identity!==original.identity||!now.bytes.equals(original.bytes))throw Error('bounded_work_stale_target');};
    const save=()=>{
      if(ancestry(ledger)!==ledgerIdentity)throw Error('bounded_work_ledger_changed');
      const fd=fs.openSync(ledger,'r+');
      try{
        const stat=fs.fstatSync(fd,{bigint:true}),live=fs.lstatSync(ledger,{bigint:true});
        if(!stat.isFile()||stat.ino!==live.ino||live.isSymbolicLink())throw Error('bounded_work_ledger_changed');
        fs.ftruncateSync(fd,0);
        fs.writeFileSync(fd,JSON.stringify(record,null,2)+'\n');
      }finally{fs.closeSync(fd);}
      const {requestId,status,afterSha256=null,checkerResult=null,reason=null}=record;
      onOutcome({requestId,status,afterSha256,checkerResult,reason});
    };
    const identity=gate();unchanged();
    const submitted=request.input?.[selectedContext?0:1];
    if(request.input?.length!==(selectedContext?1:2)||submitted?.kind!=='request'||submitted.text!==options.prompt||
       (selectedContext?submitted.role!=='user'||Object.keys(submitted).length!==3:
         request.input[0]?.kind!=='agents'||request.input[0].text!==options.agents))throw Error('bounded_work_packet_refused');
    if(consumed)throw Error('bounded_work_already_claimed');consumed=true;
    record={status:'claimed',requestId:request.requestId,identity,beforeSha256:options.beforeSha256,packetSha256:sha(JSON.stringify(request.input))};
    try{fs.writeFileSync(ledger,JSON.stringify(record,null,2)+'\n',{flag:'wx'});}catch{throw Error('bounded_work_already_claimed');}ledgerIdentity=ancestry(ledger);
    try{
      log(`source=host skill=${identity.skillId} linked_run=${identity.runId} request=${request.requestId} stage=work_claimed`);
      const inspect=()=>{
        gate();unchanged();
        for(const [source,check] of checks){const current=snapshot(source);if(current.identity!==check.identity||!current.bytes.equals(check.bytes))throw Error('bounded_work_check_changed');}
        const snapshots=[[target,original],...checks].filter(([file])=>path.basename(file)!=='mcp.js');
        const files=snapshots.map(([file,source])=>({
          path:path.basename(file),sha256:sha(source.bytes),text:new TextDecoder('utf-8',{fatal:true}).decode(source.bytes)
        }));
        record.inspected=files.map(({path,sha256})=>({path,sha256}));save();
        log('source=host request='+request.requestId+' stage=work_inspected '+JSON.stringify(record.inspected));
        return files;
      };
      const apply=async (result,contextReceipt)=>{
        gate();unchanged();
        if(!result||result.requestId!==request.requestId||result.mode!=='normal'||
           (selectedContext&&(!contextReceipt||!record.inspected)))throw Error('bounded_work_result_refused');
        if(contextReceipt)record.selectedContext=contextReceipt;
        const value=options.sourceTrial?null:validate(result.text);
        const bytes=options.sourceTrial
          ? compileEditResponse(original.bytes,result.text,selectedContext?KEYBOARD_REGION:CHAT_REGION)
          : Buffer.from(JSON.stringify(value,null,2)+'\n','utf8');
        record.status='generated';record.generatedSha256=sha(Buffer.from(result.text));record.afterSha256=sha(bytes);save();
        const test=async file=>{
          gate();
          for(const [source,check] of checks){const current=snapshot(source);if(current.identity!==check.identity||!current.bytes.equals(check.bytes))throw Error('bounded_work_check_changed');}
          const env={SystemRoot:process.env.SystemRoot||'C:\\Windows',ELECTRON_RUN_AS_NODE:'1'};
          const expected=selectedContext?'chat_keyboard_valid':options.sourceTrial?'chat_retry_valid':'reason_map_valid';
          await new Promise((resolve,reject)=>execFile(process.execPath,[checker,file,record.afterSha256],{shell:false,windowsHide:true,timeout:10000,maxBuffer:8192,env,signal:hooks.signal},(e,stdout)=>e||stdout.trim()!==expected?reject(Error('bounded_work_check_failed')):resolve()));
          return expected;
        };
        record.checkerResult=await applyPreparedEdit({
          target,bytes,precheck:options.sourceTrial,check:test,
          permitApply:()=>{gate();unchanged();},
          readApplied:()=>{gate();return snapshot(target).bytes;},
          onApplied:()=>{applied=true;record.status='applied_unverified';save();}
        });
        record.status='verified';save();log(`source=host skill=${identity.skillId} linked_run=${identity.runId} request=${request.requestId} stage=work_verified sha256=${record.afterSha256}`);
        if(contextReceipt)return ledger;
        if(options.inspectPinnedFiles)return result;
        return {...result,text:'限定作業完了: reasons.ja.json を適用し固定データ検証に合格しました。\n'+JSON.stringify(value)};
      };
      if(selectedContext)return await adapter.run(request,{...hooks,prepareWork:inspect,completeWork:apply});
      let wireRequest=request,wireHooks=hooks;
      if(options.inspectPinnedFiles){
        const files=inspect();
        wireRequest={...request,input:[
          {...request.input[0],text:request.input[0].text+'\n\nPinned files read by the extension:\n'+JSON.stringify(files)},
          request.input[1]
        ]};
        const wireHash=sha(JSON.stringify(wireRequest));
        wireHooks={...hooks,emit:event=>{
          if(event.type!=='sent')return hooks.emit(event);
          if(event.sha256!==wireHash)throw Error('bounded_work_packet_refused');
          return hooks.emit({...event,sha256:sha(JSON.stringify(request))});
        }};
      }
      return await apply(await adapter.run(wireRequest,wireHooks));
    }catch(e){
      if(record.status!=='verified')record.status=applied?'applied_unverified':'held';
      record.reason=/^(bounded_work_|run_reference_|runtime_)[a-z_]+$/.test(e.message)?e.message:'adapter_failed';
      save();throw Error(record.status==='applied_unverified'?'bounded_work_applied_unverified':record.reason);
    }
  }};
}
module.exports={wrap,TARGET};
