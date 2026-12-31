var sel=async()=>JSON.stringify((await listBrowserTabs()).filter(t=>t.active).map(t=>[t.targetId,t.focusedWindow]));
var before=await sel();
var initial=(await listBrowserTabs()).map(t=>t.targetId);
var tab=await openTab(cfg.url);
await sleep(6900);
var same=async()=>before===await sel()&&(await listBrowserTabs()).some(t=>!t.active&&!initial.includes(t.targetId)&&t.url.split('?')[0]===cfg.url.split('?')[0])&&await tab.evaluate(c=>location.origin+location.pathname===c.url.split('?')[0]&&[...document.querySelectorAll('[aria-label*="Google Account"]')].some(e=>e.ariaLabel.includes(c.email)),{url:cfg.url,email:cfg.email});
var activity=async()=>{
 if(!await same())return {count:null,reason:'same_check_failed'};
 let open=tab.locator('button[aria-label$=", open activity"]');
 let btnCount=await open.count();
 for(let i=0;i<10&&btnCount===0;i++){
  await sleep(1000);
  if(!await same())return {count:null,reason:'same_check_failed'};
  btnCount=await open.count();
 }
 if(btnCount===0){
  await tab.reload({waitUntil:'domcontentloaded'});
  await sleep(6900);
  if(!await same())return {count:null,reason:'same_check_failed'};
  open=tab.locator('button[aria-label$=", open activity"]');
  btnCount=await open.count();
  for(let i=0;i<10&&btnCount===0;i++){
   await sleep(1000);
   if(!await same())return {count:null,reason:'same_check_failed'};
   btnCount=await open.count();
  }
 }
 if(btnCount!==1)return {count:null,reason:'open_btn_count_'+btnCount};
 await open.click({timeout:3500});
 let lastReason='no_aside';
 for(let i=0;i<18;i++){
  await sleep(i===0?1200:800);
  const res=await tab.evaluate(()=>{
   let d=document.querySelector('aside[aria-label="Activity"]');
   if(!d)return {done:false,reason:'no_aside'};
   if(!d.innerText.includes('Gemini'))return {done:false,reason:'no_gemini_text'};
   // The Activity aside renders a skeleton ("Standing by" + aria-busy) for 3-6s
   // before live cards appear. Wait for it to finish instead of counting 0.
   if(d.querySelector('[data-testid="vega-activity-panel-skeleton"]')||d.querySelector('[aria-busy="true"]'))return {done:false,reason:'activity_loading'};
   // Current Activity layout may omit the Earlier header when no history exists
   // ("Standing by" with 0 stop controls). Treat a loaded panel without the
   // header as zero live actions only when there are no Stop controls at all;
   // otherwise keep the old fail-closed no_earlier_hdr result.
   let h=[...d.querySelectorAll('h3')].find(e=>e.innerText.trim()==='Earlier');
   let allStops=[...d.querySelectorAll('button[aria-label^="Stop "]')];
   if(!h&&allStops.length)return {done:false,reason:'no_earlier_hdr'};
   let live=h?d.innerText.split('\nEarlier\n')[0]:d.innerText;
   let actions=h?allStops.filter(e=>e.compareDocumentPosition(h)&4):[];
   let cancels=live.split('\n').filter(x=>x.trim()==='cancel').length;
   if(actions.length!==cancels)return {done:true,count:null,reason:'stop_cancel_mismatch_'+actions.length+'_'+cancels};
   if(!actions.length&&live.includes('\nreply\n'))return {done:true,count:null,reason:'reply_without_action'};
   const authPrompts=(live.match(/Sign in with Google/g)||[]).length;
   return {done:true,count:actions.length,authPrompts,reason:null};
  });
  if(res.done)return {count:res.count,authPrompts:res.authPrompts||0,reason:res.reason};
  lastReason=res.reason;
 }
 return {count:null,reason:lastReason};
};
var approveScan=()=>tab.evaluate(()=>{
 const d=document.querySelector('aside[aria-label="Activity"]');
 if(!d)return {err:'no_aside'};
 const h=[...d.querySelectorAll('h3')].find(e=>e.innerText.trim()==='Earlier');
 if(!h)return {n:0,titles:[]};
 const bs=[...d.querySelectorAll('button')].filter(b=>b.innerText.trim()==='Needs approval'&&(b.compareDocumentPosition(h)&4));
 const titles=bs.map(b=>{let n=b.parentElement,t='';for(let i=0;i<8&&n&&n!==d;i++,n=n.parentElement){const s=n.querySelector('button[aria-label^="Stop "]');if(s){t=s.getAttribute('aria-label').slice(5);break;}}return t.replace(/[^A-Za-z0-9 ._#:\/()-]/g,'').trim().slice(0,48);});
 return {n:bs.length,titles};
});
var approveClick=()=>tab.evaluate(()=>{
 const d=document.querySelector('aside[aria-label="Activity"]');
 const h=d&&[...d.querySelectorAll('h3')].find(e=>e.innerText.trim()==='Earlier');
 const b=h&&[...d.querySelectorAll('button')].find(x=>x.innerText.trim()==='Needs approval'&&(x.compareDocumentPosition(h)&4));
 if(!b)return {clicked:false};
 b.click();
 return {clicked:true};
});
var approveConfirm=()=>tab.evaluate((payRe)=>{
 const pri=[/^approve$/i,/^allow once$/i,/^allow$/i,/^yes$/i,/^confirm$/i,/^continue$/i,/^run$/i];
 const dlg=[...document.querySelectorAll('[role=dialog],[role=alertdialog],dialog[open]')].find(x=>x.offsetParent!==null||x.open);
 const d=document.querySelector('aside[aria-label="Activity"]');
 const h=d&&[...d.querySelectorAll('h3')].find(e=>e.innerText.trim()==='Earlier');
 const scope=dlg?[...dlg.querySelectorAll('button')]:(d?[...d.querySelectorAll('button')].filter(b=>!h||(b.compareDocumentPosition(h)&4)):[]);
 const head=dlg?dlg.innerText.replace(/\s+/g,' ').replace(/[^A-Za-z0-9 ._#:\/()?,-]/g,'').slice(0,80):'';
 for(const p of pri){const b=scope.find(x=>p.test(x.innerText.trim()));if(b){const label=b.innerText.trim();b.click();return {dialog:!!dlg,head,confirmed:label};}}
 // Gemini inline consent cards render Allow/Don't allow on the main canvas outside dialog/Activity.
 const hold=payRe?new RegExp(payRe.source,payRe.flags):/billing|credit card|stripe|prod deploy|force.push|delete branch|rotate secret|2fa|payment/i;
 const inline=[...document.querySelectorAll('button')].filter(x=>x.offsetParent!==null&&/^(approve|allow once|allow)$/i.test(x.innerText.trim()));
 let paymentHold=false;
 for(const b of inline){let n=b.closest('section');if(!n){n=b.parentElement;for(let k=0;k<1&&n&&n.parentElement&&n.parentElement.innerText.length<220;k++)n=n.parentElement;}const ctx=(n?n.innerText:'').replace(/\s+/g,' ').slice(0,220);if(!hold.test(ctx)){const label=b.innerText.trim();if(typeof b.scrollIntoView==='function')b.scrollIntoView({block:'center'});b.click();return {dialog:false,inline:true,head:ctx.slice(0,80),confirmed:label};}paymentHold=true;}
 return {dialog:!!dlg,head,confirmed:null,...(paymentHold?{paymentHold:true}:{})};
},cfg.payRe);
var approveCards=async(r)=>{
 if(cfg.approve===false)return r;
 const out=(o)=>{const na=o.needsApprovalRemaining!==undefined?o.needsApprovalRemaining:(o.needsApprovalFound||0);const res={...r,needsApprovalFound:0,approvedCount:0,confirmedClicks:0,clearedCount:0,replenishedCount:0,approvedTitles:[],needsApprovalRemaining:0,...o};res.needsApproval=(o.approvalAction==='unverified')?null:na;res.activeProgressing=(res.needsApproval===null||typeof r.active!=='number')?null:Math.max(0,r.active-res.needsApproval);return res;};
 const titleDropped=(preTitles,postTitles)=>{const t=preTitles&&preTitles[0];if(!t)return false;const cnt=(a)=>a.filter(x=>x===t).length;return cnt(postTitles||[])<cnt(preTitles);};
 let s=await approveScan();
 if(s.err)return out({approvalAction:'unverified',approvalReason:s.err});
 const found=s.n;
 if(!found)return out({approvalAction:'none'});
 if(cfg.approveDryRun)return out({needsApprovalFound:found,needsApprovalRemaining:found,approvedTitles:s.titles.slice(0,8),approvalAction:'dry_run'});
 const titles=[];let approved=0,confirmed=0,cleared=0,replenished=0,remaining=found,why=null,confirmLabel=null,dialogHead=null;
 for(let i=0;i<10;i++){
  if(Date.now()>=cfg.until*1000){why='expired';break;}
  if(!await same()){why='same_check_failed';break;}
  const pre=await approveScan();
  if(pre.err||!pre.n){remaining=pre.n||0;break;}
  const c=await approveClick();
  if(!c.clicked)break;
  let cf={confirmed:null};
  for(let k=0;k<5;k++){
   await sleep(k===0?1500:750);
   cf=await approveConfirm();
   if(cf.confirmed||cf.paymentHold)break;
  }
  if(cf.confirmed){confirmed++;if(!confirmLabel)confirmLabel=cf.confirmed;}
  if(cf.head&&!dialogHead)dialogHead=cf.head;
  if(cf.paymentHold){remaining=pre.n;why='payment_hold';break;}
  let post;
  if(cf.confirmed){
   for(let k=0;k<10;k++){
    await sleep(1500);
    post=await approveScan();
    if(post.err||post.n<pre.n||titleDropped(pre.titles,post.titles))break;
   }
  }else{
   post=await approveScan();
  }
  if(post.err){why=post.err;break;}
  remaining=post.n;
  const dropped=titleDropped(pre.titles,post.titles);
  if(post.n<pre.n||dropped){approved++;cleared++;if(post.n>=pre.n)replenished++;titles.push(pre.titles[0]||'');}
  else{why='button_not_cleared';break;}
 }
 const action=why==='expired'?'expired':why==='same_check_failed'?'unverified':remaining===0?'approved':'partial';
 return out({needsApprovalFound:found,approvedCount:approved,confirmedClicks:confirmed,clearedCount:cleared,replenishedCount:replenished,approvedTitles:titles.slice(0,8),needsApprovalRemaining:remaining,approvalAction:action,...(why?{approvalReason:why}:{}),...(confirmLabel?{approvalConfirm:confirmLabel}:{}),...(dialogHead?{approvalDialog:dialogHead}:{})});
};
var submit=async(box,msg)=>{
 const button=tab.locator('button[aria-label="Send message"]');
 for(let i=0;i<15&&await button.count()===0;i++)await sleep(300);
 if(await button.count()!==1)return 'unsent';
 if(!await same()||(await box.innerText()).trim().replace(/\s+/g,' ')!==msg.replace(/\s+/g,' '))return 'unsent';
 if(!cfg.pauseCheck)return 'unverified';
 try{
  const response=await fetch(cfg.pauseCheck,{cache:'no-store',credentials:'omit',redirect:'error'});
  if(response.status!==204)return response.status===409?'paused':'unverified';
 }catch{return 'unverified';}
 if(Date.now()>=cfg.until*1000)return 'expired';
 await button.click({timeout:4500});
 return null;
};
var inspect=async()=>{
 var res=await activity(),count=res.count,r={agent:cfg.alias,active:count,action:'observe',...(res.authPrompts?{authPrompts:res.authPrompts}:{}),...(res.reason?{reason:res.reason}:{})};
 if(count===null||!await same())return {...r,action:'unverified',reason:res.reason||'same_check_after'};
 r=await approveCards(r);
 if(!await same())return {...r,action:'unverified',reason:'same_check_after_approve'};
 if(!cfg.fill||count>=5)return r;
 if(cfg.live&&count!==0)return {...r,action:"busy"};
 const admission=()=>Date.now()>=cfg.until*1000?'expired':cfg.live&&(!cfg.window||cfg.window.owner!==cfg.liveOwner||cfg.window.revision!==cfg.liveRevision||cfg.window.until!==cfg.liveUntil||cfg.window.paused===true||cfg.window.claim!==cfg.marker)?'unverified':null;
 if(admission())return {...r,action:admission()};
 if(await tab.evaluate(m=>document.body.innerText.includes(m),cfg.marker))return {...r,action:'already sent'};
 await tab.locator('aside[aria-label="Activity"] button[aria-label="Close panel"]').click({timeout:3200});
 let box=tab.locator('[contenteditable=true][aria-label="Ask Gemini"]');
 if(!await same()||await box.count()!==1||(await box.innerText()).trim())return {...r,action:'draft or unverified'};
 let msg=cfg.live?cfg.marker+" "+cfg.instructions:cfg.marker+' '+(5-count)+' additional parallel activities needed. '+cfg.instructions;
 if(admission())return {...r,action:admission()};
 await box.fill(msg);
 const stopped=await submit(box,msg);
 if(stopped)return {...r,action:stopped};
 if(!await same()||(await box.innerText()).trim()||!await tab.evaluate(m=>document.body.innerText.includes(m),cfg.marker))return {...r,action:'uncertain'};
 return {...r,action:'sent',marker:cfg.marker};
};
var sendCliProbe=async(r)=>{
 if(cfg.boardWindow)return r;
 if(!cfg.cliProbe||cfg.observe_only||['sent','uncertain'].includes(r.action)||!await same())return r;
 if(Date.now()>=cfg.until*1000)return {...r,cliProbeAction:'expired'};
 if(await tab.evaluate(m=>document.body.innerText.includes(m),cfg.cliProbe.tag))return {...r,cliProbeAction:'already sent',cliProbeTag:cfg.cliProbe.tag};
 var close=tab.locator('aside[aria-label="Activity"] button[aria-label="Close panel"]');
 if(await close.count()===1)await close.click({timeout:3200});
 let box=tab.locator('[contenteditable=true][aria-label="Ask Gemini"]');
 if(!await same()||await box.count()!==1||(await box.innerText()).trim())return {...r,cliProbeAction:'draft or unverified'};
 await box.fill(cfg.cliProbe.prompt);
 const stopped=await submit(box,cfg.cliProbe.prompt);
 if(stopped)return {...r,cliProbeAction:stopped};
 if(!await same()||(await box.innerText()).trim()||!await tab.evaluate(m=>document.body.innerText.includes(m),cfg.cliProbe.tag))return {...r,cliProbeAction:'uncertain',cliProbeTag:cfg.cliProbe.tag};
 return {...r,cliProbeAction:'sent',cliProbeTag:cfg.cliProbe.tag};
};
var receipt=await inspect();
if(receipt.action!=='unverified')receipt=await sendCliProbe(receipt);
if(cfg.recovery)receipt.recovery='read_only_after_timeout';
if(receipt.action==='sent'&&await same()){
 const sent=receipt;
 await tab.reload({waitUntil:'domcontentloaded'});
 await sleep(6900);
 cfg={...cfg,fill:false,approveDryRun:true,cliProbe:null};
 const observed=await inspect();
 receipt={...observed,marker:sent.marker,refillSent:true,activeBefore:sent.active,
   action:observed.action==='unverified'?'unverified':'sent',
   markerVerified:await same()&&await tab.evaluate(m=>document.body.innerText.includes(m),sent.marker)};
}
var badgeHealth=null;
try{
 const b=await tab.evaluate(()=>{
  const el=document.querySelector('#gemini-agent-auto-approve-badge');
  if(!el)return {present:false,text:null,version:null,waitingCount:null};
  return {present:true,text:(el.textContent||'').trim(),version:(el.dataset&&el.dataset.version)||el.getAttribute('data-version')||null,waitingCount:el.getAttribute('data-sidebar-waiting')!==null?Number(el.getAttribute('data-sidebar-waiting')):null};
 });
 let isQuery=false;try{const u=new URL(String(cfg.url||''));isQuery=u.origin==='https://gemini.google.com'&&/^\/(?:u\/\d+\/)?agent\/?$/.test(u.pathname)&&(u.search.length>0||u.hash.length>0);}catch{}
 badgeHealth={selector:'#gemini-agent-auto-approve-badge',present:!!b.present,text:b.text,version:b.version,waitingCount:b.waitingCount,route:isQuery?'query_probe':'canonical',probeMissingExpected:isQuery&&!b.present};
}catch{badgeHealth={selector:'#gemini-agent-auto-approve-badge',present:false,text:null,version:null,waitingCount:null,route:'unknown',probeMissingExpected:false};}
console.log('ACTIVITY_RECEIPT '+JSON.stringify({...receipt,badgeHealth,focusPreserved:before===await sel()}));
