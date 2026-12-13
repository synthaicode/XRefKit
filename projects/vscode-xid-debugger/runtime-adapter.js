'use strict';
const fs=require('node:fs'),path=require('node:path');
const {spawn}=require('node:child_process');
const {createHash}=require('node:crypto');
const {strictJson}=require('./mcp');
const context=require('./context-selection');
const {createExecutionTrace,settledUsage}=require('./runtime-trace');
const {imageCapability,readImages}=require('./clipboard-images');
const DOCUMENT_HASH='d714cf143ab86878b1bce0708707cb595fef5ee5aa614f033735bfbe689ffcb6';
const TOOL={type:'function',name:'read_public_startup',description:'Read the public XRefKit startup contract by XID.',strict:true,parameters:{type:'object',properties:{xid:{type:'string',enum:['C3A1F78D9B22']}},required:['xid'],additionalProperties:false}};
const TOOL_HASH=createHash('sha256').update(JSON.stringify(TOOL)).digest('hex');
const hash=b=>createHash('sha256').update(b).digest('hex');
const responseId=value=>typeof value==='string'&&/^resp_[A-Za-z0-9_-]+$/.test(value);
const executionId=value=>typeof value==='string'&&/^[a-f0-9]{32}$/.test(value);
const callId=value=>typeof value==='string'&&/^call_[A-Za-z0-9_-]{1,195}$/.test(value);
const protocolId=value=>typeof value==='string'&&/^[A-Za-z0-9._:-]{1,200}$/.test(value);
const sha256=value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value);
const providerStatuses=['queued','in_progress','completed','failed','incomplete','cancelled'];
const knowledgeToolHash=hash(JSON.stringify(context.knowledgeTool));

function providerDetails(value){
  if(!value||typeof value!=='object'||Array.isArray(value))return null;
  const result={};
  for(const key of ['reason','providerCode','requestId','clientRequestId'])
    if(protocolId(value[key]))result[key]=value[key];
  if(providerStatuses.includes(value.providerStatus))result.providerStatus=value.providerStatus;
  if(responseId(value.responseId))result.responseId=value.responseId;
  if(Number.isInteger(value.httpStatus)&&value.httpStatus>=100&&value.httpStatus<600)result.httpStatus=value.httpStatus;
  if(Number.isInteger(value.round)&&value.round>=0&&value.round<100)result.round=value.round;
  if(typeof value.refusal==='string')result.refusal=value.refusal.slice(0,4096);
  return Object.keys(result).length?result:null;
}

function contextEvidence(selection,value,requestId,sessionId){
  const skill=selection?.skills.find(entry=>entry.id===value?.skill&&entry.sha256===value.skillHash);
  if(!skill||!protocolId(requestId)||value.requestId!==requestId||
     !responseId(value.responseId)||!callId(value.callId)||!sha256(value.bodySha256)||
     (value.skillXid!==undefined&&value.skillXid!==skill.xid)||
     (value.sessionId!==undefined&&(!protocolId(sessionId)||value.sessionId!==sessionId))||
     (value.executionId!==undefined&&!executionId(value.executionId))||
     (value.providerStatus!==undefined&&!providerStatuses.includes(value.providerStatus))||
     !Array.isArray(value.documents)||value.documents.length>3||new Set(value.documents.map(d=>d?.xid)).size!==value.documents.length||
     value.documents.some(d=>!d||!selection.documents.some(x=>x.xid===d.xid&&x.sha256===d.sha256)))
    throw Error('runtime_context_evidence_invalid');
  const trace={requestId,skill:skill.id,skillXid:skill.xid,skillHash:skill.sha256,
    documents:value.documents.map(d=>({xid:d.xid,sha256:d.sha256})),responseId:value.responseId,
    callId:value.callId,bodySha256:value.bodySha256};
  for(const key of ['sessionId','executionId','providerStatus'])if(value[key]!==undefined)trace[key]=value[key];
  return trace;
}

function recoveryResult(value,selection){
  if(!value||!['recovered','hold','already_delivered'].includes(value.status))throw Error('runtime_recovery_invalid');
  const result={status:value.status};
  if(protocolId(value.reason))result.reason=value.reason;
  if(responseId(value.responseId))result.responseId=value.responseId;
  if(protocolId(value.requestId))result.requestId=value.requestId;
  if(protocolId(value.clientRequestId))result.clientRequestId=value.clientRequestId;
  if(protocolId(value.xRequestId))result.xRequestId=value.xRequestId;
  if(executionId(value.executionId))result.executionId=value.executionId;
  if(protocolId(value.sessionId))result.sessionId=value.sessionId;
  if(providerStatuses.includes(value.providerStatus))result.providerStatus=value.providerStatus;
  if(Number.isSafeInteger(value.costMicrousd)&&value.costMicrousd>=0)result.costMicrousd=value.costMicrousd;
  if(Object.hasOwn(value,'contextAcceptance')){
    if(!result.sessionId||!result.executionId)throw Error('runtime_recovery_invalid');
    result.contextAcceptance=contextEvidence(selection,value.contextAcceptance,result.requestId,result.sessionId);
  }
  if(value.status==='recovered'){
    if(!result.responseId||!result.requestId||!result.executionId||!result.sessionId||
       typeof value.text!=='string'||!value.text.trim()||value.text.length>100000)
      throw Error('runtime_recovery_invalid');
    result.text=value.text;
  }
  return result;
}

function recoveryProbeResult(value){
  if(value?.eligible===false)return {eligible:false};
  if(value?.eligible===true&&responseId(value.responseId))return {eligible:true,responseId:value.responseId};
  throw Error('runtime_recovery_invalid');
}
function config(value){
  const keys=['python','corePython','runLog','bindingRequest','scope','apiConfig','journal','project','prices','purpose','capMicrousd','reservationMicrousd','maxOutputTokens','maxInputBytes','deadlineMs','allowStoredResponses'];
  const optional=['readTool','boundedWork','reviewWork','qaIntegration','qaHandoff','contextSelection','sessionTrial','workspaceTools','p20Trial'];
  if(!value||Object.keys(value).some(k=>!keys.includes(k)&&!optional.includes(k))||keys.some(k=>!Object.hasOwn(value,k)))throw Error('runtime_invalid_config');
  for(const key of ['python','corePython','runLog','bindingRequest','apiConfig','journal'])if(typeof value[key]!=='string'||!path.isAbsolute(value[key])||value[key].includes('\0'))throw Error('runtime_invalid_config');
  const c=JSON.parse(JSON.stringify(value));
  try{for(const [file,key]of [['runLog','runSha256'],['bindingRequest','requestSha256']]){if(fs.statSync(c[file]).size>1048576)throw Error();c[key]=hash(fs.readFileSync(c[file]));}}catch{throw Error('runtime_reference_unavailable');}
  if(c.allowStoredResponses!==true||!Number.isInteger(c.deadlineMs)||c.deadlineMs<1000||c.deadlineMs>120000)throw Error('runtime_invalid_config');
  if(c.readTool!==undefined)c.readTool=require('./mcp').validateConfig(c.readTool);
  if(c.contextSelection!==undefined){
    if(!c.readTool||c.scope!=='project8-context-read'||c.reviewWork||c.qaIntegration||c.qaHandoff||
       (c.boundedWork&&(!c.sessionTrial||c.boundedWork.sourceTrial!==true||!c.boundedWork.checkerSha256)))
      throw Error('runtime_invalid_context_selection');
    c.contextSelection=context.configure(c.contextSelection,c.sessionTrial?.contextFlow==='skill_then_xid');
  }
  if(c.sessionTrial!==undefined){
    if(!c.contextSelection)throw Error('runtime_session_invalid_config');
    c.sessionTrial=require('./session-trial').validate(c.sessionTrial);
  }
  if(c.workspaceTools!==undefined&&(!c.sessionTrial||!c.contextSelection||c.boundedWork!==undefined))
    throw Error('runtime_workspace_tools_config');
  if(c.sessionTrial?.contextFlow==='skill_then_xid'&&
     (c.contextSelection.documents.length||c.workspaceTools!==undefined||c.boundedWork!==undefined))
    throw Error('runtime_session_invalid_config');
  if(c.p20Trial!==undefined){
    const trial=c.p20Trial;
    if(!c.workspaceTools||!trial||typeof trial!=='object'||Array.isArray(trial)||
       !Object.keys(trial).length||Object.keys(trial).some(k=>!['workerMaxOutputTokens','pauseAfterWorkerReceipt'].includes(k))||
       (trial.workerMaxOutputTokens!==undefined&&(!Number.isInteger(trial.workerMaxOutputTokens)||
          trial.workerMaxOutputTokens<16||trial.workerMaxOutputTokens>c.maxOutputTokens))||
       (trial.pauseAfterWorkerReceipt!==undefined&&typeof trial.pauseAfterWorkerReceipt!=='boolean'))
      throw Error('runtime_p20_trial_config');
  }
  return c;
}
function userConfig(inspected){if(!inspected||['workspaceValue','workspaceFolderValue','workspaceLanguageValue','workspaceFolderLanguageValue'].some(k=>inspected[k]!==undefined))throw Error('runtime_workspace_config_refused');return config(inspected.globalValue);}
function exchange(c,operation,request,signal,onEvent=()=>{},spawnFn=spawn,allowed=()=>true,continuation=null,reviewReasoningEffort=null,reviewProfile=null,sessionTurn=null,workspaceOrigin=null){
  if(signal?.aborted)return Promise.reject(Error('runtime_cancelled'));
  if(!allowed())return Promise.reject(Error('runtime_host_refused'));
  if(operation==='run'&&request.mode!=='normal')return Promise.reject(Error('comparison_effect_denied'));
  return new Promise((resolve,reject)=>{
    const {python,readTool,boundedWork,reviewWork,qaIntegration,qaHandoff,contextSelection,sessionTrial,workspaceTools,p20Trial,...settings}=c;
    const sequenced=sessionTurn?.payload.contextFlow==='skill_then_xid';
    if(sessionTurn)settings.sessionPayload=sessionTurn.payload;
    if(readTool)settings.readTool=true;
    if(contextSelection)settings.contextSelection={...contextSelection,tool:context.toolFor(contextSelection,sequenced)};
    if(contextSelection&&boundedWork)settings.selectedWork=true;
    if(continuation)settings.continuation=continuation;
    if(reviewReasoningEffort)settings.reviewReasoningEffort=reviewReasoningEffort;
    if(reviewProfile)settings.reviewProfile=reviewProfile;
    let toolSeen=false;
    const toolAbort=new AbortController(), deadline=Date.now()+c.deadlineMs;
    let child,buffer=Buffer.alloc(0),result,done=false,stopped=false,interrupted=false,stopDetails;
    const workTools=sessionTurn?.workTools;
    if(workTools)settings.workspaceTools=workTools.definitions;
    if(workspaceOrigin)settings.workspaceOrigin=workspaceOrigin;
    if(operation==='run'&&p20Trial)settings.p20Trial=p20Trial;
    let workReceipt,workPending=false,requireStopRecord=false,stopRecorded=false;
    let selectedRoute,workerBodySha,acceptedContext;
    let sequenceReceipt, sequencePending=false;
    const sequenceReplies=new Map(), sequencePrepared=new Map();
    const finish=(error,value)=>{
      if(done)return;
      done=true;
      if(requireStopRecord){
        const details={...stopDetails,...error?.runtimeDetails,stopRecorded};
        error=Object.assign(Error(stopRecorded?'runtime_cancelled':'runtime_stop_unconfirmed'),{runtimeDetails:details});
      }
      toolAbort.abort();
      if(error)sessionTurn?.workspaceAbort?.abort();
      clearTimeout(timer);
      clearTimeout(effectTimer);
      signal?.removeEventListener('abort',abort);
      if(error&&child&&child.exitCode===null&&child.signalCode===null){
        child.stdin.end();
        if(process.platform==='win32'&&Number.isInteger(child.pid)){
          const killer=spawn(path.join(process.env.SystemRoot||'C:\\Windows','System32','taskkill.exe'),['/PID',String(child.pid),'/T','/F'],{shell:false,windowsHide:true,stdio:'ignore'});
          killer.on('error',()=>{});
        }else child.kill();
      }
      error?reject(error):resolve(value);
    };
    const publish=event=>{
      try{onEvent(event);}catch{
        if(!stopped||event.type!=='runtime.context_accepted')finish(Error('runtime_observation_failed'));
      }
    };
    const abort=()=>{
      if(workTools&&signal?.aborted&&signal.reason!=='runtime_observation_interrupted')requireStopRecord=true;
      if(stopped)return;
      stopped=true;
      interrupted=signal?.reason==='runtime_observation_interrupted'||Boolean(workspaceOrigin&&!signal?.aborted);
      try{
        if(interrupted)child.stdin.end();
        else child.stdin.write(JSON.stringify({operation:'cancel',requestId:request?.requestId})+'\n');
      }catch{}
      toolAbort.abort();
      sessionTurn?.workspaceAbort?.abort();
    };
    const toolAllowed=()=>!done&&!stopped&&!signal?.aborted&&Date.now()<deadline&&allowed();
    const requireToolAllowed=()=>{
      if(!toolAllowed())throw Error('runtime_cancelled');
      if(strictJson(fs.readFileSync(c.apiConfig,'utf8')).enabled!==true)throw Error('runtime_api_disabled');
    };
    async function knowledgeTool(value){
      const {arguments:args,executionId:execution,responseId:response,callId:call}=value;
      const {xid}=args??{};
      if(!sequenced||!sessionTurn.contextSteps.length||sequencePending||value.requestId!==request.requestId||
         value.name!==context.knowledgeTool.name||value.schemaSha256!==knowledgeToolHash||
         !args||Object.keys(args).join()!=='xid'||!/^[A-F0-9]{12}$/.test(xid)||
         !responseId(response)||!executionId(execution)||!callId(call)||sequenceReplies.has(call)||
         [...sequenceReplies.values()].some(reply=>reply.originatingResponseId===response)||
         sequenceReceipt?.responseId!==response||sequenceReceipt.executionId!==execution)
        return finish(Error('runtime_tool_refused'));
      sequencePending=true;
      try{
        requireToolAllowed();
        require('./run-reference').verify(sessionTurn.workReference);
        const output=await sessionTurn.session.readKnowledge(sessionTurn,request,value,toolAbort.signal);
        requireToolAllowed();
        const frame=JSON.stringify({operation:'tool_result',requestId:request.requestId,
          responseId:response,callId:call,output})+'\n';
        if(Buffer.byteLength(frame)>65536)throw Error('runtime_tool_result_too_large');
        sequenceReplies.set(call,{name:value.name,xid,status:output.status,contentHash:output.contentHash,
          originatingResponseId:response,round:sequenceReceipt.round+1});
        child.stdin.write(frame);
      }catch(error){
        sessionTurn.logFailure(error);
        if(!stopped)finish(Error('runtime_tool_failed'));
      }finally{sequencePending=false;}
    }
    async function workspaceTool(value){
      const definition=workTools?.definitions.find(tool=>tool.name===value.name);
      if(!definition||operation!=='run'||!toolSeen||!sessionTurn.contextReceipt||stopped||workPending||
         value.requestId!==request.requestId||!executionId(value.executionId)||
         !responseId(value.responseId)||!callId(value.callId)||
         workReceipt?.executionId!==value.executionId||workReceipt.responseId!==value.responseId||
         value.schemaSha256!==hash(JSON.stringify(definition))||
         value.callId===sessionTurn.contextReceipt.callId||
         !value.arguments||typeof value.arguments!=='object'||Array.isArray(value.arguments)||
         sessionTurn.workspaceCalls.some(item=>item.callId===value.callId||item.responseId===value.responseId))
        return finish(Error('runtime_workspace_tool_refused'));

      workPending=true;
      const {name,executionId:execution,responseId:response,callId:call,arguments:args}=value;
      const evidence={name,executionId:execution,responseId:response,callId:call,arguments:args,output:null};
      sessionTurn.workspaceCalls.push(evidence);
      try{
        if(done||stopped||signal?.aborted||Date.now()>=deadline||!allowed())
          throw Error('runtime_cancelled');
        publish({type:'runtime.workspace_tool_started',requestId:request.requestId,name,callId:call});
        const output=await workTools.invoke(name,args);
        evidence.output=output;
        publish({type:'runtime.workspace_tool_finished',requestId:request.requestId,name,callId:call,output});
        if(done||stopped||signal?.aborted||Date.now()>=deadline||!allowed())
          throw Error('runtime_cancelled');
        const frame=JSON.stringify({operation:'tool_result',requestId:request.requestId,callId:call,responseId:response,output})+'\n';
        if(Buffer.byteLength(frame)>65536)throw Error('runtime_workspace_result_too_large');
        publish({type:'runtime.workspace_action',requestId:request.requestId,name,
          executionId:execution,responseId:response,callId:call,output});
        if(!done&&!stopped)child.stdin.write(frame);
      }catch(error){
        sessionTurn.logFailure(error);
        if(!stopped)finish(Error('runtime_workspace_tool_failed'));
      }finally{workPending=false;}
    }
    const effectTimer=setTimeout(abort,c.deadlineMs);
    const timer=setTimeout(()=>{stopped=true;finish(Error('runtime_timeout_unconfirmed'));},c.deadlineMs+65000);
    try{child=spawnFn(python,['-I','-B',path.join(__dirname,'runtime_bridge.py')],{shell:false,windowsHide:true,stdio:['pipe','pipe','pipe']});}catch{finish(Error('runtime_spawn_failed'));return;}
    child.stderr.on('data',()=>{});child.on('error',()=>finish(Error('runtime_process_failed')));
    child.stdin.on('error',()=>finish(Error('runtime_pipe_failed')));
    child.stdout.on('data',chunk=>{
      if(done)return;
      buffer=Buffer.concat([buffer,chunk]);if(buffer.length>2097152){finish(Error('runtime_frame_limit'));return;}
      for(let n;(n=buffer.indexOf(10))>=0;){const line=buffer.subarray(0,n);buffer=buffer.subarray(n+1);let value;
        try{value=strictJson(new TextDecoder('utf-8',{fatal:true}).decode(line));}catch{finish(Error('runtime_invalid_frame'));return;}
        if(!value||typeof value!=='object'||Array.isArray(value)){finish(Error('runtime_invalid_frame'));return;}
        if(value.type==='runtime.stop_recorded'){
          if(requireStopRecord&&value.requestId===request.requestId)stopRecorded=true;
          continue;
        }
        if(value.type==='error'){
          const code=/^runtime_[a-z_]+$/.test(value.code)?value.code:'runtime_failed';
          const details=providerDetails(value.details)||stopDetails;
          finish(Object.assign(Error(interrupted?'runtime_observation_interrupted':code),{runtimeDetails:details}));
          return;
        }
        if(workTools&&value.type==='runtime.prepared'&&value.round===1&&sha256(value.sha256))
          workerBodySha=value.sha256;
        if(sequenced&&value.type==='runtime.prepared'&&Number.isInteger(value.round)&&sha256(value.sha256))
          sequencePrepared.set(value.round,value.sha256);
        if(sequenced&&value.type==='runtime.receipt'){
          sequenceReceipt=value.requestId===request.requestId&&value.outcome?.provider_status==='completed'&&
            executionId(value.executionId)&&responseId(value.outcome.response_id)&&Number.isInteger(value.round)
            ?{executionId:value.executionId,responseId:value.outcome.response_id,round:value.round}:undefined;
          if(sequenceReceipt?.round>0){
            const step=sessionTurn.contextSteps.at(-1);
            if(!step||['round','executionId','responseId'].some(key=>step[key]!==sequenceReceipt[key])){
              if(!stopped){finish(Error('runtime_context_evidence_invalid'));return;}
              sequenceReceipt=undefined;
            }
          }
        }
        if(value.type==='runtime.context_step'){
          if(!sequenced){finish(Error('runtime_context_evidence_invalid'));return;}
          const planned=sequenceReplies.get(value.callId);
          if(!planned||value.requestId!==request.requestId||!executionId(value.executionId)||
             !responseId(value.responseId)||!providerStatuses.includes(value.providerStatus)||
             !sha256(value.bodySha256)||
             sequencePrepared.get(value.round)!==value.bodySha256||
             ['name','xid','status','contentHash','originatingResponseId','round'].some(key=>value[key]!==planned[key])||
             sessionTurn.contextSteps.some(step=>step.callId===value.callId)){
            finish(Error('runtime_context_evidence_invalid'));return;
          }
          const trace={requestId:value.requestId,executionId:value.executionId,responseId:value.responseId,
            callId:value.callId,bodySha256:value.bodySha256,providerStatus:value.providerStatus,...planned};
          sessionTurn.contextSteps.push(trace);
          publish({type:value.type,...trace});
          continue;
        }
        if(value.type==='runtime.context_accepted'){
          if(workTools&&operation==='run'&&allowed()){
            try{
              const trace=contextEvidence(contextSelection,value,request.requestId,request.sessionId);
              if(selectedRoute?.callId!==trace.callId||selectedRoute.skill.id!==trace.skill||
                 workerBodySha!==trace.bodySha256||selectedRoute.documents.length!==trace.documents.length||
                 selectedRoute.documents.some((doc,index)=>doc.xid!==trace.documents[index].xid))
                throw Error('runtime_context_evidence_invalid');
              const encoded=JSON.stringify(trace);
              if(acceptedContext&&acceptedContext!==encoded)throw Error('runtime_context_evidence_invalid');
              if(!acceptedContext){acceptedContext=encoded;publish({type:value.type,...trace});}
            }catch(error){if(!stopped){finish(error);return;}}
          }
          continue;
        }
        if(stopped&&value.type!=='runtime.stopped'&&(interrupted||value.type!=='runtime.retry'))continue;
        if(['models','result','recovery','recovery_probe'].includes(value.type)){
          if(workspaceOrigin&&!allowed()){finish(Error('runtime_workspace_origin_unverified'));return;}
          const expected={models:'models',run:'result',recover:'recovery',probe_recovery:'recovery_probe'}[operation];
          if(value.type!==expected||result!==undefined){finish(Error('runtime_invalid_result'));return;}
          if(operation==='run'){
            if(!value.result||value.result.requestId!==request.requestId||value.result.mode!==request.mode||
               typeof value.result.text!=='string'||value.result.text.length>100000||
               (workTools&&(workPending||!responseId(value.result.responseId)||value.result.responseId!==workReceipt?.responseId))||
               (sequenced&&(!sessionTurn.contextSteps.length||!sequenceReceipt||value.result.responseId!==sequenceReceipt.responseId))){
              finish(Error('runtime_invalid_result'));return;
            }
            child.stdin.write(JSON.stringify({operation:'ack',requestId:request.requestId})+'\n');
          }else if(operation==='recover'){
            try{value.result=recoveryResult(value.result,contextSelection);}catch(error){finish(error);return;}
            if(value.result.status==='recovered')child.stdin.write(JSON.stringify({operation:'ack'})+'\n');
          }else if(operation==='probe_recovery'){
            try{value.result=recoveryProbeResult(value.result);}catch(error){finish(error);return;}
          }
          result=value;
        }
        else if(value.type==='runtime.tool'){
          if(stopped)continue;
          if(!readTool||operation!=='run'||stopped||toolSeen||value.requestId!==request.requestId||!/^call_[A-Za-z0-9_-]{1,195}$/.test(value.callId)||!/^resp_[A-Za-z0-9_-]+$/.test(value.responseId)||!/^[a-f0-9]{32}$/.test(value.executionId)){finish(Error('runtime_tool_refused'));return;}
          if(sequenced&&(sequenceReceipt?.responseId!==value.responseId||
             sequenceReceipt.executionId!==value.executionId||sequenceReceipt.round!==0)){finish(Error('runtime_tool_refused'));return;}
          let selection;
          try{
            if(contextSelection)selection=context.accept(contextSelection,value,sequenced);
            else if(value.name!=='read_public_startup'||JSON.stringify(value.arguments)!==JSON.stringify({xid:'C3A1F78D9B22'})||value.schemaSha256!==TOOL_HASH)throw Error('runtime_tool_refused');
          }catch{finish(Error('runtime_tool_refused'));return;}
          if(selection)selectedRoute={...selection,callId:value.callId};
          toolSeen=true;publish({type:'runtime.tool_accepted',requestId:value.requestId,executionId:value.executionId,
            callId:value.callId,name:value.name,
            schemaSha256:value.schemaSha256,...(selection?{skill:selection.skill.id,skillXid:selection.skill.xid}:{})});
          (async()=>{try{
            for(const [file,key]of [['runLog','runSha256'],['bindingRequest','requestSha256']])if(hash(fs.readFileSync(c[file]))!==c[key])throw Error('runtime_binding_stale');
            if(done||stopped||signal?.aborted||Date.now()>=deadline||!allowed())throw Error('runtime_cancelled');
            const api=strictJson(fs.readFileSync(c.apiConfig,'utf8'));if(api.enabled!==true)throw Error('runtime_api_disabled');
            const options={config:readTool,mode:request.mode,signal:toolAbort.signal,includeContent:true,log:line=>{if(!done&&!stopped)publish({type:'runtime.mcp_log',line:`${line} runtime_request=${value.requestId} model_call=${value.callId}`});}};
            let output;
            if(selection){
              output=sessionTurn
                ? await sessionTurn.session.load(sessionTurn,request,selection,value,toolAbort.signal,sessionTurn.onBound)
                : await context.load(selection,options,()=>!done&&!stopped&&!signal?.aborted&&Date.now()<deadline&&allowed());
              if(settings.selectedWork){
                if(!sessionTurn?.prepareWork||!selection.documents.length)throw Error('runtime_selected_work_unbound');
                output.work=sessionTurn.prepareWork();
              }
            }else{
              const doc=await require('./mcp').readXid({...options,xid:value.arguments.xid});
              if(doc.contentHash!==DOCUMENT_HASH)throw Error('runtime_tool_result_mismatch');
              output={xid:doc.xid,content:doc.content,contentHash:doc.contentHash};
            }
            if(done||stopped||signal?.aborted||Date.now()>=deadline||!allowed())throw Error('runtime_cancelled');
            if(sequenced)sequenceReplies.set(value.callId,{name:value.name,xid:output.skill.xid,status:'ok',
              contentHash:output.skill.contentHash,originatingResponseId:value.responseId,round:1});
            publish({type:'runtime.context_tool_finished',name:value.name,callId:value.callId});
            child.stdin.write(JSON.stringify({operation:'tool_result',requestId:request.requestId,callId:value.callId,
              ...(sequenced?{responseId:value.responseId}:{}),output})+'\n');
          }catch(error){if(sessionTurn)sessionTurn.logFailure(error);if(!stopped)finish(Error('runtime_tool_failed'));}})();
        }
        else if(value.type==='runtime.knowledge_tool'){
          if(!stopped)void knowledgeTool(value);
        }
        else if(value.type==='runtime.workspace_tool'){
          if(stopped)continue;
          if(!workTools){finish(Error('runtime_workspace_tool_refused'));return;}
          if(workPending){finish(Error('runtime_workspace_tool_refused'));return;}
          sessionTurn.workspaceFlight=workspaceTool(value);
        }
        else if(['runtime.admitted','runtime.prepared','runtime.receipt','runtime.stopped','runtime.tool_sent',
          'runtime.context_sent','runtime.provider_pending','runtime.retry'].includes(value.type)){
          if(value.type==='runtime.stopped')stopDetails=providerDetails(value.details||value)||stopDetails;
          if(workTools&&value.type==='runtime.receipt'&&value.round>=1){
            workReceipt=value.outcome?.provider_status==='completed'&&executionId(value.executionId)&&responseId(value.outcome.response_id)
              ? {executionId:value.executionId,responseId:value.outcome.response_id}:undefined;
          }
          if(!stopped||value.type==='runtime.stopped'||value.type==='runtime.retry')publish(value);
        }
        else{finish(Error('runtime_unknown_event'));return;}
      }
    });
    child.on('close',code=>{
      if(stopped)finish(Object.assign(Error(interrupted?'runtime_observation_interrupted':'runtime_cancelled'),{runtimeDetails:stopDetails}));
      else if(code!==0||buffer.length||!result)finish(Error('runtime_result_unavailable'));
      else finish(null,result);
    });
    signal?.addEventListener('abort',abort,{once:true});
    child.stdin.write(JSON.stringify({operation,config:settings,...(request?{request}:{})})+'\n');
    if(operation==='models'||operation==='probe_recovery')child.stdin.end();
  });
}
function create(c,{log=()=>{},spawnFn,allowed=()=>true,runReference,onWorkOutcome=()=>{},onReviewOutcome=()=>{},isDirty=()=>false,workspaceRootForTarget=()=>null,observe=()=>{},verifiedInventory=[],continuation=null,reviewReasoningEffort=null,reviewProfile=null}={}){
  let available=[...verifiedInventory];let sessionPending=false;
  const sessionTrial=c.sessionTrial?require('./session-trial'):null;
  const session=sessionTrial?.create(c,log);
  const workspace=c.workspaceTools===undefined?null:require('./workspace-tools').create(c.workspaceTools,{recoveryOnlyIfTargetChanged:true});
  const imageInput=continuation||reviewReasoningEffort||reviewProfile?undefined:imageCapability(c);
  workspace?.assertActive(workspaceRootForTarget);
  const scopedAllowed=()=>{
    if(!allowed())return false;
    try{workspace?.assertActive(workspaceRootForTarget);return true;}
    catch{return false;}
  };
  async function recoveryExchange(operation,signal){
    if(!workspace||!allowed())throw Error('runtime_host_refused');
    if(sessionPending)throw Error('runtime_session_busy');
    if(runReference)require('./run-reference').verify(runReference);
    const origin=workspace.verifyOrigin(workspaceRootForTarget,isDirty);
    const recoveryAllowed=()=>{
      if(!allowed())return false;
      try{workspace.verifyOrigin(workspaceRootForTarget,isDirty);return true;}
      catch{return false;}
    };
    if(operation==='recover')sessionPending=true;
    try{
      const response=await exchange(c,operation,null,signal,()=>{},spawnFn,recoveryAllowed,null,null,null,null,origin);
      if(!recoveryAllowed())throw Error('runtime_workspace_origin_unverified');
      return response.result;
    }finally{if(operation==='recover')sessionPending=false;}
  }
  const adapter={
    async hello(){
      const capabilities=['raw-input','cancel',c.readTool?'host-gated-public-read':'no-autonomous-tools','capture',
        ...(c.contextSelection?['selected-context']:[]),...(session?['session-protocol']:[]),
        ...(workspace?['host-workspace-tools','response-recovery']:[])];
      const limits=sessionTrial?{maxPromptBytes:sessionTrial.MAX_PROMPT_BYTES}:{};
      if(sessionTrial&&c.maxInputBytes>sessionTrial.MAX_PROMPT_BYTES)limits.attachmentMaxBytes=c.maxInputBytes;
      return {version:1,capabilities,...limits,...(imageInput?{imageInput}:{})};
    },
    async models(){if(!allowed())throw Error('runtime_host_refused');const r=await exchange(c,'models',null,null,()=>{},spawnFn,allowed);if(!Array.isArray(r.models)||r.models.some(m=>typeof m!=='string'||!/^[A-Za-z0-9._-]{1,100}$/.test(m)))throw Error('runtime_invalid_models');available=r.models;if(session)await session.open();return available.map(id=>({id,label:id}));},
    sessionEvidence:()=>session?.evidence(),
    dispose:()=>session?.dispose(),
    recover:({signal})=>recoveryExchange('recover',signal),
    probeRecovery:()=>recoveryExchange('probe_recovery'),
    async run(request,{signal,emit,trace=()=>{},prepareWork,completeWork}){
      if(request.mode!=='normal')throw Error('comparison_effect_denied');if(!allowed())throw Error('runtime_host_refused');
      if(Object.hasOwn(request,'images')&&!readImages(request.images,imageInput,request.mode,request.model).images.length)
        throw Error('runtime_image_invalid');
      workspace?.assertRunnable();
      const origin=workspace?.verifyOrigin(workspaceRootForTarget,isDirty);
      if(runReference){const id=require('./run-reference').verify(runReference);log(`source=host request=${request.requestId} skill=${id.skillId} linked_run=${id.runId} run_sha256=${id.runSha256} association=linked_run stage=request_associated`);}
      if(!available.includes(request.model))throw Error('runtime_model_unavailable');
      if(session&&sessionPending)throw Error('runtime_session_busy');
      let turn;
      const publishTrace=event=>{
        try{trace(event);}
        catch{log(`source=runtime request=${request.requestId} stage=execution_trace_listener_failed`);}
      };
      const telemetry=createExecutionTrace(publishTrace,{model:request.model,routing:Boolean(c.contextSelection)});
      const logFailure=error=>log('source=session stage=held '+JSON.stringify({
        requestId:request.requestId,code:error.message,operation:error.operation,details:error.details}));
      if(session)sessionPending=true;
      try{
      emit({type:'sent',requestId:request.requestId,sha256:hash(JSON.stringify(request))});
      if(session){
        if(session.completionCondition)publishTrace({type:'execution.goal',completionCondition:session.completionCondition});
        turn=await session.prepare(request,signal,metadata=>publishTrace({type:'execution.attachment',...metadata}));
        turn.session=session;turn.logFailure=logFailure;
        turn.onBound=telemetry.openAgent;
        turn.prepareWork=prepareWork;
         if(workspace){
           turn.workspaceCalls=[];
           turn.workspaceAbort=new AbortController();
           const workspaceSignal=signal?AbortSignal.any([signal,turn.workspaceAbort.signal]):turn.workspaceAbort.signal;
           const gate=()=>{
              if(workspaceSignal.aborted||!scopedAllowed())throw Error('runtime_cancelled');
             if(runReference)require('./run-reference').verify(runReference);
             const identity=require('./run-reference').verify(turn.workReference);
             if(identity.runId!==turn.child?.childId||!identity.scopeIn.includes('bounded-chat-keyboard')||
                identity.scopeOut.includes('bounded-chat-keyboard'))
               throw Error('runtime_workspace_scope_refused');
             if(strictJson(fs.readFileSync(c.apiConfig,'utf8')).enabled!==true)throw Error('runtime_api_disabled');
           };
           turn.workTools=workspace.begin({gate,signal:workspaceSignal,isDirty,requestId:request.requestId});
         }
      }
      const executionConfig=turn?{...c,contextSelection:turn.selection}:c;
      const r=await exchange(executionConfig,'run',request,signal,event=>{
        telemetry.runtime(event);
        if(turn&&(event.round===1||(workspace||turn.contextSteps)&&event.round>1)){
          if(event.type==='runtime.prepared'&&event.round===1)turn.workerStarted=new Date().toISOString();
          if(event.type==='runtime.receipt'&&event.outcome?.provider_status==='completed'&&
              responseId(event.outcome.response_id)){
            if(event.round===1)turn.firstWorkerResponseId=event.outcome.response_id;
            turn.workerReceipt={id:event.outcome.response_id,completedAt:new Date().toISOString()};
          }
        }
        if(event.type==='runtime.tool_accepted'){
          log(`source=runtime request=${event.requestId} execution=${event.executionId} model_call=${event.callId} schema_sha256=${event.schemaSha256} stage=tool_accepted`);
          if(event.skill)emit({type:'context.selected',requestId:event.requestId,skill:event.skill,skillXid:event.skillXid});
        }
        if(event.type==='runtime.mcp_log')log(event.line);
        if(event.type==='runtime.context_step'){
          const trace={...event,type:'context.step'};
          log('source=runtime stage=context_step '+JSON.stringify(trace));
          emit(trace);
        }
        if(event.type==='runtime.context_accepted'){
          const trace={...event,type:'context.accepted'};
          turn.contextAcceptance=trace;
          log('source=runtime stage=context_accepted '+JSON.stringify(trace));
          emit(trace);
        }
        if(event.type==='runtime.context_sent'&&c.contextSelection&&event.requestId===request.requestId){
          const trace={type:'context.sent',...contextEvidence(c.contextSelection,event,request.requestId,request.sessionId)};
          if(workspace&&turn.contextAcceptance&&['responseId','callId','bodySha256'].some(
            key=>turn.contextAcceptance[key]!==trace[key]))throw Error('runtime_context_evidence_invalid');
          if(turn)turn.contextReceipt=trace;
          if(!workspace){
            log('source=runtime stage=context_sent '+JSON.stringify(trace));
            emit(trace);
          }
        }
        if(event.type==='runtime.provider_pending'&&event.requestId===request.requestId&&
           executionId(event.executionId)&&responseId(event.responseId)&&
           ['queued','in_progress'].includes(event.providerStatus)&&Number.isInteger(event.round)){
          log('source=runtime stage=provider_pending '+JSON.stringify(event));
          observe({type:'pending',requestId:request.requestId,executionId:event.executionId,
            responseId:event.responseId,status:event.providerStatus});
          emit({...event,type:'provider.pending'});
        }
        if(event.type==='runtime.workspace_action'){
          const {name,requestId,callId,executionId,responseId,output}=event;
          emit({type:'workspace.action',name,requestId,callId,executionId,responseId,
            status:output.status,path:output.path,sha256:output.sha256,outcome:output.outcome,
            exitCode:output.exit_code,diagnostic:output.diagnostic,code:output.code});
        }
        if(event.type==='runtime.tool_sent'&&event.requestId===request.requestId&&event.xid==='C3A1F78D9B22'&&event.contentHash===DOCUMENT_HASH&&/^resp_[A-Za-z0-9_-]+$/.test(event.responseId))log(`source=runtime request=${request.requestId} xid=${event.xid} stage=sent receipt=${event.responseId}`);
        // Fixed metadata only. Never forward raw remote payload or self-reported XIDs.
        if(event.type==='runtime.prepared'&&sha256(event.sha256)){
          log(`source=runtime request=${request.requestId} stage=provider_prepared sha256=${event.sha256}`);
          observe({type:'prepared',requestId:request.requestId,sha256:event.sha256});
          if(workspace&&Number.isInteger(event.round))emit({type:'provider.prepared',requestId:request.requestId,round:event.round});
        }
        if(['runtime.receipt','runtime.stopped'].includes(event.type)&&executionId(event.executionId)&&event.outcome){
          const {response_id:response,provider_status:status}=event.outcome;
          if(responseId(response)&&providerStatuses.includes(status)){
            log(`source=runtime request=${request.requestId} execution=${event.executionId} stage=provider_receipt response=${response} status=${status}`);
            const usage=settledUsage(event);
            observe({type:'receipt',requestId:request.requestId,executionId:event.executionId,responseId:response,status,
              ...(usage?{usage}:{})});
            if(workspace&&Number.isInteger(event.round))emit({type:'provider.receipt',requestId:request.requestId,
              executionId:event.executionId,responseId:response,providerStatus:status,round:event.round});
          }
        }
      },spawnFn,scopedAllowed,continuation,reviewReasoningEffort,reviewProfile,turn,origin);
      if(turn){
        if(completeWork){
          if(!turn.contextReceipt||turn.contextReceipt.responseId!==turn.workerReceipt?.id)
            throw Error('runtime_selected_work_unbound');
          turn.workEvidence=await completeWork(r.result,turn.contextReceipt);
        }
        if(workspace){
          if(turn.contextReceipt?.responseId!==turn.firstWorkerResponseId||
             !turn.contextReceipt||r.result.responseId!==turn.workerReceipt?.id)
            throw Error('runtime_workspace_receipt_mismatch');
          emit({type:'workspace.answer',requestId:request.requestId,text:r.result.text});
          const outcome=turn.workTools.finish();
          turn.workEvidence=session.recordWorkspace(turn,request,outcome,r.result);
          if(!outcome.verified)throw Error('runtime_workspace_unverified');
        }
        const receipt=await session.accept(turn,request,r.result,signal);
        emit({type:'session.closed',...receipt});
      }
      telemetry.finish(null,signal);
      return r.result;
      }catch(error){
        telemetry.finish(error,signal);
        if(turn||session)logFailure(error);
        if(turn?.workTools&&!turn.workEvidence){
          await turn.workspaceFlight?.catch(logFailure);
          try{session.recordWorkspace(turn,request,null,null,error);}
          catch(evidenceError){logFailure(evidenceError);}
        }
        throw error;
      }
      finally{
        try{if(turn?.bound)await session.release(turn).catch(logFailure);}
        finally{if(session)sessionPending=false;}
      }
    }
  };
  if(c.qaHandoff){
    if(c.qaIntegration||c.reviewWork||c.boundedWork||c.readTool)throw Error('qa_handoff_conflict');
    const q=require('./qa-handoff').wrap(c.qaHandoff,{parentReference:runReference,corePython:c.corePython,runLog:c.runLog,journal:c.journal,deadlineMs:c.deadlineMs,allowed,onOutcome:onReviewOutcome,makeAdapter:({reference,bindingRequest,observe,deadlineMs,profile})=>{const raw={...c,bindingRequest,deadlineMs};delete raw.qaHandoff;delete raw.runSha256;delete raw.requestSha256;return create(config(raw),{log,spawnFn,allowed,runReference:reference,observe,reviewReasoningEffort:'none',reviewProfile:profile,verifiedInventory:Object.freeze([...available])});}});
    return {hello:async()=>({...await adapter.hello(),reviewCheckpoint:q.checkpoint}),models:()=>adapter.models(),run:async(r,h)=>{if(!available.includes(r.model))throw Error('runtime_model_unavailable');return q.run(r,h);}};
  }
  if(c.qaIntegration){
    if(c.reviewWork||c.boundedWork||c.readTool)throw Error('qa_integration_conflict');
    const q=require('./qa-integration').wrap(c.qaIntegration,{parentReference:runReference,corePython:c.corePython,runLog:c.runLog,journal:c.journal,deadlineMs:c.deadlineMs,allowed,log,onOutcome:onReviewOutcome,makeAdapter:({reference,bindingRequest,observe,deadlineMs})=>{const raw={...c,bindingRequest,deadlineMs};delete raw.qaIntegration;delete raw.runSha256;delete raw.requestSha256;return create(config(raw),{log,spawnFn,allowed,runReference:reference,observe,reviewReasoningEffort:'none',reviewProfile:'qa-integration',verifiedInventory:Object.freeze([...available])});}});
    return {hello:async()=>({...await adapter.hello(),reviewCheckpoint:q.checkpoint}),models:()=>adapter.models(),run:async(r,h)=>{if(!available.includes(r.model))throw Error('runtime_model_unavailable');return q.run(r,h);}};
  }
  if(c.reviewWork){
    if(c.readTool||c.boundedWork)throw Error('review_tool_conflict');
    const review=require('./review-work').wrap(c.reviewWork,{parentReference:runReference,corePython:c.corePython,runLog:c.runLog,journal:c.journal,deadlineMs:c.deadlineMs,allowed,log,onOutcome:onReviewOutcome,makeAdapter:({bindingRequest,reference,observe,deadlineMs,continuation})=>{const raw={...c,bindingRequest,deadlineMs};delete raw.reviewWork;delete raw.runSha256;delete raw.requestSha256;return create(config(raw),{log,spawnFn,allowed,runReference:reference,observe,continuation,reviewReasoningEffort:c.reviewWork.context?.reasoningEffort,verifiedInventory:Object.freeze([...available])});}});
    return {hello:async()=>({...await adapter.hello(),reviewCheckpoint:review.checkpoint}),models:()=>adapter.models(),run:async(request,hooks)=>{if(!available.includes(request.model))throw Error('runtime_model_unavailable');return review.run(request,hooks);}};
  }
  if(c.boundedWork){
    if(c.readTool&&(!c.contextSelection||!session||c.boundedWork.sourceTrial!==true||!c.boundedWork.checkerSha256))
      throw Error('bounded_work_tool_conflict');
    return require('./bounded-work').wrap(adapter,c.boundedWork,{runReference,allowed,log,
      onOutcome:onWorkOutcome,journal:c.journal,selectedContext:Boolean(c.contextSelection)});
  }
  return adapter;
}
module.exports={config,userConfig,exchange,create};
