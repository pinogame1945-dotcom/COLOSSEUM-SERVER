"use strict";
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
const tabs=[
 {id:1,active:true,url:"https://chatgpt.com/c/first",incognito:false},
 {id:2,active:false,url:"https://muse.ai/thread/first",incognito:false}
];
const switched=[],executed=[];
const stubEvent={addListener(){}};
const chrome={
 tabs:{
  query:async()=>tabs.map(t=>({...t})),
  get:async id=>({...tabs.find(t=>t.id===id)}),
  update:async(id,patch)=>{assert.deepEqual(Object.keys(patch),["active"]);assert.equal(patch.active,true);for(const t of tabs)t.active=t.id===id;switched.push(id);return {...tabs.find(t=>t.id===id)};}
 },
 scripting:{executeScript:async req=>{const t=tabs.find(t=>t.id===req.target.tabId);assert(t.active);executed.push(req.args[0]);return [{result:{status:"ok"}}];}},
 runtime:{onStartup:stubEvent,onInstalled:stubEvent},
 alarms:{onAlarm:stubEvent,create(){}},
 action:{setBadgeText(){}}
};
const code=fs.readFileSync("extension/worker.js","utf8").replace(/\ntick\(\);\s*$/,"\n");
const ctx=vm.createContext({chrome,crypto:{randomUUID:()=>"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},importScripts(){},adapter(){},setInterval(){},setTimeout,clearTimeout,URL});
vm.runInContext(code,ctx);
(async()=>{
 const j={agent:"モガドール",tab:2,current:tabs[1].url},g={agent:"ChatGPT",tab:1,current:tabs[0].url};
 await ctx.selectTarget(j);
 const body="【議題】\nhello\n\n[ChatGPT]\nanswer";
 const out=await ctx.run(j,{op:"draft",body});
 assert(out.tabActive);assert.equal(executed[0].body,body);
 await ctx.selectTarget(g);
 await ctx.run(g,{op:"observe",body:"test"});
 assert.deepEqual(switched,[2,1]);
 await assert.rejects(()=>ctx.run(j,{op:"observe"}));
 await assert.rejects(()=>ctx.selectTarget({...j,current:"https://muse.ai/thread/different"}));
 assert.equal(executed.length,2);
 // The actual adapter rejects a hidden page without touching any composer.
 const ac=vm.createContext({location:{hostname:"muse.ai",pathname:"/thread/first",protocol:"https:",port:"",search:"",hash:""},document:{querySelector:()=>null,visibilityState:"hidden"}});
 vm.runInContext(fs.readFileSync("extension/adapter.js","utf8")+"\nthis.check=adapter;",ac);
 assert.equal(ac.check({agent:"モガドール",op:"observe"}).status,"page_hidden");
 console.log("Foreground tab and exact relay payload fixture PASS");
})().catch(e=>{console.error(e);process.exitCode=1;});
