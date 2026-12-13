'use strict';

const path=require('node:path');
const {spawn}=require('node:child_process');
const {createHash}=require('node:crypto');
const {readImages}=require('./clipboard-images');

const agent=path.resolve(__dirname,'../../packages/xrefkit-agent-runtime/agent.py');
const model='azure-openai';
const imageInput=Object.freeze({model,maxCount:3,maxBytes:48*1024,maxSide:1024});

function environment(offline){
  const env={};
  for(const name of ['SystemRoot','WINDIR','TEMP','TMP','TMPDIR']){
    if(process.env[name])env[name]=process.env[name];
  }
  if(!offline&&process.env.AZURE_OPENAI_API_KEY)
    env.AZURE_OPENAI_API_KEY=process.env.AZURE_OPENAI_API_KEY;
  return env;
}

function create({python,profile,provider,offline}){
  if(provider!==model||typeof offline!=='boolean'||
     ![python,profile].every(file=>typeof file==='string'&&path.isAbsolute(file)))
    throw Error('runtime_agent_config_invalid');
  const args=['-I','-B','-u','-X','utf8',agent,'--config',profile];
  if(offline)args.push('--offline');
  return {
    hello:()=>({version:1,imageInput,capabilities:[
      'raw-input','cancel','capture','selected-context','host-gated-public-read'
    ]}),
    models:()=>[{id:model,label:offline?'Azure OpenAI / fixture':'Azure OpenAI'}],
    async run(request,{emit,signal,trace}){
      const {requestId,mode,input}=request;
      if(mode!=='normal')throw Error('comparison_effect_denied');
      if(request.model!==model||input?.length!==1||input[0]?.kind!=='request'||
         typeof input[0].text!=='string'||!input[0].text.trim())throw Error('runtime_invalid_request');
      const {images}=readImages(request.images,imageInput,mode,model);
      const payload={requestId,model,prompt:input[0].text,images};
      // This digest acknowledges the Controller request, before any provider activity.
      const sha256=createHash('sha256').update(JSON.stringify(request)).digest('hex');
      if(signal.aborted)throw Error('runtime_agent_refused');
      if(emit({type:'sent',requestId,sha256})===false||signal.aborted)
        throw Error('runtime_agent_refused');
      return exchange(python,args,offline,payload,signal,trace);
    }
  };
}

function exchange(python,args,offline,payload,signal,trace){
  const {requestId,images}=payload;
  const env=environment(offline);
  const key=process.env.AZURE_OPENAI_API_KEY;
  const sensitive=value=>(key&&value.includes(key))||/data:image\//i.test(value)||
    images.some(image=>value.includes(image.data));
  const token=value=>typeof value==='string'&&/^[a-zA-Z][a-zA-Z0-9_.-]{0,95}$/.test(value)&&!sensitive(value);
  const decoder=new TextDecoder('utf-8',{fatal:true});
  return new Promise((resolve,reject)=>{
    let child,terminal,span;
    let closed=false,settled=false,buffer='',sequence=0;

    function fail(){
      if(settled)return;
      settled=true;
      signal.removeEventListener('abort',fail);
      if(child&&!closed){
        try{child.kill();}catch{ /* Local termination could not be confirmed. */ }
      }
      reject(Error(terminal?.type==='held'?'runtime_agent_held':'runtime_agent_failed'));
    }

    function observe(event){
      const held=event.type==='held';
      const label=held?event.reason:event.stage;
      if(!token(event.actor)||!token(label))throw Error();
      const timestamp=held&&event.timestamp===undefined?new Date().toISOString():event.timestamp;
      if(typeof timestamp!=='string'||!/^\d{4}-\d\d-\d\dT[\d:.+Z-]{8,30}$/.test(timestamp)||
         !Number.isFinite(Date.parse(timestamp)))throw Error();
      const detail=event.actor+' · '+label+' · '+timestamp;
      // Each span records a local CLI stage, never a provider receipt.
      if(span&&held){
        trace({...span,state:'Failed',currentWork:detail,reason:detail});
        return;
      }
      if(span)trace({...span,state:'Completed'});
      span={type:'execution.span',requestId,parentId:requestId,nodeId:requestId+'.'+(++sequence),
        kind:'agent',name:event.actor+' · '+label,purpose:timestamp,currentWork:detail,
        state:held?'Failed':'Running',...(held?{reason:detail}:{})};
      if(trace(span)===false)throw Error();
    }

    function accept(line){
      const event=JSON.parse(line);
      if(terminal||event.requestId!==requestId)throw Error();
      if(event.type==='progress')return observe(event);
      if(event.type==='held'){
        observe(event);
        terminal={type:'held'};
        return;
      }
      if(event.type!=='result'||typeof event.text!=='string'||!event.text.trim()||
         event.text.length>100000||sensitive(event.text)||
         (offline?event.fixture!==true:event.fixture!==undefined&&event.fixture!==false))throw Error();
      const text=offline&&!/^\[fixture\]/i.test(event.text)?'[fixture] '+event.text:event.text;
      terminal={type:'result',text};
    }

    try{
      child=spawn(python,args,{cwd:path.dirname(agent),env,shell:false,windowsHide:true,stdio:'pipe'});
      child.on('error',fail);
      for(const stream of [child.stdin,child.stdout,child.stderr])stream.on('error',fail);
      child.stderr.resume();
      signal.addEventListener('abort',fail,{once:true});
      child.stdout.on('data',chunk=>{
        if(settled)return;
        try{
          buffer+=decoder.decode(chunk,{stream:true});
          let end;
          while(!settled&&(end=buffer.indexOf('\n'))!==-1){
            accept(buffer.slice(0,end));
            buffer=buffer.slice(end+1);
          }
          if(buffer.length>1024*1024)fail();
        }catch{fail();}
      });
      // Wait for stdio closure to rule out duplicate terminals and nonzero exits.
      child.once('close',(code,exitSignal)=>{
        closed=true;
        if(settled)return;
        try{
          buffer+=decoder.decode();
          if(buffer)accept(buffer);
          if(code!==0||exitSignal||terminal?.type!=='result'||signal.aborted)return fail();
          if(span)trace({...span,state:'Completed'});
          settled=true;
          signal.removeEventListener('abort',fail);
          resolve({requestId,mode:'normal',text:terminal.text});
        }catch{fail();}
      });
      child.stdin.end(JSON.stringify(payload)+'\n','utf8');
    }catch{fail();}
  });
}

module.exports={create};
