'use strict';

const fs=require('node:fs');
const path=require('node:path');
const {randomUUID,createHash}=require('node:crypto');
const digest=bytes=>createHash('sha256').update(bytes).digest('hex');

function requireAccess(ok){
  if(!ok)throw Error('workspace_access_denied');
}

function create(vscode,context,log=()=>{}){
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

  async function connect({offline,profile,profileSha256},tests,current,isDirty){
    requireAccess(current());
    if(profileSha256===undefined){
      checkProfile(profile);
      profileSha256=digest(fs.readFileSync(profile));
    }
    let denied=false;
    function verify(){
      if(denied)throw Error('runtime_agent_config_invalid');
      try{
        checkProfile(profile);
        const bytes=fs.readFileSync(profile);
        if(digest(bytes)===profileSha256)return bytes;
      }catch{ /* An unreadable profile also revokes consent. */ }
      denied=true;
      log('workspace_profile_changed_denied');
      throw Error('runtime_agent_config_invalid');
    }
    const picked=await window.showWorkspaceFolderPick({
      placeHolder:offline?'一覧表示を許可するフォルダーを選択してください（Azure への送信なし）':'XRefKit で使うフォルダーを選択してください'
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
      verify();
    }
    let enableCommands=false;
    const pending=new WeakMap();
    async function ask(signal,reason,show){
      const task=pending.get(signal);
      task?.update(reason);
      const choice=await show();
      check(signal);
      if(window.state?.focused===false)return false;
      if(task&&choice===undefined)task.dismissed=true;
      if(choice!==undefined)task?.update(null);
      return choice;
    }
    async function confirm(signal,message,detail,action){
      check(signal);
      if(window.state?.focused===false)return false;
      const reason=action==='結果を送信'?'利用者の結果送信承認待ち':
        action==='コマンドを実行'?'利用者のコマンド実行承認待ち':
        action==='編集を適用'?'利用者の編集承認待ち':'利用者のテスト実行承認待ち';
      const extra=action==='接続'?['コマンド付きで接続']:[];
      const choice=await ask(signal,reason,()=>window.showWarningMessage(message,{modal:true,detail},action,...extra));
      if(!allowed()||signal?.aborted||window.state?.focused===false)return false;
      verify();
      if(action==='接続'&&choice==='コマンド付きで接続'){
        enableCommands=true;
        return true;
      }
      return choice===action;
    }
    async function review(signal,message){
      check(signal);
      const choice=await ask(signal,'利用者のプレビュー確認待ち',()=>window.showInformationMessage(message,'確認しました'));
      check(signal);
      return choice==='確認しました';
    }

    requireAccess(allowed());
    const profileBytes=verify();
    function session(signal){
      async function approve(item){
        if(!allowed()||signal?.aborted||offline)return false;
        verify();
        if(item.kind==='command'){
          requireAccess(enableCommands&&path.relative(item.root,root)==='');
          const text=JSON.stringify({folder:root,executable:item.file,args:item.args},null,2);
          const warning='通常の利用者権限で実行します。フォルダー外の読み書き、削除、外部通信も可能です。'+
            '編集差分は自動表示されません。内容を確認できない場合は取り消してください。';
          const askRun=detail=>confirm(signal,'このコマンドを1回実行しますか？',warning+'\n'+detail,'コマンドを実行');
          if(text.length<=900)return askRun(text);
          return preview([text],async uri=>{
            await window.showTextDocument(await ws.openTextDocument(uri),{preview:true});
            return await review(signal,'実行ファイルとすべての引数を確認してください。')&&askRun(uri.path);
          });
        }
        if(item.kind==='test'){
          const {test_id,executable,args}=item;
          const test=Object.hasOwn(tests,test_id)&&tests[test_id];
          if(!test||test.executable!==executable||JSON.stringify(test.args)!==JSON.stringify(args))return false;
          return confirm(signal,'テスト「'+test_id+'」の実行範囲を確認しましたか？',
            '通常のユーザー権限で実行します。OS のサンドボックスによる制限はありません。\n'+
            'このコマンドの読み書きが選択フォルダー内に限られ、外部アクセスやネットワーク通信を行わず、'+
            '子プロセスやその子孫を起動しないことを確認してください。未確認のコマンドはキャンセルして実行を拒否してください。\n'+
            'フォルダー　'+root+'\n実行ファイル　'+executable+'\n引数　'+JSON.stringify(args),
            '実行範囲を確認しました。今回だけ実行');
        }
        if(item.kind!=='edit')return false;
        const {before,after}=item;
        return preview([before,after],async(left,right)=>{
          await vscode.commands.executeCommand('vscode.diff',left,right,'編集案 — '+item.path);
          const short=before.length+after.length<=800;
          if(!short&&!await review(signal,item.path+' の読み取り専用の差分をすべて確認してください。'))return false;
          const detail=short?'変更前\n'+before+'\n変更後\n'+after:'確認した差分を適用します。';
          return confirm(signal,item.path+' を編集しますか？',root+'\n'+detail,'編集を適用');
        });
      }
      return require('./workspace-session').create({root,tests,isDirty,approve,enableCommands,enableInspection:!offline,
        allowed:()=>allowed()&&!signal?.aborted});
    }

    const {testIds}=session();
    if(!offline){
      const {endpoint,deployment}=JSON.parse(profileBytes.toString('utf8'));
      let hostname='未設定';
      if(endpoint!==undefined){
        try{hostname=new URL(endpoint).hostname;}catch{throw Error('runtime_agent_config_invalid');}
        requireAccess(/^[a-z0-9.-]+$/i.test(hostname));
      }
      requireAccess(await confirm(null,'このフォルダーを Azure OpenAI に接続しますか？',
        root+'\n送信先　'+hostname+'\nデプロイ名　'+(deployment??'未設定')+
        '\nプロンプト、画像、次のテスト ID を送信します。\n'+(testIds.join('、')||'なし')+
        '\n接続すると、プログラムを起動せずに候補の有無を調べられます。OS・CPU種別と確認結果を含め、各操作の結果は送信前に個別に確認します。\n「コマンド付きで接続」ではこのフォルダーを開始場所に毎回承認して実行します。フォルダー外の変更や外部通信も可能です。','接続'));
    }
    check();
    const sessions=new WeakMap();
    async function perform(name,args,signal,update=()=>{},recordLocal=()=>{}){
      const task={update,dismissed:false};
      let status='';
      try{
        check(signal);
        requireAccess(signal&&typeof signal==='object');
        pending.set(signal,task);
        if(offline)requireAccess(name==='list_workspace_files'&&args.path==='.');
        if(!sessions.has(signal))sessions.set(signal,session(signal));
        const result=await sessions.get(signal).perform(name,args,signal,()=>{
          recordLocal({status:'unverified'});
        });
        // Sharing the result is a separate decision from the local effect.
        if(name==='run_command'){
          recordLocal(result);
          status=result.exitCode===null?'実行ファイルが見つからず未起動です。':'コマンドの終了コード '+result.exitCode+'。';
        }
        if(name==='apply_workspace_edits'||name==='run_workspace_test')recordLocal(result);
        if(name==='apply_workspace_edits')status='編集はローカルに適用済みです。';
        if(name==='run_workspace_test')status='テストはローカルで実行済みです（'+(result.passed?'成功':'失敗')+'）。';
        check(signal);
        if(!offline){
          const text=JSON.stringify(result,null,2);
          const share=detail=>confirm(signal,name+' の結果を Azure OpenAI に送信しますか？',
            (status?status+'送信を拒否しても操作は取り消されません。\n':'')+detail,'結果を送信');
          if(text.length<=1000)requireAccess(await share(text));
          else await preview([text],async uri=>{
            const doc=await ws.openTextDocument(uri);
            await window.showTextDocument(doc,{preview:true});
            requireAccess(await review(signal,name+' の結果を送信前にすべて確認してください。'));
            requireAccess(await share('確認した '+uri.path+' の全文を送信します。'));
          });
        }
        check(signal);
        return result;
      }catch{
        if(status)void window.showInformationMessage(status+'結果は送信していません。操作は取り消されません。');
        if(task.dismissed)throw Error('workspace_decision_cancelled');
        throw Error('workspace_operation_refused');
      }finally{pending.delete(signal);}
    }
    return {workspace:{testIds,perform,commands:enableCommands,inspect:!offline},check};
  }
  return {connect,checkProfile};
}

module.exports={create};
