'use strict';
const vscode=require('vscode');
const path=require('node:path');
const {html}=require('./chat-view');
const {Controller}=require('./controller');
const {createLink,validCode}=require('./editor-link');
function agentConfig(profile,host){
  const python=process.env.XREFKIT_AGENT_PYTHON;
  const offline=process.env.XREFKIT_AGENT_OFFLINE==='1';
  try{
    if(![profile,python].every(file=>typeof file==='string'&&path.isAbsolute(file)&&
       (process.platform!=='win32'||/^[a-z]:[\\/]/i.test(file))))throw Error();
    host?.checkProfile(profile);
    const bytes=require('node:fs').readFileSync(profile);
    const {provider,workspaceTests={}}=JSON.parse(bytes.toString('utf8'));
    if(provider!=='azure-openai')throw Error();
    const config={python,profile,provider,offline};
    if(host)config.profileSha256=require('node:crypto').createHash('sha256').update(bytes).digest('hex');
    return {config,workspaceTests};
  }catch{throw Error('runtime_agent_config_invalid');}
}

function activate(context){
  const testOrDevelopment=[vscode.ExtensionMode.Development,vscode.ExtensionMode.Test].includes(context.extensionMode);
  let panel; let readyCount=0; const debugLines=[]; const output=vscode.window.createOutputChannel('XRefKit Debug');
  const allowed=()=>vscode.workspace.isTrusted&&!vscode.env.remoteName&&vscode.env.uiKind===vscode.UIKind.Desktop;
  const localPath=file=>process.platform==='win32'?path.resolve(file).toLowerCase():path.resolve(file);
  const isDirty=target=>vscode.workspace.textDocuments.some(doc=>doc.isDirty&&doc.uri.scheme==='file'&&
    localPath(doc.uri.fsPath)===localPath(target));
  const workspaceRootForTarget=target=>{
    const folder=vscode.workspace.getWorkspaceFolder(vscode.Uri.file(target));
    return folder?.uri.scheme==='file'?folder.uri.fsPath:null;
  };
  const link=createLink({notify:message=>vscode.window.showWarningMessage(message)});
  let inputGeneration=0;
  const canLink=state=>allowed()&&!state.busy&&state.status!=='disconnected'&&state.models.length>0&&
    (state.mode===null||state.mode==='normal');
  function display(state){
    if(panel)panel.webview.postMessage({type:'state',state:{...state,canLinkCore:canLink(state),coreArmed:link.armed}});
  }
  function onChange(state){
    if(!canLink(state))inputGeneration++;
    if(allowed())link.observe(state);
    else link.clear();
    display(state);
  }
  const controller=new Controller({allowed,log:line=>{output.appendLine(line);debugLines.push(line);if(debugLines.length>100)debugLines.shift();},onChange});
  const report=()=>display(controller.chatSnapshot());
  async function linkCore(){
    if(!canLink(controller.chatSnapshot())){
      void vscode.window.showWarningMessage('信頼済みのローカル環境でRuntimeに接続し、通常モードで実行が終わってから操作してください。');
      return;
    }
    const generation=++inputGeneration;
    if(link.armed){
      link.clear();
      report();
      void vscode.window.showInformationMessage('次の依頼とCore計画の連携を取り消しました。');
      return;
    }
    const invalid='半角の数字と小文字の a～f で64桁の連携コードを入力してください。';
    const code=await vscode.window.showInputBox({
      title:'Core計画と連携',
      prompt:'次の通常依頼の進捗だけをローカルに保存します。Core計画の連携コードを入力してください。',
      validateInput:value=>validCode(value)?null:invalid
    });
    if(code===undefined)return;
    if(!validCode(code)){void vscode.window.showWarningMessage(invalid);return;}
    const state=controller.chatSnapshot();
    if(generation!==inputGeneration||!canLink(state)||!link.arm(code,state)){
      void vscode.window.showWarningMessage('接続または実行状況が変わったため、連携を取り消しました。');
      return;
    }
    report();
    void vscode.window.showInformationMessage('次の通常依頼だけをCore計画と連携します。');
  }
  async function selectAgents(){
    if(!allowed())throw Error('trusted_local_host_required');
    const selected=await vscode.window.showOpenDialog({canSelectMany:false,openLabel:'AGENTS.md を選択',filters:{Markdown:['md']}});
    if(!selected)return;
    if(selected[0].scheme!=='file'||!/[\\/]AGENTS\.md$/i.test(selected[0].fsPath))throw Error('select_AGENTS.md');
    const stat=await vscode.workspace.fs.stat(selected[0]);if(stat.size>1024*1024)throw Error('agents_too_large');
    controller.setAgents(await vscode.workspace.fs.readFile(selected[0]));
  }
  function open(){
    if(panel){panel.reveal();return;}
    panel=vscode.window.createWebviewPanel('xrefkitDebugger','XRefKit チャット',vscode.ViewColumn.One,{enableScripts:true,localResourceRoots:[]});
    panel.webview.html=html();
    panel.onDidDispose(()=>{panel=null;controller.interrupt();inputGeneration++;link.clear();});
    panel.webview.onDidReceiveMessage(async m=>{
      try{
        if(!m||typeof m!=='object')return;
        if(m.type==='ready'){readyCount++;report();void controller.refreshRecovery();return;}
        if(m.type==='selectAgents')await selectAgents();
        else if(m.type==='run')await controller.run({prompt:m.prompt,model:m.model,mode:m.mode,images:m.images});
        else if(m.type==='cancel')controller.cancel();
        else if(m.type==='setMode')controller.setMode(m.mode);
        else if(m.type==='showDebug')output.show(true);
        else if(m.type==='linkCore')await vscode.commands.executeCommand('xrefkitDebugger.linkCore');
        else if(m.type==='connectPmRuntime')await vscode.commands.executeCommand('xrefkitDebugger.connectPmRuntime');
        else if(m.type==='connectRuntime')await vscode.commands.executeCommand('xrefkitDebugger.connectRuntime');
        else if(m.type==='recoverRuntime')await controller.recover();
        else if(m.type==='executionDecision')controller.decideExecution(m.runId,m.decisionId,m.choice);
        else return;
      }catch(e){if(panel)panel.webview.postMessage({type:'error',code:e.message});}
    });
  }
  let workspaceHost,workspaceActive=false,connection=0;
  const commands={
    'xrefkitDebugger.open':open,
    'xrefkitDebugger.linkCore':linkCore,
    'xrefkitDebugger.connectPmRuntime':()=>connect(true),
    'xrefkitDebugger.connectRuntime':()=>connect(false)
  };
  function resetPendingLink(){
    inputGeneration++;
    if(link.armed){
      link.clear();
      report();
    }
  }
  async function connect(pm){
      resetPendingLink();
      const attempt=++connection;
      const optIn=process.env.XREFKIT_AGENT_WORKSPACE==='1';
      try{
        if(optIn||workspaceActive){
          workspaceActive=optIn;
          // Revoke the old route before any cancellable UI or configuration check.
          controller.interrupt();
          controller.connectionGeneration++;
          controller.adapter?.dispose?.();
          controller.adapter=null;
          Object.assign(controller.state,{models:[],status:'disconnected',responseRecovery:false,workspaceTools:false});
          controller.changed();
        }
        if(vscode.env.remoteName||vscode.env.uiKind!==vscode.UIKind.Desktop)
          throw Error('デスクトップ版の VS Code でローカルフォルダーを開いてから再接続してください。');
        if(!vscode.workspace.isTrusted)
          throw Error('フォルダーが信頼されていません。コマンドパレットで「Manage Workspace Trust」を開き、安全を確認できる場合だけ信頼してから再接続してください。');
        const profile=process.env.XREFKIT_AGENT_PROFILE;
        if(pm&&(!profile||process.env.XREFKIT_AGENT_OFFLINE==='1'||controller.snapshot().mode==='comparison'))
          throw Error('通常モードでAzureの実接続プロファイルを指定してください。');
        if(controller.snapshot().mode==='comparison'&&(profile===undefined||process.env.XREFKIT_AGENT_OFFLINE==='1'))
          throw Error('comparison_effect_denied');
        if(optIn){
          workspaceHost??=require('./workspace-host').create(vscode,context,controller.log);
          const {config,workspaceTests}=agentConfig(profile,workspaceHost);
          const current=()=>attempt===connection&&allowed()&&(controller.state.mode!=='comparison'||!config.offline)&&
            process.env.XREFKIT_AGENT_WORKSPACE==='1'&&!controller.disposed;
          const {workspace,check}=await workspaceHost.connect(config,workspaceTests,current,isDirty);
          check();
          const adapter=require('./foundry-adapter').create(config,pm?require('./pm-session').attach(config,workspace,current):workspace);
          const run=adapter.run.bind(adapter);
          adapter.run=async(request,options)=>{
            check(options.signal);
            return run(request,options);
          };
          await controller.connect(adapter);
        }else if(profile!==undefined){
          const {config}=agentConfig(profile);
          const host=pm?require('./pm-session').attach(config,null,()=>allowed()&&attempt===connection&&!controller.disposed):undefined;
          const adapter=require('./foundry-adapter');
          await controller.connect(pm?adapter.create(config,host):adapter.create(config));
        }else{
          const bridge=require('./runtime-adapter');
          const config=bridge.userConfig(vscode.workspace.getConfiguration('xrefkitDebugger').inspect('runtime'));
          await controller.linkRun({python:config.corePython,log:config.runLog,request:config.bindingRequest});
          await controller.connect(bridge.create(config,{
            runReference:controller.runReference,onWorkOutcome:e=>controller.recordWorkOutcome(e),
            onReviewOutcome:e=>controller.recordReviewOutcome(e),
            allowed:()=>allowed()&&controller.snapshot().mode!=='comparison',isDirty,workspaceRootForTarget,
            log:line=>{output.appendLine(line);debugLines.push(line);if(debugLines.length>100)debugLines.shift();}
          }));
        }
        open();report();
      }catch(e){vscode.window.showErrorMessage(e.message);}
    }
  Object.assign(commands,{
    'xrefkitDebugger.checkMcpReference':async()=>{try{if(controller.snapshot().mode==='comparison')throw Error('comparison_effect_denied');const xid=await vscode.window.showInputBox({prompt:'取得するXID（MCP診断・AI送信なし）',value:'C3A1F78D9B22',validateInput:v=>/^[A-F0-9]{12}$/.test(v)?null:'12桁の大文字16進XIDを指定してください'});if(!xid)return;const config=require('./mcp').userConfig(vscode.workspace.getConfiguration('xrefkitDebugger').inspect('mcp'));open();output.show(true);await controller.readMcp(config,xid);vscode.window.showInformationMessage('MCP参照取得を確認しました。AIへの送信は行っていません。');}catch(e){vscode.window.showErrorMessage(e.message);}},
    'xrefkitDebugger.recoverRuntime':async()=>{
      try{open();await controller.recover();report();}
      catch(error){vscode.window.showErrorMessage(error.message);}
    },
    'xrefkitDebugger.showDebugLog':()=>output.show(true),
    'xrefkitDebugger.runtimeDiagnostic':()=>{const d=controller.snapshot().diagnostic;vscode.window.showInformationMessage(d?`${d.distribution} ${d.version}: host-neutral=${d.hostNeutral}, tool往復=${d.toolRoundtrip}`:'Runtime診断未取得。汎用adapter未接続。');},
    'xrefkitDebugger.enableSynthetic':async()=>{if(!testOrDevelopment)throw Error('development_only');resetPendingLink();await controller.connect(require('./synthetic')());open();report();}
  });
  for(const [name,fn]of Object.entries(commands))context.subscriptions.push(vscode.commands.registerCommand(name,fn));
  context.subscriptions.push(output,{dispose:()=>{controller.dispose();if(panel)panel.dispose();}});
  // Trusted composition-root integration only. Never reachable through webview messages.
  return {open,showDebugLog:()=>output.show(true),setRuntimeDiagnostic:d=>controller.diagnostic(d),
    snapshot:()=>controller.snapshot(),
    development:testOrDevelopment?{
      connectRuntime:config=>{resetPendingLink();return controller.connect(require('./runtime-adapter').create(require('./runtime-adapter').config(config),{allowed,isDirty,workspaceRootForTarget,log:line=>{output.appendLine(line);debugLines.push(line);if(debugLines.length>100)debugLines.shift();}}));},
      controller,linkRun:config=>controller.linkRun(config),readMcp:(config,xid)=>controller.readMcp(config,xid),uiEvidence:()=>({readyCount,debugLines:[...debugLines]}),connectAdapter:a=>{resetPendingLink();return controller.connect(a);},setAgents:bytes=>controller.setAgents(bytes)
    }:undefined};
}
module.exports={activate,html};
