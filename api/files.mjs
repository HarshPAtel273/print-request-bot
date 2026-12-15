import {createHmac, timingSafeEqual} from 'node:crypto';
import {head, put, issueSignedToken, presignUrl} from '@vercel/blob';

function sign(claims) {
  const payload = Buffer.from(JSON.stringify(claims)).toString('base64url');
  return `${payload}.${createHmac('sha256',process.env.DASHBOARD_SESSION_SECRET).update(payload).digest('hex')}`;
}
function verify(value) {
  if (typeof value !== 'string' || value.length > 12000) throw Error('File access expired. Reopen the ticket.');
  const [payload,signature] = value.split('.');
  const expected = createHmac('sha256',process.env.DASHBOARD_SESSION_SECRET).update(payload).digest('hex');
  if (!signature || signature.length !== expected.length || !timingSafeEqual(Buffer.from(signature),Buffer.from(expected))) throw Error('File access expired. Reopen the ticket.');
  const c = JSON.parse(Buffer.from(payload,'base64url').toString());
  if (c.purpose !== 'file' || c.exp <= Date.now()/1000) throw Error('File access expired. Reopen the ticket.');
  return c;
}
async function signedUrl(path, operation, size) {
  const validUntil = Date.now()+(operation === 'put' ? 60 : 15)*60*1000;
  const constraints = operation === 'put' ? {maximumSizeInBytes:size || 2*1024**3} : {};
  const token = await issueSignedToken({pathname:path,operations:[operation],validUntil,...constraints});
  const result = await presignUrl(token,{pathname:path,operation,access:'private',validUntil,...constraints,
    ...(operation === 'put' ? {addRandomSuffix:false,allowOverwrite:false} : {})});
  return result.presignedUrl;
}
export default async function handler(req,res) {
  res.setHeader('Cache-Control','no-store');
  res.setHeader('X-Content-Type-Options','nosniff');
  if (req.method !== 'POST') return res.status(405).json({error:'Use the dashboard to open a file.'});
  if (req.headers.origin !== `https://${req.headers.host}` && !(process.env.DASHBOARD_LOCAL_TEST === '1' && req.headers.origin === `http://${req.headers.host}`)) return res.status(403).json({error:'Open files from your dashboard.'});
  try {
    const body = typeof req.body === 'string' ? JSON.parse(req.body) : req.body;
    const c = verify(body?.grant);
    if (body.action === 'upload' && c.operation === 'upload') {
      return res.json({url:await signedUrl(c.path,'put',c.file_size)});
    }
    if (body.action === 'complete' && c.operation === 'upload') {
      const info = await head(c.path);
      if (c.file_size != null && info.size !== c.file_size) throw Error('The browser copy must have the same file size as the original. Choose the original file.');
      return res.json({receipt:sign({...c,purpose:'receipt',file_size:info.size})});
    }
    if (body.action !== 'download' || c.operation !== 'download') throw Error('Invalid file action.');
    let size = c.file_size;
    if (!c.cached) {
      const result = await fetch(`https://api.telegram.org/bot${process.env.BOT_TOKEN}/getFile`,{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file_id:c.file_id}),signal:AbortSignal.timeout(20000)
      }).then(r=>r.json());
      if (!result.ok || !result.result?.file_path) throw Error('Telegram could not export this file. Use Add browser copy to attach the original from your computer.');
      const response = await fetch(`https://api.telegram.org/file/bot${process.env.BOT_TOKEN}/${result.result.file_path}`,{signal:AbortSignal.timeout(40000)});
      if (!response.ok || !response.body) throw Error('The original file could not be retrieved. Please try again.');
      await put(c.path,response.body,{access:'private',addRandomSuffix:false,contentType:'application/octet-stream'});
      const info = await head(c.path);
      size = info.size;
      if (c.file_size != null && size !== c.file_size) throw Error('The original download was incomplete. Please try again.');
    }
    const url = await signedUrl(c.path,'get');
    return res.json({url,receipt:c.cached ? null : sign({...c,purpose:'receipt',file_size:size})});
  } catch (error) {
    // Never return upstream error URLs: Telegram file URLs contain the bot credential.
    const safe = /^(File access expired|Invalid file action|Telegram could not export|The browser copy must|The original (file|download))/.test(error.message);
    res.status(400).json({error:safe ? error.message : 'File storage is temporarily unavailable. Please try again.'});
  }
}
