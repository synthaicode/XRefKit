'use strict';
const test=require('node:test'), assert=require('node:assert/strict');
const fs=require('node:fs'), os=require('node:os'), path=require('node:path');
const cp=require('node:child_process');
const runner=require.resolve('../../packages/xrefkit-agent-runtime/command-runner.cjs');
function setup(t) {
  const root=fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(),'command-trial-')));
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
  const previous=process.env.PATH;
  process.env.PATH=path.dirname(process.execPath);
  t.after(()=>{ if(previous===undefined)delete process.env.PATH; else process.env.PATH=previous; });
  return {root,allowed:()=>true,enableCommands:true,approve:async()=>true,isDirty:()=>false};
}
function call(options,args,signal=new AbortController().signal) {
  return require('./workspace-session').create(options).perform('run_command',{executable:'node',args},signal);
}
test('normal argv and nonzero exit are returned without expanding shell input',async t=>{
  const options=setup(t);
  const value='a & echo 1 > bad';
  const r=await call(options,['-e','console.log(process.argv[1]);console.error("failed");process.exitCode=2',value]);
  assert.equal(r.exitCode,2);
  assert.equal(r.stdout.trim(),value);
  assert.equal(r.stderr.trim(),'failed');
  assert.deepEqual(fs.readdirSync(options.root),[]);
});
test('command denied, disabled or stale after approval',async t=>{
  const options=setup(t), args=['-e','require("fs").writeFileSync("bad","1")'];
  await assert.rejects(call({...options,enableCommands:false},args));
  await assert.rejects(call({...options,approve:async()=>false},args));
  let ok=true;
  await assert.rejects(call({...options,allowed:()=>ok,approve:async()=>{ok=false;return true;}},args));
  assert.deepEqual(fs.readdirSync(options.root),[]);
});
test('child environment and output size',async t=>{
  const r=await call(setup(t),['-e','process.stdout.write("a".repeat(36000));if(process.env.AZURE_OPENAI_API_KEY)process.exitCode=1']);
  assert.equal(r.exitCode,0);
  assert.equal(r.stdout.length,32768);
  assert.equal(r.truncated,true);
});
for(const trigger of ['abort','deadline'])test('stop after spawn by '+trigger,{timeout:15000},async t=>{
  const options=setup(t),ac=new AbortController();
  const timeout=120000, schedule=setTimeout, spawn=cp.spawn;
  let fire,child,closed,guardTimer,stops=0;
  t.mock.method(globalThis,'setTimeout',(fn,ms,...args)=>{
    if(ms!==timeout)return schedule(fn,ms,...args);
    fire=fn;
    return {unref(){}};
  });
  t.mock.method(cp,'spawn',(...args)=>{
    child=spawn(...args);
    closed=new Promise(resolve=>child.once('close',resolve));
    return child;
  });
  if(process.platform==='win32'){
    const execFile=cp.execFile;
    t.mock.method(cp,'execFile',(file,args,...rest)=>{
      if(path.basename(file)==='taskkill.exe'&&args.includes(String(child.pid)))stops++;
      return execFile(file,args,...rest);
    });
  }else{
    const kill=process.kill;
    t.mock.method(process,'kill',(pid,signal)=>{
      if(pid===-child.pid&&signal==='SIGKILL')stops++;
      return kill.call(process,pid,signal);
    });
  }
  // The runner binds spawn and execFile at module load.
  delete require.cache[runner];
  t.after(()=>{delete require.cache[runner];});
  let markEffect;
  const spawned=new Promise(resolve=>{markEffect=resolve;});
  const expiry=new Promise((_,reject)=>{
    guardTimer=schedule(()=>reject(Error('stop guard expired')),10000);
  });
  try{
    const running=require(runner).run({...options,request:{executable:'node',args:['-e','setInterval(()=>{},1000)']},
      signal:ac.signal,guard(){},timeout,markEffect});
    await Promise.race([spawned,running.then(()=>assert.fail('completed before spawn')),expiry]);
    assert.ok(child.pid);
    assert.equal(child.exitCode,null);
    assert.equal(stops,0);
    assert.equal(typeof fire,'function');
    if(trigger==='abort')ac.abort();
    else fire();
    await assert.rejects(Promise.race([running,expiry]),{message:'command_stop_unconfirmed'});
    assert.equal(stops,1);
    assert.equal(ac.signal.aborted,trigger==='abort');
  }finally{
    clearTimeout(guardTimer);
    if(child&&child.exitCode===null&&child.signalCode===null)child.kill();
    await closed;
  }
});

for(const [executable,args,exitCode,stderr] of [
  ['missing-xrefkit-program-1382',[],null,'Executable not found on PATH'],
  ['node',['-e','process.exit(127)'],127,'']
])test('local command result for '+executable,{timeout:10000},async t=>{
  const options=setup(t);
  options.approve=t.mock.fn(async()=>true);
  const result=await require('./workspace-session').create(options).perform('run_command',
    {executable,args},new AbortController().signal);
  assert.equal(options.approve.mock.callCount(),exitCode===null?0:1);
  assert.deepEqual(result,{status:'ok',exitCode,stdout:'',stderr,truncated:false});
});

test('MCP rejects changed public content and closes session',async t=>{
  const options=setup(t);
  const profile=path.join(options.root,'profile.json');
  fs.writeFileSync(profile,JSON.stringify({root:options.root}));
  let closed=0;
  const entry={skill_id:'work_progress_coordination',definition_xid:'A4D902C7E651',
    package_id:'xrefkit.skills.project_management',skill_content:'changed'};
  const host=require('./pm-session').attach({profile,python:process.execPath},null,()=>true,
    async()=>({call:async name=>({get_startup_context:{missing:[],startup_contract_pack:{stale:false}},
      list_skills:[entry],get_skill:entry})[name],close:async()=>closed++}));
  assert.equal(host.pm,'only');
  const signal=new AbortController().signal;
  await assert.rejects(host.perform('pm_get_document',{xid:'62A9D4E7B103'},signal),/runtime_pm_unavailable/);
  await assert.rejects(host.perform('pm_get_skill',{skill_id:entry.skill_id},signal),/runtime_pm_unavailable/);
  await host.closePm(signal);
  assert.equal(closed,1);
});
