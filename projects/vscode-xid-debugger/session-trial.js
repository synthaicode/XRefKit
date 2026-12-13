'use strict';

const fs = require('node:fs');
const path = require('node:path');
const {execFile} = require('node:child_process');
const {createHash,randomUUID} = require('node:crypto');
const {openSession,strictJson} = require('./mcp');
const {configure} = require('./context-selection');
const {MAX_PROMPT_BYTES,storePromptAttachment,promptArgument} = require('./prompt-attachment');
const sha = value => createHash('sha256').update(value).digest('hex');
const catalogPath = 'skills/repository_adoption.json';
const protocolNames = ['prompt_flow','workflow','reporting'];
const workspaceCriterion = 'The worker response and workspace tool outcomes are recorded, including a passing checker for the current target revision.';

function validate(value) {
  if (!value || Object.keys(value).some(key=>!['root','workDir','contextFlow'].includes(key)) ||
      [value.root,value.workDir].some(p => typeof p !== 'string' || !path.isAbsolute(p) || p.includes('\0')) ||
      (value.contextFlow!==undefined && value.contextFlow!=='skill_then_xid'))
    throw Error('runtime_session_invalid_config');
  const root = fs.realpathSync(value.root);
  const workDir = fs.realpathSync(value.workDir);
  const relative = path.relative(path.join(root,'work'),workDir);
  if (!relative || relative.startsWith('..') || path.isAbsolute(relative))
    throw Error('runtime_session_invalid_config');
  return {root,workDir,...(value.contextFlow?{contextFlow:value.contextFlow}:{})};
}

function cli(config, args, signal) {
  return new Promise((resolve,reject) => {
    const env = {...process.env,...config.readTool.env, OPENAI_API_KEY:'', GH_TOKEN:'', GITHUB_TOKEN:''};
    execFile(config.readTool.command,['-I','-m','xrefkit',...args,'--json'],{
      cwd:config.sessionTrial.root,windowsHide:true,maxBuffer:1048576,timeout:30000,encoding:'utf8',env,signal
    },(error, stdout) => {
      if (error) {
        let details;
        try {details = strictJson(stdout).errors;} catch {}
        // Only trusted local Core errors for this opt-in trial; never print subprocess stderr.
        const known = Array.isArray(details) && details.every(x=>typeof x==='string') ? details.join(' ').slice(0,260) : '';
        reject(Object.assign(Error('runtime_session_core_failed'),{operation:args.slice(0,2).join(' '),details:known}));
        return;
      }
      try {resolve(strictJson(stdout));} catch {reject(Error('runtime_session_invalid_core_result'));}
    });
  });
}

function create(config, log) {
  const {root,workDir} = config.sessionTrial;
  const sequenced=config.sessionTrial.contextFlow==='skill_then_xid';
  const hasLocalWork=Boolean(config.boundedWork||config.workspaceTools);
  const workerCriterion=config.workspaceTools?workspaceCriterion:
    config.boundedWork?'The worker response, applied edit and checker result are recorded.':'The real worker response is recorded for this turn.';
  let connection, startup, outbound, selection, adoption, last;
  let life = new AbortController();
  const note = (stage, value) => log('source=session stage='+stage+' '+JSON.stringify(value));
  const save = (name,value) => {
    const file = path.join(workDir,name);
    fs.writeFileSync(file,typeof value==='string'?value:JSON.stringify(value,null,2)+'\n',{encoding:'utf8',flag:'wx'});
    return file;
  };
  const core = (args,signal) => cli(config,args,signal);
  async function open() {
    if (connection) return;
    life = new AbortController();
    try {
      connection = await openSession(config.readTool,life.signal);
      const reply = await connection.call('get_startup_context',{});
      const pack = reply.startup_contract_pack;
      const mode = reply.initial_protocol_selection;
      const fingerprint = reply.repository_identity?.repository_fingerprint;
      if (reply.access_policy?.mode !== 'mcp_only' || reply.missing?.length!==0 ||
          !/^(?:[a-f0-9]{32}|[a-f0-9]{64})$/.test(fingerprint) || pack?.stale!==false || typeof pack.body!=='string' ||
          sha(pack.body)!==pack.pack_hash || !Array.isArray(mode?.selected) ||
          mode.selected.length!==protocolNames.length || protocolNames.some(n=>!mode.selected.includes(n) ||
            !reply[n+'_protocol'] || !['1','2'].includes(reply[n+'_protocol'].version)))
        throw Error('runtime_session_invalid_startup');
      outbound = {startup_contract_pack:pack.body,initial_protocol_selection:mode,
        ...Object.fromEntries(protocolNames.map(name=>[name+'_protocol',reply[name+'_protocol']]))};
      const raw = {...outbound,repository_identity:{repository_fingerprint:fingerprint}};
      startup = {file:save('startup-'+randomUUID()+'.json',raw),fingerprint,packSha256:pack.pack_hash,
        payloadSha256:sha(JSON.stringify(outbound)),protocols:[...mode.selected]};
      const listed = await connection.call('list_skills',{});
      const routing = listed.result;
      adoption = strictJson(fs.readFileSync(path.join(root,catalogPath),'utf8')).entries;
      const skills = config.contextSelection.skills.map(skill=>{
        const candidate = routing.find(r=>r.skill_id===skill.id);
        const entry = adoption.find(r=>r.skill_id===skill.id&&r.definition_xid===skill.xid&&r.adopted);
        if (!candidate || !entry || typeof candidate.summary!=='string' ||
            (sequenced && (candidate.definition_xid!==skill.xid ||
              candidate.definition_content_hash!==skill.sha256 || candidate.zone_metadata?.identity_conflict)))
          throw Error('runtime_session_missing_candidate');
        return {...skill,hint:candidate.summary.slice(0,180)};
      });
      selection = configure({skills,documents:config.contextSelection.documents},sequenced);
      if (sequenced) {
        outbound={...outbound,skill_catalog:skills.map(({id,hint})=>({id,summary:hint}))};
        startup.payloadSha256=sha(JSON.stringify(outbound));
      }
      note('mcp_initialized',{mcpProtocol:connection.protocol,...startup,file:undefined,candidates:skills.map(s=>s.id)});
    } catch (error) {
      dispose();
      throw error;
    }
  }
  async function prepare(request,signal,onAttachment=()=>{}) {
    if (!startup || signal.aborted) throw Error('runtime_session_not_initialized');
    const prompt = request.input[0].text;
    const attachment = storePromptAttachment(request.requestId,prompt,workDir,config.maxInputBytes);
    if (attachment) onAttachment(attachment.metadata);
    const flow = await core(['mcp','flow-init','--startup-context',startup.file,...promptArgument('--prompt',prompt,attachment),
      '--cache-root',path.join(workDir,'mcp-cache'),'--repository-fingerprint',startup.fingerprint],signal);
    const correlation = flow.root_run_correlation;
    const flowId = correlation?.flow_id, parent = correlation?.root_run_id;
    if (!/^[a-f0-9-]{36}$/.test(flowId)||! /^[a-f0-9-]{36}$/.test(parent)) throw Error('runtime_session_invalid_flow');
    const parentLog = path.join(workDir,request.requestId+'-root.md');
    const run=await core(['workflow','run','--root',root,'--out',parentLog,'--run-id',parent,'--flow-id',flowId,
      '--root-run-id',parent,...promptArgument('--task',prompt,attachment),'--purpose','One scoped VS Code trial turn',
      '--scope-in',config.scope,'--authority','Project #8 multi-turn trial',
      '--completion-condition',hasLocalWork?workerCriterion:'The routed child closes and has a recorded result.'],signal);
    if (run.run_id!==parent) throw Error('runtime_session_invalid_flow');
    const criterion='Selected Skill produces a scoped, reviewable response.';
    await core(['skill','workitem','--log',parentLog,'--item','P8-SKILL','--text','Execute selected Skill',
      '--completion-criterion',criterion,'--status','in_progress','--role',run.assigned_roles.executor],signal);
    note('turn_prepared',{requestId:request.requestId,sessionId:request.sessionId,flowId,parent,
      startupSha256:startup.payloadSha256,previousRequest:last?.requestId??null,previousResultSha256:last?.sha256??null});
    return {parentLog,parent,flowId,parentRoles:run.assigned_roles,selection,prior:last,attachment,
      ...(sequenced?{contextSteps:[]}:{}),
      payload:{startup:outbound,previous:last?.text??null,
        ...(sequenced?{contextFlow:config.sessionTrial.contextFlow}:{})}};
  }
  async function load(turn, request, picked, event, signal, onBound=()=>{}) {
    const entry=adoption.find(r=>r.skill_id===picked.skill.id && r.definition_xid===picked.skill.xid);
    const definition=entry?.definition_path;
    if (typeof definition!=='string'||!/^skills\/[a-zA-Z0-9/_-]+\/SKILL\.v1\.md$/.test(definition))
      throw Error('runtime_session_invalid_definition');
    const task=request.input[0].text;
    await core(['workflow','routing','--log',turn.parentLog,'--selection-mode','semantic',
      '--selected-skill',picked.skill.id,...turn.selection.skills.flatMap(s=>['--candidate',s.id]),
      '--target-work-item','P8-SKILL','--reason','OpenAI semantic function proposal '+event.responseId],signal);
    const capability='Apply a repository Skill to the conversational request';
    const tuning=hasLocalWork?'Scoped public XRefKit material and pinned workspace files':'Scoped public XRefKit material and synthetic trial data';
    const responsibility=config.workspaceTools?'Use the scoped VS Code tools for the requested work and verify the target revision':
      config.boundedWork?'Propose the bounded edit for the trusted VS Code checker':'Return the requested result for the current turn within the trial';
    const childId=randomUUID(), childLog=path.join(workDir,request.requestId+'-child.md');
    const correlation={run_id:childId,skill_id:picked.skill.id,flow_id:turn.flowId,root_run_id:turn.parent,
      parent_run_id:turn.parent,work_item_id:'P8-SKILL',node_id:'p8-executor'};
    const opened=await core(['workflow','delegate','--root',root,'--parent-log',turn.parentLog,
      '--definition',definition,...promptArgument('--task',task,turn.attachment),'--out',childLog,'--run-id',childId,
      '--work-item-id','P8-SKILL','--node-id','p8-executor',
      '--capability',capability,'--tuning',tuning,'--responsibility',responsibility,'--execution-mode','subagent_required'],signal);
    if (opened.run_id!==childId || opened.skill_id!==picked.skill.id) throw Error('runtime_session_invalid_child');
    const roles=opened.assigned_roles;
    const bound=await connection.call('bind_skill_run',correlation);
    if (Object.keys(correlation).some(key=>bound[key]!==correlation[key]) ||
        bound.repository_fingerprint!==startup.fingerprint || typeof bound.mcp_session_id!=='string' || !bound.client_record_command)
      throw Error('runtime_session_bind_mismatch');
    turn.bound=bound;
    await core(['skill','correlate','--log',childLog,'--run-id',childId,
      '--mcp-session-id',bound.mcp_session_id,'--repository-fingerprint',startup.fingerprint],signal);
    await core(['skill','workitem','--log',childLog,'--item','P8-EXEC','--text','Produce the requested work',
      '--completion-criterion',workerCriterion,
      '--status','in_progress','--role',roles.executor],signal);
    const bindingRequest=save(request.requestId+'-worker-binding.json',{
      work_item_id:'P8-EXEC',source_mode:'mcp',repository_fingerprint:startup.fingerprint,purpose:responsibility,
      capability,tuning,responsibility,instruction_basis:'run.task',scope_in:hasLocalWork?[config.scope,'bounded-chat-keyboard']:[config.scope],
      scope_out:['repository publication','arbitrary filesystem mutation','private data'],
      stop_conditions:['Cancellation','Invalid startup or binding','Unavailable required public knowledge'],
      protocols:protocolNames,knowledge_access:{mode:'on_demand',catalog_tool:'search_knowledge_catalog',resolve_tool:'get_document_by_xid'},references:picked.documents.map(d=>({xid:d.xid,content_hash:d.sha256}))
    });
    const wireBinding={runLog:childLog,bindingRequest,runSha256:sha(fs.readFileSync(childLog)),
      requestSha256:sha(fs.readFileSync(bindingRequest))};
    turn.workReference=await require('./run-reference').load({python:config.corePython,log:childLog,request:bindingRequest},signal);
    onBound({childId,skillId:picked.skill.id});
    const method=await connection.call('get_skill',{skill_id:picked.skill.id,known_document_versions:{}});
    const methodDoc=method.documents?.[0];
    if (method.skill_id!==picked.skill.id || method.path!==definition || method.definition_xid!==picked.skill.xid ||
        method.definition_content_hash!==picked.skill.sha256 || method.documents?.length!==1 ||
        methodDoc.xid!==picked.skill.xid || methodDoc.repository_fingerprint!==startup.fingerprint ||
        methodDoc.content_hash!==picked.skill.sha256 || typeof methodDoc.content!=='string' ||
        sha(methodDoc.content)!==picked.skill.sha256) throw Error('runtime_session_skill_mismatch');
    note('mcp_acquired',{requestId:request.requestId,runId:childId,mcpSessionId:bound.mcp_session_id,
      xid:methodDoc.xid,sha256:methodDoc.content_hash,...(sequenced?{callId:event.callId,responseId:event.responseId}:{})});
    const retrieve=async entry=>{
      const doc=await connection.call('get_document_by_xid',{xid:entry.xid});
      if (doc.xid!==entry.xid || typeof doc.content!=='string' ||
          doc.content_hash!==entry.sha256 || sha(doc.content)!==entry.sha256)
        throw Error('runtime_session_document_mismatch');
      note('mcp_acquired',{requestId:request.requestId,runId:childId,mcpSessionId:bound.mcp_session_id,xid:entry.xid,sha256:entry.sha256});
      return {xid:doc.xid,content:doc.content,contentHash:doc.content_hash};
    };
    const skill={id:picked.skill.id,xid:methodDoc.xid,content:methodDoc.content,contentHash:methodDoc.content_hash};
    if (sequenced) {
      turn.knowledgeLinks=new Set();
      for(const [,link,xid] of skill.content.matchAll(/\]\(([^()\s]+)#xid-([A-F0-9]{12})\)/g)){
        if(/^[A-Za-z0-9_./-]+$/.test(link)&&!path.posix.isAbsolute(link)&&
           path.posix.normalize(path.posix.join(path.posix.dirname(definition),link)).startsWith('knowledge/'))
          turn.knowledgeLinks.add(xid);
      }
    }
    const documents=[];
    for (const doc of picked.documents) documents.push(await retrieve(doc));
    turn.child={childId,childLog,roles,skillId:skill.id};
    note('skill_bound',{requestId:request.requestId,flowId:turn.flowId,childId,skillId:skill.id,mcpSessionId:bound.mcp_session_id,routeResponseId:event.responseId});
    return {skill,documents,worker:wireBinding};
  }
  async function readKnowledge(turn,request,event,signal) {
    const {xid}=event.arguments;
    const reject=code=>{
      note('mcp_knowledge_refused',{requestId:request.requestId,runId:turn.child?.childId,xid,
        callId:event.callId,responseId:event.responseId,code});
      return {status:'error',xid,code};
    };
    if (!sequenced || !turn.bound || !turn.child || signal.aborted)
      throw Error('runtime_cancelled');
    if (!turn.knowledgeLinks?.has(xid)) return reject('runtime_knowledge_unlinked');
    let document;
    try {document=await connection.call('get_document_by_xid',{xid});}
    catch(error){
      if (signal.aborted) throw Error('runtime_cancelled');
      if (error.message==='mcp_tool_error') return reject('runtime_knowledge_unavailable');
      throw error;
    }
    if (signal.aborted) throw Error('runtime_cancelled');
    if (document?.ok===false) return reject('runtime_knowledge_unavailable');
    if (document?.xid!==xid || document.repository_fingerprint!==startup.fingerprint ||
        typeof document.content!=='string' || sha(document.content)!==document.content_hash ||
        document.content_omitted!==false)
      return reject('runtime_knowledge_identity_mismatch');
    if (Buffer.byteLength(document.content)>50000) return reject('runtime_knowledge_too_large');
    note('mcp_knowledge_acquired',{requestId:request.requestId,runId:turn.child.childId,
      mcpSessionId:turn.bound.mcp_session_id,xid,sha256:document.content_hash,
      callId:event.callId,responseId:event.responseId});
    return {status:'ok',xid,content:document.content,contentHash:document.content_hash};
  }
  function recordWorkspace(turn, request, outcome, result, error) {
    const code=typeof error?.message==='string'&&/^[a-z_]{1,100}$/.test(error.message)?error.message:null;
    const file=save(request.requestId+'-workspace-evidence.json',{
      requestId:request.requestId,sessionId:request.sessionId,model:request.model,mode:request.mode,
      flowId:turn.flowId,childId:turn.child?.childId??null,previousRequest:turn.prior?.requestId??null,
      selection:turn.contextReceipt??null,contextAcceptance:turn.contextAcceptance??null,prompt:request.input[0].text,
      calls:turn.workspaceCalls,outcome,error:code,
      response:result?{id:result.responseId,text:result.text}:null
    });
    note('workspace_evidence',{requestId:request.requestId,childId:turn.child?.childId,
      actions:turn.workspaceCalls.length,verified:outcome?.verified===true,file});
    return file;
  }
  async function accept(turn, request, result, signal) {
    const {childId,childLog,roles,skillId}=turn.child;
    if (!turn.workerStarted || !turn.workerReceipt || !result.text.trim())
      throw Error('runtime_session_worker_unconfirmed');
    if (hasLocalWork&&!turn.workEvidence)throw Error('runtime_selected_work_unbound');
    const resultFile=save(request.requestId+'-result.md',result.text+'\n');
    const sequenceFile=sequenced?save(request.requestId+'-context-sequence.json',{
      requestId:request.requestId,flowId:turn.flowId,childId,skillId,steps:turn.contextSteps
    }):null;
    const receiptFile=save(request.requestId+'-host-execution.json',{
      schema_version:1,run_id:childId,flow_id:turn.flowId,root_run_id:turn.parent,parent_run_id:turn.parent,
      work_item_id:'P8-SKILL',invocation_id:turn.workerReceipt.id,started_at:turn.workerStarted,
      completed_at:turn.workerReceipt.completedAt,outcome:'succeeded'
    });
    await core(['workflow','record-child-execution','--root',root,'--log',childLog,'--receipt',receiptFile],signal);
    const record=async (logFile,owner,item,criterion,beforeVerify)=>{
      await core(['skill','artifact','--log',logFile,'--artifact','P8-RESULT','--kind','output','--status','done',
        '--target',resultFile,'--item',item,'--role',owner.executor],signal);
      await core(['skill','artifact','--log',logFile,'--artifact','P8-PROVIDER-RECEIPT','--kind','evidence','--status','done',
        '--target',receiptFile,'--item',item,'--role',owner.executor],signal);
      if(sequenceFile)await core(['skill','artifact','--log',logFile,'--artifact','P8-CONTEXT-SEQUENCE','--kind','evidence','--status','done',
        '--target',sequenceFile,'--item',item,'--role',owner.executor],signal);
      if(turn.workEvidence)await core(['skill','artifact','--log',logFile,'--artifact','P8-LOCAL-TEST','--kind','evidence','--status','done',
        '--target',turn.workEvidence,'--item',item,'--role',owner.executor],signal);
      if (criterion) await core(['skill','workitem','--log',logFile,'--item',item,'--completion-criterion',criterion,
        '--status','done','--role',owner.executor],signal);
      await core(['skill','phase','--log',logFile,'--phase','execution','--status','done','--role',owner.executor],signal);
      await core(['skill','artifact','--log',logFile,'--artifact','P8-HANDOFF','--kind','handoff','--status','done',
        '--target',resultFile,'--item',item,'--role',owner.handoff_owner],signal);
      await core(['skill','phase','--log',logFile,'--phase','handoff','--status','done','--role',owner.handoff_owner],signal);
      if (beforeVerify) await beforeVerify();
      await core(['skill','verify','--log',logFile],signal);
      await core(['skill','close','--log',logFile],signal);
    };
    await record(childLog,roles,'P8-EXEC',workerCriterion);
    await record(turn.parentLog,turn.parentRoles,'P8-SKILL',null,
      ()=>core(['workflow','reconcile','--log',turn.parentLog,'--apply-child-status'],signal));
    await release(turn);
    turn.bound=null;
    last={requestId:request.requestId,text:result.text,sha256:sha(result.text)};
    note('turn_closed',{requestId:request.requestId,sessionId:request.sessionId,flowId:turn.flowId,childId,skillId,
      resultSha256:last.sha256,resultFile});
    return {requestId:request.requestId,flowId:turn.flowId,childId,skillId,startupSha256:startup.payloadSha256,
      previousRequest:turn.prior?.requestId??null,previousResultSha256:turn.prior?.sha256??null};
  }
  async function release(turn) {
    if (!turn?.bound || !connection) return;
    const released=await connection.call('end_skill_run',{run_id:turn.bound.run_id});
    if (released.run_id!==turn.bound.run_id) throw Error('runtime_session_unbind_mismatch');
  }
  function dispose() {
    life.abort();
    const current=connection;
    connection=null;
    last=undefined;
    void current?.close().catch(()=>{});
  }
  return {open,prepare,load,readKnowledge,accept,release,dispose,recordWorkspace,completionCondition:workerCriterion,
    evidence:()=>startup&&{packSha256:startup.packSha256,payloadSha256:startup.payloadSha256,protocols:startup.protocols}};
}
module.exports = {validate,create,MAX_PROMPT_BYTES};
