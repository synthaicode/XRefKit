'use strict';
const {test, beforeEach} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const Module = require('node:module'), cp = require('node:child_process');
const {EventEmitter} = require('node:events'), {PassThrough} = require('node:stream');
const {setImmediate:tick} = require('node:timers/promises');
const provider = 'azure-openai', requestId = 'req1', line = obj => JSON.stringify(obj)+'\n';
const smoke = {executable:process.execPath,args:['-e','process.exit(0)']};
const call = {type:'workspace_call',requestId,callId:'call1',name:'git_workspace',arguments:{operation:'log',path:'.'}};
const result = {status:'ok',text:'GIT_METADATA_CANARY'};
const terminal = {type:'result',requestId,text:'done'};

beforeEach(t => {
  const env = process.env, dir = fs.mkdtempSync(path.join(fs.realpathSync.native(os.tmpdir()),'workspace-'));
  const root = dir+'/project', profile = dir+'/profile.json', python = dir+'/python.exe';
  fs.mkdirSync(root); fs.writeFileSync(python,'');
  t.profile = (workspaceTests, file=profile) => fs.writeFileSync(file,JSON.stringify({provider,workspaceTests}));
  t.profile();
  process.env = {XREFKIT_AGENT_WORKSPACE:'1',XREFKIT_AGENT_PROFILE:profile,XREFKIT_AGENT_PYTHON:python,
    AZURE_OPENAI_API_KEY:'TOKEN_CANARY',HOME:dir,USERPROFILE:dir,TEMP:dir,TMP:dir,TMPDIR:dir};
  const unexpected = [], commands = {}, providers = {}, prompts = t.prompts = [];
  t.after(() => { process.env=env; fs.rmSync(dir,{recursive:true,force:true}); assert.deepEqual(unexpected,[]); });
  for (const [obj,names] of [[cp,['exec','execSync','execFile','execFileSync','fork','spawnSync']],
    [require('node:net').Socket.prototype,['connect']],[globalThis,['fetch']]])
    for (const name of names) t.mock.method(obj,name,()=>{ unexpected.push(name); throw Error(name); });
  t.wire = '';
  t.mock.method(cp,'spawn',(file,args,options)=>{
    if (file!==python || t.child || options.shell) { unexpected.push(file); throw Error(); }
    t.args = args;
    const stdin = new PassThrough();
    stdin.on('data',chunk=>{ t.wire+=chunk; });
    return t.child = Object.assign(new EventEmitter(),{stdin,stdout:new PassThrough(),stderr:new PassThrough(),kill:()=>true});
  });
  const folder = t.folder = {name:'project',index:0,uri:{scheme:'file',fsPath:root}};
  const prompt = async (message,...items)=>{
    prompts.push([message,...items]);
    if (t.preview) await t.preview();
    if (t.deny) return;
    return items.find(i=>typeof i==='string'||i.title);
  };
  const workspace = t.ws = {isTrusted:true,textDocuments:[],workspaceFolders:[folder],
    getWorkspaceFolder:()=>workspace.workspaceFolders[0],getConfiguration:()=>({inspect:()=>({}),get:()=>undefined}),
    registerTextDocumentContentProvider:(scheme,p)=>{ providers[scheme]=p; return {dispose(){}}; }};
  const vscode = {UIKind:{Desktop:1,Web:2},ExtensionMode:{Test:3,Development:2},ViewColumn:{One:1},
    env:t.host={uiKind:1},workspace,Uri:{file:fsPath=>({scheme:'file',fsPath}),
      parse:s=>({scheme:s.split(':')[0],path:s.slice(s.indexOf(':')+1),toString:()=>s}),from:parts=>parts},
    commands:{registerCommand:(id,fn)=>{ commands[id]=fn; },async executeCommand(id,a,b){
      if (id==='vscode.diff') t.diff=await Promise.all([a,b].map(uri=>providers[uri.scheme].provideTextDocumentContent(uri)));
    }},
    window:{showWorkspaceFolderPick:async()=>{ t.picked=true; return t.cancelPick?undefined:folder; },
      showWarningMessage:prompt,showInformationMessage:prompt,showErrorMessage(){},createOutputChannel:()=>({appendLine(){}}),
      createWebviewPanel:()=>({onDidDispose(){},dispose(){},reveal(){},webview:{onDidReceiveMessage(){},postMessage(){}}})}};
  for (const id of ['./extension','./foundry-adapter','./workspace-session']) delete require.cache[require.resolve(id)];
  const load = Module._load;
  t.mock.method(Module,'_load',function(id,...rest){
    if (id==='vscode') return vscode;
    if (id==='./runtime-adapter') return {userConfig(){ t.legacy=true; return {}; },create:()=>({})};
    const mod = load.call(this,id,...rest);
    if (id==='./foundry-adapter') return {create(...args){ t.config=args; return t.adapter=mod.create(...args); }};
    if (id==='./workspace-session') return {create(options){
      const session=mod.create(options);
      t.options=options;
      return {...session,perform:(...args)=>t.perform(...args)};
    }};
    return mod;
  });
  const controller = require('./extension').activate({extensionMode:3,subscriptions:[]}).development.controller;
  t.controller=controller;
  t.mock.method(controller,'linkRun',async()=>{});
  t.after(()=>controller.dispose());
  t.connect=commands['xrefkitDebugger.connectRuntime'];
  t.perform=t.mock.fn(async()=>result);
  t.abort=new AbortController();
  t.traces=[];
  t.run=adapter=>adapter.run({requestId,model:provider,mode:'normal',input:[{kind:'request',text:'hello'}],images:[]},
      {signal:t.abort.signal,emit(){},trace:e=>t.traces.push(e)});
  t.connected=()=>controller.adapter;
  t.start=async()=>{
    await t.connect();
    t.done=t.run(t.adapter);
    t.done.catch(()=>{});
    await tick();
    assert.ok(t.child);
  };
  t.close=()=>{ t.child.stdout.end(line(terminal)); t.child.emit('close',0); return t.done; };
});

for (const flag of [undefined,'0']) test('default connection '+flag,async t=>{
  if (flag===undefined) delete process.env.XREFKIT_AGENT_WORKSPACE;
  else process.env.XREFKIT_AGENT_WORKSPACE=flag;
  await t.start();
  assert.equal(t.config.length,1);
  assert.ok(!t.picked && !t.prompts.length && !t.args.includes('--workspace'));
  assert.ok(t.child.stdin.writableEnded);
  assert.match(t.wire,/^[^\n]+\n$/);
  assert.deepEqual(JSON.parse(t.wire),{requestId,model:provider,prompt:'hello',images:[]});
  assert.deepEqual(await t.close(),{requestId,mode:'normal',text:'done'});
  const manifest=fs.readFileSync(path.join(__dirname,'package.json'),'utf8').replaceAll('\r\n','\n');
  assert.equal(require('node:crypto').createHash('sha256').update(manifest).digest('hex'),
    '61a0919987f3e7b9eeb27b022e633f4123dcc9eb08e2c830b7faf59caec63a0b');
});

for (const [name,change] of Object.entries({
  remote:t=>t.host.remoteName='ssh',web:t=>t.host.uiKind=2,untrusted:t=>t.ws.isTrusted=false,
  profile:()=>delete process.env.XREFKIT_AGENT_PROFILE,python:()=>delete process.env.XREFKIT_AGENT_PYTHON,
  picker:t=>t.cancelPick=true,consent:t=>t.deny=true,
  internal:t=>t.profile({smoke},process.env.XREFKIT_AGENT_PROFILE=t.folder.uri.fsPath+'/profile.json'),
  relative:t=>t.profile({smoke:{...smoke,executable:'node'}}),invalid:t=>t.profile({smoke:{...smoke,args:[42]}})
})) test('no connection or fallback on '+name,async t=>{
  change(t); await t.connect();
  assert.ok(!t.adapter && !t.child && !t.legacy);
});

for (const connectInComparison of [true,false])
  test('comparison bypasses workspace operations, selected before connect '+connectInComparison,async t=>{
    t.profile({smoke});
    if (connectInComparison) t.controller.setMode('comparison');
    await t.connect();
    assert.equal(t.controller.snapshot().status,'ready');
    t.controller.setMode('comparison');
    t.prompts.length=0;
    const done=t.controller.run({requestId,model:provider,mode:'comparison',prompt:'compare'});
    await Promise.race([done,tick()]);
    assert.ok(t.child);
    assert.ok(t.args.includes('--comparison') && !t.args.includes('--workspace'));
    const initial=t.wire;
    const {requestId:id}=JSON.parse(initial);
    assert.deepEqual(JSON.parse(initial),{requestId:id,model:provider,prompt:'compare',images:[]});
    t.child.stdout.end(line({...terminal,requestId:id}));
    t.child.emit('close',0);
    await done;
    assert.equal(t.controller.snapshot().status,'result_available');
    assert.equal(t.controller.snapshot().result,terminal.text);
    assert.deepEqual(t.prompts,[]);
    assert.equal(t.perform.mock.callCount(),0);
    assert.equal(t.wire,initial);
  });

test('changing the connection profile before a run prevents launch',async t=>{
  t.profile({smoke});
  await t.connect();
  const adapter=t.connected();
  assert.equal(typeof adapter.run,'function');
  t.profile({smoke:{...smoke,args:['-e','process.exit(1)']}});
  const run=Promise.resolve().then(()=>t.run(adapter));
  run.catch(()=>{});
  await tick();
  assert.ok(!t.child);
  await assert.rejects(run);
});

test('workspace request streams progress and awaits each Azure preview',async t=>{
  t.profile({smoke}); await t.start();
  assert.ok(t.picked && t.args.includes('--workspace') && !t.child.stdin.writableEnded);
  assert.match(JSON.stringify(t.prompts),/azure/i);
  const initial=t.wire;
  assert.match(initial,/^[^\n]+\n$/);
  assert.deepEqual(JSON.parse(initial),{requestId,model:provider,prompt:'hello',images:[],workspace:{testIds:['smoke']}});
  const progress=line({type:'progress',requestId,actor:'runtime',stage:'working',timestamp:'2026-12-13T01:02:03Z'});
  t.child.stdout.write(progress.slice(0,9));
  t.prompts.length=0;
  let allow;
  t.preview=()=>new Promise(resolve=>{ allow=resolve; });
  t.child.stdout.write(progress.slice(9)+line(call)); await tick();
  assert.match(JSON.stringify(t.traces),/working/);
  const [name,args,signal]=t.perform.mock.calls[0].arguments;
  assert.deepEqual([name,args],[call.name,call.arguments]);
  assert.ok(signal instanceof AbortSignal && !signal.aborted);
  assert.match(JSON.stringify(t.prompts),/GIT_METADATA_CANARY/);
  assert.equal(t.wire,initial);
  t.preview=null; allow(); await tick();
  const sent=t.wire;
  assert.ok(sent.endsWith('\n'));
  assert.deepEqual(JSON.parse(sent.slice(initial.length)),{type:'workspace_result',requestId,callId:'call1',result});
  t.prompts.length=0; t.deny=true;
  t.child.stdout.write(line({...call,callId:'call2'})); await tick();
  assert.match(JSON.stringify(t.prompts),/GIT_METADATA_CANARY/);
  await assert.rejects(t.close()); assert.equal(t.wire,sent);
});

for (const outcome of ['allow','dismiss','profile-change'])
  test('workspace result sharing decision '+outcome,{timeout:3000},async t=>{
    await t.connect();
    const controller=t.controller;
    const trace=t.mock.method(controller,'traceExecution');
    const done=controller.run({mode:'normal',model:provider,prompt:'hello',images:[]});
    await tick();
    const initial=t.wire;
    const {requestId:id}=JSON.parse(initial);
    assert.ok(id);
    const run=()=>controller.snapshot().executions.find(entry=>entry.id===id);
    t.prompts.length=0;
    let resolvePrompt;
    t.preview=()=>new Promise(resolve=>{ resolvePrompt=resolve; });
    t.child.stdout.write(line({...call,requestId:id}));
    await tick();
    assert.match(JSON.stringify(t.prompts),/GIT_METADATA_CANARY/);
    assert.equal(t.wire,initial);
    const waiting=run().nodes.find(node=>node.parentId===id && node.state==='AwaitingDecision');
    assert.ok(waiting,'the open result-sharing dialog must be visible on a child span');
    assert.match(waiting.reason,/利用者/);
    assert.match(waiting.reason,/送信/);
    const events=trace.mock.calls.map(entry=>entry.arguments[1])
      .filter(event=>event.nodeId===waiting.id && event.state==='AwaitingDecision');
    assert.ok(events.length && events.every(event=>event.requestId===id));
    assert.doesNotMatch(JSON.stringify(events),/GIT_METADATA_CANARY|TOKEN_CANARY/);

    t.preview=null;
    t.deny=outcome==='dismiss';
    if (outcome==='profile-change') t.profile({smoke});
    resolvePrompt();
    await tick();
    if (outcome==='allow') {
      assert.deepEqual(JSON.parse(t.wire.slice(initial.length)),
        {type:'workspace_result',requestId:id,callId:call.callId,result});
      t.child.stdout.end(line({...terminal,requestId:id}));
      t.child.emit('close',0);
    } else {
      t.child.emit('close',1);
    }
    await done;
    const state=controller.snapshot();
    const child=run().nodes.find(node=>node.id===waiting.id);
    if (outcome==='allow') {
      assert.equal(child.state,'Completed');
      assert.equal(state.status,'result_available');
      assert.equal(state.result,terminal.text);
    } else {
      assert.equal(t.wire,initial);
      assert.equal(child.state,outcome==='dismiss'?'Cancelled':'Failed');
      assert.equal(state.status,outcome==='dismiss'?'cancelled':'held_adapter_error');
      assert.equal(state.result,'');
    }
  });

for (const operation of ['edit','test-pass','test-fail'])
  test('local operation recorded before sharing and retained on refusal '+operation,{timeout:3000},async t=>{
    const edit=operation==='edit', sha256='b'.repeat(64), exitCode=operation==='test-fail'?1:0;
    const name=edit?'apply_workspace_edits':'run_workspace_test';
    const args=edit?{path:'note.txt',sha256:'a'.repeat(64),find:'OLD_CANARY',replace:'NEW_CANARY'}:
      {test_id:'smoke'};
    const local=edit?{status:'ok',sha256}:{status:'ok',passed:exitCode===0,exitCode};
    const expected=edit?{name,path:'note.txt',sha256}:{name,testId:'smoke',exitCode};
    t.profile({smoke});
    t.perform=t.mock.fn(async()=>local);
    await t.connect();
    const done=t.controller.run({mode:'normal',model:provider,prompt:'hello',images:[]});
    await tick();
    const initial=t.wire;
    const {requestId:id}=JSON.parse(initial);
    const turn=()=>t.controller.chatSnapshot().turns.find(entry=>entry.requestId===id);
    assert.deepEqual(turn().localOperations??[],[]);
    t.prompts.length=0;
    let release;
    t.preview=()=>new Promise(resolve=>{ release=resolve; });
    t.child.stdout.write(line({...call,requestId:id,name,arguments:args}));
    await tick();
    assert.equal(t.perform.mock.callCount(),1);
    assert.deepEqual(t.perform.mock.calls[0].arguments.slice(0,2),[name,args]);
    assert.match(t.prompts[0][0],/送信/);
    assert.equal(t.wire,initial);
    assert.deepEqual(turn().localOperations,[expected]);
    assert.doesNotMatch(JSON.stringify(turn()),/OLD_CANARY|NEW_CANARY|TOKEN_CANARY/);

    t.preview=null;
    t.deny=true;
    release();
    await tick();
    t.child.emit('close',1);
    await done;
    assert.equal(t.controller.snapshot().status,'cancelled');
    assert.equal(t.wire,initial);
    assert.deepEqual(turn().localOperations,[expected]);
    assert.doesNotMatch(JSON.stringify(turn()),/OLD_CANARY|NEW_CANARY|TOKEN_CANARY/);
  });

test('host reviews readonly edit and local command even with claimed approval',async t=>{
  t.profile({smoke}); await t.start();
  t.deny=true; t.prompts.length=0;
  const edit={kind:'edit',path:'a.txt',before:'old text',after:'new text',approved:true};
  assert.equal(await t.options.approve(edit),false);
  assert.deepEqual(t.diff,[edit.before,edit.after]);
  assert.ok(t.prompts.some(items=>items.some(i=>i?.modal)));
  t.prompts.length=0;
  assert.equal(await t.options.approve({kind:'test',test_id:'smoke',...smoke,approved:true}),false);
  const details=t.prompts.flat().map(i=>i?.detail||i).join(' ');
  for (const value of [smoke.executable,...smoke.args]) assert.ok(details.includes(value));
  assert.match(details,/permission|privilege|権限/i);
  t.abort.abort(); await assert.rejects(t.done);
});

test('live-mode workspace accepts a normal text result without a tool call',async t=>{
  await t.start();
  const initial=t.wire;
  assert.deepEqual(JSON.parse(initial).workspace,{testIds:[]});
  t.prompts.length=0;
  assert.deepEqual(await t.close(),{requestId,mode:'normal',text:terminal.text});
  assert.equal(t.perform.mock.callCount(),0);
  assert.equal(t.wire,initial);
  assert.deepEqual(t.prompts,[]);
});

test('offline workspace fixture still requires its list operation',async t=>{
  process.env.XREFKIT_AGENT_OFFLINE='1';
  await t.start();
  const initial=t.wire;
  t.child.stdout.end(line({...terminal,fixture:true}));
  t.child.emit('close',0);
  await assert.rejects(t.done);
  assert.equal(t.perform.mock.callCount(),0);
  assert.equal(t.wire,initial);
});

test('offline list needs no sharing prompt',async t=>{
  process.env.XREFKIT_AGENT_OFFLINE='1';
  t.perform=async()=>({status:'ok',entries:['demo.txt']});
  await t.start();
  assert.deepEqual(JSON.parse(t.wire).workspace,{testIds:[]});
  t.child.stdout.write(line({...call,name:'list_workspace_files',arguments:{path:'.'}})); await tick();
  assert.match(t.wire,/demo\.txt/); assert.deepEqual(t.prompts,[]);
  t.child.stdout.end(line({...terminal,fixture:true})); t.child.emit('close',0); await t.done;
});

test('child exit aborts a host operation before pending approval can take effect',async t=>{
  t.profile({smoke});
  let signal,allow,effects=0;
  t.perform=async(name,args,operationSignal)=>{
    signal=operationSignal;
    const approved=await t.options.approve({kind:'test',test_id:args.test_id,...smoke});
    if (approved && !signal.aborted) effects++;
    return {status:'ok',passed:true,exitCode:0};
  };
  await t.start();
  const initial=t.wire;
  t.preview=()=>new Promise(resolve=>{ allow=resolve; });
  t.child.stdout.write(line({...call,name:'run_workspace_test',arguments:{test_id:'smoke'}}));
  await tick();
  assert.equal(typeof allow,'function');
  assert.ok(signal instanceof AbortSignal && !signal.aborted);
  t.child.emit('exit',0);
  const abortedBeforeApproval=signal.aborted;
  t.preview=null;
  allow();
  await tick();
  assert.equal(effects,0);
  assert.equal(t.wire,initial);
  t.child.emit('close',0);
  await assert.rejects(t.done);
  assert.equal(abortedBeforeApproval,true);
});

for (const fault of ['malformed','wrong','duplicate','concurrent','error','cancel','close','trust','folder'])
  test('fail closed on '+fault,async t=>{
    let release;
    const pending=new Promise(resolve=>{ release=resolve; });
    t.perform=t.mock.fn(async()=>{ if (fault==='error') throw Error(); return pending; });
    await t.start();
    let previewed=false;
    t.preview=()=>{
      previewed=true;
      if (fault==='trust') t.ws.isTrusted=false;
      if (fault==='folder') t.ws.workspaceFolders=[];
    };
    const initial=t.wire;
    t.child.stdout.write(fault==='malformed'?'{\n':line(fault==='wrong'?{...call,requestId:'other'}:call));
    if (fault==='concurrent') t.child.stdout.write(line({...call,callId:'call2'}));
    if (fault==='cancel') {
      await tick();
      const signal=t.perform.mock.calls[0].arguments[2];
      assert.ok(signal instanceof AbortSignal && !signal.aborted);
      t.abort.abort();
      assert.equal(signal.aborted,true);
    }
    if (fault==='close') t.child.emit('close',0);
    release(result); await tick();
    if (['trust','folder'].includes(fault)) assert.ok(previewed);
    const expected=fault==='duplicate'?t.wire:initial;
    if (fault==='duplicate') { assert.match(expected,/workspace_result/); t.child.stdout.write(line(call)); await tick(); }
    if (fault==='close') { t.child.stdout.write(line({...call,callId:'late'})); await tick(); }
    await assert.rejects(fault==='close'?t.done:t.close());
    assert.equal(t.wire,expected);
    assert.ok(t.perform.mock.callCount()<=(['wrong','malformed'].includes(fault)?0:1));
  });
