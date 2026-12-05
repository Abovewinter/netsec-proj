import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { createModelDetection, DetectorError } from './detector.mjs';
const reply=body=>async()=>({ok:true,json:async()=>body});
test('model adapter sends numeric stages and maps per-attack results',async()=>{
 let sent;const fetchImpl=async(url,init)=>{sent={url:String(url),body:JSON.parse(init.body)};return {ok:true,json:async()=>({detector:'gdn',predictedStages:[1,4],targetResults:[{attackId:'a',detected:true,event:3,rootCauses:['P101'],replayed:[10,28],eventSteps:40}]})};};
 const result=await createModelDetection({targets:[{componentId:'P101',attackId:'a'}],plantTargets:[{componentId:'P101',attackId:'a'},{componentId:'UF',attackId:'b'}],recheck:true},'http://model:8000',{fetchImpl});
 assert.equal(sent.url,'http://model:8000/detect');assert.deepEqual(sent.body.targets,[{componentId:'P101',attackId:'a',stage:1}]);assert.equal(sent.body.plantTargets[1].stage,3);assert.equal(sent.body.recheck,true);
 assert.equal(result.detector,'gdn');assert.equal(result.simulated,false);assert.equal(result.targetResults[0].detected,true);assert.equal(result.targetResults[0].stage,'P1');
 assert.deepEqual(result.attackedStages,[1,3]);assert.deepEqual(result.stageAlarms,[true,false,false,true,false,false]);assert.equal(result.correct,false);
});
test('model failures are DetectorErrors; bad input stays a RangeError',async()=>{
 await assert.rejects(createModelDetection({targets:[{componentId:'P101',attackId:'a'}]},'http://x',{fetchImpl:async()=>{throw Error('ECONNREFUSED');}}),DetectorError);
 await assert.rejects(createModelDetection({targets:[{componentId:'P101',attackId:'a'}]},'http://x',{fetchImpl:reply({detector:'gdn',predictedStages:[],targetResults:[]})}),DetectorError);
 await assert.rejects(createModelDetection({targets:[{componentId:'nope',attackId:'a'}]},'http://x',{fetchImpl:reply({})}),RangeError);
});
test('server proxies to DETECTOR_URL and reports 502 when it is down',async()=>{
 const fake=createServer((req,res)=>{let b='';req.on('data',c=>b+=c).on('end',()=>{const {targets}=JSON.parse(b);res.end(JSON.stringify({detector:'gdn',predictedStages:[],targetResults:targets.map(t=>({attackId:t.attackId,detected:false}))}));});});
 await new Promise(r=>fake.listen(0,'127.0.0.1',r));
 process.env.DETECTOR_URL=`http://127.0.0.1:${fake.address().port}`;
 const { server }=await import(`./server.mjs?model=${Date.now()}`);
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const url=`http://127.0.0.1:${server.address().port}`;
 try{
  assert.deepEqual(await (await fetch(url+'/api/status')).json(),{detector:'gdn'});
  const ok=await fetch(url+'/api/attacks',{method:'POST',body:JSON.stringify({targets:[{componentId:'T101',attackId:'x'}]})});
  assert.equal(ok.status,200);assert.equal((await ok.json()).targetResults[0].detected,false);
  await new Promise(r=>fake.close(r));
  assert.equal((await fetch(url+'/api/attacks',{method:'POST',body:JSON.stringify({targets:[{componentId:'T101',attackId:'y'}]})})).status,502);
 }finally{delete process.env.DETECTOR_URL;fake.close();await new Promise(r=>server.close(r));}
});
