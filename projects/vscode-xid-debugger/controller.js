'use strict';
const {createHash, randomUUID} = require('node:crypto');
const {ExecutionState}=require('./execution-state');
const {validateLimits,readImages}=require('./clipboard-images');
const clone = value => JSON.parse(JSON.stringify(value));
function freeze(value) { Object.freeze(value); for (const v of Object.values(value)) if(v && typeof v==='object') freeze(v); return value; }
const hash = value => createHash('sha256').update(value).digest('hex');
const safeLabel = s => typeof s==='string' && /^[\p{L}\p{N}_. /-]{1,100}$/u.test(s);
const responseId = s => typeof s==='string'&&/^resp_[A-Za-z0-9_-]{1,195}$/.test(s);
const pendingProvider = ['queued','in_progress'];
const terminalProvider = ['completed','failed','incomplete','cancelled'];
class Controller {
  constructor({onChange=()=>{}, log=()=>{}, allowed=()=>true}={}) {
    this.onChange=onChange; this.log=log; this.allowed=allowed; this.adapter=null; this.active=null; this.sessionId=randomUUID(); this.connectionGeneration=0; this.recoveryProbeGeneration=0; this.disposed=false;
    this.state={status:'disconnected',models:[],agents:null,mode:null,result:'',captures:[],turns:[],diagnostic:null};
    this.executions=new ExecutionState();
  }
  snapshot(){return {...clone(this.state),executions:clone(this.executions.snapshot()),busy:this.active!==null};}
  chatSnapshot(){
    const {agents,captures,...state}=this.state;
    return {...clone({
      ...state,executions:this.executions.snapshot(),agents:agents&&{label:agents.label,sha256:agents.sha256},
      captures:captures.map(({prepared,...metadata})=>metadata)
    }),busy:this.active!==null};
  }
  changed(){this.onChange(this.chatSnapshot());}
  setMode(mode){if(this.disposed)throw Error('disposed');if(this.active)throw Error('busy');if(!['normal','comparison'].includes(mode))throw Error('mode_required');if(this.state.mode===mode)return;this.state.mode=mode;this.state.recoveryCandidate=null;this.changed();if(mode==='normal')void this.refreshRecovery();}
  async connect(adapter) {
    if(this.disposed) throw Error('disposed');
    if(this.active) throw Error('busy');
    const generation=++this.connectionGeneration;
    this.adapter?.dispose?.(); this.adapter=null; this.state.models=[]; this.state.reviewCheckpoint=null;
    this.state.sessionEvidence=null; this.state.sessionTurns=[]; this.state.responseRecovery=false; this.state.recovery=null;
    this.state.recoveryCandidate=null; this.state.lastRecovered=null;
    this.state.maxPromptBytes=null;
    this.state.attachmentMaxBytes=null;
    this.state.imageInput=null;
    this.state.status='disconnected'; this.changed();
    const hello=await adapter.hello();
    if(this.disposed||generation!==this.connectionGeneration) throw Error('stale_connection');
    if(hello.version!==1 || !Array.isArray(hello.capabilities) || !['raw-input','cancel','capture'].every(x=>hello.capabilities.includes(x)) || !['no-autonomous-tools','host-gated-public-read'].some(x=>hello.capabilities.includes(x))) throw Error('unsupported_capability');
    if(hello.maxPromptBytes!==undefined&&(!Number.isSafeInteger(hello.maxPromptBytes)||hello.maxPromptBytes<1))
      throw Error('unsupported_capability');
    if(hello.attachmentMaxBytes!==undefined&&(!Number.isSafeInteger(hello.attachmentMaxBytes)||
      !Number.isSafeInteger(hello.maxPromptBytes)||hello.attachmentMaxBytes<=hello.maxPromptBytes||hello.attachmentMaxBytes>100000))
      throw Error('unsupported_capability');
    const imageInput=hello.imageInput===undefined?null:validateLimits(hello.imageInput);
    const models=await adapter.models();
    if(this.disposed||generation!==this.connectionGeneration) throw Error('stale_connection');
    if(!Array.isArray(models)||!models.length||models.some(m=>!safeLabel(m.id)||!safeLabel(m.label))||new Set(models.map(m=>m.id)).size!==models.length) throw Error('invalid_models');
    this.adapter=adapter; this.source=hello.synthetic===true?'synthetic':'adapter';
    this.sessionId=randomUUID();this.state.turns=[];this.state.captures=[];this.state.result='';
    this.state.reviewOutcome=null;this.state.workOutcome=null;this.state.reasonMessage='';
    this.state.selectedContext=hello.capabilities.includes('selected-context');
    this.state.workspaceTools=hello.capabilities.includes('host-workspace-tools');
    this.state.responseRecovery=hello.capabilities.includes('response-recovery')&&typeof adapter.recover==='function';
    this.state.maxPromptBytes=hello.maxPromptBytes??null;
    this.state.attachmentMaxBytes=hello.attachmentMaxBytes??null;
    this.state.imageInput=imageInput;
    this.state.sessionEvidence=hello.capabilities.includes('session-protocol')?adapter.sessionEvidence():null;
    this.state.reviewCheckpoint=typeof hello.reviewCheckpoint==='string'&&hello.reviewCheckpoint.length<1600?hello.reviewCheckpoint:null; this.state.models=clone(models); this.state.status='ready'; this.changed();
    await this.refreshRecovery();
  }
  async refreshRecovery(){
    const adapter=this.adapter;
    const generation=++this.recoveryProbeGeneration;
    if(this.disposed||!this.state.responseRecovery||!this.allowed()||this.active||this.state.mode==='comparison'||
       typeof adapter.probeRecovery!=='function')return;
    let candidate=null;
    try{
      const value=await adapter.probeRecovery();
      if(value?.eligible===true&&responseId(value.responseId))candidate={responseId:value.responseId};
    }catch{ /* A missing or unverifiable record never creates a primary recovery action. */ }
    if(this.disposed||this.active||this.adapter!==adapter||this.state.mode==='comparison'||
       generation!==this.recoveryProbeGeneration||!this.allowed())return;
    if(this.state.recoveryCandidate?.responseId!==candidate?.responseId){
      this.state.recoveryCandidate=candidate;
      this.changed();
    }
  }
  setAgents(bytes,label='AGENTS.md') {
    if(this.active) throw Error('busy');
    const raw=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(bytes);
    this.state.agents={label,raw,sha256:hash(Buffer.from(bytes)),bytes:bytes.length}; this.changed();
  }
  diagnostic(d) {
    if(!d||!safeLabel(d.distribution)||!safeLabel(d.version)||!safeLabel(d.source)||typeof d.hostNeutral!=='boolean'||typeof d.toolRoundtrip!=='boolean') throw Error('invalid_diagnostic');
    this.state.diagnostic={distribution:d.distribution,version:d.version,source:d.source,hostNeutral:d.hostNeutral,toolRoundtrip:d.toolRoundtrip}; this.changed();
  }
  async linkRun(config){
    if(this.disposed)throw Error('disposed');if(!this.allowed())throw Error('trusted_local_host_required');if(this.active)throw Error('busy');
    if(this.state.mode==='comparison')throw Error('comparison_effect_denied');
    ++this.connectionGeneration;const active={abort:new AbortController(),cancelled:false};this.active=active;this.runReference=null;this.state.linkedRun=null;this.state.status='run_reference_loading';this.changed();
    try{const ref=await require('./run-reference').load(config,active.abort.signal);if(this.active!==active||active.cancelled||this.disposed)throw Error('run_reference_cancelled');this.runReference=ref;this.state.linkedRun=require('./run-reference').verify(ref);this.state.status='run_reference_linked';return this.state.linkedRun;}
    catch(e){if(this.active===active&&!active.cancelled)this.state.status=e.message;throw e;}
    finally{if(this.active===active){this.active=null;this.changed();}}
  }
  async readMcp(config,xid){
    if(this.disposed)throw Error('disposed');if(!this.allowed())throw Error('trusted_local_host_required');
    if(this.state.mode==='comparison')throw Error('comparison_effect_denied');if(this.active)throw Error('busy');
    const active={abort:new AbortController(),cancelled:false};this.active=active;this.state.status='mcp_diagnostic_running';this.changed();
    try{const result=await require('./mcp').readXid({config,xid,mode:'normal',signal:active.abort.signal,log:this.log,runReference:this.runReference});if(this.active!==active||active.cancelled||this.disposed)throw Error('mcp_cancelled');this.state.mcpReference=result;this.state.status='mcp_reference_acquired';return result;}
    catch(e){if(this.active===active&&!active.cancelled)this.state.status=e.message;throw e;}
    finally{if(this.active===active){this.active=null;this.changed();}}
  }
  // Trusted host composition only; never a webview/model message. Retain partial effects after cancellation.
  recordWorkOutcome(value){
    if(!value||!['generated','applied_unverified','verified','held'].includes(value.status)||
       value.afterSha256!==null&&!/^[a-f0-9]{64}$/.test(value.afterSha256))return false;
    const turn=this.state.turns.find(entry=>entry.requestId===value.requestId);
    if(!turn)return false;
    const outcome={requestId:value.requestId,status:value.status,afterSha256:value.afterSha256,
      checkerResult:safeLabel(value.checkerResult)?value.checkerResult:null,
      reason:safeLabel(value.reason)?value.reason:null};
    turn.workOutcome=outcome;
    this.state.workOutcome=outcome;
    this.changed();
    return true;
  }
  recordReviewOutcome(value){
    if(!value||!this.state.captures.some(c=>c.requestId===value.requestId)||!['claimed','running','partial','collected','integration_collected','needs_review','held','cancelled'].includes(value.status)||!Number.isInteger(value.completed)||value.completed<0||value.completed>2||value.total!==2)return false;
    const context=value.context&&['requested','acquired','continued'].every(k=>Number.isInteger(value.context[k])&&value.context[k]>=0&&value.context[k]<=2)?{requested:value.context.requested,acquired:value.context.acquired,continued:value.context.continued}:null;const effect=value.kind==='nonclean'&&value.trialEffect;const trialEffect=effect&&['created','returned_to_design','apply_started','applied_unverified','reevaluated'].includes(effect.status)&&typeof effect.applied==='boolean'&&typeof effect.uncertain==='boolean'?{status:effect.status,applied:effect.applied,uncertain:effect.uncertain}:null;this.state.reviewOutcome={requestId:value.requestId,status:value.status,completed:value.completed,total:2,context,trialEffect,kind:['handoff','nonclean'].includes(value.kind)?value.kind:'review'};this.changed();return true;
  }
  async recover(){
    if(this.disposed)throw Error('disposed');
    if(!this.allowed())throw Error('trusted_local_host_required');
    if(this.active)throw Error('busy');
    if(!this.state.responseRecovery)throw Error('runtime_recovery_unavailable');
    if(this.state.mode==='comparison')throw Error('comparison_effect_denied');
    const active={operation:'recover',abort:new AbortController(),cancelled:false};
    this.active=active;
    this.state.recoveryCandidate=null;
    this.state.adapterError=null;
    this.state.status='recovering';
    this.changed();
    try{
      const result=await this.adapter.recover({signal:active.abort.signal});
      if(this.active!==active||active.cancelled)return;
      this.state.recovery=result;
      if(result.status==='recovered')this.state.lastRecovered=result;
      if((result.status==='recovered'||result.status==='already_delivered')&&
         result.providerStatus==='completed'&&result.sessionId===this.sessionId){
        const origin=this.state.turns.find(turn=>turn.requestId===result.requestId&&
          turn.provider?.responseId===result.responseId&&responseId(result.responseId)&&
          (!turn.provider.executionId||turn.provider.executionId===result.executionId));
        if(origin){
          const {submitting,...provider}=origin.provider;
          origin.provider={...provider,providerStatus:'completed'};
          if(!origin.recoveryStatus||result.status==='recovered')origin.recoveryStatus=result.status;
          this.executions.recovery(origin.requestId,result.responseId);
        }
      }
      this.state.status=result.status==='recovered'?'recovery_available':
        result.status==='already_delivered'?'recovery_already_delivered':'recovery_held';
    }catch(error){
      if(this.active===active&&active.cancelled){
        this.state.status='observation_interrupted';
      }else if(this.active===active){
        const code=typeof error?.message==='string'&&/^runtime_[a-z_]+$/.test(error.message)?error.message:'runtime_recovery_unavailable';
        this.state.recovery={status:'hold',reason:code};
        this.state.status='recovery_held';
      }
    }finally{
      if(this.active===active){this.active=null;this.changed();}
      void this.refreshRecovery();
    }
  }
  async run({prompt,model,mode,images:clipboard}) {
    if(this.disposed) throw Error('disposed');
    if(!this.allowed()) throw Error('trusted_local_host_required');
    if(this.active) throw Error('busy');
    if(!this.adapter) throw Error('disconnected');
    if(!['normal','comparison'].includes(mode)) throw Error('mode_required');
    if(!this.state.models.some(m=>m.id===model)) throw Error('unknown_model');
    if(typeof prompt!=='string'||prompt.length>100000) throw Error('invalid_prompt');
    const {images,metadata}=readImages(clipboard,this.state.imageInput,mode,model);
    if(!prompt.trim()){
      if(!images.length)throw Error('invalid_prompt');
      prompt='添付画像の内容を説明してください。';
    }
    const limit=mode==='normal'?(this.state.attachmentMaxBytes??this.state.maxPromptBytes):this.state.maxPromptBytes;
    if(limit!=null&&Buffer.byteLength(prompt,'utf8')>limit)
      throw Error('runtime_session_prompt_too_large');
    if(!this.state.selectedContext&&!this.state.agents) throw Error('agents_required');
    const input=this.state.selectedContext?[]:[{role:'user',kind:'agents',text:this.state.agents.raw}];
    input.push({role:'user',kind:'request',text:prompt});
    const fields={version:1,sessionId:this.sessionId,requestId:randomUUID(),mode,model,input,tools:[]};
    const request=freeze({...fields,...(images.length?{images}:{})});
    const digest=hash(JSON.stringify(request));
    const capture={requestId:request.requestId,prepared:clone(fields),preparedSha256:digest,sentSha256:null,source:this.source};
    const turn={requestId:request.requestId,prompt,model,status:'running',text:'',...(metadata.length?{images:metadata}:{})};
    const active={operation:'run',request,capture,turn,abort:new AbortController(),seen:new Set(),held:false,cancelled:false};
    this.active=active; this.state.mode=mode; this.state.recoveryCandidate=null; this.state.captures.push(capture);this.state.turns.push(turn);
    this.executions.begin(request.requestId,prompt,mode,model);
    this.state.status='running'; this.state.result='';this.state.reasonMessage='';this.state.adapterError=null;this.changed();
    try {
      this.executions.running(request.requestId);
      this.changed();
      const execution=this.adapter.run(request,{signal:active.abort.signal,emit:e=>this.event(active,e),
        recordLocal:operation=>{
          if(this.disposed||mode!=='normal'||!this.state.turns.includes(turn))return;
          (turn.localOperations??=[]).push(operation);
          this.changed();
        },
        trace:e=>this.traceExecution(active,e),requestDecision:decision=>this.requestDecision(active,decision)});
      let result;
      if(this.state.responseRecovery)result=await execution;
      else{
        const cancelled=new Promise(resolve=>active.abort.signal.addEventListener('abort',()=>resolve(null),{once:true}));
        result=await Promise.race([execution,cancelled]);
      }
      if(this.active!==active||active.cancelled) return;
      if(!active.held) {
        if(!result||result.requestId!==request.requestId||typeof result.text!=='string'||result.text.length>100000||result.mode!==request.mode) {this.state.status='held_invalid_result';}
        else if(!active.capture.sentSha256) {this.state.status='held_capture_missing';}
        else {
          this.state.result=result.text;
          turn.text=result.text;
          if(result.inspectionCounts)turn.inspectionCounts=result.inspectionCounts;
          this.state.status='result_available';
        }
      }
    } catch(error) {
      if(this.active===active){
        if(error.runtimeDetails){
          const details=error.runtimeDetails;
          const round=details.round??turn.provider?.round;
          if(round===undefined||turn.provider?.round===undefined||round>=turn.provider.round){
            const prior=round===turn.provider?.round?turn.provider:null;
            const status=terminalProvider.includes(prior?.providerStatus)&&pendingProvider.includes(details.providerStatus)
              ? prior.providerStatus:details.providerStatus;
            turn.provider={...prior,...details,...(status?{providerStatus:status}:{})};
          }
        }
        if(active.cancelled){
          if(error.runtimeDetails?.stopRecorded===false)
            this.state.status='cancel_unconfirmed';
          else if(error.runtimeDetails?.providerStatus==='cancelled'||error.message==='runtime_provider_cancelled')
            this.state.status='cancel_confirmed';
          else if(error.runtimeDetails?.stopRecorded===true)
            this.state.status='cancel_recorded';
        }else if(error.message==='workspace_decision_cancelled'){
          this.state.status='cancelled';
        }else if(error.message==='review_decision_stopped'){
          this.state.status='cancelled';
          this.state.adapterError='review_decision_stopped';
        }else{
          this.state.status=error.message==='comparison_effect_denied'?'comparison_effect_denied':'held_adapter_error';
          this.state.adapterError=/^(runtime_|bounded_work_|review_)[a-z_]+$/.test(error.message)?error.message:'adapter_failed';
          if(error.message==='comparison_effect_denied'){
            try{this.state.reasonMessage=require('./reason-map').read(require('node:path').join(__dirname,'reasons.ja.json')).comparison_effect_denied;}
            catch{this.state.reasonMessage='comparison_effect_denied';}
          }
        }
      }
    }
    finally {
      if(this.active===active){
        turn.status=this.state.status;turn.reason=this.state.reasonMessage||this.state.adapterError||null;
        this.executions.finish(request.requestId,turn.status,turn.reason);
        this.active=null;this.changed();
      }
      void this.refreshRecovery();
    }
  }
  traceExecution(active,event){
    if(this.active!==active||this.disposed||!this.executions.trace(active.request.requestId,event))return false;
    if(event.type==='execution.attachment')active.capture.attachment={name:event.name,bytes:event.bytes,sha256:event.sha256};
    this.changed();
    return true;
  }
  requestDecision(active,decision){
    if(this.active!==active||this.disposed||active.abort.signal.aborted||active.request.mode!=='normal'||
       !this.allowed()||!this.executions.request(active.request.requestId,decision))throw Error('execution_decision_unavailable');
    return new Promise((resolve,reject)=>{
      const signal=active.abort.signal;
      const abort=()=>{
        active.resolveDecision=null;
        reject(Error('execution_decision_cancelled'));
      };
      signal.addEventListener('abort',abort,{once:true});
      active.resolveDecision=choice=>{
        active.resolveDecision=null;
        signal.removeEventListener('abort',abort);
        resolve(choice);
      };
      this.changed();
    });
  }
  decideExecution(runId,decisionId,choice){
    const active=this.active;
    if(!active?.resolveDecision||active.request.requestId!==runId||!this.allowed()||
       !this.executions.decide(runId,decisionId,choice))throw Error('execution_decision_unavailable');
    active.resolveDecision(choice);
    this.changed();
  }
  event(active,e) {
    if(this.disposed||this.active!==active||active.held||!e||e.requestId!==active.request.requestId||
       (active.cancelled&&!['context.accepted','context.step'].includes(e.type)))return false;
    if(e.type==='xid.reference'&&this.source!=='synthetic')return false; // No verified production reference-event bridge yet.
    if(e.type==='sent') {if(e.sha256!==active.capture.preparedSha256){active.held=true;this.state.status='held_capture_mismatch';}else active.capture.sentSha256=e.sha256;}
    else if(e.type==='session.closed'&&this.state.sessionEvidence) {
      this.state.sessionTurns.push({requestId:e.requestId,flowId:e.flowId,skillId:e.skillId,childId:e.childId,
        previousRequest:e.previousRequest});
    }
    else if(e.type==='context.selected'&&this.state.selectedContext) {
      if(active.capture.contextSelection||!safeLabel(e.skill)||!/^[A-F0-9]{12}$/.test(e.skillXid))return false;
      active.capture.contextSelection={skill:e.skill,skillXid:e.skillXid};
    }
    else if(e.type==='context.sent'&&this.state.selectedContext) {
      active.capture.contextTrace={skill:e.skill,skillXid:e.skillXid,skillHash:e.skillHash,documents:clone(e.documents),
        responseId:e.responseId,callId:e.callId,bodySha256:e.bodySha256};
    }
    else if(e.type==='context.step'&&this.state.selectedContext&&active.request.mode==='normal'){
      const steps=active.capture.contextSteps??=[];
      if(!['get_skill','get_document_by_xid'].includes(e.name)||!['ok','error'].includes(e.status)||
         !/^[A-F0-9]{12}$/.test(e.xid)||!/^call_[A-Za-z0-9_-]{1,195}$/.test(e.callId)||
         !responseId(e.responseId)||!responseId(e.originatingResponseId)||
         !/^[a-f0-9]{64}$/.test(e.bodySha256)||
         (e.status==='ok'&&!/^[a-f0-9]{64}$/.test(e.contentHash))||
         e.round!==steps.length+1||steps.some(step=>step.callId===e.callId)||
         (e.name==='get_skill'?(steps.length>0||e.xid!==active.capture.contextSelection?.skillXid)
           :steps.at(-1)?.responseId!==e.originatingResponseId))
        return false;
      const {type,...metadata}=e;
      steps.push(clone(metadata));
    }
    else if(e.type==='context.accepted'&&this.state.selectedContext&&this.state.workspaceTools&&active.request.mode==='normal'){
      if(active.capture.contextAcceptance||!Array.isArray(e.documents))return false;
      const {type,...metadata}=e;
      active.capture.contextAcceptance=clone(metadata);
    }
    else if(['provider.prepared','provider.pending','provider.receipt'].includes(e.type)&&
            this.state.responseRecovery&&active.request.mode==='normal'){
      const previous=active.turn.provider;
      if(!Number.isInteger(e.round)||e.round<0||e.round>=100||e.round<(previous?.round??-1))return false;
      if(e.type==='provider.prepared'){
        if(e.round===previous?.round)return false;
        active.turn.provider={round:e.round,submitting:true};
      }else{
        const allowed=e.type==='provider.receipt'?[...pendingProvider,...terminalProvider]:pendingProvider;
        if(!allowed.includes(e.providerStatus)||!responseId(e.responseId)||! /^[a-f0-9]{32}$/.test(e.executionId))return false;
        if(e.round===previous?.round&&previous.responseId&&
           (previous.responseId!==e.responseId||previous.executionId!==e.executionId||
            (terminalProvider.includes(previous.providerStatus)&&previous.providerStatus!==e.providerStatus)))return false;
        active.turn.provider={providerStatus:e.providerStatus,responseId:e.responseId,executionId:e.executionId,round:e.round};
      }
    }
    else if(e.type==='workspace.action'&&this.state.workspaceTools&&active.request.mode==='normal') {
      if(!['read_workspace_file','apply_workspace_edits','run_workspace_test'].includes(e.name)||
         !['ok','error'].includes(e.status)||!/^call_[A-Za-z0-9_-]{1,195}$/.test(e.callId)||
         !/^resp_[A-Za-z0-9_-]+$/.test(e.responseId)||! /^[a-f0-9]{32}$/.test(e.executionId))return false;
      const actions=active.turn.workspaceActions??=[];
      if(actions.some(action=>action.callId===e.callId))return false;
      actions.push({name:e.name,status:e.status,callId:e.callId,responseId:e.responseId,executionId:e.executionId,
        path:typeof e.path==='string'&&e.path.length<=500?e.path:null,
        sha256:/^[a-f0-9]{64}$/.test(e.sha256)?e.sha256:null,
        outcome:['applied_unverified','passed','failed','timeout','unavailable'].includes(e.outcome)?e.outcome:null,
        exitCode:Number.isInteger(e.exitCode)?e.exitCode:null,
        diagnostic:typeof e.diagnostic==='string'?e.diagnostic.slice(0,4096):null,
        code:safeLabel(e.code)?e.code:null});
    }
    else if(e.type==='workspace.answer'&&this.state.workspaceTools&&active.request.mode==='normal') {
      if(typeof e.text!=='string'||e.text.length>100000||active.turn.text)return false;
      active.turn.text=e.text;
    }
    else if(['tool.proposed','action.proposed','mode.change'].includes(e.type)) {active.held=true;this.state.status=active.request.mode==='comparison'?'comparison_effect_denied':'held_permission_unconfigured';}
    else if(e.type==='xid.reference') {
      if(!safeLabel(e.skillName)||!/^[A-F0-9]{12}$/.test(e.xid)||!['acquired','sent','failure'].includes(e.stage)) return false;
      const key=JSON.stringify([e.skillName,e.xid,e.stage]); if(active.seen.has(key)) return false; active.seen.add(key);
      this.log(`${new Date().toISOString()} source=${this.source} session=${this.sessionId} request=${e.requestId} skill=${e.skillName} xid=${e.xid} stage=${e.stage}`);
    } else return false;
    this.changed();return true;
  }
  stopActive(interrupted){
    const active=this.active;
    if(!active)return;
    if(interrupted&&active.cancelled)return;
    if(!active.cancelled){
      active.cancelled=true;
      if(active.request&&!interrupted)this.executions.stopRequested(active.request.requestId);
      active.abort.abort(interrupted?'runtime_observation_interrupted':undefined);
      this.state.status=interrupted?'observation_interrupted':'cancel_requested';
      if(active.turn)active.turn.status=this.state.status;
    }
    if(interrupted||!this.state.responseRecovery||!['run','recover'].includes(active.operation)){
      if(active.request)this.executions.finish(active.request.requestId,this.state.status);
      this.active=null;
    }
    this.changed();
  }
  cancel(){this.stopActive(false);}
  interrupt(){this.stopActive(true);}
  dispose(){this.disposed=true;this.connectionGeneration++;this.interrupt();this.adapter?.dispose?.();this.adapter=null;this.state.models=[];this.state.status='disconnected';this.state.agents=null;this.state.captures=[];this.state.turns=[];this.runReference=null;this.state.linkedRun=null;}
}
module.exports={Controller,hash};
