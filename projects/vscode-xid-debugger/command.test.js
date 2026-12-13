'use strict';
const test=require('node:test'), assert=require('node:assert/strict');
const fs=require('node:fs'), os=require('node:os'), path=require('node:path');
const runtime=require('../../packages/xrefkit-agent-runtime/command-runner.cjs');
function setup(t) {
  const root=fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(),'command-trial-')));
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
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
test('abort and timeout interrupt an approved command',async t=>{
  const options=setup(t);
  for(const abort of [true,false]){
    const ac=new AbortController();
    await assert.rejects(runtime.run({...options,request:{executable:'node',args:['-e','setTimeout(()=>{},8000)']},
      signal:ac.signal,guard(){},timeout:300,markEffect(){if(abort)ac.abort();}}),/stop_unconfirmed/);
  }
});
test('missing executable is never recorded as process exit 127',async t=>{
  const options=setup(t);
  options.approve=async()=>assert.fail('unexpected launch');
  const r=await require('./workspace-session').create(options).perform('run_command',
    {executable:'missing-xrefkit-program-1382',args:[]},new AbortController().signal);
  assert.equal(r.exitCode,null);
});
