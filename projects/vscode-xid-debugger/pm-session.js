'use strict';
const {spawn}=require('node:child_process');
const {readFileSync}=require('node:fs');
const {createHash}=require('node:crypto');
const path=require('node:path');
const {openSession}=require('./mcp');
const skill='work_progress_coordination', xid='62A9D4E7B103';
const hash=text=>createHash('sha256').update(text).digest('hex');
const definitions=new Set([
  '322f6c0c88793d7dd96cd244239cf9a40e09ff31d54304b18aac5466905addd4',
  '1cf49ee8f014e5733077018db79ba09fa96c5590d6631df8e9e6c5d6b059baec'
]);
function requireValid(ok){if(!ok)throw Error('runtime_pm_unavailable');}

function cleanSpawn(file,args,options){
  const env={};
  for(const k of ['PATH','SystemRoot','WINDIR','TMP','TEMP','TMPDIR','LANG'])
    if(process.env[k])env[k]=process.env[k];
  return spawn(file,args,{...options,env});
}

function attach(config,workspace,allowed,open=openSession){
  const command=process.env.XREFKIT_MCP_PYTHON||config.python;
  const bytes=readFileSync(config.profile), root=JSON.parse(bytes.toString('utf8')).root;
  requireValid(!config.offline&&path.isAbsolute(command)&&path.isAbsolute(root));
  const digest=hash(bytes);
  requireValid(!config.profileSha256||config.profileSha256===digest);
  config.profileSha256=digest;
  const server={command,args:['-I','-B','-X','utf8','-m','xrefkit','mcp','serve',
    '--repo',root,'--transport','stdio'],timeoutMs:60000};
  const sessions=new WeakMap();
  async function perform(name,args,signal,...callbacks){
    if(!['pm_get_skill','pm_get_document'].includes(name)){
      requireValid(workspace);
      return workspace.perform(name,args,signal,...callbacks);
    }
    const check=()=>requireValid(allowed()&&!signal.aborted&&hash(readFileSync(config.profile))===digest);
    try{
      check();
      let session=sessions.get(signal),text;
      if(name==='pm_get_skill'){
        requireValid(!session&&args.skill_id===skill);
        session=await open(server,signal,cleanSpawn);
        sessions.set(signal,session);
        const init=await session.call('get_startup_context',{});
        requireValid(!init.missing.length&&init.startup_contract_pack.stale===false);
        const rows=await session.call('list_skills',{include_content:false});
        requireValid((rows.result||rows).some(s=>s.skill_id===skill&&s.package_id==='xrefkit.skills.project_management'));
        check();
        const entry=await session.call('get_skill',{skill_id:skill});
        text=entry.skill_content;
        requireValid(entry.skill_id===skill&&entry.definition_xid==='A4D902C7E651'&&
          entry.package_id==='xrefkit.skills.project_management'&&definitions.has(hash(text))&&
          hash(text)===entry.definition_content_hash&&text.includes('#xid-'+xid));
      }else{
        requireValid(session&&args.xid===xid);
        const doc=await session.call('get_document_by_xid',{xid});
        text=doc.content;
        requireValid(doc.xid===xid&&hash(text)===doc.content_hash&&
          doc.content_hash==='e6aa90581429c1160cf87a87e06246533c535b61f6f1995d9adc73639f7a8ac5');
      }
      check();
      return {status:'ok',text};
    }catch{throw Error('runtime_pm_unavailable');}
  }
  return {...workspace,testIds:workspace?.testIds??[],pm:workspace?'with_workspace':'only',perform,
    async closePm(signal){const s=sessions.get(signal);sessions.delete(signal);await s?.close();}};
}
module.exports={attach};
