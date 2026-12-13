'use strict';

// Shared host-side runtime. No VS Code dependency and no model credentials.
const fs = require('node:fs');
const path = require('node:path');
const {spawn, execFile} = require('node:child_process');
const win = process.platform === 'win32';
const limit = 32768;

function validName(name) {
  return typeof name === 'string' && /^[A-Za-z0-9_+-][A-Za-z0-9_.+-]{0,63}$/.test(name);
}

function validNames(names) {
  return Array.isArray(names) && names.length >= 1 && names.length <= 12
    && [...names].every(validName) && new Set(names).size === names.length;
}

function valid({executable,args}) {
  return validName(executable)
    && Array.isArray(args) && args.length <= 64
    && args.every(s => typeof s === 'string' && !/[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/u.test(s))
    && Buffer.byteLength(JSON.stringify(args)) <= 8192;
}

function snapshot(file) {
  const s = fs.statSync(file,{bigint:true});
  if (!s.isFile()) throw Error('invalid_command');
  return [s.dev,s.ino,s.size,s.mtimeNs].join(':');
}

function resolve(root, name) {
  const outside = file => {
    const rel = path.relative(root,file);
    return path.isAbsolute(rel) || rel === '..' || rel.startsWith('..'+path.sep);
  };
  const dirs = [];
  for (const dir of (process.env.PATH || '').split(path.delimiter)) {
    if (!path.isAbsolute(dir) || (win && !/^[a-z]:[\\/]/i.test(dir))) continue;
    try {
      const real = fs.realpathSync.native(dir);
      if (outside(real) && fs.statSync(real).isDirectory()) dirs.push(real);
    } catch { /* Ignore stale PATH entries. */ }
  }
  const base = win && !/\.exe$/i.test(name) ? name+'.exe' : name;
  for (const dir of dirs) {
    try {
      const file = fs.realpathSync.native(path.join(dir,base));
      if (!outside(file) || (win && !/\.exe$/i.test(file))) continue;
      fs.accessSync(file,fs.constants.X_OK);
      return {file,identity:snapshot(file),search:dirs.join(path.delimiter)};
    } catch { /* Continue looking for an installed program. */ }
  }
}

function inspect(root,names) {
  if (!validNames(names)) throw Error('invalid_command');
  return {platform:process.platform,arch:process.arch,
    programs:names.map(name=>({name,available:Boolean(resolve(root,name))}))};
}

async function run({root,request,approve,guard,signal,markEffect,timeout=120000}) {
  if (!valid(request)) throw Error('invalid_command');
  const {executable,args} = request;
  const argv = [...args];
  guard();
  const target = resolve(root,executable);
  if (!target) return {exitCode:null,stdout:'',stderr:'Executable not found on PATH',truncated:false};
  const {file,identity,search} = target;
  if (await approve({kind:'command',root,file,args:[...argv]}) !== true) throw Error('command_denied');
  guard();
  if (signal.aborted || fs.realpathSync.native(file)!==file || snapshot(file)!==identity)
    throw Error('command_changed');
  const env = {PATH:search,GIT_TERMINAL_PROMPT:'0',GIT_CONFIG_NOSYSTEM:'1',
    GIT_CONFIG_GLOBAL:win?'NUL':'/dev/null',GH_PROMPT_DISABLED:'1'};
  for (const key of ['SystemRoot','WINDIR','TEMP','TMP','TMPDIR','LANG'])
    if (process.env[key]) env[key]=process.env[key];
  return new Promise((resolve,reject)=>{
    const child=spawn(file,argv,{cwd:root,env,shell:false,windowsHide:true,
      detached:!win,stdio:['ignore','pipe','pipe']});
    const result={truncated:false};
    for (const key of ['stdout','stderr']) {
      let bytes=Buffer.alloc(0);
      child[key].on('data',chunk=>{
        if (chunk.length+bytes.length>limit) result.truncated=true;
        if (bytes.length<limit) bytes=Buffer.concat([bytes,chunk.subarray(0,limit-bytes.length)]);
      });
      child[key].on('end',()=>{ result[key]=bytes.toString('utf8'); });
      child[key].on('error',stop);
    }
    let stopped=false, fallback;
    function stop() {
      if (stopped) return;
      stopped=true;
      if (child.pid && child.exitCode===null) {
        if (win) execFile(path.join(process.env.SystemRoot,'System32','taskkill.exe'),
          ['/PID',String(child.pid),'/T','/F'],{windowsHide:true,timeout:5000,env},
          error=>{ if(error) child.kill(); });
        else { try { process.kill(-child.pid,'SIGKILL'); } catch { child.kill(); } }
      }
      fallback=setTimeout(()=>finish(Error('command_stop_unconfirmed')),6000);
    }
    const timer=setTimeout(stop,timeout);
    function finish(error,value) {
      clearTimeout(timer); clearTimeout(fallback);
      signal.removeEventListener('abort',stop);
      if (error) reject(error); else resolve(value);
    }
    signal.addEventListener('abort',stop,{once:true});
    child.once('spawn',markEffect);
    child.once('error',error=>finish(error));
    child.once('close',exitCode=>{
      if (stopped) return finish(Error('command_stop_unconfirmed'));
      if (!Number.isSafeInteger(exitCode)) return finish(Error('command_interrupted'));
      finish(null,{...result,exitCode});
    });
  });
}

module.exports={run,valid,inspect,validNames};
