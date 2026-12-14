'use strict';
const {randomBytes}=require('node:crypto');
const {executionView}=require('./execution-view');

function chatClient(){
  const api=acquireVsCodeApi();
  const el=id=>document.getElementById(id);
  const transcript=el('transcript'), prompt=el('prompt'), model=el('model'), mode=el('mode');
  const send=el('run'), stop=el('cancel'), preflight=el('preflight');
  const cards=new Map();
  const preview=el('image-preview'), imageStatus=el('image-status');
  let images=[], packingImages=false, imageMessage='';
  const retried=new Set();
  let state, pending=null, modelsKey='';
  const draft=api.getState()?.draft;
  if(typeof draft==='string')prompt.value=draft;
  const statuses={
    disconnected:'未接続',ready:'接続済み',running:'実行中',result_available:'応答を受信',
    run_reference_loading:'実行環境を確認中',run_reference_linked:'実行環境の確認済み',
    mcp_diagnostic_running:'MCPを確認中',mcp_reference_acquired:'MCP参照を取得',
    cancel_requested:'停止を要求しました。APIでの取消は未確認です',cancel_confirmed:'APIの取消を確認しました',
    cancel_recorded:'停止を記録しました。APIでの取消は未確認です',
    cancel_unconfirmed:'停止を要求しました。停止記録は未確認です',
    cancelled:'利用者の判断で停止しました',
    observation_interrupted:'取得を中断しました',held_adapter_error:'実行を保留しました',
    recovering:'保存した応答を取得中',recovery_available:'保存した応答を取得しました',
    recovery_already_delivered:'保存した応答は取得済み',recovery_held:'応答の取得を保留しました',
    held_invalid_result:'応答を確認できませんでした',held_capture_missing:'送信記録を確認できませんでした',
    held_capture_mismatch:'送信記録が一致しませんでした',
    held_permission_unconfigured:'この操作は実行範囲に含まれていません',
    comparison_effect_denied:'比較モードでは外部操作を行いません'
  };
  const errors={invalid_prompt:'メッセージを確認してください。',busy:'実行中の処理が完了するまでお待ちください。',
    runtime_session_prompt_too_large:'メッセージが上限を超えています。下書きを短くしてください。',
    unknown_model:'利用できるモデルを選択してください。',
    runtime_image_unavailable:'このモデルまたはモードでは画像を送信できません。画像は下書きに残しています。',
    runtime_image_invalid:'画像の形式を確認できませんでした。画像は下書きに残しています。',
    runtime_image_limit:'送信できる画像の枚数または容量を超えています。画像は下書きに残しています。',
    execution_decision_unavailable:'判断の受付状況が変わりました。実行管理の表示を確認してください。',
    disconnected:'Runtimeに接続してください。',agents_required:'AGENTS.mdを選択してください。',
    runtime_recovery_unavailable:'通常モードでRuntimeに接続してから取得してください。'};
  const providerReasons={
    runtime_workspace_environment_failed:'実行環境を確認できませんでした。作業フォルダーと接続設定を確認してください。',
    runtime_workspace_command_failed:'コマンドの結果を確認できません。再実行前に実行中の処理と作業フォルダーを確認してください。',
    runtime_pm_unavailable:'XRefKit MCPのPM資料を取得できません。MCP用Python、接続先と資料の版を確認して再接続してください。',
    runtime_workspace_git_failed:'ローカルGit参照に失敗しました。選択フォルダーの対象パスと履歴を確認してください。GitHubの検索とは別の操作です。',
    runtime_workspace_read_failed:'ファイル読取に失敗しました。再実行前に対象パスとファイルの状態を確認してください。',
    runtime_workspace_list_failed:'一覧を取得できませんでした。選択したフォルダーと対象パスを確認してください。',
    runtime_workspace_search_failed:'検索を完了できませんでした。検索語と対象フォルダーを確認してください。',
    runtime_workspace_edit_failed:'編集の処理が中断しました。再実行前にファイルの内容と差分を確認してください。',
    runtime_workspace_test_failed:'登録テストの処理が中断しました。再実行前にテストの状態と出力を確認してください。',
    runtime_agent_failed:'Runtimeとの処理が中断しました。実行ツリーで最後の処理を確認し、再実行前に操作結果を確認してください。',
    runtime_agent_config_invalid:'接続設定が変わったか読み込めません。APIには未送信です。Runtimeに再接続してから再送してください。',
    runtime_provider_rate_limited:'APIのレート制限に達しました。',
    runtime_provider_slow_down:'APIから送信頻度を下げるよう通知されました。',
    runtime_provider_quota:'APIの利用枠または残高を確認してください。',
    runtime_provider_rate_limit_unknown:'APIから429を受信しました。原因は未確定です。',
    runtime_provider_overloaded:'APIが一時的に過負荷です。',
    runtime_provider_server_error:'APIでサーバーエラーが発生しました。',
    runtime_provider_invalid_request:'APIはリクエストの形式を受け付けませんでした。',
    runtime_provider_authentication:'APIの認証を確認してください。',
    runtime_provider_permission:'APIの実行権限を確認してください。',
    runtime_provider_response_unavailable:'保存した応答をAPIから取得できませんでした。',
    runtime_provider_http_error:'APIからHTTPエラーを受信しました。',
    runtime_provider_outcome_unconfirmed:'送信成否を照合中です。対象のリクエストと費用予約を保持しています。',
    runtime_provider_incomplete:'APIの応答が途中で終了しました。',
    runtime_provider_failed:'APIの応答は失敗で終了しました。',
    runtime_provider_refusal:'モデルが応答を拒否しました。',
    runtime_provider_cancelled:'APIの取消を確認しました。',
    runtime_recovery_pending:'ローカル取得を中断しました。',
    review_decision_stopped:'利用者が終了を選びました。',
    runtime_observation_interrupted:'ローカル取得を中断しました。',
    runtime_workspace_origin_unverified:'開いている作業ツリーと対象を確認できませんでした。',
    response_unconfirmed:'APIが返す応答IDは未確認です。送信記録を照合してください。',
    owner_or_binding_unverified:'現在の実行範囲に一致する復旧記録を確認できませんでした。',
    retrieval_unconfirmed:'保存した応答の状態は未確認です。'
  };
  const providerPhases={queued:'APIで待機中',in_progress:'APIで処理中',
    completed:'APIの生成完了',failed:'APIの生成失敗',incomplete:'APIの生成は未完了',cancelled:'APIの生成を取消済み'};
  const actionLabels={read_workspace_file:'ファイル参照',apply_workspace_edits:'差分適用',
    run_workspace_test:'テスト'};
  const actionOutcomes={applied_unverified:'適用済み・未検証',passed:'合格',failed:'失敗',
    timeout:'時間切れ',unavailable:'実行できませんでした'};
  function make(tag,cls,text){
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    if(text!==undefined)node.textContent=text;
    return node;
  }
  const execution=executionView({el,make,post:message=>api.postMessage(message),
    describeReason:reason=>providerReasons[reason]||reason});
  const saveDraft=()=>api.setState({draft:prompt.value});
  const promptBytes=text=>new TextEncoder().encode(text).byteLength;
  const attachmentLimit=runMode=>runMode==='normal'?state?.attachmentMaxBytes:null;
  const sendLimit=runMode=>attachmentLimit(runMode)??state?.maxPromptBytes;
  function oversized(text,runMode){const limit=sendLimit(runMode);return Number.isSafeInteger(limit)&&promptBytes(text)>limit;}
  const imageMessages={
    image_unavailable:'画像を貼り付けるには、対応Runtimeに接続し、通常モードと対応モデルを選んでください。',
    image_busy:'画像の処理が終わってから、もう一度貼り付けてください。',
    image_count:'画像は指定された枚数まで添付できます。',
    image_invalid:'画像を読み込めませんでした。',
    image_limit:'画像の容量が上限を超えています。'
  };
  function imagePolicy(){
    const policy=state?.imageInput;
    if((mode.value!=='normal'&&!(mode.value==='comparison'&&model.value==='azure-openai'))||!policy||model.value!==policy.model||
       !state.models.some(entry=>entry.id===policy.model)||
       !Number.isSafeInteger(policy.maxCount)||policy.maxCount<1||policy.maxCount>3||
       !Number.isSafeInteger(policy.maxBytes)||policy.maxBytes<1||
       !Number.isSafeInteger(policy.maxSide)||policy.maxSide<1||policy.maxSide>1024)return null;
    return policy;
  }
  const totalImageBytes=entries=>entries.reduce((total,image)=>total+image.bytes,0);
  function renderImageDraft(){
    preview.hidden=images.length===0;
    preview.replaceChildren(...images.map((image,index)=>{
      const item=make('li','image-draft');
      const thumbnail=make('img','');
      thumbnail.src='data:'+image.mediaType+';base64,'+image.data;
      thumbnail.alt='貼り付け画像 '+(index+1);
      const remove=make('button','image-remove','削除');
      remove.type='button';
      remove.setAttribute('aria-label','貼り付け画像 '+(index+1)+' を削除');
      remove.addEventListener('click',()=>{
        images=images.filter(entry=>entry!==image);
        imageMessage='';
        renderImageDraft();
        controls();
        prompt.focus();
      });
      item.append(thumbnail,remove);
      return item;
    }));
  }
  function insertPasteText(text){
    if(!text)return;
    const start=prompt.selectionStart, end=prompt.selectionEnd;
    const available=prompt.maxLength<0?text.length:Math.max(0,prompt.maxLength-(prompt.value.length-end+start));
    prompt.setRangeText(text.slice(0,available),start,end,'end');
    saveDraft();
  }
  async function pasteImages(event){
    const data=event.clipboardData;
    if(!data)return;
    const imageItems=Array.from(data.items||[]).filter(item=>item.kind==='file'&&item.type.startsWith('image/'));
    const files=imageItems.length?imageItems.map(item=>item.getAsFile()):
      Array.from(data.files||[]).filter(file=>file.type.startsWith('image/'));
    if(!files.length)return;
    event.preventDefault();
    insertPasteText(data.getData('text/plain'));
    const policy=imagePolicy();
    if(!policy||packingImages||pending!==null||images.length+files.length>policy.maxCount){
      const code=!policy?'image_unavailable':packingImages||pending!==null?'image_busy':'image_count';
      imageMessage=imageMessages[code];
      controls();
      return;
    }
    packingImages=true;
    imageMessage='画像を処理しています…';
    controls();
    try{
      const normalized=[];
      for(const file of files){
        const remaining=policy.maxBytes-totalImageBytes(images)-totalImageBytes(normalized);
        normalized.push(await normalizeClipboardImage(file,policy.maxSide,remaining));
      }
      const current=imagePolicy();
      if(!current)throw Error('image_unavailable');
      if(images.length+normalized.length>current.maxCount)throw Error('image_count');
      if(totalImageBytes(images)+totalImageBytes(normalized)>current.maxBytes)throw Error('image_limit');
      images=[...images,...normalized];
      imageMessage='';
      renderImageDraft();
    }catch(error){
      imageMessage=imageMessages[error?.message]||imageMessages.image_invalid;
    }finally{
      packingImages=false;
      controls();
    }
  }
  function retryCandidate(){
    const turn=state?.turns[state.turns.length-1];
    if(turn?.status==='comparison_effect_denied'&&!turn.images?.length&&!retried.has(turn.requestId)&&
       (state.selectedContext||state.agents)&&state.models.some(entry=>entry.id===turn.model)&&!oversized(turn.prompt,'normal'))return turn;
  }
  function controls(){
    const busy=Boolean(state?.busy||pending!==null);
    const limit=state?.maxPromptBytes;
    const bytes=Number.isSafeInteger(limit)?promptBytes(prompt.value):null;
    const maxFile=attachmentLimit(mode.value);
    const overflow=bytes!==null&&bytes>(maxFile??limit);
    const asFile=bytes!==null&&bytes>limit&&!overflow;
    const connected=Boolean(state?.models.length);
    const hasModel=state?.models.some(entry=>entry.id===model.value);
    const hasContext=state?.selectedContext||state?.agents;
    const policy=imagePolicy();
    const imageBlocked=images.length>0&&(!policy||images.length>policy.maxCount||totalImageBytes(images)>policy.maxBytes);
    send.disabled=busy||packingImages||!connected||!hasModel||!hasContext||
      (!prompt.value.trim()&&images.length===0)||overflow||imageBlocked;
    imageStatus.textContent=[imageMessage,images.length?`添付画像 ${images.length}枚`:null,
      imageBlocked?'画像を送るには対応モデルと通常モードを選び、上限内に収めてください。':null].filter(Boolean).join(' · ');
    const check=[bytes!==null?`送信前チェック: ${bytes} / ${asFile||overflow&&maxFile?maxFile:limit} バイト（UTF-8）`:null,
      !connected?'Runtimeに接続すると送信できます。':!hasModel?'利用できるモデルを選択してください。':
      !hasContext?'AGENTS.md を選択してください。':overflow?'上限を超えています。下書きを短くしてください。':
        asFile?'送信時にUTF-8ファイルとして取り込みます。':null
    ].filter(Boolean).join(' · ');
    preflight.textContent=check;
    preflight.classList.toggle('overflow',overflow);
    prompt.setAttribute('aria-invalid',String(overflow));
    send.textContent=asFile?'ファイルとして送信':'送信';
    stop.hidden=!state?.busy;
    stop.disabled=!state?.busy;
    for(const control of [model,mode,el('agents'),el('connect')])control.disabled=busy;
    el('connectPm').disabled=busy||mode.value==='comparison';
    el('linkCore').hidden=!state?.canLinkCore||busy||mode.value!=='normal';
    el('linkCore').textContent=state?.coreArmed?'Core計画との連携を取り消す':'Core計画と連携';
    const recover=el('recover');
    recover.hidden=!state?.recoveryCandidate||mode.value==='comparison';
    recover.disabled=busy||recover.hidden;
    const candidate=retryCandidate();
    for(const [id,card] of cards){
      card.retry.hidden=id!==candidate?.requestId;
      card.retry.disabled=busy||card.retry.hidden;
    }
  }
  function startRun(text,modelId,runMode,isRetry=false){
    const selectedImages=isRetry?[]:images.slice();
    pending={turnCount:state.turns.length,text,isRetry,images:selectedImages,
      attachment:Number.isSafeInteger(attachmentLimit(runMode))&&promptBytes(text)>state.maxPromptBytes};
    el('error').textContent='';
    controls();
    const message={type:'run',prompt:text,model:modelId,mode:runMode};
    if(selectedImages.length)message.images=selectedImages.map(({mediaType,data})=>({mediaType,data}));
    api.postMessage(message);
  }
  function submit(){
    if(send.disabled)return;
    startRun(prompt.value,model.value,mode.value);
  }
  function retryTurn(id){
    const turn=retryCandidate();
    if(!turn||turn.requestId!==id||state.busy||pending!==null)return;
    retried.add(id);
    mode.value='normal';
    startRun(turn.prompt,turn.model,'normal',true);
  }
  el('composer').addEventListener('submit',event=>{event.preventDefault();submit();});
  prompt.addEventListener('input',()=>{saveDraft();controls();});
  prompt.addEventListener('paste',pasteImages);
  prompt.addEventListener('keydown',event=>{
    if(event.key==='Enter'&&!event.shiftKey&&(!event.ctrlKey||mode.value==='normal')&&!event.metaKey&&!event.altKey&&
       !event.isComposing&&event.keyCode!==229){event.preventDefault();submit();}
  });
  mode.addEventListener('change',()=>api.postMessage({type:'setMode',mode:mode.value}));
  model.addEventListener('change',controls);
  for(const [id,type] of [['agents','selectAgents'],['debug','showDebug'],['connect','connectRuntime'],['connectPm','connectPmRuntime'],['linkCore','linkCore'],['cancel','cancel']])
    el(id).addEventListener('click',()=>api.postMessage({type}));
  el('recover').addEventListener('click',()=>{
    if(!el('recover').disabled)api.postMessage({type:'recoverRuntime'});
  });

  function turnSummary(capture, receipt, actions, status, local=[]){
    const accepted=capture?.contextAcceptance;
    const skill=accepted?.skill||receipt?.skillId||capture?.contextTrace?.skill||capture?.contextSelection?.skill;
    const xids=Array.isArray(capture?.contextSteps)?capture.contextSteps
      .filter(step=>step.name==='get_document_by_xid'&&step.status==='ok').map(step=>step.xid)
      :Array.isArray(accepted?.documents)?accepted.documents.map(doc=>doc.xid):null;
    const edits=new Map(), tests=[];
    for(const [index,action] of actions.entries()){
      if(!action.path||!action.sha256)continue;
      if(action.name==='apply_workspace_edits'&&action.status==='ok'&&action.outcome==='applied_unverified')
        edits.set(action.path,{sha256:action.sha256,index});
      if(action.name==='run_workspace_test'&&['passed','failed','timeout','unavailable'].includes(action.outcome))
        tests.push({...action,index});
    }
    const resultLabel=test=>test?`${actionOutcomes[test.outcome]}（版 ${test.sha256.slice(0,12)}）`:'同じ版のテスト結果なし';
    const results=edits.size?[...edits].map(([path,edit])=>{
      const latest=tests.findLast(test=>test.path===path&&test.sha256===edit.sha256&&test.index>edit.index);
      return `${path}: ${resultLabel(latest)}`;
    }):tests.length?[resultLabel(tests.at(-1))]:[];
    return [
      ['Skill',skill??(status==='running'?'選択を確認中':'選択記録なし')],
      ['API受理済みのXID',xids?xids.join('、')||'なし':'受理記録なし'],
      ...(local.length?local.map(op=>op.name==='run_command'
        ?['コマンド '+op.executable,op.unverified?'停止・結果未確認。再実行前に状態を確認してください。':op.exitCode===null?'未起動。実行ファイルとPATHを確認してください。':'終了コード '+op.exitCode]
        :op.unverified
        ?(op.name==='apply_workspace_edits'
          ?['ファイル置換済み・結果未確認',op.path+'（再編集前に内容を確認してください）']
          :['テスト起動済み・結果未確認',op.testId+'（再実行前に状態を確認してください）'])
        :op.name==='apply_workspace_edits'
        ?['ローカルで変更済み',op.path+'（版 '+op.sha256.slice(0,12)+'）']
        :['登録テスト '+op.testId,(op.exitCode===0?'成功':'失敗')+'（終了コード '+op.exitCode+'、対象版は未確認）'])
        :[['変更ファイル',[...edits.keys()].join('、')||'変更記録なし']]),
      ...(local.length?[]:[['テスト（記録された同一版）',results.join(' / ')||'テスト記録なし']])
    ].map(([label,value])=>`${label}：${value}`);
  }

  function renderTurns(follow){
    follow||=transcript.scrollHeight-transcript.clientHeight-transcript.scrollTop<65;
    const ids=new Set(state.turns.map(turn=>turn.requestId));
    for(const [id,card] of cards){
      if(!ids.has(id)){card.row.remove();cards.delete(id);}
    }
    const captures=new Map(state.captures.map(c=>[c.requestId,c]));
    const receipts=new Map((state.sessionTurns||[]).map(turn=>[turn.requestId,turn]));
    for(const turn of state.turns){
      let card=cards.get(turn.requestId);
      if(!card){
        const row=make('article','turn');
        const user=make('section','message user');
        const userText=make('div','text',turn.prompt);
        const userAttachment=make('details','user-attachment');
        const attachmentLabel=make('summary','');
        userAttachment.hidden=true;
        userAttachment.append(attachmentLabel,make('div','text',turn.prompt));
        const userImages=make('p','sent-images');
        userImages.hidden=true;
        user.append(make('h2','author','あなた'),userText,userAttachment,userImages);
        const assistant=make('section','message assistant');
        const answer=make('div','text');
        answer.setAttribute('role','status');
        const hostStatus=make('p','work-status');
        hostStatus.setAttribute('role','status');
        const actions=make('ul','workspace-actions');
        actions.setAttribute('aria-label','VS Codeで実行した操作');
        const workStatus=make('p','work-status');
        workStatus.setAttribute('role','status');
        workStatus.hidden=true;
        const overview=make('ul','turn-summary');
        overview.setAttribute('aria-label','ターンの要約');
        const details=make('details','turn-details');
        const metadata=make('pre','metadata');
        details.append(make('summary','','実行記録'),metadata);
        const retry=make('button','','通常モードで再実行');
        retry.type='button';
        retry.hidden=true;
        const id=turn.requestId;
        retry.addEventListener('click',()=>retryTurn(id));
        const inspection=make('p','inspection-counts');
        inspection.setAttribute('role','status');
        assistant.append(inspection,make('h2','author',turn.model),answer,hostStatus,overview,actions,workStatus,retry,details);
        row.append(user,assistant);
        transcript.append(row);
        card={row,inspection,answer,hostStatus,overview,actions,workStatus,metadata,retry,userText,userAttachment,attachmentLabel,userImages};
        cards.set(turn.requestId,card);
      }
      const provider=turn.provider;
      const providerPhase=providerPhases[provider?.providerStatus]||
        (turn.status==='running'&&provider?.submitting?'APIに送信中':null);
      const obsoleteRecoveryReason=turn.recoveryStatus&&
        ['runtime_recovery_pending','runtime_observation_interrupted'].includes(turn.reason);
      const originStatus=turn.recoveryStatus&&
        (obsoleteRecoveryReason||turn.status==='observation_interrupted')
        ? (turn.recoveryStatus==='recovered'?'保存した応答を取得しました':'保存した応答は取得済み')+
          ' · 作業の完了は未確認'
        : statuses[turn.status]||turn.status;
      const hostValue=[originStatus,providerPhase,obsoleteRecoveryReason?null:providerReasons[turn.reason]||turn.reason,
        provider?.refusal,provider?.reason&&provider.reason!==turn.reason&&
        !(turn.recoveryStatus&&['runtime_recovery_pending','runtime_observation_interrupted'].includes(provider.reason))
          ?provider.reason:null].filter(Boolean).join('\n');
      const value=turn.text||(turn.status==='result_available'?'空の応答':hostValue);
      const counts=turn.inspectionCounts;
      card.inspection.hidden=!counts;
      card.inspection.textContent=counts?
        'Runtime集計　調査した候補 '+counts.total+'件　検出 '+counts.available+'件　未検出 '+counts.unavailable+'件'+
        '（重複を除き、最後の確認結果を使用）':'';
      if(card.answer.textContent!==value)card.answer.textContent=value;
      card.answer.classList.toggle('pending',!turn.text&&turn.status!=='result_available');
      card.hostStatus.hidden=!turn.text||(turn.status==='result_available'&&!providerPhase);
      card.hostStatus.textContent=card.hostStatus.hidden?'':hostValue;
      const actions=turn.workspaceActions||[];
      card.actions.hidden=actions.length===0;
      if(card.actions.children.length!==actions.length){
        card.actions.replaceChildren(...actions.map(action=>make('li','',[
          actionLabels[action.name],actionOutcomes[action.outcome]||(action.status==='ok'?'完了':'実行できませんでした'),
          action.path,action.code
        ].filter(Boolean).join(' · '))));
      }
      const work=turn.workOutcome;
      card.workStatus.hidden=!work;
      if(work){
        const label={generated:'差分を受領・適用前検証中',applied_unverified:'差分適用済み・テスト未確認',
          verified:'差分を適用・テスト合格',held:'差分の適用を保留'}[work.status];
        card.workStatus.textContent=['ハーネス',label,work.checkerResult,work.reason].filter(Boolean).join(' · ');
      }
      const capture=captures.get(turn.requestId), receipt=receipts.get(turn.requestId);
      if(capture?.attachment){
        card.userText.hidden=true;
        card.userAttachment.hidden=false;
        card.attachmentLabel.textContent=`取り込んだ入力 · ${capture.attachment.bytes} バイト`;
      }
      const sentImages=Array.isArray(turn.images)?turn.images:[];
      card.userImages.hidden=sentImages.length===0;
      card.userImages.textContent=sentImages.length?`添付画像 ${sentImages.length}枚`:'';
      const summary=turnSummary(capture,receipt,actions,turn.status,turn.localOperations);
      if(card.summaryKey!==summary.join('\n')){
        card.summaryKey=summary.join('\n');
        card.overview.replaceChildren(...summary.map(value=>make('li','',value)));
      }
      const lines=['要求 '+turn.requestId];
      if(sentImages.length)lines.push('添付画像',JSON.stringify(sentImages.map(({mediaType,bytes,sha256})=>({mediaType,bytes,sha256})),null,2));
      if(receipt)lines.push('Skill '+receipt.skillId,'子Run '+receipt.childId);
      if(work?.afterSha256)lines.push('作業結果 SHA-256 '+work.afterSha256);
      if(provider){
        const {refusal,...trace}=provider;
        if(Object.keys(trace).length)lines.push('APIの状態',JSON.stringify(trace,null,2));
      }
      if(actions.length)lines.push('VS Codeで実行した操作',JSON.stringify(actions,null,2));
      if(capture){
        lines.push('入力準備 '+capture.preparedSha256,'Runtime受領 '+(capture.sentSha256||'未確認'));
        if(capture.attachment)lines.push('入力ファイル',JSON.stringify(capture.attachment,null,2));
        if(capture.contextSelection)lines.push('選択されたSkill',JSON.stringify(capture.contextSelection,null,2));
        if(capture.contextAcceptance)lines.push('実APIが受理したSkill・XID',JSON.stringify(capture.contextAcceptance,null,2));
        if(capture.contextSteps?.length)lines.push('実APIが受理したSkill・XIDの往復',JSON.stringify(capture.contextSteps,null,2));
        if(capture.contextTrace)lines.push('実APIに投入したSkill・XID',JSON.stringify(capture.contextTrace,null,2));
      }
      card.metadata.textContent=lines.join('\n');
    }
    el('empty').hidden=state.turns.length>0;
    const recovery=state.lastRecovered||state.recovery, attempt=state.recovery;
    el('recovery').hidden=!recovery;
    el('recovery-status').textContent=recovery
      ? [recovery.status==='recovered'?'保存した応答':recovery.status==='already_delivered'?'保存した応答は取得済み':'取得を保留',
         recovery.responseId,recovery.clientRequestId,recovery.xRequestId,
         providerReasons[recovery.reason]||recovery.reason].filter(Boolean).join(' · ')
      : '';
    el('recovery-text').textContent=recovery?.text||'';
    const accepted=recovery?.contextAcceptance;
    el('recovery-context').hidden=!accepted;
    el('recovery-context-metadata').textContent=accepted?JSON.stringify(accepted,null,2):'';
    const recoveryAttempt=attempt&&state.lastRecovered&&attempt.status!=='recovered'?attempt:null;
    el('recovery-attempt').textContent=recoveryAttempt?[
      recoveryAttempt.status==='already_delivered'?'最後の取得操作：取得済み':'最後の取得操作：保留',
      recoveryAttempt.responseId,providerReasons[recoveryAttempt.reason]||recoveryAttempt.reason
    ].filter(Boolean).join(' · '):'';
    if(follow)transcript.scrollTop=transcript.scrollHeight;
  }
  function renderDiagnostics(){
    const {linkedRun,sessionEvidence,sessionTurns,workOutcome,reviewOutcome,diagnostic,reviewCheckpoint}=state;
    const lines=[];
    if(linkedRun)lines.push('実行環境 '+linkedRun.skillId+' / '+linkedRun.runId);
    if(sessionEvidence)lines.push('MCP '+sessionEvidence.protocols.join(', ')+' / 完了ターン '+sessionTurns.length);
    if(workOutcome)lines.push('作業 '+workOutcome.status+' / '+workOutcome.requestId,workOutcome.afterSha256);
    if(reviewOutcome)lines.push('レビュー '+reviewOutcome.status+' / '+reviewOutcome.completed+'/'+reviewOutcome.total+' / '+reviewOutcome.requestId,
      reviewOutcome.context&&JSON.stringify(reviewOutcome.context),reviewOutcome.trialEffect&&JSON.stringify(reviewOutcome.trialEffect));
    if(diagnostic)lines.push(JSON.stringify(diagnostic));
    if(reviewCheckpoint)lines.push(reviewCheckpoint);
    el('diagnostic').textContent=lines.filter(Boolean).join('\n');
  }

  window.addEventListener('message',({data:message})=>{
    if(message.type==='error'){
      pending=null;
      execution.reportError();
      el('error').textContent=errors[message.code]||message.code;
      controls();
      return;
    }
    if(message.type!=='state')return;
    state=message.state;
    const accepted=pending!==null&&state.turns.length>pending.turnCount;
    if(accepted){
      const turn=state.turns[pending.turnCount];
      const capture=state.captures.find(entry=>entry.requestId===turn?.requestId);
      const imagesAccepted=!pending.images.length||
        turn?.images?.length===pending.images.length&&pending.images.every((image,index)=>
          turn.images[index]?.mediaType===image.mediaType&&turn.images[index]?.bytes===image.bytes);
      if(imagesAccepted&&(!pending.attachment||capture?.attachment)){
        if(!pending.isRetry&&prompt.value===pending.text){prompt.value='';saveDraft();}
        if(pending.images.length){
          images=images.filter(image=>!pending.images.includes(image));
          imageMessage='';
          renderImageDraft();
        }
        pending=null;
      } else if(!state.busy) pending=null;
    }
    if(pending?.isRetry)mode.value='normal';
    else if(state.mode)mode.value=state.mode;
    const nextModelsKey=JSON.stringify(state.models);
    if(nextModelsKey!==modelsKey){
      modelsKey=nextModelsKey;
      const previous=model.value;
      model.replaceChildren(...state.models.map(entry=>{
        const option=make('option','',entry.label);
        option.value=entry.id;
        return option;
      }));
      if(state.models.some(entry=>entry.id===previous))model.value=previous;
    }
    const connected=state.models.length>0;
    const waiting=state.status==='running'&&state.executions?.at(-1)?.nodes.some(n=>n.state==='AwaitingDecision');
    el('status').textContent=waiting?'利用者の判断待ち':statuses[state.status]||state.status;
    el('status').classList.toggle('connected',connected);
    el('connect').hidden=connected;
    el('agents').hidden=!connected||state.selectedContext;
    el('agents').textContent=state.agents?'AGENTS.md を変更':'AGENTS.md を選択';
    el('retention').hidden=!connected;
    if(model.value==='azure-openai')el('retention').textContent=mode.value==='comparison'
      ?'比較では入力と添付画像だけをAzure OpenAIに送信します。作業フォルダーは操作しません。'
      :'入力と添付画像をAzure OpenAIに送信します。作業フォルダーの操作結果は送信前に確認します。';
    renderTurns(accepted);
    renderDiagnostics();
    execution.render(state.executions??[],{showStop:state.busy&&state.status!=='recovering',
      stopRequested:state.status==='cancel_requested'});
    controls();
  });
  controls();
  api.postMessage({type:'ready'});
}

async function normalizeClipboardImage(file,maxSide,maxBytes){
  // Clipboard contents are untrusted. Restrict parsing to local raster formats.
  if(!file||!/^image\/(png|jpeg|webp|gif|bmp|x-ms-bmp|avif)$/.test(file.type)||file.size===0)throw Error('image_invalid');
  if(file.size>16*1024*1024||maxBytes<1)throw Error('image_limit');
  const bitmap=await createImageBitmap(file);
  try{
    if(!bitmap.width||!bitmap.height)throw Error('image_invalid');
    const longest=Math.max(bitmap.width,bitmap.height);
    const initialSide=Math.min(longest,maxSide);
    const canvas=document.createElement('canvas');
    function draw(side,flatten){
      canvas.width=Math.max(1,Math.round(bitmap.width*side/longest));
      canvas.height=Math.max(1,Math.round(bitmap.height*side/longest));
      const context=canvas.getContext('2d');
      if(!context)throw Error('image_invalid');
      if(flatten){
        context.fillStyle='#fff';
        context.fillRect(0,0,canvas.width,canvas.height);
      }
      context.drawImage(bitmap,0,0,canvas.width,canvas.height);
    }
    async function encode(type,quality){
      const blob=await new Promise(resolve=>canvas.toBlob(resolve,type,quality));
      if(!blob||blob.type!==type||!blob.size)throw Error('image_invalid');
      return blob;
    }
    let normalized;
    if(file.type!=='image/jpeg'){
      draw(initialSide,false);
      const png=await encode('image/png');
      if(png.size<=maxBytes)normalized=png;
    }
    if(!normalized){
      // Preserve dimensions while reducing quality. Only then try smaller sizes.
      // Keep the search bounded and never shrink the long edge below 256 px.
      const minimumSide=Math.min(initialSide,256);
      const sides=new Set([1,0.8,0.65,0.5,0.38,0.25].map(
        factor=>Math.max(minimumSide,Math.round(initialSide*factor))));
      jpeg: for(const side of sides){
        draw(side,true);
        for(const quality of [0.9,0.72,0.55]){
          const blob=await encode('image/jpeg',quality);
          if(blob.size<=maxBytes){normalized=blob;break jpeg;}
        }
      }
    }
    if(!normalized)throw Error('image_limit');
    const mediaType=normalized.type;
    const url=await new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result);
      reader.onerror=()=>reject(Error('image_invalid'));
      reader.readAsDataURL(normalized);
    });
    const prefix='data:'+mediaType+';base64,';
    if(typeof url!=='string'||!url.startsWith(prefix))throw Error('image_invalid');
    return {mediaType,data:url.slice(prefix.length),bytes:normalized.size};
  }finally{
    bitmap.close();
  }
}

function html(){
  const nonce=randomBytes(24).toString('hex');
  return `<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}'; img-src data:; script-src 'nonce-${nonce}';">
<style nonce="${nonce}">
*{box-sizing:border-box}
html,body{margin:0;height:100%}
[hidden]{display:none!important}
body{font:var(--vscode-font-size)/1.55 var(--vscode-font-family);color:var(--vscode-foreground);background:var(--vscode-editor-background)}
main{height:100%;max-width:1560px;margin:auto;display:grid;grid-template-rows:auto minmax(0,1fr) auto}
header,footer{padding:12px clamp(12px,3vw,28px)}
header{border-bottom:1px solid var(--vscode-panel-border);display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}
h1{font-size:16px}h1,h2,p{margin:0}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.status,.author,.pending,#empty,summary,small{color:var(--vscode-descriptionForeground)}
.status::before{content:'';display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:6px;background:currentColor}
.status.connected::before{background:var(--vscode-testing-iconPassed,var(--vscode-descriptionForeground))}
#transcript{min-height:0;overflow:auto;padding:16px clamp(12px,3vw,28px) 24px}
.workspace-layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(300px,36%);min-height:0}
#execution-panel{border-left:1px solid var(--vscode-panel-border);overflow:auto;min-height:0;padding:14px 16px 20px}
#execution-panel h2{font-size:14px}
#execution-panel h3{margin:8px 0 4px;font-size:12px}
.exec-top{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:0 0 10px}
.exec-top select{max-width:58%}
.exec-state-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0 0 9px}
.exec-state-row .exec-badge{margin-right:auto}
.exec-badge{font-size:.87em;font-weight:600;white-space:nowrap}
.exec-badge.Running,.exec-badge.Completed{color:var(--vscode-testing-iconPassed,var(--vscode-foreground))}
.exec-badge.Failed{color:var(--vscode-errorForeground)}
.exec-badge.Waiting,.exec-badge.AwaitingDecision,.exec-badge.Paused{color:var(--vscode-editorWarning-foreground,var(--vscode-foreground))}
.exec-fields{margin:0;display:grid;grid-template-columns:minmax(90px,39%) minmax(0,1fr);gap:3px 10px}
.exec-fields dt{color:var(--vscode-descriptionForeground)}
.exec-fields dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.exec-section{border-top:1px solid var(--vscode-panel-border);padding-top:9px;margin-top:11px}
.exec-section>summary{font-weight:600;color:var(--vscode-foreground)}
.exec-decision{margin-top:11px;padding:8px 10px;border:1px solid var(--vscode-editorWarning-foreground,var(--vscode-panel-border));border-radius:4px}
.exec-decision .row{margin-top:7px}
.exec-tree,.exec-children,.timeline-rows{list-style:none;margin:6px 0;padding:0}
.exec-children{margin-left:7px;padding-left:10px;border-left:1px solid var(--vscode-panel-border)}
.exec-node{margin:4px 0}
.exec-node-line{display:flex;align-items:center;justify-content:space-between;gap:8px}
.exec-node-link{background:transparent;border-color:transparent;padding:2px 4px;overflow-wrap:anywhere;text-align:left}
.exec-node-link[aria-pressed="true"]{border-color:var(--vscode-focusBorder);color:var(--vscode-textLink-foreground)}
.exec-branch>summary{padding-left:5px;font-size:.87em}
.exec-events{font-size:.88em;margin:4px 0;padding:0 0 0 20px;overflow-wrap:anywhere}
.timeline-row{display:grid;grid-template-columns:minmax(90px,39%) minmax(0,1fr);gap:8px;align-items:center;margin:4px 0}
.timeline-label{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.timeline-track{display:grid;grid-template-columns:repeat(50,minmax(0,1fr));background:var(--vscode-editorWidget-background);min-height:10px;border-radius:2px}
.timeline-bar{grid-row:1;background:var(--vscode-charts-blue,var(--vscode-textLink-foreground));border-radius:2px;min-width:2px}
.timeline-bar.Waiting,.timeline-bar.AwaitingDecision,.timeline-bar.Paused{background:var(--vscode-charts-yellow,var(--vscode-editorWarning-foreground))}
.timeline-bar.Failed{background:var(--vscode-charts-red,var(--vscode-errorForeground))}
.timeline-bar.Completed{background:var(--vscode-charts-green,var(--vscode-testing-iconPassed))}
.timeline-bar.Unknown,.timeline-bar.Pending,.timeline-bar.Cancelled{background:var(--vscode-descriptionForeground)}
@media(max-width:740px){.workspace-layout{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(120px,43%) minmax(0,1fr)}#execution-panel{grid-row:1;border-left:0;border-bottom:1px solid var(--vscode-panel-border)}}
.turn{display:grid;gap:13px;margin-bottom:22px}
.message{min-width:0;max-width:100%;padding:9px 13px}
.user{justify-self:end;width:fit-content;max-width:90%;border-radius:8px;background:var(--vscode-editorWidget-background);border:1px solid var(--vscode-widget-border,var(--vscode-panel-border))}
.assistant{border-left:2px solid var(--vscode-textLink-foreground)}
.author{font-size:.86em;margin-bottom:4px}
.text,.metadata{white-space:pre-wrap;overflow-wrap:anywhere}
.work-status{margin:8px 0 0;color:var(--vscode-descriptionForeground);overflow-wrap:anywhere}
.workspace-actions{margin:8px 0 0;padding-left:20px;color:var(--vscode-descriptionForeground);overflow-wrap:anywhere}
.turn-summary{margin:8px 0 0;padding:7px 10px;list-style:none;border-left:1px solid var(--vscode-panel-border);overflow-wrap:anywhere}
.turn-details{margin-top:8px}
summary{cursor:pointer}
.metadata{margin:5px 0;padding:7px;background:var(--vscode-textCodeBlock-background);font:var(--vscode-editor-font-size,12px) var(--vscode-editor-font-family,monospace)}
footer{border-top:1px solid var(--vscode-panel-border)}
textarea,select,button{font:inherit;color:var(--vscode-input-foreground);background:var(--vscode-input-background);border:1px solid var(--vscode-input-border,var(--vscode-panel-border));border-radius:4px}
textarea{width:100%;display:block;min-height:56px;max-height:35vh;padding:8px;resize:vertical}
#image-preview{display:flex;flex-wrap:wrap;gap:8px;list-style:none;padding:0;margin:6px 0}
.image-draft{display:flex;gap:4px;align-items:flex-end}
.image-draft img{width:64px;height:48px;object-fit:contain;background:var(--vscode-editor-background);border:1px solid var(--vscode-panel-border);border-radius:4px}
.image-remove{padding:2px 5px}
#image-status:not(:empty){display:block;margin:4px 0;color:var(--vscode-descriptionForeground)}
.sent-images{margin:4px 0 0;color:var(--vscode-descriptionForeground)}
select,button{padding:4px 8px}button{cursor:pointer}button:disabled{opacity:.55;cursor:default}
:focus-visible{outline:1px solid var(--vscode-focusBorder);outline-offset:2px}
.inspection-counts{border-left:3px solid var(--vscode-focusBorder);padding:6px 10px;margin:0 0 8px;font-weight:600}
#run{color:var(--vscode-button-foreground);background:var(--vscode-button-background)}
#run:hover:not(:disabled){background:var(--vscode-button-hoverBackground)}
.composer-controls{justify-content:space-between;margin-top:7px}
#error:not(:empty){color:var(--vscode-errorForeground);margin-top:4px}
#preflight.overflow{color:var(--vscode-errorForeground)}
small{display:block;margin-top:5px}
</style></head><body><main>
<header>
 <div class="row"><h1>XRefKit チャット</h1><span id="status" class="status" role="status">未接続</span></div>
 <div class="row">
  <button id="connect" type="button">Runtimeに接続</button>
  <button id="connectPm" type="button" title="通常モードで進捗調整の公開スキルと引継ぎ資料を利用">XRefKit MCPに接続</button>
  <button id="linkCore" type="button" hidden>Core計画と連携</button>
  <button id="recover" type="button" hidden>保存した応答を取得</button>
  <button id="agents" type="button" hidden>AGENTS.md を選択</button>
  <details><summary>診断</summary><pre id="diagnostic" class="metadata"></pre><button id="debug" type="button">Debug Log を表示</button></details>
 </div>
</header>
<div class="workspace-layout">
<section id="transcript" aria-label="会話"><p id="empty">ここに依頼と応答が表示されます。</p>
 <section id="recovery" class="message assistant" hidden><p id="recovery-status" role="status"></p><div id="recovery-text" class="text"></div>
  <details id="recovery-context" hidden><summary>実APIが受理したSkill・XID</summary><pre id="recovery-context-metadata" class="metadata"></pre></details>
  <p id="recovery-attempt" role="status"></p>
 </section>
</section>
<aside id="execution-panel" aria-label="実行管理">
 <p id="execution-empty">実行管理 · まだ実行がありません。</p>
 <div id="execution-content" hidden>
  <div class="exec-top"><h2>実行サマリー</h2><select id="execution-picker" aria-label="表示する実行"></select></div>
  <div class="exec-state-row"><span id="execution-state" class="exec-badge" role="status"></span><span id="execution-elapsed" aria-label="経過時間"></span>
   <button id="execution-stop" type="button" hidden>実行を停止</button></div>
  <p id="execution-stop-status" role="status"></p>
  <dl id="execution-facts" class="exec-fields"></dl>
  <section id="execution-decision" class="exec-decision" aria-label="利用者の判断" hidden>
   <p id="decision-prompt"></p><div id="decision-actions" class="row"></div>
  </section>
  <details class="exec-section" open><summary>エージェント実行ツリー</summary>
   <ul id="execution-tree" class="exec-tree" aria-label="エージェント実行ツリー"></ul>
   <details><summary>選択した処理の詳細</summary><h3 id="execution-detail-title"></h3>
    <dl id="execution-detail-fields" class="exec-fields"></dl>
    <details><summary>状態イベント</summary><ul id="execution-detail-events" class="exec-events"></ul></details>
   </details>
  </details>
  <details id="execution-timeline-panel" class="exec-section"><summary>実行タイムライン</summary>
   <small id="timeline-range"></small><ul id="execution-timeline" class="timeline-rows" aria-label="実行タイムライン"></ul>
  </details>
 </div>
</aside>
</div>
<footer><form id="composer">
 <textarea id="prompt" rows="2" maxlength="100000" aria-label="メッセージ" aria-describedby="preflight image-status" placeholder="メッセージを入力・画像は貼り付けで添付"></textarea>
 <ul id="image-preview" aria-label="貼り付けた画像" hidden></ul>
 <small id="image-status" role="status" aria-live="polite"></small>
 <small id="preflight"></small>
 <div class="row composer-controls">
  <div class="row"><label>モデル <select id="model"></select></label>
  <label>モード <select id="mode"><option value="normal">通常</option><option value="comparison">比較</option></select></label></div>
  <div class="row"><button id="cancel" type="button" hidden>停止</button><button id="run" type="submit" disabled>送信</button></div>
 </div>
 <p id="error" role="alert"></p>
 <small id="retention" hidden>入力と応答はAPI側に保存されます。秘密情報は入力しないでください。</small>
</form></footer>
</main><script nonce="${nonce}">${executionView.toString()}\n${normalizeClipboardImage.toString()}\n(${chatClient.toString()})();</script></body></html>`;
}
module.exports={html};
