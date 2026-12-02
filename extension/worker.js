"use strict";
importScripts("adapter.js");
let port=null,pending=null,running=false,epoch=crypto.randomUUID();
function disconnect(){
 const p=port;port=null;
 if(pending){const q=pending;pending=null;clearTimeout(q.timer);q.reject(Error("Bridge disconnected"));}
 if(p)try{p.disconnect();}catch(e){}
}
function connect(){
 if(port)return;
 epoch=crypto.randomUUID();
 const p=chrome.runtime.connectNative("com.colosseum.arena");port=p;
 p.onMessage.addListener(r=>{
  if(port!==p||!pending)return;
  const q=pending;pending=null;clearTimeout(q.timer);
  if(r?.ok)q.resolve(r);else q.reject(Error(r?.error||"Bridge rejected"));
 });
 p.onDisconnect.addListener(()=>{void chrome.runtime.lastError;if(port===p)disconnect();});
}
function call(op,fields={}){
 return new Promise((resolve,reject)=>{
  if(!port||pending){reject(Error("Bridge unavailable"));return;}
  const timer=setTimeout(disconnect,10000);
  pending={resolve,reject,timer};
  try{port.postMessage({op,epoch,...fields});}catch(e){disconnect();}
 });
}
function route(raw){
 try{
  const u=new URL(raw),p=u.pathname;
  if(u.protocol!=="https:"||u.port||u.search||u.hash)return null;
  if(["chatgpt.com","www.chatgpt.com"].includes(u.hostname)&&/^\/(?:|(?:g\/[A-Za-z0-9_-]+\/)?c\/[A-Za-z0-9_-]+\/?)$/.test(p))return ["ChatGPT",u.origin+p];
  if(u.hostname==="muse.ai"&&/^\/thread\/(?:new|[A-Za-z0-9-]+\/?)$/.test(p))return ["モガドール",u.origin+p];
  if(u.hostname==="claude.ai"&&/^\/(?:new|chat\/[A-Fa-f0-9-]{36}\/?)$/.test(p))return ["Claude",u.origin+p];
 }catch(e){}
 return null;
}
async function run(j,args){
 const all=await chrome.tabs.query({});
 const matches=all.filter(t=>!t.incognito&&route(t.url)?.[0]===j.agent);
 if(matches.length!==1||matches[0].id!==j.tab)throw Error("Ambiguous target");
 const t=await chrome.tabs.get(j.tab),r=route(t.url);
 if(!r||r[0]!==j.agent||r[1]!==j.current||t.pendingUrl)throw Error("Target changed");
 let timer;
 let a;
 try{a=await Promise.race([chrome.scripting.executeScript({target:{tabId:j.tab},func:adapter,args:[args]}),new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error("Page operation timed out")),8000);})]);}finally{clearTimeout(timer); }
 if(a.length!==1||!a[0].result)throw Error("No result");
 return a[0].result;
}
async function step(j){
 const fields={id:j.id,agent:j.agent,url:j.current,tab:j.tab};
 try{
  if(j.state==="QUEUED"){
   const r=await call("ext_claim",fields);
   const result=await run(j,{agent:j.agent,op:"draft",body:r.prompt,expectedUrl:j.url,expiresAt:r.expiresAt});
   await call("ext_draft",{...fields,result});
  }else if(j.state==="READY"){
   const r=await call("ext_begin_send",fields);
   const result=await run(j,{agent:j.agent,op:"approve",body:r.prompt,expectedUrl:j.url,baseline:r.marker,expiresAt:r.expiresAt});
   await call("ext_sent",{...fields,result});
  }else if(j.state==="WAITING"){
   const result=await run(j,{agent:j.agent,op:"observe",body:j.prompt,baseline:j.marker,expectedUrl:j.current});
   await call("ext_observe",{...fields,result});
  }else if(["DRAFTING","SENDING"].includes(j.state)){
   await call("ext_fail",fields);
  }
 }catch(e){
  if(port)try{await call("ext_fail",fields);}catch(e){}
 }
}
async function tick(){
 if(running)return;running=true;
 try{
  connect();
  const tabs=(await chrome.tabs.query({})).flatMap(t=>{
   const r=route(t.url);
   return r&&!t.pendingUrl&&!t.incognito&&Number.isInteger(t.id)?[{agent:r[0],url:r[1],tab:t.id}]:[];
  });
  const r=await call("ext_scan",{tabs});
  for(const j of r.jobs)await step(j);
  chrome.action.setBadgeText({text:"ON"});
 }catch(e){disconnect();chrome.action.setBadgeText({text:"OFF"});}
 finally{running=false;}
}
chrome.runtime.onStartup.addListener(tick);
chrome.runtime.onInstalled.addListener(tick);
chrome.alarms.onAlarm.addListener(a=>{if(a.name==="arena-health")tick();});
chrome.alarms.create("arena-health",{periodInMinutes:0.5});
setInterval(tick,2000);
tick();
