'use strict';

const {createHash} = require('node:crypto');

const providerStates = {
  queued:'Waiting', in_progress:'Running', completed:'Completed',
  failed:'Failed', incomplete:'Failed', cancelled:'Cancelled'
};
const terminal = new Set(['Completed','Failed','Cancelled','Unknown']);
const unknownReason = new Set([
  'runtime_recovery_pending','runtime_observation_interrupted','runtime_provider_outcome_unconfirmed',
  'runtime_timeout_unconfirmed','runtime_stop_unconfirmed','runtime_result_unavailable'
]);
const toolNames={
  read_workspace_file:'ファイル参照', apply_workspace_edits:'差分適用',
  run_command:'コマンド実行', run_workspace_test:'テスト', read_public_startup:'起動情報の参照'
};
const lookupNames={retrieve:'保存済み応答の再取得',cancel:'取消要求の再試行',create:'未送信確認後の再送信'};
const validRound = round => Number.isInteger(round) && round >= 0 && round < 100;
const responseId = value => /^resp_[A-Za-z0-9_-]{1,195}$/.test(value) ? value : undefined;
const reasonToken = value => typeof value === 'string' && /^[a-z][a-z0-9_]{0,119}$/.test(value) ? value : undefined;
const safeCount = value => Number.isSafeInteger(value) && value >= 0;

function settledUsage(event) {
  const {outcome,usage}=event;
  const state=providerStates[outcome?.provider_status];
  if (!responseId(outcome?.response_id) || !terminal.has(state) || !usage) return undefined;
  const {inputTokens,outputTokens,costMicrousd}=usage;
  if (![inputTokens,outputTokens,costMicrousd].every(safeCount) || costMicrousd !== outcome.cost_microusd) return undefined;
  return {inputTokens,outputTokens,costMicrousd};
}

function createExecutionTrace(publish,{model,routing}) {
  const spans = new Map();
  let agent;

  function update(span) {
    const previous=spans.get(span.nodeId);
    if (terminal.has(previous?.state) && span.state!==previous.state) return;
    if (previous?.responseId && span.responseId && previous.responseId!==span.responseId) return;
    const merged={...previous,...span};
    if (previous && JSON.stringify(previous)===JSON.stringify(merged)) return;
    spans.set(span.nodeId,merged);
    publish({type:'execution.span',...merged});
  }

  function openAgent({childId,skillId}) {
    agent={
      nodeId:`agent-${childId}`,taskId:'P8-EXEC',kind:'agent',
      name:skillId,purpose:'選択したSkillで依頼を処理し、結果を確認する'
    };
    update({...agent,state:'Running'});
  }

  function api(round, values) {
    const route=routing && round === 0;
    const purpose=route?'利用するSkillと関連XIDを選択する':
      !routing||round===1?'依頼に対する応答を生成する':'ツール実行結果を受けて応答を続行する';
    update({
      nodeId:`api-${round}`,taskId:route?'P8-SKILL':agent?.taskId??'request',
      ...(agent&&round>0?{parentId:agent.nodeId}:{}),
      kind:'api',name:`OpenAI Responses · ${model}`,purpose,...values
    });
  }

  function runTool(event,state,withAgent) {
    if (typeof event.callId !== 'string') return;
    const suffix=createHash('sha256').update(event.callId).digest('hex').slice(0,24);
    const name=toolNames[event.name]??'SkillとXIDの取得';
    update({
      nodeId:`tool-${suffix}`,taskId:withAgent?agent?.taskId??'request':'P8-SKILL',
      ...(withAgent&&agent?{parentId:agent.nodeId}:{}),kind:'tool',name,purpose:name,state,
      ...(event.output?.outcome?{result:event.output.outcome}:{}),
      ...(reasonToken(event.output?.code)?{reason:event.output.code}:{})
    });
  }

  function receipt(event,round) {
    const status=event.outcome?.provider_status;
    const id=responseId(event.outcome?.response_id);
    const state=providerStates[status];
    if (id&&state) {
      const usage=settledUsage(event);
      api(round,{state,providerStatus:status,responseId:id,...(usage?{usage}:{})});
    } else if (status==='not_submitted') {
      api(round,{state:'Failed',reason:'runtime_provider_not_submitted'});
    }
  }

  function runtime(event) {
    const {type}=event;
    const round=event.round===undefined?0:event.round;
    if (!validRound(round)) return;
    if (type==='runtime.prepared') api(round,{state:'Running'});
    else if (type==='runtime.provider_pending') {
      const id=responseId(event.responseId);
      if (id&&['queued','in_progress'].includes(event.providerStatus))
        api(round,{state:providerStates[event.providerStatus],providerStatus:event.providerStatus,responseId:id});
    } else if (type==='runtime.receipt'||type==='runtime.stopped') receipt(event,round);
    else if (type==='runtime.tool_accepted') runTool(event,'Running',false);
    else if (type==='runtime.context_tool_finished') runTool(event,'Completed',false);
    else if (type==='runtime.workspace_tool_started') runTool(event,'Running',true);
    else if (type==='runtime.workspace_tool_finished')
      runTool(event,event.output?.status==='ok'?'Completed':'Failed',true);
    else if (type==='runtime.retry') {
      const {sequence,operation,state}=event;
      const name=lookupNames[operation];
      if (!Number.isInteger(sequence)||sequence<1||sequence>1000||typeof name!=='string'||
          !['Running','Completed','Failed','Unknown'].includes(state)) return;
      update({nodeId:`api-${round}-retry-${sequence}`,parentId:`api-${round}`,taskId:agent?.taskId??'request',
        kind:'retry',name,purpose:name,state,...(reasonToken(event.reason)?{reason:event.reason}:{})});
    }
  }

  function finish(error,signal) {
    const reason=reasonToken(error?.message);
    const interrupted=signal?.reason==='runtime_observation_interrupted';
    const stopping=Boolean(signal?.aborted&&!interrupted);
    const lastRound=error?.runtimeDetails?.round;
    for (const span of spans.values()) {
      const apiNode=span.kind==='api';
      const matchingRound=lastRound===undefined||span.nodeId===`api-${lastRound}`;
      const status=apiNode&&matchingRound?error?.runtimeDetails?.providerStatus:undefined;
      if (terminal.has(span.state)) {
        if (apiNode&&matchingRound&&span.state==='Failed'&&reason) {
          update({nodeId:span.nodeId,state:span.state,reason:reasonToken(error.runtimeDetails?.reason)??reason});
        }
        continue;
      }
      const knownStatus=providerStates[status];
      let state;
      if (terminal.has(knownStatus)) state=knownStatus;
      else if (apiNode&&(stopping||interrupted||unknownReason.has(reason)||span.providerStatus==='queued'||span.providerStatus==='in_progress'))
        state='Unknown';
      else if (stopping) state='Cancelled';
      else if (interrupted) state='Unknown';
      else if (error) state='Failed';
      else state=span.kind==='agent'?'Completed':'Unknown';
      update({nodeId:span.nodeId,state,...(knownStatus?{providerStatus:status}:{}),...(reason?{reason}:{})});
    }
  }

  return {openAgent,runtime,finish};
}

module.exports={createExecutionTrace,settledUsage};
