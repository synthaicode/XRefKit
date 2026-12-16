'use strict';
const {test, beforeEach} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const Module = require('node:module'), cp = require('node:child_process');
const {spawn,execFile} = cp;
const systemRoot = process.env.SystemRoot;
const runner = require.resolve('../../packages/xrefkit-agent-runtime/command-runner.cjs');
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
  t.after(async () => {
    process.env=env;
    for(const {child,closed} of t.launches??[]){
      if(child.exitCode===null&&child.signalCode===null)child.kill();
      await closed;
    }
    fs.rmSync(dir,{recursive:true,force:true});
    assert.deepEqual(unexpected,[]);
  });
  for (const [obj,names] of [[cp,['exec','execSync','execFile','execFileSync','fork','spawnSync']],
    [require('node:net').Socket.prototype,['connect']],[globalThis,['fetch']]])
    for (const name of names) t.mock.method(obj,name,()=>{ unexpected.push(name); throw Error(name); });
  t.wire = '';
  t.mock.method(cp,'spawn',(file,args,options)=>{
    if(t.launches&&file===t.node&&options.shell===false&&options.cwd===t.root){
      const child=spawn(file,args,options);
      const closed=new Promise(resolve=>child.once('close',resolve));
      t.launches.push({file,args:[...args],cwd:options.cwd,child,closed});
      return child;
    }
    if (file!==python || t.child || options.shell) { unexpected.push(file); throw Error(); }
    t.args = args;
    const stdin = new PassThrough();
    stdin.on('data',chunk=>{ t.wire+=chunk; });
    return t.child = Object.assign(new EventEmitter(),{stdin,stdout:new PassThrough(),stderr:new PassThrough(),kill:()=>true});
  });
  const folder = t.folder = {name:'project',index:0,uri:{scheme:'file',fsPath:root}};
  const prompt = async (message,...items)=>{
    prompts.push([message,...items]);
    if(t.decisions&&items[0]?.modal)return new Promise(resolve=>{
      t.decisions.push({action:items[1],detail:items[0].detail,resolve});
    });
    if (t.preview) await t.preview();
    if (t.deny) return;
    if(t.commands&&items.includes('コマンド付きで接続'))return 'コマンド付きで接続';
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
      showWarningMessage:prompt,showInformationMessage:prompt,showErrorMessage(message){t.connectionError=message;},createOutputChannel:()=>({appendLine(){}}),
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
      if(t.sessions)t.sessions.push(t.mock.method(session,'perform'));
      if(t.realSession)return session;
      return {...session,perform:(...args)=>t.perform(...args)};
    }};
    return mod;
  });
  const controller = require('./extension').activate({extensionMode:3,subscriptions:[]}).development.controller;
  t.controller=controller;
  t.mock.method(controller,'linkRun',async()=>{});
  t.after(()=>controller.dispose());
  t.connectPm=commands['xrefkitDebugger.connectPmRuntime'];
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
    '4822c53202471266e9b7c1b55c8e1ad69f6bf59d4bdd6d4ccbe8164bcccc8556');
});

for (const [name,change] of Object.entries({
  remote:t=>t.host.remoteName='ssh',web:t=>t.host.uiKind=2,untrusted:t=>t.ws.isTrusted=false,
  profile:()=>delete process.env.XREFKIT_AGENT_PROFILE,python:()=>delete process.env.XREFKIT_AGENT_PYTHON,
  picker:t=>t.cancelPick=true,consent:t=>t.deny=true,
  internal:t=>t.profile({smoke},process.env.XREFKIT_AGENT_PROFILE=t.folder.uri.fsPath+'/profile.json'),
  relative:t=>t.profile({smoke:{...smoke,executable:'node'}}),invalid:t=>t.profile({smoke:{...smoke,args:[42]}})
})) test('no connection or fallback on '+name,async t=>{
  change(t); await t.connect();
  if(name==='untrusted')assert.match(t.connectionError,/Manage Workspace Trust/);
  if(name==='remote'||name==='web')assert.match(t.connectionError,/デスクトップ版/);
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

function renderedTurnText(state){
  const nodes=new Map();
  const make=()=>({children:[],value:'',style:{},classList:{toggle(){}},
    append(...children){this.children.push(...children);},
    replaceChildren(...children){this.children=children;},
    addEventListener(){},setAttribute(){}});
  const document={createElement:make,getElementById(id){
    if(!nodes.has(id))nodes.set(id,make());
    return nodes.get(id);
  }};
  let receive;
  const window={addEventListener(event,fn){if(event==='message')receive=fn;}};
  const api={getState(){},setState(){},postMessage(){}};
  const html=require('./chat-view').html();
  const script=html.match(/<script[^>]*>([\s\S]*?)<\/script>/)[1];
  require('node:vm').runInNewContext(script,{window,document,TextEncoder,acquireVsCodeApi:()=>api});
  receive({data:{type:'state',state}});
  const visible=node=>node.hidden?'':[node.textContent,...node.children.map(visible)].join(' ');
  return visible(nodes.get('transcript'));
}

for(const mode of ['normal','comparison'])
  for(const profile of ['valid','changed','missing'])
    test('controller verifies profile before launch '+mode+' '+profile,{timeout:3000},async t=>{
      t.profile({smoke});
      t.controller.setMode(mode);
      await t.connect();
      assert.equal(t.controller.snapshot().status,'ready');
      if(profile==='changed')t.profile({smoke:{...smoke,args:['-e','process.exit(1)']}});
      if(profile==='missing')fs.unlinkSync(process.env.XREFKIT_AGENT_PROFILE);
      const done=t.controller.run({mode,model:provider,prompt:'hello',images:[]});
      await tick();
      if(profile==='valid'){
        assert.equal(t.args.includes('--comparison'),mode==='comparison');
        const {requestId:id}=JSON.parse(t.wire);
        t.child.stdout.end(line({...terminal,requestId:id}));
        t.child.emit('close',0);
      }
      await done;
      const state=t.controller.chatSnapshot(), turn=state.turns.at(-1);
      assert.equal(turn.status,state.status);
      const text=renderedTurnText(state);
      if(profile==='valid'){
        assert.equal(state.status,'result_available');
        assert.equal(turn.text,terminal.text);
        assert.doesNotMatch(text,/再接続/);
      }else{
        assert.equal(t.child,undefined);
        assert.equal(t.wire,'');
        assert.equal(state.result,'');
        assert.equal(state.status,'held_adapter_error');
        assert.equal(turn.reason,'runtime_agent_config_invalid');
        assert.match(text,/APIには未送信/);
        assert.match(text,/再接続/);
      }
    });


for(const name of ['git_workspace','read_workspace_file'])
  test('connected workspace refusal explains '+name,{timeout:3000},async t=>{
    t.realSession=true;
    await t.connect();
    assert.equal(t.controller.snapshot().status,'ready');
    const done=t.controller.run({mode:'normal',model:provider,prompt:'inspect project',images:[]});
    await tick();
    const initial=t.wire;
    const {requestId:id}=JSON.parse(initial);
    const git=name==='git_workspace', missing='MISSING_CANARY.txt';
    assert.equal(fs.existsSync(path.join(t.folder.uri.fsPath,missing)),false);
    const args=git?{operation:'log',path:missing}:{path:missing,start_line:1,end_line:1};
    t.prompts.length=0;
    t.child.stdout.write(line({...call,requestId:id,name,arguments:args}));
    await tick();
    t.child.emit('close',1);
    await done;
    const state=t.controller.chatSnapshot();
    const turn=state.turns.find(entry=>entry.requestId===id);
    assert.equal(turn.status,'held_adapter_error');
    assert.equal(state.result,'');
    assert.deepEqual(turn.localOperations??[],[]);
    assert.equal(t.wire,initial);
    assert.ok(!t.prompts.some(items=>items.includes('結果を送信')));
    assert.equal(turn.reason,git?'runtime_workspace_git_failed':'runtime_workspace_read_failed');
    const text=renderedTurnText(state);
    assert.doesNotMatch(text,/runtime_agent_failed|MISSING_CANARY|TOKEN_CANARY/);
    if(git){
      assert.match(text,/ローカル[^。]*Git/);
      assert.match(text,/参照[^。]*(失敗|できません)/);
      assert.match(text,/パス/);
      assert.match(text,/履歴/);
      assert.match(text,/確認/);
      assert.match(text,/GitHub[^。]*検索[^。]*(別|異な|ではありませ|違い)/);
    }else{
      assert.match(text,/ファイル[^。]*(読み|読取)[^。]*失敗/);
      assert.match(text,/再実行[^。]*前[^。]*状態[^。]*確認/);
    }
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
  assert.deepEqual(JSON.parse(initial),{requestId,model:provider,prompt:'hello',images:[],workspace:{testIds:['smoke'],inspect:true}});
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

// Use real file operations in the temporary fixture and a synthetic registered test.
for (const failure of ['after-rename','after-exit','abort-started','spawn-failed','deny-edit','deny-test'])
  test('local evidence boundary '+failure,{timeout:3000},async t=>{
    const edit=failure==='after-rename'||failure==='deny-edit';
    const denied=failure.startsWith('deny-');
    const name=edit?'apply_workspace_edits':'run_workspace_test';
    const file=path.join(t.folder.uri.fsPath,'note.txt');
    fs.writeFileSync(file,'old');
    let renamed=false,started=false,finished=false,launchFailed=false;
    const rename=fs.renameSync;
    t.mock.method(fs,'renameSync',(from,to)=>{
      rename(from,to);
      assert.equal(path.resolve(to),path.resolve(file));
      assert.equal(fs.readFileSync(file,'utf8'),'NEW_CANARY');
      renamed=true;
      // A second writer replaces the result before the post-rename digest check.
      fs.writeFileSync(file,'OTHER_CANARY');
    });
    cp.execFile.mock.mockImplementation((exe,args,options,callback)=>{
      assert.deepEqual(args,smoke.args);
      const child=new EventEmitter();
      child.stdin=new PassThrough();
      queueMicrotask(()=>{
        if(failure==='spawn-failed'){
          launchFailed=true;
          callback(Object.assign(Error('spawn failed'),{code:'ENOENT'}),Buffer.alloc(0));
          return;
        }
        started=true;
        child.emit('spawn');
        if(failure==='abort-started'){
          options.signal.addEventListener('abort',()=>{
            finished=true;
            callback(Object.assign(Error('aborted'),{killed:true}),Buffer.alloc(0));
          },{once:true});
          return;
        }
        finished=true;
        child.emit('exit',0);
        callback(null,Buffer.alloc(0));
        // The registered process exited but the continuation no longer has trust.
        t.ws.isTrusted=false;
      });
      return child;
    });
    t.realSession=true;
    t.profile({smoke});
    await t.connect();
    const done=t.controller.run({mode:'normal',model:provider,prompt:'hello',images:[]});
    await tick();
    const {requestId:id}=JSON.parse(t.wire);
    const turn=()=>t.controller.chatSnapshot().turns.find(entry=>entry.requestId===id);
    const invoke=(callId,name,args)=>t.child.stdout.write(line({...call,requestId:id,callId,name,arguments:args}));
    let args={test_id:'smoke'};
    if(edit){
      invoke('read1','read_workspace_file',{path:'note.txt',start_line:1,end_line:1});
      await tick();
      const read=JSON.parse(t.wire.trim().split('\n')[1]);
      assert.equal(read.result.text,'old');
      args={path:'note.txt',sha256:read.result.sha256,find:'old',replace:'NEW_CANARY'};
    }
    const initial=t.wire;
    t.prompts.length=0;
    t.deny=denied;
    invoke('effect1',name,args);
    await tick();
    if(failure==='abort-started'){
      assert.ok(started&&!finished);
      t.controller.cancel();
      await tick();
    }
    assert.equal(renamed,edit&&!denied);
    assert.equal(launchFailed,failure==='spawn-failed');
    assert.equal(started,!edit&&!denied&&!launchFailed);
    assert.equal(finished,started);
    assert.equal(fs.readFileSync(file,'utf8'),renamed?'OTHER_CANARY':'old');
    assert.ok(t.prompts.length>0);
    assert.ok(!t.prompts.some(items=>items.includes('結果を送信')));
    t.child.emit('close',1);
    await done;
    assert.equal(t.wire,initial);
    assert.equal(t.controller.snapshot().result,'');
    const local=turn().localOperations??[];
    if(denied||launchFailed){
      assert.deepEqual(local,[]);
      return;
    }
    assert.deepEqual(local,[edit?{name,path:'note.txt',unverified:true}:
      {name,testId:'smoke',unverified:true}]);
    assert.doesNotMatch(JSON.stringify(turn()),/NEW_CANARY|OTHER_CANARY|TOKEN_CANARY/);
    const html=require('./chat-view').html();
    const start=html.indexOf('function turnSummary('), end=html.indexOf('function renderTurns(',start);
    assert.ok(start>=0&&end>start);
    const summarize=require('node:vm').runInNewContext('('+html.slice(start,end).trim()+')');
    const text=summarize(null,null,[],turn().status,local).join('\n');
    assert.match(text,edit?/note\.txt/:/smoke/);
    assert.match(text,edit?/ファイル置換済み・結果未確認/:/テスト起動済み・結果未確認/);
    assert.doesNotMatch(text,/変更済み|成功|終了コード|適用済み/);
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
  assert.deepEqual(JSON.parse(initial).workspace,{testIds:[],inspect:true});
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

const execute='コマンドを実行',share='結果を送信';
const firstArgs=['-e','console.log(process.argv[1]);process.exitCode=2','first value'];

async function until(check,label){
  const end=Date.now()+8000;
  while(!check()){
    if(Date.now()>=end)assert.fail('Timed out waiting for '+label);
    await tick();
  }
  await tick();
}

async function commandTurn(t,enabled=true){
  t.commands=enabled;
  t.realSession=true;
  process.env.PATH=path.dirname(process.execPath);
  if(process.platform==='win32'){
    process.env.SystemRoot=systemRoot;
    cp.execFile.mock.mockImplementation((file,args,options,callback)=>{
      assert.equal(file,path.join(systemRoot,'System32','taskkill.exe'));
      assert.deepEqual(args,['/PID',String(t.launches[0].child.pid),'/T','/F']);
      return execFile(file,args,options,callback);
    });
  }
  t.node=fs.realpathSync.native(process.execPath);
  t.root=fs.realpathSync.native(t.folder.uri.fsPath);
  t.launches=[];
  t.sessions=[];
  // Bind the runner to this case's spawn observer, independently of the adapter child.
  delete require.cache[runner];
  t.after(()=>{delete require.cache[runner];});
  await t.connect();
  t.decisions=[];
  const done=t.controller.run({mode:'normal',model:provider,prompt:'trial',images:[]});
  await tick();
  const initial=t.wire,request=JSON.parse(initial),id=request.requestId;
  assert.equal(request.workspace.commands,enabled?true:undefined);
  const turn=()=>t.controller.chatSnapshot().turns.find(entry=>entry.requestId===id);
  const frames=[];
  let accepted=initial;
  function checkWire(){
    assert.equal(t.wire,accepted);
  }
  function recordFrame(){
    assert.ok(t.wire.startsWith(accepted)&&t.wire.endsWith('\n'));
    const rest=t.wire.slice(initial.length);
    assert.deepEqual(rest.slice(0,-1).split('\n').map(row=>JSON.parse(row)),frames);
    accepted=t.wire;
  }
  function invoke(callId,args,executable='node'){
    t.child.stdout.write(line({...call,requestId:id,callId,name:'run_command',arguments:{executable,args}}));
  }
  const actions=[];
  async function decision(action){
    actions.push(action);
    await until(()=>t.decisions.length>=actions.length,action);
    assert.deepEqual(t.decisions.map(d=>d.action),actions);
    checkWire();
    const {detail,resolve}=t.decisions.at(-1);
    return {detail,preview:JSON.parse(detail.slice(detail.indexOf('{'))),answer:yes=>resolve(yes?action:undefined)};
  }
  async function consent(args,yes=true){
    const {detail,preview,answer}=await decision(execute);
    assert.match(detail,/フォルダー外/);
    assert.equal(fs.realpathSync.native(preview.folder),t.root);
    assert.equal(preview.executable,t.node);
    assert.deepEqual(preview.args,args);
    assert.equal(t.launches.length,frames.length);
    answer(yes);
  }
  function checkSpawn(index,args){
    assert.equal(t.launches.length,index+1);
    const {file,cwd,args:argv}=t.launches[index];
    assert.deepEqual({file,cwd,argv},{file:t.node,cwd:t.root,argv:args});
  }
  const local=[];
  async function sharing(callId,executable,args,expected,yes=true){
    const {preview,answer}=await decision(share);
    if(expected.exitCode===null)assert.equal(t.launches.length,0);
    else checkSpawn(frames.length,args);
    local.push({name:'run_command',executable,exitCode:expected.exitCode});
    assert.deepEqual(turn().localOperations,local);
    if(args[0]==='--version'){
      assert.equal(preview.stdout.replace(/\r\n$/, '\n'),expected.stdout);
      expected={...expected,stdout:preview.stdout};
    }
    assert.deepEqual(preview,expected);
    const calls=t.sessions.flatMap(perform=>perform.mock.calls);
    assert.equal(calls.length,local.length);
    assert.deepEqual(await calls.at(-1).result,expected);
    checkWire();
    const before=t.wire;
    answer(yes);
    if(yes){
      frames.push({type:'workspace_result',requestId:id,callId,result:expected});
      await until(()=>t.wire!==before,'workspace_result');
      recordFrame();
    }
  }
  async function finish(status){
    if(status==='result_available')t.child.stdout.end(line({...terminal,requestId:id}));
    else await done;
    t.child.emit('close',0);
    await done;
    await tick();
    assert.equal(turn().status,status);
    assert.deepEqual(turn().localOperations??[],local);
    assert.deepEqual(t.decisions.map(d=>d.action),actions);
    assert.equal(t.launches.length,local.filter(op=>op.exitCode!==null).length);
    checkWire();
  }
  return {invoke,consent,sharing,finish,checkSpawn,turn,done,checkWire};
}

test('command gate disabled',{timeout:10000},async t=>{
  const run=await commandTurn(t,false);
  run.invoke('cmd1',firstArgs);
  await run.finish('held_adapter_error');
});

for(const choice of ['deny execution','deny sharing','deny retry','accept retry'])
  test('command approvals '+choice,{timeout:25000},async t=>{
    const run=await commandTurn(t);
    run.invoke('cmd1',firstArgs);
    await run.consent(firstArgs,choice!=='deny execution');
    if(choice==='deny execution')return run.finish('cancelled');
    await run.sharing('cmd1','node',firstArgs,
      {status:'ok',stdout:'first value\n',stderr:'',truncated:false,exitCode:2},choice!=='deny sharing');
    assert.match(renderedTurnText(t.controller.chatSnapshot()),/コマンド node.*終了コード 2/);
    if(choice==='deny sharing')return run.finish('cancelled');
    const args=['--version'];
    run.invoke('cmd2',args);
    await run.consent(args,choice==='accept retry');
    if(choice==='deny retry')return run.finish('cancelled');
    await run.sharing('cmd2','node',args,
      {status:'ok',stdout:process.version+'\n',stderr:'',truncated:false,exitCode:0});
    await run.finish('result_available');
  });

for(const [executable,args,exitCode,stderr] of [
  ['missing-xrefkit-program-1382',[],null,'Executable not found on PATH'],
  ['node',['-e','process.exit(127)'],127,'']
])test('separate sharing approval for '+executable,{timeout:15000},async t=>{
  const run=await commandTurn(t);
  run.invoke('cmd1',args,executable);
  if(exitCode!==null)await run.consent(args);
  await run.sharing('cmd1',executable,args,{status:'ok',exitCode,stdout:'',stderr,truncated:false});
  await run.finish('result_available');
});

test('cancel a running command and observe the late close',{timeout:20000},async t=>{
  const run=await commandTurn(t);
  const args=['-e','require("fs").writeFileSync("ready","1");setInterval(()=>{},1000)'];
  run.invoke('cmd1',args);
  await run.consent(args);
  await until(()=>fs.existsSync(path.join(t.root,'ready')),'command ready marker');
  run.checkSpawn(0,args);
  const {child,closed}=t.launches[0];
  assert.equal(child.exitCode,null);
  assert.equal(child.signalCode,null);
  assert.deepEqual(run.turn().localOperations??[],[]);
  t.controller.cancel();
  await run.done;
  await closed;
  const calls=t.sessions.flatMap(perform=>perform.mock.calls);
  assert.equal(calls.length,1);
  await assert.rejects(calls[0].result,/workspace_operation_refused/);
  t.child.emit('close',1);
  await tick();
  assert.equal(t.sessions.flatMap(perform=>perform.mock.calls).length,1);
  assert.deepEqual(run.turn().localOperations,[{name:'run_command',executable:'node',unverified:true}]);
  assert.deepEqual(t.decisions.map(d=>d.action),[execute]);
  run.checkSpawn(0,args);
  run.checkWire();
});

for (const mode of ['normal','comparison']) test('PM selection and isolation '+mode, async t=>{
  fs.writeFileSync(process.env.XREFKIT_AGENT_PROFILE,JSON.stringify({provider,root:t.folder.uri.fsPath}));
  await t.connectPm();
  assert.equal(t.controller.snapshot().status,'ready');
  assert.match(t.controller.snapshot().models[0].label,/XRefKit MCP/);
  t.controller.setMode(mode);
  const done=t.controller.run({mode,model:provider,prompt:'test',images:[]});
  await tick();
  const initial=JSON.parse(t.wire);
  if(mode==='normal') assert.equal(initial.workspace.pm,'with_workspace');
  else {
    assert.equal(initial.workspace,undefined);
    assert(!t.args.includes('--workspace'));
  }
  t.child.stdout.end(line({...terminal,requestId:initial.requestId}));
  t.child.emit('close',0);
  await done;
  assert.equal(t.controller.snapshot().status,'result_available');
});

const inspectCall={...call,name:'inspect_environment',arguments:{names:['node']}};

for(const mode of ['legacy','pm-only','offline','comparison'])
  test('forged inspection never reaches host in '+mode,{timeout:3000},async t=>{
    if(mode==='offline')process.env.XREFKIT_AGENT_OFFLINE='1';
    if(mode==='pm-only'){
      delete process.env.XREFKIT_AGENT_WORKSPACE;
      fs.writeFileSync(process.env.XREFKIT_AGENT_PROFILE,JSON.stringify({provider,root:t.folder.uri.fsPath}));
      await t.connectPm();
    }else{
      t.commands=mode==='comparison';
      await t.connect();
      if(mode==='legacy')delete t.config[1].inspect;
    }
    const perform=t.mock.method(t.config[1],'perform',async()=>{throw Error('unexpected dispatch');});
    const done=t.adapter.run({requestId,model:provider,mode:mode==='comparison'?'comparison':'normal',
      input:[{kind:'request',text:'hello'}],images:[]},{signal:t.abort.signal,emit(){},trace(){}});
    const rejected=assert.rejects(done);
    await tick();
    const initial=t.wire, request=JSON.parse(initial);
    if(mode==='comparison'){
      assert.equal(t.config[1].commands,true);
      assert.equal(request.workspace,undefined);
      assert.ok(t.args.includes('--comparison'));
    }else{
      assert.deepEqual(request.workspace,mode==='pm-only'?{testIds:[],pm:'only'}:{testIds:[]});
      assert.equal(t.args.includes('--offline'),mode==='offline');
    }
    t.prompts.length=0;
    t.child.stdout.write(line(inspectCall));
    await rejected;
    t.child.emit('close',1);
    assert.equal(perform.mock.callCount(),0);
    assert.deepEqual(t.prompts,[]);
    assert.equal(t.wire,initial);
  });

for(const commands of [true,false])for(const choice of ['deny','cancel','approve'])
  test('inspection sharing '+choice+' commands='+commands,{timeout:12000},async t=>{
    t.commands=commands; t.realSession=true;
    process.env.PATH=path.dirname(process.execPath);
    delete require.cache[runner];
    t.after(()=>{delete require.cache[runner];});
    await t.start();
    const initial=t.wire;
    assert.deepEqual(JSON.parse(initial).workspace,{testIds:[],[commands?'commands':'inspect']:true});
    t.decisions=[];
    t.child.stdout.write(line(inspectCall));
    await until(()=>t.decisions.length>0,'inspection review');
    assert.deepEqual(t.decisions.map(d=>d.action),[share]);
    const review=t.decisions[0], preview=JSON.parse(review.detail);
    assert.deepEqual(preview,{status:'ok',platform:process.platform,arch:process.arch,
      programs:[{name:'node',available:true}]});
    assert.equal(t.wire,initial);
    if(choice==='cancel')t.abort.abort();
    // A late affirmative answer must not revive a cancelled operation.
    review.resolve(choice==='deny'?undefined:share);
    await tick();
    let expected=initial;
    if(choice==='approve'){
      await until(()=>t.wire!==initial,'approved inspection');
      assert.deepEqual(JSON.parse(t.wire.slice(initial.length)),
        {type:'workspace_result',requestId,callId:inspectCall.callId,result:preview});
      expected=t.wire;
      t.child.stdout.write(line({...call,callId:'cmd2',name:'run_command',
        arguments:{executable:'node',args:['--version']}}));
      if(commands){
        await until(()=>t.decisions.length>1,'fresh execution approval');
        assert.deepEqual(t.decisions.map(d=>d.action),[share,execute]);
        const execution=t.decisions[1];
        const command=JSON.parse(execution.detail.slice(execution.detail.indexOf('{')));
        assert.equal(command.executable,fs.realpathSync.native(process.execPath));
        assert.deepEqual(command.args,['--version']);
        assert.equal(t.wire,expected);
        execution.resolve(undefined);
        await tick();
      }
    }
    await assert.rejects(t.done);
    if(!commands)assert.deepEqual(t.decisions.map(d=>d.action),[share]);
    t.child.emit('close',1);
    assert.equal(t.wire,expected);
    assert.equal(cp.spawn.mock.callCount(),1); // Only the simulated runtime.
  });

test('Runtime counts above the unmodified model answer',async t=>{
  await t.connect();
  const done=t.controller.run({mode:'normal',model:provider,prompt:'inspect',images:[]});
  await tick();
  const initial=t.wire,id=JSON.parse(initial).requestId;
  t.perform=async()=>({status:'ok',platform:process.platform,arch:process.arch,
    programs:[{name:'node',available:true}]});
  t.child.stdout.write(line({...inspectCall,requestId:id}));
  await until(()=>t.wire!==initial,'inspection reply');
  const inspectionCounts={total:1,available:1,unavailable:0};
  t.child.stdout.end(line({...terminal,requestId:id,text:'19件',inspectionCounts}));
  t.child.emit('close',0);
  await done;
  const state=t.controller.chatSnapshot(),turn=state.turns.at(-1);
  assert.equal(turn.text,'19件');
  assert.deepEqual(turn.inspectionCounts,inspectionCounts);
  assert.match(renderedTurnText(state),/Runtime集計.*候補 1件.*検出 1件.*未検出 0件/);
});

for (const [scenario,reason] of [
  ['malformed frame','exchange_failed'],
  ['cancellation','cancelled'],
  ['inspection count mismatch','exchange_failed']
]) test('trace one failure across late close after '+scenario,async t=>{
  if(scenario==='inspection count mismatch'){
    t.perform=async()=>({status:'ok',platform:process.platform,arch:process.arch,
      programs:[{name:'node',available:true}]});
  }
  await t.start();
  if(scenario==='malformed frame')t.child.stdout.write('{\n');
  else if(scenario==='cancellation')t.abort.abort();
  else {
    const initial=t.wire;
    t.child.stdout.write(line(inspectCall));
    await until(()=>t.wire!==initial,'inspection reply');
    t.child.stdout.write(line({...terminal,inspectionCounts:{total:1,available:0,unavailable:0}}));
  }
  const checkFailure=()=>{
    const entries=t.traces.filter(e=>e.requestId===requestId&&['Failed','Completed','Cancelled'].includes(e.state));
    assert.deepEqual(entries.map(e=>e.state),['Failed']);
    assert.ok(entries[0].reason.startsWith('workspace · '+reason+' · '));
  };
  await assert.rejects(t.done,/runtime_agent_failed/);
  checkFailure();
  const traceCount=t.traces.length;
  t.child.stdout.end();
  await tick();
  t.child.emit('close',0);
  await tick();
  checkFailure();
  assert.equal(t.traces.length,traceCount);
});

test('reject counts without an approved inspection',async t=>{
  await t.start();
  t.child.stdout.end(line({...terminal,inspectionCounts:{total:1,available:1,unavailable:0}}));
  t.child.emit('close',0);
  await assert.rejects(t.done);
});
