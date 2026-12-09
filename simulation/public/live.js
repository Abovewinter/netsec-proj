import { EQUIPMENT } from './equipment.js';
const STAGE=new Map(EQUIPMENT.map(e=>[e.componentId,e.stage]));
export class LiveFeed{
 constructor({url='/api/stream',EventSourceImpl=globalThis.EventSource,fetchImpl=(...args)=>fetch(...args),grace=18,staleMs=10000,schedule=(fn,ms)=>setTimeout(fn,ms),cancel=h=>clearTimeout(h),now=()=>Date.now()}={}){
  Object.assign(this,{url,EventSourceImpl,fetchImpl,grace,staleMs,schedule,cancel,now});
  this.tick=null;this.count=0;this.receivedAt=0;this.listeners=new Set();this.waiters=new Set();this.falseAlarms=new Set();this.closed=false;
  this.connect();
 }
 connect(){
  if(this.closed)return;
  const source=new this.EventSourceImpl(this.url);this.source=source;
  source.onmessage=event=>this.receive(JSON.parse(event.data));
  source.onerror=()=>{if(source.readyState===2&&!this.closed)this.retry=this.schedule(()=>this.connect(),2000);};
 }
 receive(tick){
  this.tick=tick;this.count++;this.receivedAt=this.now();
  for(const stage of tick.falseAlarms)this.falseAlarms.add(stage);
  for(const fn of this.listeners)fn(tick);
  for(const waiter of [...this.waiters])waiter();
 }
 onTick(fn){this.listeners.add(fn);return()=>this.listeners.delete(fn);}
 stale(){return !this.tick||this.now()-this.receivedAt>this.staleMs;}
 async post(path,body){
  const response=await this.fetchImpl(`/api/live/${path}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const data=await response.json().catch(()=>({}));
  if(!response.ok)throw Object.assign(Error(data.error||`HTTP ${response.status}`),{status:response.status});
  return data;
 }
 inject(attackId,componentId,variant){return this.post('inject',{attackId,componentId,variant});}
 stop(attackId){return this.post('stop',{attackId});}
 detect(input,signal){
  if(!this.count)return this.firstTick(signal).then(()=>this.detect(input,signal));
  if(this.stale())return Promise.reject(Error('Live feed unavailable'));
  const targets=input.targets??[];
  if(!targets.length){const predictedStages=[...this.falseAlarms].sort((a,b)=>a-b);this.falseAlarms.clear();return Promise.resolve({detector:'gdn-live',targetResults:[],predictedStages});}
  return new Promise((resolve,reject)=>{
   const from=this.count;let watchdog;
   const finish=()=>{this.waiters.delete(check);this.cancel(watchdog);signal?.removeEventListener('abort',abort);};
   const fail=error=>{finish();reject(error);};
   const abort=()=>fail(Error('Check aborted'));
   const check=()=>{
    this.cancel(watchdog);watchdog=this.schedule(()=>fail(Error('Live feed unavailable')),this.staleMs);
    const found=targets.map(t=>this.tick.attacks.find(a=>a.id===t.attackId));
    if(!found.every(a=>a?.detected)&&this.count-from<this.grace)return;
    finish();
    resolve({detector:'gdn-live',predictedStages:[],targetResults:targets.map((t,i)=>({...t,stage:STAGE.get(t.componentId),detected:found[i]?.detected===true,detectedAfter:found[i]?.detectedAfter}))});
   };
   if(signal?.aborted)return reject(Error('Check aborted'));
   signal?.addEventListener('abort',abort);
   this.waiters.add(check);check();
  });
 }
 firstTick(signal){
  return new Promise((resolve,reject)=>{
   const done=error=>{this.waiters.delete(waiter);this.cancel(timer);signal?.removeEventListener('abort',abort);error?reject(error):resolve();};
   const waiter=()=>done(),abort=()=>done(Error('Check aborted'));
   const timer=this.schedule(()=>done(Error('Live feed unavailable')),this.staleMs);
   signal?.addEventListener('abort',abort);this.waiters.add(waiter);
  });
 }
 close(){this.closed=true;this.cancel(this.retry);this.source?.close();for(const waiter of [...this.waiters])this.waiters.delete(waiter);}
}
