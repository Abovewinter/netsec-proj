import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { LiveFeed } from './public/live.js';

class FakeSource{constructor(url){this.url=url;this.readyState=1;FakeSource.last=this;}close(){this.readyState=2;}}
const tick=(t,attacks=[],falseAlarms=[])=>({t,attacks,falseAlarms,alarms:[],seconds:t*10,speed:2});
function feed(){
 let now=0;const timers=new Set();
 const f=new LiveFeed({EventSourceImpl:FakeSource,grace:3,staleMs:1000,now:()=>now,schedule:(fn,ms)=>{const h={fn,at:now+ms};timers.add(h);return h;},cancel:h=>timers.delete(h)});
 const source=FakeSource.last,send=x=>source.onmessage({data:JSON.stringify(x)});
 const advance=ms=>{now+=ms;for(const h of [...timers])if(h.at<=now){timers.delete(h);h.fn();}};
 return {f,send,advance};
}

test('an attack check resolves as soon as the feed marks the attack detected',async()=>{
 const {f,send}=feed();send(tick(5));
 const check=f.detect({targets:[{componentId:'P101',attackId:'a'}]});
 send(tick(6,[{id:'a',detected:false}]));send(tick(7,[{id:'a',detected:true,detectedAfter:20}]));
 assert.deepEqual((await check).targetResults,[{componentId:'P101',attackId:'a',stage:'P1',detected:true,detectedAfter:20}]);
});

test('an attack check reports a miss after the grace steps, including an attack that ended',async()=>{
 const {f,send}=feed();send(tick(5));
 const check=f.detect({targets:[{componentId:'T301',attackId:'b'}]});
 send(tick(6,[{id:'b',detected:false}]));send(tick(7));send(tick(8));
 assert.equal((await check).targetResults[0].detected,false);
});

test('whole-plant checks report false alarms seen since the previous check',async()=>{
 const {f,send}=feed();send(tick(5,[],[3]));send(tick(6,[],[1,3]));
 assert.deepEqual((await f.detect({targets:[]})).predictedStages,[1,3]);
 send(tick(7));
 assert.deepEqual((await f.detect({targets:[]})).predictedStages,[]);
});

test('checks fail when the feed is stale or stops, and can be aborted',async()=>{
 const {f,send,advance}=feed();
 const early=f.detect({targets:[]});send(tick(4,[],[2]));
 assert.deepEqual((await early).predictedStages,[2]);
 const none=feed();const never=none.f.detect({targets:[]});none.advance(1001);
 await assert.rejects(never,/unavailable/);
 advance(1001);await assert.rejects(f.detect({targets:[]}),/unavailable/);
 send(tick(5));
 const stalled=f.detect({targets:[{componentId:'UV',attackId:'c'}]});advance(1001);
 await assert.rejects(stalled,/unavailable/);
 send(tick(6));const abort=new AbortController();
 const aborted=f.detect({targets:[{componentId:'UV',attackId:'d'}]},abort.signal);abort.abort();
 await assert.rejects(aborted,/aborted/);
 f.source.readyState=2;f.source.onerror();const dead=f.source;advance(2000);
 assert.notEqual(f.source,dead);assert.equal(f.source.readyState,1);
});

test('server proxies the live feed and commands to DETECTOR_URL, and 502s when it is down',async()=>{
 const posted=[];
 const fake=createServer((req,res)=>{
  if(req.url==='/stream'){res.writeHead(200,{'Content-Type':'text/event-stream'});res.write(`data: ${JSON.stringify(tick(9))}\n\n`);return;}
  let b='';req.on('data',c=>b+=c).on('end',()=>{posted.push([req.url,JSON.parse(b)]);res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify({ok:true}));});
 });
 await new Promise(r=>fake.listen(0,'127.0.0.1',r));
 process.env.DETECTOR_URL=`http://127.0.0.1:${fake.address().port}`;
 const { server }=await import(`./server.mjs?live=${Date.now()}`);
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const url=`http://127.0.0.1:${server.address().port}`;
 const post=(path,body)=>fetch(url+path,{method:'POST',body:typeof body==='string'?body:JSON.stringify(body)});
 try{
  assert.deepEqual(await (await fetch(url+'/api/status')).json(),{detector:'gdn-live'});
  const stream=await fetch(url+'/api/stream');assert.equal(stream.headers.get('content-type'),'text/event-stream');
  const reader=stream.body.getReader();const first=new TextDecoder().decode((await reader.read()).value);await reader.cancel();
  assert.equal(JSON.parse(first.slice(6)).t,9);
  const injected=await post('/api/live/inject',{attackId:'a',componentId:'P101',variant:1});
  assert.equal(injected.status,200);assert.deepEqual(posted.at(-1),['/inject',{attackId:'a',componentId:'P101',variant:1}]);
  assert.equal((await post('/api/live/jump',{componentId:'P601'})).status,404);assert.equal(posted.length,1);
  assert.equal((await post('/api/live/stop','not json')).status,400);
  assert.equal((await post('/api/attacks',{targets:[]})).status,409);
  fake.closeAllConnections();await new Promise(r=>fake.close(r));
  assert.equal((await post('/api/live/stop',{attackId:'a'})).status,502);
  assert.equal((await fetch(url+'/api/stream')).status,502);
 }finally{delete process.env.DETECTOR_URL;fake.closeAllConnections();fake.close();server.closeAllConnections();await new Promise(r=>server.close(r));}
});
