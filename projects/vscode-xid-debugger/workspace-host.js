'use strict';

const fs=require('node:fs');
const path=require('node:path');
const {randomUUID}=require('node:crypto');

function requireAccess(ok){
  if(!ok)throw Error('workspace_access_denied');
}

function create(vscode,context){
  const {workspace:ws,window}=vscode;
  const scheme='xrefkit-workspace-preview';
  const documents=new Map();
  context.subscriptions.push(ws.registerTextDocumentContentProvider(scheme,{
    provideTextDocumentContent:uri=>documents.get(uri.toString())
  }));

  function checkProfile(profile){
    const outside=(root,file)=>{
      const relative=path.relative(root,file);
      return path.isAbsolute(relative)||relative==='..'||relative.startsWith('..'+path.sep);
    };
    const real=fs.realpathSync.native(profile);
    requireAccess(fs.statSync(real).nlink===1);
    for(const {uri} of ws.workspaceFolders||[]){
      if(uri.scheme==='file')requireAccess(outside(uri.fsPath,profile)&&outside(fs.realpathSync.native(uri.fsPath),real));
    }
  }

  async function preview(texts,show){
    const id=randomUUID();
    const uris=texts.map((text,i)=>{
      const uri=vscode.Uri.parse(scheme+':/'+id+'/'+(texts.length===1?'result.json':i?'after.txt':'before.txt'));
      documents.set(uri.toString(),text);
      return uri;
    });
    try{return await show(...uris);}
    finally{for(const uri of uris)documents.delete(uri.toString());}
  }

  async function connect({offline,profile},tests,current,isDirty){
    requireAccess(current());
    const picked=await window.showWorkspaceFolderPick({
      placeHolder:offline?'Allow offline listing of this folder (no Azure sends)':'Choose a folder for XRefKit'
    });
    requireAccess(picked?.uri.scheme==='file'&&!picked.uri.authority);
    const root=picked.uri.fsPath;
    const folder=ws.workspaceFolders?.find(f=>f.uri.scheme==='file'&&f.uri.fsPath===root);
    requireAccess(folder);
    const allowed=()=>Boolean(current()&&root&&folder.uri.scheme==='file'&&!folder.uri.authority&&
      !/^[\\/]{2}/.test(root)&&path.isAbsolute(root)&&folder.uri.fsPath===root&&
      ws.workspaceFolders?.includes(folder));
    function check(signal){
      requireAccess(allowed()&&!signal?.aborted);
    }
    async function confirm(signal,message,detail,action){
      check(signal);
      const choice=await window.showWarningMessage(message,{modal:true,detail},action);
      return choice===action&&allowed()&&!signal?.aborted;
    }
    async function review(signal,message){
      check(signal);
      return await window.showInformationMessage(message,'Continue')==='Continue';
    }

    check();
    function session(signal){
      async function approve(item){
        if(!allowed()||signal?.aborted||offline)return false;
        if(item.kind==='test'){
          const {test_id,executable,args}=item;
          const test=Object.hasOwn(tests,test_id)&&tests[test_id];
          if(!test||test.executable!==executable||JSON.stringify(test.args)!==JSON.stringify(args))return false;
          return confirm(signal,'Run trusted test '+test_id+'?',
            'Only run trusted tests. Code runs locally without a sandbox with your user permissions.\n'+
            'Folder: '+root+'\nExecutable: '+executable+'\nArguments: '+JSON.stringify(args),'Run test');
        }
        if(item.kind!=='edit')return false;
        const {before,after}=item;
        return preview([before,after],async(left,right)=>{
          await vscode.commands.executeCommand('vscode.diff',left,right,'Proposed edit — '+item.path);
          const short=before.length+after.length<=800;
          if(!short&&!await review(signal,'Review the full read-only diff for '+item.path+'.'))return false;
          const detail=short?'Before\n'+before+'\nAfter\n'+after:'Apply the reviewed changes?';
          return confirm(signal,'Apply edit to '+item.path+'?',root+'\n'+detail,'Apply edit');
        });
      }
      return require('./workspace-session').create({root,tests,isDirty,approve,
        allowed:()=>allowed()&&!signal?.aborted});
    }

    const {testIds}=session();
    if(!offline)requireAccess(await confirm(null,'Connect this folder to Azure OpenAI?',
      root+'\nPrompts and images go to Azure. Each workspace result requires separate approval.','Connect'));
    check();
    checkProfile(profile);
    const sessions=new WeakMap();
    async function perform(name,args,signal){
      try{
        check(signal);
        requireAccess(signal&&typeof signal==='object');
        if(offline)requireAccess(name==='list_workspace_files'&&args.path==='.');
        if(!sessions.has(signal))sessions.set(signal,session(signal));
        const result=await sessions.get(signal).perform(name,args,signal);
        check(signal);
        if(!offline){
          const text=JSON.stringify(result,null,2);
          const share=detail=>confirm(signal,'Send '+name+' result to Azure OpenAI?',detail,'Send result');
          if(text.length<=1000)requireAccess(await share(text));
          else await preview([text],async uri=>{
            const doc=await ws.openTextDocument(uri);
            await window.showTextDocument(doc,{preview:true});
            requireAccess(await review(signal,'Review the full '+name+' result before sharing.'));
            requireAccess(await share('Send the entire reviewed document '+uri.path+'?'));
          });
        }
        check(signal);
        return result;
      }catch{throw Error('workspace_operation_refused');}
    }
    return {workspace:{testIds,perform},check};
  }
  return {connect,checkProfile};
}

module.exports={create};
