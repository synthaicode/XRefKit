'use strict';

const path=require('node:path');
const {readFileSync}=require('node:fs');
const {spawn}=require('node:child_process');
const {createHash}=require('node:crypto');
const {readImages}=require('./clipboard-images');

const agent=path.resolve(__dirname,'../../packages/xrefkit-agent-runtime/agent.py');
const model='azure-openai';
const imageInput=Object.freeze({model,maxCount:3,maxBytes:48*1024,maxSide:1024});

function environment(offline){
  const env={};
  for(const name of ['SystemRoot','WINDIR','TEMP','TMP','TMPDIR']){
    if(process.env[name])env[name]=process.env[name];
  }
  if(!offline&&process.env.AZURE_OPENAI_API_KEY)
    env.AZURE_OPENAI_API_KEY=process.env.AZURE_OPENAI_API_KEY;
  return env;
}

const identifier=value=>typeof value==='string'&&/^[A-Za-z0-9_.:-]{1,128}$/.test(value);
const fields=(obj,...keys)=>obj!==null&&typeof obj==='object'&&!Array.isArray(obj)&&
  Object.keys(obj).length===keys.length&&keys.every(key=>Object.hasOwn(obj,key));
const hash=value=>typeof value==='string'&&/^[a-f0-9]{64}$/i.test(value);
const relative=value=>typeof value==='string'&&value.length<=4096&&
  value.split('/').every(part=>part&&part.trim()===part&&!/^[.]|[.]$|[\\:\x00-\x1f]/.test(part));

function validCall(name,a,testIds){
  switch(name){
    case 'pm_get_skill':return fields(a,'skill_id')&&a.skill_id==='work_progress_coordination';
    case 'pm_get_document':return fields(a,'xid')&&a.xid==='62A9D4E7B103';
    case 'inspect_environment':
      return fields(a,'names')&&require('../../packages/xrefkit-agent-runtime/command-runner.cjs').validNames(a.names);
    case 'run_command':
      return fields(a,'executable','args')&&require('../../packages/xrefkit-agent-runtime/command-runner.cjs').valid(a);
    case 'list_workspace_files':
      return fields(a,'path')&&(a.path==='.'||relative(a.path));
    case 'read_workspace_file':
      return fields(a,'path','start_line','end_line')&&relative(a.path)&&
        Number.isSafeInteger(a.start_line)&&Number.isSafeInteger(a.end_line)&&
        a.start_line>=1&&a.end_line>=a.start_line;
    case 'search_workspace':
      return fields(a,'query')&&typeof a.query==='string'&&a.query.length>0&&!a.query.includes('\0');
    case 'git_workspace':
      return fields(a,'operation','path')&&['status','diff','log'].includes(a.operation)&&
        (relative(a.path)||(a.operation!=='diff'&&a.path==='.'));
    case 'apply_workspace_edits':
      return fields(a,'path','sha256','find','replace')&&relative(a.path)&&hash(a.sha256)&&
        typeof a.find==='string'&&a.find.length>0&&typeof a.replace==='string'&&
        !a.find.includes('\0')&&!a.replace.includes('\0');
    case 'run_workspace_test':
      return fields(a,'test_id')&&testIds.includes(a.test_id);
    default:return false;
  }
}

function validResult(name,r,a){
  if(r?.status!=='ok')return false;
  switch(name){
    case 'inspect_environment':
      return fields(r,'status','platform','arch','programs')&&r.platform===process.platform&&r.arch===process.arch
        &&Array.isArray(r.programs)&&r.programs.length===a.names.length
        &&a.names.every((expected,i)=>{
          const row=r.programs[i];
          return fields(row,'name','available')&&row.name===expected&&typeof row.available==='boolean';
        });
    case 'run_command':
      return fields(r,'status','exitCode','stdout','stderr','truncated')&&(r.exitCode===null||Number.isSafeInteger(r.exitCode))
        &&typeof r.truncated==='boolean'&&[r.stdout,r.stderr].every(s=>typeof s==='string'&&s.length<=32768);
    case 'list_workspace_files':
      return fields(r,'status','entries')&&Array.isArray(r.entries)&&r.entries.every(relative);
    case 'read_workspace_file':
      return fields(r,'status','text','sha256')&&typeof r.text==='string'&&hash(r.sha256);
    case 'search_workspace':
      return fields(r,'status','matches')&&Array.isArray(r.matches)&&r.matches.every(m=>
        fields(m,'path','line','text')&&relative(m.path)&&Number.isSafeInteger(m.line)&&
        m.line>0&&typeof m.text==='string');
    case 'pm_get_skill':
    case 'pm_get_document':
    case 'git_workspace':
      return fields(r,'status','text')&&typeof r.text==='string';
    case 'apply_workspace_edits':
      return fields(r,'status','sha256')&&hash(r.sha256);
    case 'run_workspace_test':
      return fields(r,'status','passed','exitCode')&&Number.isSafeInteger(r.exitCode)&&
        r.passed===(r.exitCode===0);
    default:return false;
  }
}

function create({python,profile,profileSha256,provider,offline},workspace){
  if(provider!==model||typeof offline!=='boolean'||
     ![python,profile].every(file=>typeof file==='string'&&path.isAbsolute(file)))
    throw Error('runtime_agent_config_invalid');
  const args=['-I','-B','-u','-X','utf8',agent,'--config',profile];
  if(offline)args.push('--offline');
  let testIds;
  if(workspace!==undefined){
    if(typeof workspace?.perform!=='function'||!Array.isArray(workspace.testIds))
      throw Error('runtime_agent_config_invalid');
    testIds=[...workspace.testIds];
    if(!testIds.every(identifier)||new Set(testIds).size!==testIds.length)
      throw Error('runtime_agent_config_invalid');
    args.push('--workspace');
    if(profileSha256!==undefined){
      if(!hash(profileSha256))throw Error('runtime_agent_config_invalid');
      args.push('--profile-sha256',profileSha256.toLowerCase());
    }
  }
  return {
    hello:()=>({version:1,imageInput,capabilities:[
      'raw-input','cancel','capture','selected-context','host-gated-public-read'
    ]}),
    models:()=>[{id:model,label:offline?'Azure OpenAI / fixture':workspace?.pm?'Azure OpenAI / XRefKit MCP':'Azure OpenAI'}],
    async run(request,{emit,signal,trace,recordLocal}){
      const {requestId,mode,input}=request;
      const comparison=mode==='comparison'&&!offline;
      if(mode!=='normal'&&!comparison)throw Error('comparison_effect_denied');
      if(request.model!==model||input?.length!==1||input[0]?.kind!=='request'||
         typeof input[0].text!=='string'||!input[0].text.trim())throw Error('runtime_invalid_request');
      const {images}=readImages(request.images,imageInput,mode,model);
      const payload={requestId,model,prompt:input[0].text,images};
      if(workspace){
        if(!identifier(requestId))throw Error('runtime_invalid_request');
        if(profileSha256!==undefined){
          let digest;
          try{digest=createHash('sha256').update(readFileSync(profile)).digest('hex');}
          catch{throw Error('runtime_agent_config_invalid');}
          if(digest!==profileSha256.toLowerCase())throw Error('runtime_agent_config_invalid');
        }
        if(!comparison){
          payload.workspace={testIds};
          if(!offline&&workspace.commands===true)payload.workspace.commands=true;
          else if(!offline&&workspace.inspect===true)payload.workspace.inspect=true;
        }
        if(!comparison&&!offline&&workspace.pm)payload.workspace.pm=workspace.pm;
      }
      // This digest acknowledges the Controller request, before any provider activity.
      const sha256=createHash('sha256').update(JSON.stringify(request)).digest('hex');
      if(signal.aborted)throw Error('runtime_agent_refused');
      if(emit({type:'sent',requestId,sha256})===false||signal.aborted)
        throw Error('runtime_agent_refused');
      if(comparison){
        const direct=args.filter(arg=>arg!=='--workspace');
        direct.push('--comparison');
        const result=await exchange(python,direct,false,payload,signal,trace);
        return {...result,mode};
      }
      return exchange(python,args,offline,payload,signal,trace,workspace,recordLocal);
    }
  };
}

function exchange(python,args,offline,payload,signal,trace,workspace,recordLocal){
  const {requestId,images}=payload;
  const env=environment(offline);
  const key=process.env.AZURE_OPENAI_API_KEY;
  const sensitive=value=>(key&&value.includes(key))||/data:image\//i.test(value)||
    images.some(image=>value.includes(image.data));
  const token=value=>typeof value==='string'&&/^[a-zA-Z][a-zA-Z0-9_.-]{0,95}$/.test(value)&&!sensitive(value);
  const decoder=new TextDecoder('utf-8',{fatal:true});
  const lifecycle=new AbortController();
  return new Promise((resolve,reject)=>{
    let child,terminal,span;
    let closed=false,settled=false,buffer='',sequence=0;
    const calls=new Set(),effects=new Set();
    let inspected=0;
    let pending=false,testFailed=false,exited=false;

    function fail(error){
      const dismissed=pending&&!signal.aborted&&error?.message==='workspace_decision_cancelled';
      if(settled)return;
      settled=true;
      signal.removeEventListener('abort',fail);
      lifecycle.abort();
      if(child&&!closed){
        try{child.kill();}catch{ /* Local termination could not be confirmed. */ }
      }
      if(workspace&&terminal?.type!=='held'){
        try{
          if(dismissed)trace({...span,state:'Cancelled',reason:'利用者が確認を取り消しました'});
          else observe({type:'held',actor:'workspace',reason:signal.aborted?'cancelled':
            testFailed?'test_failed':pending?'operation_failed':'exchange_failed'});
        }catch{ /* A rejected trace must not prevent cancellation. */ }
      }
      if(error?.message==='runtime_pm_unavailable')return reject(Error('runtime_pm_unavailable'));
      if(dismissed)return reject(Error('workspace_decision_cancelled'));
      if(pending&&!signal.aborted&&error?.message==='workspace_operation_refused'){
        const reason={inspect_environment:'environment',run_command:'command',git_workspace:'git',read_workspace_file:'read',list_workspace_files:'list',
          search_workspace:'search',apply_workspace_edits:'edit',run_workspace_test:'test'}[pending];
        return reject(Error('runtime_workspace_'+reason+'_failed'));
      }
      reject(Error(terminal?.type==='held'?'runtime_agent_held':'runtime_agent_failed'));
    }

    function observe(event){
      const held=event.type==='held';
      const label=held?event.reason:event.stage;
      if(!token(event.actor)||!token(label))throw Error();
      const timestamp=held&&event.timestamp===undefined?new Date().toISOString():event.timestamp;
      if(typeof timestamp!=='string'||!/^\d{4}-\d\d-\d\dT[\d:.+Z-]{8,30}$/.test(timestamp)||
         !Number.isFinite(Date.parse(timestamp)))throw Error();
      const detail=event.actor+' · '+label+' · '+timestamp;
      // Each span records a local CLI stage, never a provider receipt.
      if(span&&held){
        trace({...span,state:'Failed',currentWork:detail,reason:detail});
        return;
      }
      if(span)trace({...span,state:'Completed'});
      span={type:'execution.span',requestId,parentId:requestId,nodeId:requestId+'.'+(++sequence),
        kind:'agent',name:event.actor+' · '+label,purpose:timestamp,currentWork:detail,
        state:held?'Failed':'Running',...(held?{reason:detail}:{})};
      if(trace(span)===false)throw Error();
    }

    function dispatch(event){
      const {callId,name,arguments:a}=event;
      if(!workspace||closed||exited||signal.aborted||testFailed||
         !fields(event,'type','requestId','callId','name','arguments')||
         !identifier(callId)||calls.has(callId)||!validCall(name,a,payload.workspace.testIds)||
         (name.startsWith('pm_')?!payload.workspace.pm:payload.workspace.pm==='only')||
         (name==='run_command'&&payload.workspace.commands!==true)||
         (name==='inspect_environment'&&!payload.workspace.commands&&!payload.workspace.inspect)||
         (offline&&(calls.size||name!=='list_workspace_files'||a.path!=='.')))throw Error();
      // A replay may have a fresh call ID or reordered argument keys.
      if(name==='apply_workspace_edits'||name==='run_workspace_test'){
        const effect=JSON.stringify([name,a.path,a.sha256?.toLowerCase(),a.find,a.replace,a.test_id]);
        if(effects.has(effect))throw Error();
        effects.add(effect);
      }
      calls.add(callId);
      pending=name;
      observe({type:'progress',actor:'workspace',stage:name,timestamp:new Date().toISOString()});
      // Check the rest of this batch before starting any local work.
      Promise.resolve().then(async()=>{
        if(settled||closed||signal.aborted)return;
        const args=name==='inspect_environment'?{names:[...a.names]}:a;
        const result=await workspace.perform(name,args,lifecycle.signal,reason=>{
          if(settled||signal.aborted||closed||exited)throw Error();
          const event={...span,state:reason?'AwaitingDecision':'Running'};
          if(reason)event.reason=reason;
          if(trace(event)===false)throw Error();
        },local=>{
          if(name==='run_command'&&local?.status==='unverified')
            return recordLocal?.({name,executable:a.executable,unverified:true});
          if(local?.status==='unverified'){
            if(name==='apply_workspace_edits')recordLocal?.({name,path:a.path,unverified:true});
            if(name==='run_workspace_test')recordLocal?.({name,testId:a.test_id,unverified:true});
            return;
          }
          if(!validResult(name,local,a))throw Error();
          if(name==='run_command')recordLocal?.({name,executable:a.executable,exitCode:local.exitCode});
          if(name==='apply_workspace_edits')recordLocal?.({name,path:a.path,sha256:local.sha256});
          if(name==='run_workspace_test')recordLocal?.({name,testId:a.test_id,exitCode:local.exitCode});
        });
        if(settled||closed||signal.aborted)return;
        if(!validResult(name,result,a))throw Error();
        const reply=JSON.stringify({type:'workspace_result',requestId,callId,result})+'\n';
        if(Buffer.byteLength(reply)>1024*1024||sensitive(reply))throw Error();
        if(name==='inspect_environment')inspected+=result.programs.length;
        testFailed=name==='run_workspace_test'&&!result.passed;
        if(settled)return;
        pending=false;
        child.stdin.write(reply,'utf8');
      }).catch(fail);
    }

    function acceptResult(event){
      if(event.type!=='result'||typeof event.text!=='string'||!event.text.trim()||
         event.text.length>100000||sensitive(event.text)||
         (offline?event.fixture!==true:event.fixture!==undefined&&event.fixture!==false))throw Error();
      const text=offline&&!/^\[fixture\]/i.test(event.text)?'[fixture] '+event.text:event.text;
      terminal={type:'result',text};
      const counts=event.inspectionCounts;
      if(counts!==undefined){
        if(!fields(counts,'total','available','unavailable')||
           !Object.values(counts).every(n=>Number.isSafeInteger(n)&&n>=0)||
           !counts.total||counts.total>inspected||counts.available+counts.unavailable!==counts.total)throw Error();
        terminal.inspectionCounts=counts;
      }
    }

    function accept(line){
      if(workspace&&(pending||Buffer.byteLength(line)>1024*1024))throw Error();
      const event=JSON.parse(line);
      if(terminal||event.requestId!==requestId)throw Error();
      if(event.type==='workspace_call')return dispatch(event);
      if(event.type==='progress')return observe(event);
      if(event.type==='held'){
        observe(workspace?{type:'held',actor:'workspace',reason:testFailed?'test_failed':'runtime_held'}:event);
        terminal={type:'held'};
        if(workspace)child.stdin.end();
        return;
      }
      if(workspace&&((offline&&!calls.size)||testFailed))throw Error();
      acceptResult(event);
      if(workspace)child.stdin.end();
    }

    try{
      child=spawn(python,args,{cwd:path.dirname(agent),env,shell:false,windowsHide:true,stdio:'pipe'});
      child.on('error',fail);
      if(workspace){
        const stopCalls=()=>{
          exited=true;
          if(pending)fail();
        };
        child.once('exit',stopCalls);
        child.stdout.once('end',stopCalls);
        child.stdout.once('close',stopCalls);
      }
      for(const stream of [child.stdin,child.stdout,child.stderr])stream.on('error',fail);
      child.stderr.resume();
      signal.addEventListener('abort',fail,{once:true});
      child.stdout.on('data',chunk=>{
        if(settled)return;
        if(pending)return fail();
        try{
          buffer+=decoder.decode(chunk,{stream:true});
          let end;
          while(!settled&&(end=buffer.indexOf('\n'))!==-1){
            accept(buffer.slice(0,end));
            buffer=buffer.slice(end+1);
          }
          if((pending&&buffer)||buffer.length>1024*1024)fail();
        }catch{fail();}
      });
      // Wait for stdio closure to rule out duplicate terminals and nonzero exits.
      child.once('close',(code,exitSignal)=>{
        closed=true;
        if(settled)return;
        if(pending)return fail();
        try{
          buffer+=decoder.decode();
          if(buffer)accept(buffer);
          if(code!==0||exitSignal||terminal?.type!=='result'||signal.aborted)return fail();
          if(span)trace({...span,state:'Completed'});
          settled=true;
          signal.removeEventListener('abort',fail);
          const result={requestId,mode:'normal',text:terminal.text};
          if(terminal.inspectionCounts)result.inspectionCounts=terminal.inspectionCounts;
          resolve(result);
        }catch{fail();}
      });
      if(signal.aborted||settled)return fail();
      const initial=JSON.stringify(payload)+'\n';
      if(workspace)child.stdin.write(initial,'utf8');
      else child.stdin.end(initial,'utf8');
    }catch{fail();}
  }).finally(()=>workspace?.closePm?.(lifecycle.signal));
}

module.exports={create};
