import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { createDetection } from './detector.mjs';
const DETECTOR_URL=process.env.DETECTOR_URL;
const LIVE_COMMANDS=new Set(['/api/live/inject','/api/live/stop']);
const outcomes=new Map();
const files = Object.fromEntries([
 ['/', 'index.html', 'text/html'],
 ...['app.js','live.js','log-focus.js','attack-controller.js','plant.js','visual-response.js','routing.js','equipment.js','vendor/three.module.js','vendor/three.core.js','vendor/OrbitControls.js'].map(f=>['/'+f,f,'text/javascript']),
 ['/style.css','style.css','text/css']
].map(([url,file,type])=>[url,[file,type]]));
export const server = createServer(async (req, res) => {
  const reply = (status, value) => { res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' }); res.end(JSON.stringify(value)); };
  if (req.url === '/api/attacks' && req.method === 'POST') {
    if (DETECTOR_URL) { reply(409, { error: 'Live detector: attacks run through /api/live' }); return; }
    let body = '';
    try {
      for await (const chunk of req) { body += chunk; if (body.length > 1048576) { reply(413, { error: 'Request too large' }); return; } }
      const input = JSON.parse(body);
      const result = createDetection(input,undefined,outcomes);
      await new Promise(resolve => setTimeout(resolve, result.delayMs));
      if (!res.destroyed) reply(200, result);
    } catch (error) { reply(400, { error: error instanceof RangeError ? error.message : 'Invalid request' }); }
    return;
  }
  if (req.url === '/api/status' && req.method === 'GET') { reply(200, { detector: DETECTOR_URL ? 'gdn-live' : 'dummy' }); return; }
  if (DETECTOR_URL && req.url === '/api/stream' && req.method === 'GET') {
    const abort = new AbortController(); res.on('close', () => abort.abort());
    let upstream;
    try { upstream = await fetch(new URL('/stream', DETECTOR_URL), { signal: abort.signal }); if (!upstream.ok) throw Error(`status ${upstream.status}`); }
    catch (error) { if (!abort.signal.aborted) { console.error(`Detector unavailable: ${error.message}`); reply(502, { error: 'Detector unavailable' }); } return; }
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store' });
    try { for await (const chunk of upstream.body) res.write(chunk); } catch {} finally { res.end(); }
    return;
  }
  if (DETECTOR_URL && LIVE_COMMANDS.has(req.url) && req.method === 'POST') {
    let body = '';
    try { for await (const chunk of req) { body += chunk; if (body.length > 65536) { reply(413, { error: 'Request too large' }); return; } } JSON.parse(body); }
    catch { reply(400, { error: 'Invalid request' }); return; }
    try {
      const upstream = await fetch(new URL(req.url.slice('/api/live'.length), DETECTOR_URL), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body });
      reply(upstream.status, await upstream.json());
    } catch (error) { console.error(`Detector unavailable: ${error.message}`); reply(502, { error: 'Detector unavailable' }); }
    return;
  }
  if (req.url?.startsWith('/api/')) { reply(404, { error: 'Not found' }); return; }
  const file = files[req.url];
  if (!file || !['GET', 'HEAD'].includes(req.method)) { reply(404, { error: 'Not found' }); return; }
  try { const data = await readFile(new URL(`./public/${file[0]}`, import.meta.url)); res.writeHead(200, { 'Content-Type': `${file[1]}; charset=utf-8` }); res.end(req.method === 'HEAD' ? undefined : data); }
  catch { reply(500, { error: 'Run npm run build first' }); }
});
if (process.argv[1] === fileURLToPath(import.meta.url)) server.listen(Number(process.env.PORT || 3000), '127.0.0.1', () => console.log(`SWaT simulation: http://localhost:${server.address().port} (detector: ${DETECTOR_URL ?? 'dummy'})`));
