'use strict';

function executionView({el, make, post, describeReason}) {
  const labels={Pending:'開始待ち',Running:'実行中',Waiting:'待機中',AwaitingDecision:'人間の判断待ち',
    Paused:'一時停止中',Completed:'完了',Failed:'失敗',Cancelled:'停止済み',Unknown:'不明'};
  const kinds={agent:'エージェント',api:'API',tool:'ツール',retry:'再試行'};
  const ongoing=new Set(['Pending','Running','Waiting','AwaitingDecision','Paused']);
  const expanded=new Map();
  let current=null, selectedRun=null, selectedNode=null, pendingDecision=null, lastKey='';

  function elapsed(start, end=Date.now()) {
    if(start==null)return '未取得';
    const value=Math.max(0,(end-start)/1000);
    return value<60?`${value.toFixed(value<10?1:0)} 秒`:`${Math.floor(value/60)} 分 ${Math.floor(value%60)} 秒`;
  }

  function stamp(value){return value==null?'未取得':new Date(value).toLocaleTimeString('ja-JP');}

  function fields(container, pairs) {
    container.replaceChildren(...pairs.flatMap(([key,value])=>[make('dt','',key),make('dd','',value||'未取得')]));
  }

  function usageOf(nodes) {
    const api=nodes.filter(node=>node.kind==='api'&&node.billable!==false);
    const counts=api.filter(node=>node.usage?.inputTokens!=null&&node.usage?.outputTokens!=null);
    const costs=api.filter(node=>node.usage?.costMicrousd!=null);
    const tokens=counts.reduce((sum,{usage})=>sum+usage.inputTokens+usage.outputTokens,0);
    const cost=costs.reduce((sum,{usage})=>sum+usage.costMicrousd,0);
    return {
      tokens:counts.length?`${tokens.toLocaleString('ja-JP')} tokens（${counts.length}/${api.length} 件確定）`:'未取得',
      cost:costs.length?`USD ${(cost/1000000).toFixed(6)}（${costs.length}/${api.length} 件・設定単価換算）`:'未取得'
    };
  }

  function childrenOf(run,id){return run.nodes.filter(n=>n.parentId===id);}

  function branch(run,node,depth) {
    const group=make('li','exec-node');
    const children=childrenOf(run,node.id);
    const name=make('button','exec-node-link',node.name);
    name.type='button';
    name.setAttribute('aria-pressed',String(selectedNode===node.id));
    name.addEventListener('click',()=>{
      selectedNode=node.id;
      el('execution-tree').querySelectorAll?.('.exec-node-link').forEach(button=>button.setAttribute('aria-pressed',String(button===name)));
      renderDetail(run,node);
    });
    const line=make('div','exec-node-line');
    line.append(name,make('span','exec-badge '+node.state,labels[node.state]||'不明'));
    const key=run.id+'/'+node.id;
    if(children.length){
      const details=make('details','exec-branch');
      details.open=expanded.get(key)??depth<2;
      details.addEventListener('toggle',()=>expanded.set(key,details.open));
      details.append(make('summary','',`${node.name} の子処理（${children.length}）`));
      const list=make('ul','exec-children');
      list.append(...children.map(child=>branch(run,child,depth+1)));
      details.append(list);
      group.append(line,details);
    }else group.append(line);
    return group;
  }

  function renderDetail(run,node) {
    const parent=run.nodes.find(n=>n.id===node.parentId);
    // Child and sibling usage stay distinct. Only this node's subtree contributes.
    const collect=entry=>[entry,...childrenOf(run,entry.id).flatMap(collect)];
    const usage=usageOf(collect(node));
    el('execution-detail-title').textContent=node.name;
    fields(el('execution-detail-fields'),[
      ['種別',kinds[node.kind]],['委任内容・目的',node.purpose],['呼び出し元',parent?.name??'利用者'],
      ['処理',node.currentWork??node.name],['実行状態',labels[node.state]],['API状態',node.providerStatus],
      ['開始・終了',`${stamp(node.startedAt)} – ${stamp(node.endedAt)}`],
      ['経過時間',elapsed(node.startedAt,node.endedAt??Date.now())],['確認済みトークン',usage.tokens],
      ['確認済みAPI費用',usage.cost],['結果',node.result],['停止・エラー',describeReason(node.reason)],
      ['実行ID',run.id],['エージェント・処理ID',node.id],['タスクID',node.taskId],['応答ID',node.responseId]
    ]);
    el('execution-detail-events').replaceChildren(...run.events.filter(event=>event.nodeId===node.id).map(event=>
      make('li','',`${stamp(event.observedAt)} ${labels[event.state]||event.state}${event.reason?' · '+describeReason(event.reason):''} · ${event.id}`)));
  }

  function renderTimeline(run, now) {
    const root=run.nodes.find(node=>node.id===run.id);
    const start=run.createdAt;
    const end=root.endedAt??now;
    const duration=Math.max(1,end-start);
    const rows=run.nodes.map(node=>{
      const row=make('li','timeline-row');
      const label=make('span','timeline-label',node.name);
      const track=make('div','timeline-track');
      const events=run.events.filter(event=>event.nodeId===node.id);
      const position=t=>Math.min(50,Math.max(0,Math.floor(50*(t-start)/duration)));
      for(const [index,event] of events.entries()){
        const last=index===events.length-1;
        const next=events[index+1]?.observedAt??node.endedAt??end;
        const segment=make('span','timeline-bar '+event.state);
        const from=Math.min(49,position(event.observedAt));
        segment.style.gridColumn=`${from+1} / ${Math.max(from+2,position(next)+1)}`;
        const description=`${labels[event.state]||event.state} · ${elapsed(start,event.observedAt)}${event.reason?' · '+describeReason(event.reason):''}`;
        segment.title=description;
        if(last)label.title=`${node.name} · ${description}`;
        track.append(segment);
      }
      const parent=run.nodes.find(entry=>entry.id===node.parentId);
      row.append(label,track);
      row.setAttribute('aria-label',[node.name,parent?.name,labels[node.state],node.providerStatus,
        node.startedAt!=null?`${elapsed(start,node.startedAt)} – ${elapsed(start,node.endedAt??end)}`:'開始未取得',
        describeReason(node.reason)].filter(Boolean).join(' · '));
      return row;
    });
    el('timeline-range').textContent=`0 秒 – ${elapsed(start,end)}（拡張ホストで観測）`;
    el('execution-timeline').replaceChildren(...rows);
  }

  function updateClock(now=Date.now()) {
    if(!current)return;
    const root=current.nodes.find(node=>node.id===current.id);
    el('execution-elapsed').textContent=elapsed(root.startedAt,root.endedAt??now);
    if(!root.endedAt&&el('execution-timeline-panel').open)renderTimeline(current,now);
  }

  function renderDecision(run) {
    const dec=run.decision, last=run.decisions.at(-1);
    if(!dec||pendingDecision?.id!==dec.id)pendingDecision=null;
    el('execution-decision').hidden=!dec&&!last;
    el('decision-prompt').textContent=dec?.prompt||(!last?.choice?'判断待ちを終了しました。':
      `記録した判断 · ${last.options.find(option=>option.id===last.choice)?.label??last.choice}`);
    el('decision-actions').replaceChildren(...(dec?.options??[]).map(option=>{
      const button=make('button','',option.label);
      button.type='button';
      button.disabled=Boolean(pendingDecision);
      button.addEventListener('click',()=>{
        if(pendingDecision)return;
        pendingDecision={id:dec.id};
        renderDecision(run);
        post({type:'executionDecision',runId:run.id,decisionId:dec.id,choice:option.id});
      });
      return button;
    }));
  }

  function render(runs, {showStop=false, stopRequested=false}={}) {
    const picker=el('execution-picker');
    const latest=runs.at(-1);
    const run=runs.find(entry=>entry.id===selectedRun)??latest;
    el('execution-empty').hidden=Boolean(run);
    el('execution-content').hidden=!run;
    if(!run){current=null;return;}
    if(current?.id!==run.id)selectedNode=run.id;
    current=run;
    const key=runs.map(entry=>entry.id).join(',');
    if(key!==lastKey){
      lastKey=key;
      picker.replaceChildren(...runs.toReversed().map((entry,index)=>{
        const option=make('option','',`${index===0?'最新の実行':stamp(entry.createdAt)} · ${entry.model}`);
        option.value=entry.id;
        return option;
      }));
    }
    picker.onchange=()=>{selectedRun=picker.value===latest.id?null:picker.value;render(runs,{showStop,stopRequested});};
    picker.value=run.id;
    const root=run.nodes.find(node=>node.id===run.id);
    const usage=usageOf(run.nodes);
    const active=run.nodes.filter(node=>node.id!==run.id&&ongoing.has(node.state));
    const waiting=active.find(node=>node.state==='AwaitingDecision');
    el('execution-state').textContent=labels[waiting?.state??root.state];
    el('execution-state').className='exec-badge '+(waiting?.state??root.state);
    const stop=el('execution-stop');
    stop.hidden=!showStop||run.id!==latest.id||!ongoing.has(root.state);
    stop.disabled=stopRequested||run.stopRequestedAt!==null;
    el('execution-stop-status').textContent=run.stopRequestedAt!==null&&ongoing.has(root.state)?'停止要求を送りました。終了確認待ち。':'';

    const unresolved=run.nodes.filter(node=>node.id!==run.id&&node.kind==='agent'&&['Failed','Unknown','Cancelled'].includes(node.state));
    fields(el('execution-facts'),[
      ['実行ID',run.id],['開始時刻',stamp(root.startedAt)],['終了時刻',stamp(root.endedAt)],
      ['作業全体の目的',root.purpose],
      [run.goalSource==='user'?'ゴール（利用者の依頼）':'ゴール（ハーネス）',run.goal+(run.goalTruncated?'…（全文は会話を参照）':'')],
      ['完了条件',run.completionCondition],
      ['現在の処理・目的',ongoing.has(root.state)?active.length?active.slice(-3).map(n=>`${n.name}（${labels[n.state]}）${n.purpose?' · '+n.purpose:''}`).join('\n'):
        run.currentWork:'処理終了'],
      ['累積トークン',usage.tokens],['累積API費用',usage.cost],
      ['残作業・未解決',[
        active.length?`${active.length} 件の処理を追跡中`:'実行中の子処理なし',
        unresolved.length?`未解決 ${unresolved.length} 件（${unresolved.map(node=>node.name).join('、')}）`:''
      ].filter(Boolean).join('\n')],
      ['完了見通し（予測）','未取得'],['人間による判断',run.decision?.prompt??waiting?.reason??'現在の要求なし'],
      ...(run.attachment?[['取り込んだ入力ファイル',`${run.attachment.name} · ${run.attachment.bytes} バイト`]]:[])
    ]);
    renderDecision(run);
    const tree=el('execution-tree');
    const signature=JSON.stringify(run.nodes.map(n=>[n.id,n.state,n.name]));
    if(tree.traceKey!==signature){
      tree.traceKey=signature;
      tree.replaceChildren(branch(run,root,0));
    }
    renderDetail(run,run.nodes.find(node=>node.id===selectedNode)??root);
    renderTimeline(run,Date.now());
    updateClock();
  }

  el('execution-stop').addEventListener('click',()=>post({type:'cancel'}));
  window.setInterval?.(()=>updateClock(),1000);
  return {render,reportError(){pendingDecision=null;if(current)renderDecision(current);}};
}

module.exports={executionView};
