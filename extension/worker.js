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
async function checkedTab(j){
 const all=await chrome.tabs.query({});
 const matches=all.filter(t=>!t.incognito&&route(t.url)?.[0]===j.agent);
 if(matches.length!==1||matches[0].id!==j.tab)throw Error("Ambiguous target");
 const t=await chrome.tabs.get(j.tab),r=route(t.url);
 if(!r||r[0]!==j.agent||r[1]!==j.current||t.pendingUrl)throw Error("Target changed");
 return t;
}
async function selectTarget(j){
 const t=await checkedTab(j);
 if(!t.active){await chrome.tabs.update(t.id,{active:true});}
 const current=await checkedTab(j);
 if(!current.active)throw Error("tab_not_active");
 // Allow the real tab visibility event and layout to settle before requesting a write grant.
 if(!t.active)await new Promise(resolve=>setTimeout(resolve,350));
 await checkedTab(j);
}
async function run(j,args){
 const t=await checkedTab(j);
 if(!t.active)throw Error("tab_not_active");
 let timer;
 let a;
 try{a=await Promise.race([chrome.scripting.executeScript({target:{tabId:j.tab},func:adapter,args:[args]}),new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error("Page operation timed out")),8000);})]);}finally{clearTimeout(timer); }
 if(a.length!==1||!a[0].result)throw Error("no_page_result");
 return {...a[0].result,tabActive:t.active};
}
async function step(j){
 const fields={id:j.id,agent:j.agent,url:j.current,tab:j.tab};
 try{
  if(["QUEUED","READY","WAITING"].includes(j.state))await selectTarget(j);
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
  const reason=["tab_not_active","no_page_result","Target changed","Ambiguous target","Page operation timed out"].includes(e?.message)?e.message:"browser_operation_failed";
  if(port)try{await call("ext_fail",{...fields,reason});}catch(e){}
 }
}
async function openConversation(n){
 const fields={id:n.id,agent:n.agent};
 let tab=null,reason="navigation_failed";
 try{
  const grant=await call("ext_open_claim",fields);
  const targets={"ChatGPT":["chatgpt.com","www.chatgpt.com"],"モガドール":["muse.ai"],"Claude":["claude.ai"]};
  if(route(grant.url)?.[0]!==n.agent||grant.url!==n.url){reason="invalid_target";throw Error("Unexpected navigation URL");}
  const all=await chrome.tabs.query({});
  const related=all.filter(t=>{
   try{return !t.incognito&&targets[n.agent].includes(new URL(t.pendingUrl||t.url).hostname);}catch(e){return false;}
  });
  // Never replace an authentication, challenge or otherwise unsupported page.
  if(grant.tab===null){
   if(related.length){reason="existing_tab";throw Error("Existing provider tab is not ready");}
   tab=await chrome.tabs.create({url:grant.url,active:false});
  }else{
   if(related.length!==1||related[0].id!==grant.tab){reason="target_changed";throw Error("Target tab changed");}
   const t=related[0],r=route(t.url);
   if(!r||r[0]!==n.agent||r[1]!==grant.previous||t.pendingUrl){reason="target_changed";throw Error("Target changed before navigation");}
   tab=await chrome.tabs.update(t.id,{url:grant.url});
  }
  await call("ext_open_done",{...fields,success:true,tab:tab.id});
 }catch(e){
  if(port)try{await call("ext_open_done",{...fields,success:false,reason});}catch(_){}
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
  for(const n of (r.navigation||[]))await openConversation(n);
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
