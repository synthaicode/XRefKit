'use strict';
const {hash}=require('./controller');
module.exports=()=>({
  async hello(){return {version:1,synthetic:true,capabilities:['raw-input','cancel','no-autonomous-tools','capture']};},
  async models(){return [{id:'synthetic-local',label:'合成テスト ネットワークなし'}];},
  async run(request,{signal,emit}) {
    emit({type:'sent',requestId:request.requestId,sha256:hash(JSON.stringify(request))});
    emit({type:'xid.reference',requestId:request.requestId,skillName:'synthetic_fixture',xid:'C3A1F78D9B22',stage:'sent'});
    await new Promise(resolve=>{const timer=setTimeout(resolve,200);signal.addEventListener('abort',()=>{clearTimeout(timer);resolve();},{once:true});});
    return {requestId:request.requestId,mode:request.mode,text:'合成テスト完了。AGENTS文字列と入力の配送境界を確認しました。AI解釈・MCP取得・Runtime実行は行っていません。'};
  }
});
