'use strict';
const {spawn}=require('node:child_process');
const path=require('node:path');
const {randomUUID,createHash}=require('node:crypto');
const WIRE='2025-11-25';
function strictJson(text){
  let i=0;const ws=()=>{while(/\s/.test(text[i]||'')&&i<text.length)i++;};
  const string=()=>{const start=i++;while(i<text.length){const c=text[i++];if(c==='\\'){i++;continue;}if(c==='"')return JSON.parse(text.slice(start,i));}throw Error('json');};
  function value(depth=0){if(depth>100)throw Error('json');ws();if(text[i]==='"'){string();return;}if(text[i]==='{'){i++;ws();const keys=new Set();if(text[i]==='}'){i++;return;}while(true){ws();if(text[i]!=='"')throw Error('json');const key=string();if(keys.has(key))throw Error('json');keys.add(key);ws();if(text[i++]!==':')throw Error('json');value(depth+1);ws();const c=text[i++];if(c==='}')return;if(c!==',')throw Error('json');}}if(text[i]==='['){i++;ws();if(text[i]===']'){i++;return;}while(true){value(depth+1);ws();const c=text[i++];if(c===']')return;if(c!==',')throw Error('json');}}const start=i;while(i<text.length&&!/[\s,}\]]/.test(text[i]))i++;if(start===i)throw Error('json');JSON.parse(text.slice(start,i));}
  value();ws();if(i!==text.length)throw Error('json');return JSON.parse(text);
}
function validateConfig(c){
  if(!c||typeof c.command!=='string'||!path.isAbsolute(c.command)||!Array.isArray(c.args)||c.args.some(x=>typeof x!=='string'||x.includes('\0'))||Object.keys(c).some(k=>!['command','args','env','timeoutMs','maxFrameBytes'].includes(k)))throw Error('mcp_invalid_config');
  if(c.env&&(!Object.getPrototypeOf(c.env)||typeof c.env!=='object'||Array.isArray(c.env)||Object.entries(c.env).some(([k,v])=>!/^[A-Za-z_][A-Za-z0-9_]*$/.test(k)||typeof v!=='string'||v.includes('\0'))))throw Error('mcp_invalid_env');
  const timeoutMs=c.timeoutMs??20000,maxFrameBytes=c.maxFrameBytes??2097152;
  if(!Number.isInteger(timeoutMs)||timeoutMs<100||timeoutMs>60000||!Number.isInteger(maxFrameBytes)||maxFrameBytes<1024||maxFrameBytes>8388608)throw Error('mcp_invalid_limits');
  return {command:c.command,args:[...c.args],env:{...c.env},timeoutMs,maxFrameBytes};
}
function userConfig(inspected){
  if(!inspected||['workspaceValue','workspaceFolderValue','workspaceLanguageValue','workspaceFolderLanguageValue'].some(k=>inspected[k]!==undefined))throw Error('mcp_workspace_config_refused');
  return validateConfig(inspected.globalValue);
}
class Client{
  constructor(config,signal,spawnFn=spawn){
    this.config=validateConfig(config);this.pending=new Map();this.next=0;this.buffer=Buffer.alloc(0);this.closed=false;this.signal=signal;
    if(signal.aborted)throw Error('mcp_cancelled');
    this.child=spawnFn(this.config.command,this.config.args,{shell:false,windowsHide:true,stdio:['pipe','pipe','pipe'],env:{...process.env,...this.config.env}});
    this.child.stdout.on('data',b=>this.data(b));this.child.stderr.on('data',()=>{});
    this.child.on('error',()=>this.fail('mcp_process_error'));this.child.on('exit',()=>this.fail('mcp_eof'));this.child.stdout.on('end',()=>this.fail('mcp_eof'));this.child.stdin.on('error',()=>this.fail('mcp_write_error'));
    this.abort=()=>this.fail('mcp_cancelled');signal.addEventListener('abort',this.abort,{once:true});
  }
  fail(code){if(this.closed)return;this.closed=true;for(const p of this.pending.values()){clearTimeout(p.timer);p.reject(Error(code));}this.pending.clear();this.child.stdin.end();}
  send(value){if(this.closed)throw Error('mcp_closed');const line=JSON.stringify(value)+'\n';if(Buffer.byteLength(line)>this.config.maxFrameBytes)throw Error('mcp_frame_limit');this.child.stdin.write(line);}
  data(chunk){
    if(this.closed)return;this.buffer=Buffer.concat([this.buffer,chunk]);
    while(true){const n=this.buffer.indexOf(10);if(n<0)break;if(n>this.config.maxFrameBytes){this.fail('mcp_frame_limit');return;}const b=this.buffer.subarray(0,n);this.buffer=this.buffer.subarray(n+1);let m;
      try{m=strictJson(new TextDecoder('utf-8',{fatal:true}).decode(b));}catch{this.fail('mcp_invalid_frame');return;}
      if(!m||m.jsonrpc!=='2.0'){this.fail('mcp_invalid_frame');return;}
      if(Object.hasOwn(m,'method')){if(typeof m.method!=='string'||!m.method||Object.hasOwn(m,'result')||Object.hasOwn(m,'error')||(Object.hasOwn(m,'id')&&!(typeof m.id==='string'||Number.isSafeInteger(m.id)))){this.fail('mcp_invalid_frame');return;}if(m.id!==undefined){try{this.send({jsonrpc:'2.0',id:m.id,error:{code:-32601,message:'Client requests unsupported'}});}catch{this.fail('mcp_write_error');}}continue;}
      if(Object.hasOwn(m,'result')===Object.hasOwn(m,'error')||(Object.hasOwn(m,'error')&&(!m.error||typeof m.error.code!=='number'||typeof m.error.message!=='string'))){this.fail('mcp_invalid_frame');return;}
      const p=this.pending.get(m.id);if(!p){this.fail('mcp_correlation_error');return;}this.pending.delete(m.id);clearTimeout(p.timer);
      if(m.error)p.reject(Error('mcp_rpc_error'));else if(!Object.hasOwn(m,'result'))p.reject(Error('mcp_invalid_frame'));else p.resolve({callId:m.id,result:m.result});
    }if(this.buffer.length>this.config.maxFrameBytes)this.fail('mcp_frame_limit');
  }
  rpc(method,params){if(this.closed)return Promise.reject(Error('mcp_closed'));return new Promise((resolve,reject)=>{const id=++this.next;const timer=setTimeout(()=>this.fail('mcp_timeout'),this.config.timeoutMs);this.pending.set(id,{resolve,reject,timer});try{this.send({jsonrpc:'2.0',id,method,params});}catch{this.fail('mcp_write_error');}});}
  async tool(name,args){if(!['get_startup_context','get_document_by_xid'].includes(name))throw Error('mcp_tool_refused');const r=await this.rpc('tools/call',{name,arguments:args});if(r.result?.isError)throw Object.assign(Error('mcp_tool_error'),{callId:r.callId});return r;}
  async close(){this.signal.removeEventListener('abort',this.abort);this.fail('mcp_closed');if(this.child.exitCode!==null||this.child.signalCode!==null)return;
    await new Promise(resolve=>{const timer=setTimeout(resolve,1500);this.child.once('exit',()=>{clearTimeout(timer);resolve();});});
    if(this.child.exitCode===null&&this.child.signalCode===null){
      if(process.platform==='win32'&&Number.isInteger(this.child.pid))await new Promise(resolve=>{const killer=spawn(path.join(process.env.SystemRoot||'C:\\Windows','System32','taskkill.exe'),['/PID',String(this.child.pid),'/T','/F'],{windowsHide:true,stdio:'ignore',shell:false});killer.once('exit',resolve);killer.once('error',resolve);});
      else this.child.kill();
    }
  }
}
function body(result){if(result?.structuredContent)return result.structuredContent;try{return strictJson(result.content.find(x=>x.type==='text').text);}catch{throw Error('mcp_invalid_result');}}
async function readXid({config,xid,signal,mode,log=()=>{},spawnFn,includeContent=false,runReference}){
  if(mode!=='normal')throw Error('comparison_effect_denied');
  if(typeof xid!=='string'||!/^[A-F0-9]{12}$/.test(xid))throw Error('mcp_invalid_xid');
  const identity=runReference?require('./run-reference').verify(runReference):null;
  const trace=identity?`skill=${identity.skillId} linked_run=${identity.runId} run_sha256=${identity.runSha256} association=linked_run`:'skill=unassigned';
  const sessionId=randomUUID(),requestId=randomUUID();let client,callId='none';
  const emit=(stage,code)=>log(`${new Date().toISOString()} source=mcp session=${sessionId} request=${requestId} call=${callId} ${trace} xid=${xid} stage=${stage}${code?' code='+code:''}`);
  try{
    client=new Client(config,signal,spawnFn);
    const init=await client.rpc('initialize',{protocolVersion:WIRE,capabilities:{},clientInfo:{name:'xrefkit-vscode-read-diagnostic',version:'0.0.1'}});
    if(init.result?.protocolVersion!==WIRE||!init.result.capabilities?.tools)throw Error('mcp_unsupported_protocol');
    client.send({jsonrpc:'2.0',method:'notifications/initialized'});
    const names=new Set();let cursor;const cursors=new Set();
    for(let page=0;page<20;page++){const listed=await client.rpc('tools/list',cursor?{cursor}:{});if(!Array.isArray(listed.result?.tools))throw Error('mcp_invalid_tools');for(const t of listed.result.tools){if(['get_startup_context','get_document_by_xid'].includes(t.name)){const schema=t.inputSchema;if(!schema||schema.type!=='object'||!schema.properties||typeof schema.properties!=='object'||(schema.required??[]).some(k=>t.name!=='get_document_by_xid'||k!=='xid')||(t.name==='get_document_by_xid'&&(schema.properties.xid?.type!=='string'||!schema.required?.includes('xid'))))throw Error('mcp_unsupported_tool_schema');}names.add(t.name);}cursor=listed.result.nextCursor;if(!cursor)break;if(cursors.has(cursor)||page===19)throw Error('mcp_pagination_limit');cursors.add(cursor);}
    if(!['get_startup_context','get_document_by_xid'].every(n=>names.has(n)))throw Error('mcp_missing_tools');
    const startup=body((await client.tool('get_startup_context',{})).result);
    if(!Array.isArray(startup.missing)||startup.missing.length||startup.startup_contract_pack?.stale!==false)throw Error('mcp_startup_incomplete');
    const doc=await client.tool('get_document_by_xid',{xid});callId=doc.callId;const d=body(doc.result);
    if(d.xid!==xid||typeof d.content!=='string'||typeof d.content_hash!=='string'||createHash('sha256').update(d.content).digest('hex')!==d.content_hash)throw Error('mcp_document_mismatch');
    if(signal.aborted)throw Error('mcp_cancelled');if(runReference)require('./run-reference').verify(runReference);emit('acquired');return {xid,contentHash:d.content_hash,bytes:Buffer.byteLength(d.content),protocolVersion:WIRE,sessionId,requestId,callId,source:'mcp',stage:'acquired',...(includeContent?{content:d.content}:{}),linkedRun:identity};
  }catch(e){callId=e.callId??callId;const code=/^mcp_[a-z_]+$/.test(e.message)||e.message==='run_reference_stale'?e.message:'mcp_failure';emit('failure',code);throw Error(code);}
  finally{await client?.close();if(signal.aborted)throw Error('mcp_cancelled');if(runReference)require('./run-reference').verify(runReference);}
}
async function openSession(config,signal,spawnFn){
  const client=new Client(config,signal,spawnFn);
  const allowed=['get_startup_context','list_skills','bind_skill_run','end_skill_run','get_skill','get_document_by_xid'];
  try{
    const init=await client.rpc('initialize',{protocolVersion:WIRE,capabilities:{},
      clientInfo:{name:'xrefkit-vscode-session-trial',version:'0.0.1'},xrefkit:{excluded_protocols:[]}});
    if(init.result?.protocolVersion!==WIRE||!init.result.capabilities?.tools)throw Error('mcp_unsupported_protocol');
    client.send({jsonrpc:'2.0',method:'notifications/initialized'});
    const names=new Set();let cursor;const cursors=new Set();
    do{
      const page=await client.rpc('tools/list',cursor?{cursor}:{});
      if(!Array.isArray(page.result?.tools))throw Error('mcp_invalid_tools');
      for(const tool of page.result.tools)if(tool.inputSchema?.type==='object')names.add(tool.name);
      cursor=page.result.nextCursor;
      if(cursor&&(cursors.has(cursor)||cursors.size>=19))throw Error('mcp_pagination_limit');
      if(cursor)cursors.add(cursor);
    }while(cursor);
    if(!allowed.every(name=>names.has(name)))throw Error('mcp_missing_tools');
    return {protocol:WIRE,close:()=>client.close(),async call(name,args){
      if(!allowed.includes(name))throw Error('mcp_tool_refused');
      const {result}=await client.rpc('tools/call',{name,arguments:args});
      if(result?.isError)throw Error('mcp_tool_error');
      return body(result);
    }};
  }catch(error){await client.close();throw error;}
}
module.exports={readXid,validateConfig,userConfig,Client,strictJson,openSession};
