"use strict";
const $=id=>document.getElementById(id);
let tab,agent,job,url;
function current(raw){
 const u=new URL(raw);
 if(u.protocol!=="https:"||u.port||u.search||u.hash)throw Error("対象AIの会話画面を開いてください");
 const p=u.pathname;
 if(["chatgpt.com","www.chatgpt.com"].includes(u.hostname)&&/^\/(?:|(?:g\/[A-Za-z0-9_-]+\/)?c\/[A-Za-z0-9_-]+\/?)$/.test(p))return ["ChatGPT",u.origin+p];
 if(u.hostname==="muse.ai"&&/^\/thread\/(?:new|[A-Za-z0-9-]+\/?)$/.test(p))return ["モガドール",u.origin+p];
 if(u.hostname==="claude.ai"&&/^\/(?:new|chat\/[A-Fa-f0-9-]{36}\/?)$/.test(p))return ["Claude",u.origin+p];
 throw Error("認証・対象外のページでは動作しません");
}
async function call(op,fields={}){
 const r=await chrome.runtime.sendNativeMessage("com.colosseum.arena",{op,agent,url,tab:tab.id,...fields});
 if(!r?.ok)throw Error(r?.error||"Bridge error");return r;
}
async function run(args){
 const t=await chrome.tabs.get(tab.id);
 const [a,u]=current(t.url);
 if(a!==agent||u!==url)throw Error("タブが変わりました。拡張機能を開き直してください");
 const out=await chrome.scripting.executeScript({target:{tabId:tab.id},func:adapter,args:[args]});
 if(out.length!==1||!out[0].result)throw Error("ページ確認失敗");
 return out[0].result;
}
function disable(){ $("draft").disabled=true;$("reply").disabled=true; }
async function init(){
 [tab]=await chrome.tabs.query({active:true,currentWindow:true});
 [agent,url]=current(tab.url);
 const r=await call("ext_jobs");job=r.jobs[0];
 $("status").textContent=agent+" / "+(job?"許可済みジョブ":"待機中。ARENAで下書きを許可");
 $("prompt").textContent=job?.prompt||"";
 if(job){$("draft").disabled=job.tab!==null;$("reply").disabled=job.tab===null||job.marker===null;}
}
$("draft").onclick=async()=>{
 disable();
 try{
  const r=await call("ext_claim",{id:job.id});
  let result;
  try{result=await run({agent,op:"draft",body:r.prompt});}catch(e){result={status:"error"};}
  await call("ext_draft",{id:job.id,result});
  $("status").textContent=result.status==="filled"?"下書き入力済み。閉じて手動送信してください":"下書き確認失敗。ARENAで停止して確認してください";
 }catch(e){$("status").textContent=e.message;}
};
$("reply").onclick=async()=>{
 disable();
 try{
  const args={agent,op:"observe",body:job.prompt,baseline:job.marker};
  const a=await run(args);
  await new Promise(r=>setTimeout(r,350));
  const b=await run(args);
  if(a.status!=="ok"||b.status!=="ok"||!a.complete||!b.complete||!a.matched||!b.matched||a.busy||b.busy||!a.replyId||a.replyId!==b.replyId||a.reply!==b.reply||a.marker!==b.marker||a.url!==b.url)throw Error("回答が未完成、または一致を確認できません");
  await call("ext_reply",{id:job.id,result:b});
  $("status").textContent="回答取り込み完了";
 }catch(e){$("status").textContent=e.message;$("reply").disabled=false;}
};
init().catch(e=>{$("status").textContent=e.message;disable();});
