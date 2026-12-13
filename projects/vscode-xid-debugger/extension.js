'use strict';
const vscode=require('vscode');
const path=require('node:path');
const {html}=require('./chat-view');
const {Controller}=require('./controller');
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
  const controller=new Controller({allowed,log:line=>{output.appendLine(line);debugLines.push(line);if(debugLines.length>100)debugLines.shift();},onChange:state=>{if(panel)panel.webview.postMessage({type:'state',state});}});
  const report=()=>{if(panel)panel.webview.postMessage({type:'state',state:controller.chatSnapshot()});};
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
    panel.onDidDispose(()=>{panel=null;controller.interrupt();});
    panel.webview.onDidReceiveMessage(async m=>{
      try{
        if(!m||typeof m!=='object')return;
        if(m.type==='ready'){readyCount++;report();void controller.refreshRecovery();return;}
        if(m.type==='selectAgents')await selectAgents();
        else if(m.type==='run')await controller.run({prompt:m.prompt,model:m.model,mode:m.mode,images:m.images});
        else if(m.type==='cancel')controller.cancel();
        else if(m.type==='setMode')controller.setMode(m.mode);
        else if(m.type==='showDebug')output.show(true);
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
    'xrefkitDebugger.connectPmRuntime':()=>connect(true),
    'xrefkitDebugger.connectRuntime':()=>connect(false)
  };
  async function connect(pm){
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
        if(!allowed())throw Error('trusted_local_host_required');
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
    'xrefkitDebugger.enableSynthetic':async()=>{if(!testOrDevelopment)throw Error('development_only');await controller.connect(require('./synthetic')());open();report();}
  });
  for(const [name,fn]of Object.entries(commands))context.subscriptions.push(vscode.commands.registerCommand(name,fn));
  context.subscriptions.push(output,{dispose:()=>{controller.dispose();if(panel)panel.dispose();}});
  // Trusted composition-root integration only. Never reachable through webview messages.
  return {open,showDebugLog:()=>output.show(true),setRuntimeDiagnostic:d=>controller.diagnostic(d),
    snapshot:()=>controller.snapshot(),
    development:testOrDevelopment?{
      connectRuntime:config=>controller.connect(require('./runtime-adapter').create(require('./runtime-adapter').config(config),{allowed,isDirty,workspaceRootForTarget,log:line=>{output.appendLine(line);debugLines.push(line);if(debugLines.length>100)debugLines.shift();}})),
      controller,linkRun:config=>controller.linkRun(config),readMcp:(config,xid)=>controller.readMcp(config,xid),uiEvidence:()=>({readyCount,debugLines:[...debugLines]}),connectAdapter:a=>controller.connect(a),setAgents:bytes=>controller.setAgents(bytes)
    }:undefined};
}
module.exports={activate,html};
