'use strict';
// Fixed data-only check. Never load or evaluate model output as code.
const {createHash}=require('node:crypto'),fs=require('node:fs');
const bytes=fs.readFileSync(process.argv[2]);
if(createHash('sha256').update(bytes).digest('hex')!==process.argv[3])process.exit(2);
require('./reason-map').validate(new TextDecoder('utf-8',{fatal:true}).decode(bytes));
process.stdout.write('reason_map_valid\n');
