/* Adapted from the Android v0.36.0 RelayScripts/ClaudeScripts structure.
 * One user-approved prompt only; no hidden endpoints, challenges or retries.
 * Requires unambiguous UI, thread, post and reply identities. */
const adapter = ({agent,op,body="",expectedUrl="",baseline="",expiresAt=0})=>{
 const host=location.hostname, path=location.pathname;
 const g=agent==="ChatGPT", m=agent==="モガドール", c=agent==="Claude";
 const origin=g?["chatgpt.com","www.chatgpt.com"].includes(host):m?host==="muse.ai":c?host==="claude.ai":false;
 if(!origin||location.protocol!=="https:"||(location.port&&location.port!=="443"))return {status:"origin"};
 const home=g?path==="/":m?path==="/thread/new":path==="/new";
 const thread=g?/^\/(?:g\/[A-Za-z0-9_-]+\/)?c\/[a-zA-Z0-9_-]+\/?$/.test(path):m?/^\/thread\/[a-zA-Z0-9-]+\/?$/.test(path)&&!home:/^\/chat\/[a-fA-F0-9-]{36}\/?$/.test(path);
 if((!home&&!thread)||location.search||location.hash)return {status:"route_not_supported"};
 if(document.querySelector('iframe[src*="challenges.cloudflare.com"],iframe[src*="recaptcha"],iframe[src*="hcaptcha"],#challenge-form'))return {status:"access_check"};
 if(document.visibilityState!=="visible")return {status:"page_hidden"};
 const vis=e=>!!e&&e.isConnected&&e.getClientRects().length>0&&getComputedStyle(e).visibility!=="hidden";
 const list=(r,s)=>Array.from(r.querySelectorAll(s)).filter(vis);
 const usable=e=>vis(e)&&!e.disabled&&!e.readOnly&&e.getAttribute("aria-disabled")!=="true";
 const norm=s=>String(s||"").replace(/\r\n/g,"\n").replace(/\u00a0/g," ").trim();
 const eq=(a,b)=>norm(a)===norm(b);
 const label=e=>(e.getAttribute("aria-label")||e.getAttribute("title")||"").trim();
 const stop=e=>/^(stop|stop generating|stop generation|stop response|停止|回答を停止|生成を停止)$/i.test(label(e))||["stop-button","stop-generating-button"].includes(e.getAttribute("data-testid"));
 const outer=a=>a.filter(e=>!a.some(x=>x!==e&&x.contains(e)));
 const join=a=>outer(a).map(e=>norm(e.innerText)).filter(Boolean).join("\n\n");
 const editorSel=g?'[data-composer-markdown][role="textbox"][contenteditable="true"],[data-composer-input] [role="textbox"][contenteditable="true"]':m?'textarea,[role="textbox"][contenteditable="true"]':'[data-testid="chat-input"][contenteditable="true"]';
 let scope=null,editor=null;
 if(c){
   const a=list(document,editorSel).filter(usable);
   if(a.length===1){editor=a[0];scope=editor.closest("[data-composer-card-holder]");}
 }else{
   const a=list(document,g?"[data-thread-scroll-footer]":"[data-hatch-composer-root]").filter(e=>list(e,editorSel).some(usable));
   if(a.length===1)scope=a[0];
   if(!a.length&&g&&home&&!list(document,"[data-virtualized-turn],[data-response-body],[data-message-author-role]").length){
     const f=list(document,editorSel).filter(usable);
     if(f.length===1){
       const p=[...new Set([f[0].closest("[data-composer-body]"),f[0].closest("form"),f[0].closest("[data-composer-root]")].filter(vis))];
       const v=p.filter(e=>list(e,editorSel).filter(usable).length===1&&list(e,"[data-composer-trailing-controls]").length===1);
       if(v.length&&v.every(x=>v.every(y=>x.contains(y)||y.contains(x))))scope=v.find(x=>v.every(y=>x.contains(y)));
     }
   }
   const f=scope?list(scope,editorSel).filter(usable):[];
   if(f.length===1)editor=f[0];
 }
 if(!scope||!editor)return {status:"composer_missing_or_ambiguous"};
 const url=location.origin+location.pathname;
 if(expectedUrl&&url!==expectedUrl)return {status:"thread_changed"};
 const busy=list(scope,"button").some(stop)||(c&&(list(scope,"[data-busy],[data-stop-arm]").length>0||list(document,'[data-testid="assistant-message"][data-busy],[data-testid="assistant-message"][data-is-streaming="true"]').length>0));
 const readEditor=()=>editor.isContentEditable?editor.innerText:editor.value;
 const plainTree=e=>{
   const nodes=Array.from(e.childNodes||[]);
   if(!nodes.length||!nodes.every(n=>n.nodeType===1&&["P","DIV"].includes(n.tagName)))return null;
   function inline(n){
     if(n.nodeType===3)return n.nodeValue||"";
     if(n.nodeType!==1)return null;
     if(n.tagName==="BR")return n.classList.contains("ProseMirror-trailingBreak")?"":"\n";
     if(!["P","DIV","SPAN","B","STRONG","I","EM","U","S","CODE","A"].includes(n.tagName))return null;
     if(["P","DIV"].includes(n.tagName)&&!nodes.includes(n))return null;
     const a=Array.from(n.childNodes).map(inline);return a.includes(null)?null:a.join("");
   }
   const a=nodes.map(inline);return a.includes(null)?null:a.join("\n");
 };
 const match=()=>eq(readEditor(),body)||(editor.isContentEditable&&plainTree(editor)!==null&&eq(plainTree(editor),body));
 // Rendered paragraphs may have extra layout newlines. Compare exact text from
 // the same unique user bubble using its rendered, textual and plain DOM forms.
 const userText=(root,blocks)=>{
   if(!root)return "";
   const candidates=[root.innerText,root.textContent,plainTree(root)];
   if(blocks.length===1)candidates.push(blocks[0].innerText,blocks[0].textContent,plainTree(blocks[0]));
   else if(blocks.length>1){
     candidates.push(blocks.map(e=>e.innerText).join("\n"),blocks.map(e=>e.textContent).join("\n"),blocks.map(e=>e.innerText).join("\n\n"));
   }
   return candidates.find(v=>typeof v==="string"&&eq(v,body))||candidates.find(v=>typeof v==="string"&&norm(v))||"";
 };
 function snapshot(){
   let u="",user="",replyId="",reply="",complete=false,empty=false,museEvidence=null;
   if(g){
     const turns=list(document,"[data-virtualized-turn]");
     if(!turns.length){
       if(home&&!document.querySelector("[data-response-body],[data-message-author-role]"))empty=true;
       else return {status:"turn_missing"};
     }else{
       const last=turns.at(-1), users=list(last,"[data-search-result-target]").filter(e=>!e.closest("[data-response-body]"));
       const p=users.length===1?list(users[0],".whitespace-pre-wrap"):[];
       user=users.length===1?userText(users[0],p):"";
       u=last.getAttribute("data-turn-key")||last.querySelector("[data-turn-key]")?.getAttribute("data-turn-key")||"";
       const raw=list(last,"[data-response-body]"), b=outer(raw.length?raw:list(last,'[data-message-author-role="assistant"]'));
       const ids=[...new Set(b.flatMap(e=>{const found=[e,...list(e,"[data-chatgpt-selection-message-id]")].map(x=>x.getAttribute("data-chatgpt-selection-message-id")||"").filter(Boolean);if(!found.length&&e.getAttribute("data-message-author-role")==="assistant"&&e.getAttribute("data-message-id"))found.push(e.getAttribute("data-message-id"));return found;}))];
       if(ids.length>1)return {status:"response_ambiguous"};
       complete=last.querySelector("[data-talvt-turn-state]")?.getAttribute("data-talvt-turn-state")==="complete";
       if(op==="observe"&&u&&u!==baseline&&eq(user,body)&&complete&&ids.length===1){replyId=ids[0];reply=join(b);}
     }
   }else if(m){
     const logs=list(document,'[role="log"]');
     if(logs.length!==1||getComputedStyle(logs[0]).flexDirection==="column-reverse")return {status:"log_ambiguous"};
     const rows=list(logs[0],"[data-message-item][data-message-role]");
     if(!rows.length){if(home&&!document.querySelector("[data-message-item]"))empty=true;else return {status:"turn_missing"};}
     else{
       const prev=rows.findLast(e=>e.getAttribute("data-message-role")==="user");
       if(prev){
         const b=list(prev,".bg-chat-user-bubble"),p=b.length===1?list(b[0],"p.whitespace-pre-wrap"):[],q=b.length===1&&!p.length?list(b[0],"[data-hatch-plain-text]"):[];
         u=prev.getAttribute("data-message-id")||"";user=b.length===1?userText(b[0],p.length?p:q):"";
       }
       const last=rows.at(-1);
       if(op==="observe"&&prev===last&&u&&u!==baseline&&eq(user,body)&&list(prev,"span.text-text-destructive").some(e=>norm(e.innerText).replace(/\s+/g,"").includes("配信が確認されていません")))return {status:"delivery_unconfirmed"};
       if(op==="observe"&&u&&u!==baseline&&eq(user,body)&&last.getAttribute("data-message-role")==="assistant"){
         const tid=last.getAttribute("data-message-turn-id")||"",group=[last];
         if(tid)for(let i=rows.length-2;i>=0;i--){if(rows[i].getAttribute("data-message-role")!=="assistant"||rows[i].getAttribute("data-message-turn-id")!==tid)break;group.unshift(rows[i]);}
         const ids=rows.filter(e=>e.getAttribute("data-message-role")==="user").map(e=>e.getAttribute("data-message-id")||"");
         if(ids.length<=256&&ids.every(v=>v&&v.length<=512))museEvidence={ids,prior:ids.at(-2)||"",adjacent:rows.indexOf(group[0])===rows.indexOf(prev)+1,unique:ids.filter(v=>v===u).length===1};
         const streaming=group.some(e=>e.getAttribute("aria-busy")==="true"||list(e,'[data-hatch-markdown-streaming="true"],[aria-busy="true"]').length);
         const b=group.flatMap(e=>list(e,"[data-hatch-assistant-message-body]"));
         const artifacts=group.some(e=>list(e,'[data-testid="hatch-chat-attachment-presentation-file"]').length);
         if(artifacts)return {status:"artifact_not_supported"};
         complete=!streaming;replyId=tid?"muse-turn:"+tid:last.getAttribute("data-message-id")||"";reply=join(b);
       }
     }
   }else{
     const logs=list(document,'[data-testid="transcript-list"]');
     if(home&&!document.querySelector('[data-testid="transcript-row"],[data-testid="user-message"],[data-testid="assistant-message"]'))empty=true;
     else{
       if(logs.length!==1||getComputedStyle(logs[0]).flexDirection==="column-reverse")return {status:"log_ambiguous"};
       const rows=list(logs[0],'[data-testid="transcript-row"]'),tail=rows.filter(e=>e.hasAttribute("data-last-message"));
       if(tail.length!==1||tail[0]!==rows.at(-1))return {status:"turn_missing"};
       const message=(r,role)=>{const a=list(r,'[data-testid="'+role+'-message"]');return a.length===1?a[0]:null;};
       const id=(e,role)=>{if(!e)return "";const v=e.getAttribute("id")||"";if(v&&!/^(_r_|base-ui-)/.test(v))return v;const k=e.getAttribute("data-turn-key")||e.closest("[data-turn-key]")?.getAttribute("data-turn-key")||"";return k?role+":"+k:"";};
       const answer=message(rows.at(-1),"assistant"),prev=answer?rows.at(-2):rows.at(-1);
       const e=prev?message(prev,"user"):null;
       if(e){u=id(e,"user");const p=outer(list(e,"p.whitespace-pre-wrap.break-words"));const candidates=[norm(p.map(x=>x.innerText).join("\n")),norm(p.map(x=>x.textContent).join("\n")),norm(e.innerText)];user=candidates.find(v=>eq(v,body))||candidates.find(Boolean)||"";}
       if(op==="observe"&&u&&u!==baseline&&eq(user,body)&&answer){
         complete=!answer.hasAttribute("data-busy")&&answer.getAttribute("data-is-streaming")!=="true"&&list(answer,'[data-testid="message-actions"]').length===1;
         replyId=id(answer,"assistant");reply=join(list(answer,"[data-perf-reply-text]"));
       }
     }
   }
   if(!empty&&(!u||!user))return {status:"post_marker_missing"};
   return {status:"ok",url,home,empty,marker:u,matched:!!u&&eq(user,body),replyId,reply,complete,busy,museEvidence};
 }
 const snap=snapshot();
 if(op==="observe")return snap;
 if(snap.status!=="ok")return snap;
 if(busy)return {status:"generating"};
 if(op==="draft"){
   if(!Number.isFinite(expiresAt)||Date.now()>=expiresAt)return {status:"grant_expired"};
   if(norm(readEditor()))return {status:"draft_exists"};
   if(list(scope,"img,[role=progressbar],[aria-busy=true]").length||Array.from(scope.querySelectorAll("input[type=file]")).some(e=>e.files?.length))return {status:"attachment_or_busy"};
   editor.focus();
   if(editor.isContentEditable){
     const range=document.createRange();range.selectNodeContents(editor);range.collapse(false);
     const sel=window.getSelection();sel.removeAllRanges();sel.addRange(range);
     document.execCommand("insertText",false,body);
   }else{
     const setter=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,"value")?.set;
     if(!setter)return {status:"unsupported_editor"};
     setter.call(editor,body);editor.dispatchEvent(new Event("input",{bubbles:true}));
   }
   return {status:editor.isConnected&&match()?"filled":"verify_pending",url,home,marker:snap.marker};
 }
 if(op==="approve"){
   if(snap.marker!==baseline||!match())return {status:"draft_or_post_changed"};
   const buttons=list(scope,"button").filter(e=>c?e.getAttribute("data-testid")==="chat-input-send":/^(send|send message|送信|メッセージを送信)$/i.test(label(e))||e.getAttribute("data-testid")==="send-button");
   if(buttons.length!==1||!usable(buttons[0]))return {status:"send_not_ready"};
   if(!Number.isFinite(expiresAt)||Date.now()>=expiresAt)return {status:"grant_expired"};
   buttons[0].click();return {status:"sent_click"};
 }
 return {status:"invalid_op"};
}
