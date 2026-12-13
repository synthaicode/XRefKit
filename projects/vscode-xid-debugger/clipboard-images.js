'use strict';

const {createHash}=require('node:crypto');
const PNG=Buffer.from('89504e470d0a1a0a','hex');
const PNG_END=Buffer.from('0000000049454e44ae426082','hex');
const jpegFrames=new Set([0xc0,0xc1,0xc2]);
const imageModel='gpt-6.2-sol';

function imageCapability(config){
  if(config.scope!=='project8-context-read'||!config.readTool||!config.contextSelection||
     !config.sessionTrial||!config.workspaceTools||!config.prices?.[imageModel]||
     config.boundedWork||config.reviewWork||config.qaIntegration||config.qaHandoff||
     !Number.isSafeInteger(config.maxInputBytes))return undefined;
  const maxBytes=Math.min(48*1024,Math.floor(config.maxInputBytes/4));
  if(maxBytes<1024)return undefined;
  return {model:imageModel,maxCount:3,maxBytes,maxSide:1024};
}

function validateLimits(value){
  if(!value||![imageModel,'azure-openai'].includes(value.model)||!Number.isInteger(value.maxCount)||value.maxCount<1||value.maxCount>3||
     !Number.isInteger(value.maxBytes)||value.maxBytes<1024||value.maxBytes>48*1024||
     !Number.isInteger(value.maxSide)||value.maxSide<1||value.maxSide>1024)throw Error('unsupported_capability');
  return {model:value.model,maxCount:value.maxCount,maxBytes:value.maxBytes,maxSide:value.maxSide};
}

function dimensions(bytes,mediaType){
  if(mediaType==='image/png'){
    if(bytes.length<45||!bytes.subarray(0,8).equals(PNG)||bytes.readUInt32BE(8)!==13||
       bytes.toString('ascii',12,16)!=='IHDR'||!bytes.subarray(-12).equals(PNG_END))return null;
    return {width:bytes.readUInt32BE(16),height:bytes.readUInt32BE(20)};
  }
  if(mediaType!=='image/jpeg'||bytes.length<17||bytes.readUInt16BE(0)!==0xffd8||bytes.readUInt16BE(bytes.length-2)!==0xffd9)
    return null;
  let i=2;
  while(i+3<bytes.length&&bytes[i++]===0xff){
    while(bytes[i]===0xff)i++;
    const marker=bytes[i++];
    if(i+2>bytes.length||marker===0xda)return null;
    const length=bytes.readUInt16BE(i);
    if(length<2||i+length>bytes.length)return null;
    if(jpegFrames.has(marker))return length>=8?{width:bytes.readUInt16BE(i+5),height:bytes.readUInt16BE(i+3)}:null;
    i+=length;
  }
  return null;
}

function readImages(value,limits,mode,model){
  if(value===undefined||Array.isArray(value)&&!value.length)return {images:[],metadata:[]};
  if(!Array.isArray(value))throw Error('runtime_image_invalid');
  if(!limits||(mode!=='normal'&&!(mode==='comparison'&&model==='azure-openai'))||model!==limits.model)throw Error('runtime_image_unavailable');
  if(value.length>limits.maxCount)throw Error('runtime_image_limit');
  const images=[],metadata=[];
  let used=0;
  for(const item of value){
    if(!item||Object.keys(item).length!==2||!['image/png','image/jpeg'].includes(item.mediaType)||
       typeof item.data!=='string'||!item.data.length)throw Error('runtime_image_invalid');
    const {mediaType,data}=item;
    if(data.length>4*Math.ceil((limits.maxBytes-used)/3))throw Error('runtime_image_limit');
    if(!/^[A-Za-z0-9+/]+={0,2}$/.test(data))throw Error('runtime_image_invalid');
    const bytes=Buffer.from(data,'base64');
    if(bytes.toString('base64')!==data)throw Error('runtime_image_invalid');
    used+=bytes.length;
    if(used>limits.maxBytes)throw Error('runtime_image_limit');
    const size=dimensions(bytes,mediaType);
    if(!size?.width||!size?.height)throw Error('runtime_image_invalid');
    if(Math.max(size.width,size.height)>limits.maxSide)throw Error('runtime_image_limit');
    images.push({mediaType,data});
    metadata.push({mediaType,bytes:bytes.length,width:size.width,height:size.height,sha256:createHash('sha256').update(bytes).digest('hex')});
  }
  return {images,metadata};
}

module.exports={validateLimits,readImages,imageCapability};
