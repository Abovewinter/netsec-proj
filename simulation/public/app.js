import { mountPlant } from './plant.js';
import { AttackController } from './attack-controller.js';
import { LogFocus } from './log-focus.js';
import { LiveFeed } from './live.js';
const events=document.querySelector('#events');
let plant,controller;
const logFocus=new LogFocus(events,updateLogFade);
function updateLogFade(){
 events.dataset.atTop=String(events.scrollTop<=1);
 events.dataset.atBottom=String(events.scrollHeight-events.clientHeight-events.scrollTop<=1);
}
events.addEventListener('scroll',updateLogFade,{passive:true});
new ResizeObserver(updateLogFade).observe(events);
updateLogFade();
function log(kind,text,context={}){
 const previousHeight=events.scrollHeight,readingHistory=events.scrollTop>8;
 const row=document.createElement('li'),time=document.createElement('time'),label=document.createElement('span'),message=document.createElement('span');
 const now=new Date();time.dateTime=now.toISOString();time.textContent=now.toLocaleTimeString('en-GB')+'.'+String(now.getMilliseconds()).padStart(3,'0');
 label.className='log-level';label.textContent=kind==='monitor'?'MONITORING':kind.toUpperCase();message.className='log-message';message.textContent=text;
 row.dataset.kind=kind;
 logFocus.add(row,context); row.title=`${time.textContent} ${label.textContent} ${text}`;row.append(time,label,message);events.prepend(row);
 if(readingHistory)events.scrollTop+=events.scrollHeight-previousHeight;else events.scrollTop=0;
 logFocus.refresh();
 updateLogFade();
}
function componentObject(id){let found=null;plant.scene.traverse(o=>{if(!found&&o.userData.id===id&&o.userData.stage)found=o;});return found;}
const status=await fetch('/api/status').then(r=>r.json()).catch(()=>({detector:'dummy'}));
const live=status.detector==='gdn-live'?new LiveFeed():null;
const intro=live?'GDN detector · live SWaT feed · click equipment to inject an attack':'Dummy detector · simulated attacks and repairs';
const injected=new Map();let nextAttackId=null;
function attack(stage,component){const id=component.userData.id;return controller.toggle({componentId:id,stage,name:`${stage} / ${id}`,component});}
try{
 plant=mountPlant(document.querySelector('canvas'),attack);
 controller=new AttackController({
  retryMisses:true,
  intro,
  repairDelay:3500,
  timeout:live?60000:10000,
  idFactory:()=>nextAttackId??crypto.randomUUID(),
  onStart:target=>{
   const type=plant.select(target.stage,target.component);
   if(!live)return type;
   if(target.recorded)return `recorded attack ${target.recorded.event+1} (${target.recorded.rootCauses.join(', ')})`;
   const variant=plant.states()[target.componentId]?.variant??0;
   injected.set(target.componentId,target.attackId);
   live.inject(target.attackId,target.componentId,variant).catch(()=>log('error',`${target.name} · injection failed`));
   return `injected ${['step change','frozen reading','oscillating reading'][variant]}`;
  },
  onState:(id,state)=>{
   plant.setState(id,state);
   if(live&&(state==='resolved'||state==='stopped')&&injected.has(id)){live.stop(injected.get(id)).catch(()=>{});injected.delete(id);}
  },
  onSuspicion:(stage,on)=>plant.setSuspicion(stage,on),
  onMonitoring:phase=>plant.setMonitoring(phase),
  onEvent:log,
  detect:live?(input,signal)=>live.detect(input,signal):async(input,signal)=>{const response=await fetch('/api/attacks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(input),signal});if(!response.ok)throw Error('API error');return response.json();}
 });
 controller.start();
}catch(error){document.querySelector('#graphics-error').hidden=false;console.error(error);}
if(live&&plant){
 const started=new Set();let lastEvent=null;
 live.onTick(tick=>{
  plant.setLive(tick);
  for(const a of tick.attacks){
   if(a.source!=='recorded'||started.has(a.id))continue;started.add(a.id);
   const component=componentObject(a.componentId);
   if(!component||controller.snapshot().some(t=>t.componentId===a.componentId))continue;
   nextAttackId=a.id;
   try{controller.toggle({componentId:a.componentId,stage:`P${a.stage}`,name:`P${a.stage} / ${a.componentId}`,component,recorded:a});}finally{nextAttackId=null;}
  }
  const running=new Set(tick.attacks.map(a=>a.id));
  for(const t of controller.snapshot())if(t.attackId.startsWith('rec-')&&!running.has(t.attackId)&&t.state!=='repairing')controller.toggle(t);
  const event=tick.recorded?.event??null;
  if(event!==null&&event!==lastEvent&&!tick.recorded.components.length)log('attack',`recorded attack ${event+1} · target not documented`);
  lastEvent=event;
 });
}
const autoButton=document.querySelector('#auto');let autoTimer=null;
function autoAttack(){
 if(!plant||!controller)return;
 const busy=new Set(controller.snapshot().map(t=>t.componentId));if(busy.size>=4)return;
 const free=plant.components().filter(c=>!busy.has(c.id));if(!free.length)return;
 const target=componentObject(free[Math.floor(Math.random()*free.length)].id);
 if(target)attack(target.userData.stage,target);
}
function scheduleAuto(delay){autoTimer=setTimeout(()=>{autoAttack();scheduleAuto(2000+Math.random()*1500);},delay);}
autoButton.addEventListener('click',()=>{
 const on=autoButton.getAttribute('aria-pressed')!=='true';autoButton.setAttribute('aria-pressed',String(on));
 clearTimeout(autoTimer);autoTimer=null;if(on)scheduleAuto(800);
});
if(!plant)autoButton.hidden=true;
window.addEventListener('pagehide',()=>clearTimeout(autoTimer));
window.__plant=plant;
window.__attacks=controller;
window.addEventListener('pagehide',()=>{controller?.dispose();live?.close();});
