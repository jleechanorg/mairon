import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export const DEFAULT_EXTENSION_NAME = "Gemini Agent Auto-Approve";
export const BADGE_SELECTOR = "#gemini-agent-auto-approve-badge";
export const DEFAULT_EXTENSION_REL_PATH = path.join("extensions", "gemini-agent-auto-approve");

const AGENT_PATH_RE = /^\/(?:u\/\d+\/)?agent\/?$/;
const EXT_ID_RE = /^[a-p]{32}$/;

/**
 * Strip query string and hash from a Gemini Agent URL and normalize trailing slash.
 * Persistent background tabs must use the exact canonical path without query params.
 */
export function canonicalAgentUrl(rawUrl) {
  const parsed = new URL(String(rawUrl));
  if (parsed.protocol !== "https:" || parsed.hostname !== "gemini.google.com") {
    throw new Error(`invalid_agent_origin:${parsed.origin}`);
  }
  if (!AGENT_PATH_RE.test(parsed.pathname)) {
    throw new Error(`invalid_agent_path:${parsed.pathname}`);
  }
  const normalizedPath = parsed.pathname.replace(/\/+$/, "");
  return `${parsed.origin}${normalizedPath}`;
}

export function isEphemeralProbeUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl));
    if (parsed.protocol !== "https:" || parsed.hostname !== "gemini.google.com") return false;
    if (!AGENT_PATH_RE.test(parsed.pathname)) return false;
    return parsed.search.length > 0 || parsed.hash.length > 0;
  } catch {
    return false;
  }
}

/**
 * Resolve an agent's route dynamically from live config (supports any alias,
 * with zero hardcoded G1/G2/G3 enumeration or hardcoded emails).
 */
export function resolveAgentRoute(agent, baseConfig = {}) {
  const rawUrl = agent?.canonicalUrl || agent?.url || null;
  const canonicalUrl = rawUrl ? canonicalAgentUrl(rawUrl) : null;
  const probeUrl = agent?.url || null;
  return {
    alias: agent?.alias || null,
    account: agent?.account || baseConfig?.account || null,
    profile: agent?.profile || baseConfig?.profile || null,
    email: agent?.email || null,
    canonicalUrl,
    probeUrl,
    isQueryProbe: probeUrl ? isEphemeralProbeUrl(probeUrl) : false,
  };
}

/**
 * Derive Chromium unpacked extension ID from its directory path using SHA-256
 * (first 32 hex digits mapped 0-9a-f -> a-p). Uses fs.realpathSync when path exists.
 */
export function deriveUnpackedExtensionId(extPath) {
  let resolved = path.resolve(String(extPath));
  if (fs.existsSync(resolved)) {
    resolved = fs.realpathSync(resolved);
  }
  const hex = crypto.createHash("sha256").update(resolved, "utf8").digest("hex").slice(0, 32);
  let id = "";
  for (let i = 0; i < hex.length; i++) {
    id += String.fromCharCode(97 + parseInt(hex[i], 16));
  }
  return id;
}

/**
 * Resolve extension ID from explicit override, configured extensionPath, or
 * default $HOME/extensions/gemini-agent-auto-approve via SHA-256.
 */
export function resolveExtensionId({ extensionId = null, extensionPath = null, homeDir = null } = {}) {
  const cleanId = typeof extensionId === "string" ? extensionId.trim() : "";
  if (cleanId) {
    if (!EXT_ID_RE.test(cleanId)) {
      throw new Error(`invalid_extension_id:${cleanId}`);
    }
    return cleanId;
  }
  const cleanPath = typeof extensionPath === "string" ? extensionPath.trim() : "";
  if (cleanPath) {
    return deriveUnpackedExtensionId(cleanPath);
  }
  const cleanHome = typeof homeDir === "string" ? homeDir.trim() : "";
  if (cleanHome) {
    return deriveUnpackedExtensionId(path.join(cleanHome, DEFAULT_EXTENSION_REL_PATH));
  }
  throw new Error("missing_extension_id_or_path");
}

export function classifyProfileTabs(tabs, rawCanonicalUrl) {
  const canonical = canonicalAgentUrl(rawCanonicalUrl);
  const all = tabs || [];
  let agentTabCount = 0;
  const canonicalTabs = [];
  const probeTabs = [];

  for (const tab of all) {
    const raw = String(tab.url || "");
    let base = null;
    try {
      base = canonicalAgentUrl(raw);
    } catch {
      continue;
    }
    agentTabCount++;
    if (base !== canonical) continue;
    if (isEphemeralProbeUrl(raw)) {
      probeTabs.push(tab);
    } else {
      canonicalTabs.push(tab);
    }
  }

  return {
    canonicalUrl: canonical,
    profileTabCount: all.length,
    agentTabCount,
    canonicalTabs,
    probeTabs,
  };
}

/**
 * Evaluate #gemini-agent-auto-approve-badge health separately from persistent tab health.
 */
export function evaluateBadgeHealth({
  canonicalBadge = null,
  probeBadge = null,
  probeUrl = null,
} = {}) {
  const canonicalPresent = Boolean(canonicalBadge?.present);
  const probePresent = Boolean(probeBadge?.present);
  const probeMissingExpected = Boolean(
    probeUrl && isEphemeralProbeUrl(probeUrl) && !probePresent,
  );

  if (canonicalPresent) {
    return {
      ok: true,
      status: "healthy",
      selector: BADGE_SELECTOR,
      canonicalPresent: true,
      text: canonicalBadge?.text ?? null,
      version: canonicalBadge?.version ?? null,
      waitingCount: canonicalBadge?.waitingCount ?? null,
      probePresent,
      probeMissingExpected,
      note: probeMissingExpected
        ? "canonical_badge_healthy;missing_badge_on_query_probe_expected"
        : "canonical_badge_healthy",
    };
  }

  return {
    ok: false,
    status: "missing_on_canonical",
    selector: BADGE_SELECTOR,
    canonicalPresent: false,
    text: null,
    version: null,
    waitingCount: null,
    probePresent,
    probeMissingExpected,
    note: probeMissingExpected
      ? "canonical_badge_missing;missing_badge_on_query_probe_expected"
      : "canonical_badge_missing",
  };
}

/**
 * Single authoritative Aside REPL script invoked by check.sh on scheduled ticks.
 * Uses only real Aside REPL globals: listBrowserTabs, attachBrowserTab, openTab, closeTab.
 */
export function buildRepairScript() {
  return `
var sel=async()=>JSON.stringify((await listBrowserTabs()).filter(t=>t.active).map(t=>[t.targetId,t.focusedWindow??null]));
var safeSel=async()=>{try{return await sel();}catch{return null;}};
var normUrl=(u)=>{const s=String(u||'');const q=s.search(/[?#]/);const base=(q===-1?s:s.slice(0,q)).replace(/\\/+$/,'');return {base,hasQuery:q!==-1};};
var inspectExistingTab=async(t)=>{
 const info=await t.evaluate((c)=>{
  const locBase=location.origin+location.pathname.replace(/\\/+$/,'');
  const urlMatch=locBase===c.canonicalUrl;
  const email=String(c.email||'').trim();
  let hasEmail=false;
  if(email){
   const escaped=email.replace(/[.*+?^\${}()|[\\]\\\\]/g,'\\\\$&');
   const re=new RegExp('(^|[^A-Za-z0-9._%+-])'+escaped+'($|[^A-Za-z0-9.-])','i');
   hasEmail=[...document.querySelectorAll('[aria-label*="Google Account"]')].some(e=>re.test(String(e.ariaLabel||'')));
  }
  const composer=document.querySelector('[contenteditable=true][aria-label="Ask Gemini"],textarea[aria-label="Ask Gemini"]');
  let hasDraft=false,draftCheck='clean';
  if(!composer){
   hasDraft=true;draftCheck='unsafe_missing_composer';
  }else{
   const isVisible=(el)=>!el.disabled&&!el.readOnly&&(el.offsetParent===undefined||el.offsetParent!==null);
   const hasText=[
    ...[...document.querySelectorAll('textarea')].filter(isVisible).map(el=>String(el.value||'').trim()),
    ...[...document.querySelectorAll('[contenteditable]')].filter(el=>el.getAttribute('contenteditable')!=='false'&&isVisible(el)).map(el=>String(el.innerText||el.textContent||'').trim()),
    ...[...document.querySelectorAll('input[type="text"],input:not([type]),input[type="search"],input[type="url"],input[type="email"],[role="textbox"]')].filter(isVisible).map(el=>String(el.value||el.innerText||el.textContent||'').trim()),
   ].some(v=>v.length>0);
   const scope=(typeof composer.closest==='function'&&composer.closest('form'))||composer.parentElement||null;
   const hasAttachment=Boolean(scope&&typeof scope.querySelector==='function'&&scope.querySelector('img,video,[contenteditable="false"],[data-attachment],[data-testid*="attachment"],[data-testid*="chip"],[class*="attachment"]'));
   if(hasText){hasDraft=true;draftCheck='text_draft';}
   else if(hasAttachment){hasDraft=true;draftCheck='attachment_present';}
  }
  const openBtn=document.querySelector('button[aria-label$=", open activity"]');
  const badge=document.querySelector(c.badgeSelector);
  const sameAccount=urlMatch&&hasEmail;
  return {
   urlMatch,
   sameAccount,
   healthy:sameAccount&&!!openBtn,
   hasDraft,
   draftCheck,
   badge:badge?{present:true,text:(badge.textContent||'').trim(),version:(badge.dataset&&badge.dataset.version)||badge.getAttribute('data-version')||null,waitingCount:badge.getAttribute('data-sidebar-waiting')!==null?Number(badge.getAttribute('data-sidebar-waiting')):null}:{present:false,text:null,version:null,waitingCount:null},
   reason:!email?'missing_email':(!urlMatch?'url_mismatch':(!hasEmail?'email_mismatch':(openBtn?null:'open_activity_missing')))
  };
 },{canonicalUrl:cfg.canonicalUrl,email:cfg.email||'',badgeSelector:cfg.badgeSelector||'${BADGE_SELECTOR}'});
 return {...info,active:t.active===true};
};
var before=null;
var out={agent:cfg.alias,canonicalUrl:cfg.canonicalUrl,profileTabCount:null,probeTabCount:null,duplicates:null,action:'unverified',mutated:false,focusPreserved:null};
try{
 var readOnly=Boolean(cfg.observeOnly||cfg.recovery);
 before=await safeSel();
 if(before===null){
  out={...out,action:'unverified',reason:'focus_check_failed',focusPreserved:null};
 }else{
  var tabs=await listBrowserTabs();
  var owned=new Set(cfg.ownedTargetIds||[]);
  var canonicalTabs=tabs.filter(t=>{const n=normUrl(t.url);return n.base===cfg.canonicalUrl&&!n.hasQuery;});
  var probeTabs=tabs.filter(t=>{const n=normUrl(t.url);return n.base===cfg.canonicalUrl&&n.hasQuery;});
  out={...out,profileTabCount:tabs.length,probeTabCount:probeTabs.length,duplicates:Math.max(0,canonicalTabs.length-1),focusPreserved:true};
  if(cfg.paused){
   out={...out,action:'paused'};
  }else{
   var inspected=[];
   for(const t of canonicalTabs){
    const handle=await attachBrowserTab(t.targetId);
    inspected.push({tab:t,handle,info:await inspectExistingTab(handle)});
   }
   var sameAccount=inspected.filter(e=>e.info.sameAccount===true);
   var healthy=sameAccount.find(e=>e.info.healthy===true);
   if(healthy){
    out={...out,action:'reused',targetId:healthy.tab.targetId,duplicates:Math.max(0,sameAccount.length-1),badgeHealth:{ok:Boolean(healthy.info.badge&&healthy.info.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...healthy.info.badge}};
   }else if(sameAccount.length>0){
    const cand=sameAccount.find(e=>owned.has(e.tab.targetId))||sameAccount[0];
    const badgeHealth={ok:Boolean(cand.info.badge&&cand.info.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...cand.info.badge};
    if(readOnly){
     out={...out,action:'observe_broken',targetId:cand.tab.targetId,reason:cand.info.reason||'unhealthy',hasDraft:cand.info.hasDraft,draftCheck:cand.info.draftCheck,badgeHealth};
    }else if(!owned.has(cand.tab.targetId)){
     out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:'unowned_tab',badgeHealth};
    }else if(cand.tab.active===true||cand.info.active===true){
     out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:'active_tab',badgeHealth};
    }else if(cand.info.hasDraft!==false){
     out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:cand.info.draftCheck==='unsafe_missing_composer'?'unsafe_missing_composer':(cand.info.draftCheck==='attachment_present'?'attachment_present':'draft_present'),draftCheck:cand.info.draftCheck,badgeHealth};
    }else if(before!==await safeSel()){
     out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:'focus_changed',badgeHealth,focusPreserved:false};
    }else{
     await cand.handle.reload({waitUntil:'domcontentloaded'});
     await sleep(cfg.waitMs||6900);
     const post=await inspectExistingTab(cand.handle);
     out={...out,action:'reloaded',targetId:cand.tab.targetId,mutated:true,recovered:post.healthy===true,badgeHealth:{ok:Boolean(post.badge&&post.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...post.badge}};
    }
   }else if(readOnly){
    out={...out,action:'observe_missing',...(inspected.length>0?{reason:inspected[0].info.reason||'wrong_account_tab_present'}:{})};
   }else if(inspected.length>0&&inspected.every(e=>e.info.reason==='email_mismatch')){
    out={...out,action:'restore_aborted',reason:'email_mismatch'};
   }else if(!String(cfg.email||'').trim()){
    out={...out,action:'restore_aborted',reason:'missing_email'};
   }else if(!cfg.extensionId){
    out={...out,action:'restore_aborted',reason:'missing_extension_id'};
   }else if(before!==await safeSel()){
    out={...out,action:'restore_aborted',reason:'focus_changed',focusPreserved:false};
   }else{
    const popupUrl='chrome-extension://'+cfg.extensionId+'/popup.html';
    let popupTab=null,openedHandle=null,popupTargetId=null,popupClosed=false;
    const prePopupIds=new Set(tabs.map(t=>t.targetId));
    try{
     const opened=await openTab(popupUrl);
     if(opened&&typeof opened==='object')openedHandle=opened;
     await sleep(cfg.popupWaitMs||500);
     const afterPopupTabs=await listBrowserTabs();
     const popupAdded=afterPopupTabs.filter(t=>!prePopupIds.has(t.targetId)&&String(t.url||'').startsWith(popupUrl));
     if(popupAdded.length===1){
      popupTargetId=popupAdded[0].targetId;
     }else if(openedHandle&&typeof openedHandle.targetId==='string'&&!prePopupIds.has(openedHandle.targetId)){
      popupTargetId=openedHandle.targetId;
     }else{
      out={...out,action:'restore_aborted',reason:'popup_target_count_'+popupAdded.length};
     }
     if(popupTargetId){
      popupTab=(openedHandle&&typeof openedHandle.evaluate==='function'&&openedHandle.targetId===popupTargetId)?openedHandle:await attachBrowserTab(popupTargetId);
      const meta=await popupTab.evaluate(async()=>{
       const m=(typeof chrome!=='undefined'&&chrome.runtime&&chrome.runtime.getManifest)?chrome.runtime.getManifest():{};
       const cur=(typeof chrome!=='undefined'&&chrome.tabs&&chrome.tabs.getCurrent)?await chrome.tabs.getCurrent():null;
       return {
        runtimeId:(typeof chrome!=='undefined'&&chrome.runtime&&chrome.runtime.id)||null,
        name:m.name||null,
        tabActive:cur?cur.active:null
       };
      });
      const popupEntry=afterPopupTabs.find(t=>t.targetId===popupTargetId)||popupTab;
      const asideInactive=popupEntry.active===false;
      if(meta.runtimeId!==cfg.extensionId){
       out={...out,action:'restore_aborted',reason:'popup_runtime_id_mismatch'};
      }else if(meta.name!==cfg.extensionName){
       out={...out,action:'restore_aborted',reason:'popup_name_mismatch'};
      }else if(meta.tabActive!==false||!asideInactive){
       out={...out,action:'restore_aborted',reason:'popup_not_inactive'};
      }else if(before!==await safeSel()){
       out={...out,action:'restore_aborted',reason:'focus_changed',focusPreserved:false};
      }else{
       const preCreateIds=new Set((await listBrowserTabs()).map(t=>t.targetId));
       const created=await popupTab.evaluate((url)=>chrome.tabs.create({url,active:false}),cfg.canonicalUrl);
       const chromeTabId=(created&&typeof created.id==='number')?created.id:null;
       await sleep(cfg.waitMs||6900);
       const postTabs=await listBrowserTabs();
       const added=postTabs.filter(t=>{const n=normUrl(t.url);return !preCreateIds.has(t.targetId)&&t.targetId!==popupTargetId&&t.active===false&&n.base===cfg.canonicalUrl&&!n.hasQuery;});
       if(added.length!==1){
        out={...out,action:'restore_unverified',reason:'new_target_count_'+added.length,chromeTabId,extensionId:cfg.extensionId,popupUrl,mutated:true};
       }else{
        const boundTargetId=added[0].targetId;
        const newHandle=await attachBrowserTab(boundTargetId);
        const verified=await inspectExistingTab(newHandle);
        const badgeHealth={ok:Boolean(verified.badge&&verified.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...verified.badge};
        if(!verified.sameAccount){
         out={...out,action:'restore_unverified',sameAccount:false,reason:verified.reason||'identity_mismatch',targetId:boundTargetId,chromeTabId,extensionId:cfg.extensionId,popupUrl,mutated:true,badgeHealth};
        }else if(!badgeHealth.ok){
         out={...out,action:'restore_unverified',sameAccount:true,reason:'badge_missing_after_restore',targetId:boundTargetId,chromeTabId,extensionId:cfg.extensionId,popupUrl,mutated:true,badgeHealth};
        }else{
         out={...out,action:'restored',sameAccount:true,targetId:boundTargetId,chromeTabId,extensionId:cfg.extensionId,popupUrl,mutated:true,badgeHealth};
        }
       }
      }
     }
    }catch(err){
     out={...out,action:'restore_aborted',reason:'popup_error',error:String(err&&err.message||err)};
    }finally{
     const closeHandle=popupTab||openedHandle;
     if(closeHandle){
      try{
       await closeTab(closeHandle);
       if(popupTargetId){
        const remaining=await listBrowserTabs();
        popupClosed=!remaining.some(t=>t.targetId===popupTargetId);
       }else{
        popupClosed=false;
       }
      }catch(e){
       popupClosed=false;
       console.error('popup_close_failed',e&&e.message||e);
      }
     }else{
      popupClosed=false;
     }
    }
    out.popupClosed=popupClosed;
   }
  }
 }
}catch(err){
 out={...out,action:'unverified',reason:'repair_error',error:String(err&&err.message||err)};
}
var after=await safeSel();
if(before===null||after===null){
 if(out.focusPreserved!==false)out.focusPreserved=null;
}else{
 out.focusPreserved=(before===after)&&out.focusPreserved!==false;
}
console.log('TAB_HEALTH_RECEIPT '+JSON.stringify(out));
`.trim();
}
