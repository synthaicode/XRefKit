'use strict';

const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');

const MAX_PROMPT_BYTES = 6000;

function storePromptAttachment(requestId, text, workDir, attachmentMaxBytes) {
  const content = Buffer.from(text, 'utf8');
  if (content.toString('utf8') !== text) throw Error('runtime_session_prompt_invalid_utf8');
  if (content.length <= MAX_PROMPT_BYTES) return null;
  if (!Number.isSafeInteger(attachmentMaxBytes) || content.length > attachmentMaxBytes) {
    throw Error('runtime_session_prompt_too_large');
  }
  if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(requestId)) {
    throw Error('runtime_session_attachment_unavailable');
  }
  const name = `${requestId}-prompt.txt`;
  const file = path.join(workDir, name);
  try {
    if (fs.realpathSync(workDir) !== workDir) throw Error('workDir changed');
    fs.writeFileSync(file, content, {flag:'wx',mode:0o600});
  } catch {
    throw Error('runtime_session_attachment_unavailable');
  }
  return {
    file,
    metadata:{name,bytes:content.length,sha256:createHash('sha256').update(content).digest('hex')}
  };
}

function promptArgument(flag, text, attachment) {
  return attachment ? [`${flag}-file`,attachment.file] : [`${flag}=${text}`];
}

module.exports={MAX_PROMPT_BYTES,storePromptAttachment,promptArgument};
