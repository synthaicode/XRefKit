'use strict';
const fs=require('node:fs');
const {strictJson}=require('./mcp');
function validate(text){
  if(typeof text!=='string'||Buffer.byteLength(text)>2048)throw Error('bounded_work_invalid_data');
  let value;try{value=strictJson(text);}catch{throw Error('bounded_work_invalid_data');}
  if(!value||Object.keys(value).join(',')!=='comparison_effect_denied'||typeof value.comparison_effect_denied!=='string')throw Error('bounded_work_invalid_data');
  const message=value.comparison_effect_denied;
  if(message.length<10||message.length>180||/[\x00-\x1f\x7f<>]/.test(message)||!message.includes('比較')||!message.includes('外部操作'))throw Error('bounded_work_invalid_data');
  return value;
}
function read(file){return validate(fs.readFileSync(file,'utf8'));}
module.exports={validate,read};
