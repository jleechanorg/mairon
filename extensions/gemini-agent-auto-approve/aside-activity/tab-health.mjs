import crypto from "node:crypto";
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
 * (first 32 hex digits mapped 0-9a-f -> a-p).
 */
export function deriveUnpackedExtensionId(extPath) {
  const resolved = path.resolve(String(extPath));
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
    if (raw === canonical) {
      canonicalTabs.push(tab);
    } else if (isEphemeralProbeUrl(raw)) {
      probeTabs.push(tab);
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
 * A missing badge on a query-string probe route (e.g. ?pageId=none) does NOT
 * mark the canonical persistent tab broken.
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
 * Single authoritative Aside REPL script invoked by check.sh on scheduled ticks:
 * - Reuses a healthy canonical same-account tab (no duplicates).
 * - Reloads ONLY a broken, owned (by real Aside targetId), inactive, same-account
 *   tab with NO editable drafts (textarea, [contenteditable], or active input).
 * - In observeOnly / recovery mode: queries tabs & badge health with ZERO mutations
 *   (no create, no reload, no popup open/close).
 * - Restores a missing tab via inactive popup chrome-extension://<ID>/popup.html,
 *   verifying chrome.runtime.id, manifest.name, chrome.tabs.getCurrent().active === false,
 *   and Aside tab inactive state; calls chrome.tabs.create({url, active: false});
 *   re-enumerates listBrowserTabs() to bind the EXACT new inactive Aside targetId
 *   (never storing the numeric Chrome tab id); verifies identity + badge before
 *   reporting restored; and closes ONLY the owned popup.
 */
export function buildRepairScript() {
  return `
var sel=async()=>JSON.stringify((await listBrowserTabs()).filter(t=>t.active).map(t=>[t.targetId,t.focusedWindow??null]));
var inspectExistingTab=async(t)=>{
 const info=await t.evaluate((c)=>{
  const urlMatch=location.origin+location.pathname.replace(/\\/+$/,'')===c.canonicalUrl;
  const hasEmail=!c.email||[...document.querySelectorAll('[aria-label*="Google Account"]')].some(e=>(e.ariaLabel||'').includes(c.email));
  const isVisible=(el)=>!el.disabled&&!el.readOnly&&(el.offsetParent===undefined||el.offsetParent!==null);
  const hasDraft=[
   ...[...document.querySelectorAll('textarea')].filter(isVisible).map(el=>String(el.value||'').trim()),
   ...[...document.querySelectorAll('[contenteditable]')].filter(el=>el.getAttribute('contenteditable')!=='false').map(el=>String(el.innerText||el.textContent||'').trim()),
   ...[...document.querySelectorAll('input[type="text"],input:not([type]),input[type="search"],input[type="url"],input[type="email"],[role="textbox"]')].filter(isVisible).map(el=>String(el.value||el.innerText||el.textContent||'').trim()),
  ].some(v=>v.length>0);
  const openBtn=document.querySelector('button[aria-label$=", open activity"]');
  const badge=document.querySelector(c.badgeSelector);
  return {
   urlMatch,
   sameAccount:urlMatch&&hasEmail,
   healthy:urlMatch&&hasEmail&&!!openBtn,
   hasDraft,
   badge:badge?{present:true,text:(badge.textContent||'').trim(),version:(badge.dataset&&badge.dataset.version)||badge.getAttribute('data-version')||null,waitingCount:badge.getAttribute('data-sidebar-waiting')!==null?Number(badge.getAttribute('data-sidebar-waiting')):null}:{present:false,text:null,version:null,waitingCount:null},
   reason:openBtn?null:'open_activity_missing'
  };
 },{canonicalUrl:cfg.canonicalUrl,email:cfg.email||'',badgeSelector:cfg.badgeSelector||'${BADGE_SELECTOR}'});
 return {...info,active:t.active===true};
};
var readOnly=Boolean(cfg.observeOnly||cfg.recovery);
var before=await sel();
var tabs=await listBrowserTabs();
var owned=new Set(cfg.ownedTargetIds||[]);
var canonicalTabs=tabs.filter(t=>t.url===cfg.canonicalUrl);
var probeTabs=tabs.filter(t=>typeof t.url==='string'&&t.url.startsWith(cfg.canonicalUrl)&&(t.url.includes('?')||t.url.includes('#')));
var out={agent:cfg.alias,canonicalUrl:cfg.canonicalUrl,profileTabCount:tabs.length,probeTabCount:probeTabs.length,duplicates:Math.max(0,canonicalTabs.length-1),action:'unverified',mutated:false,focusPreserved:true};
if(cfg.paused){
 out={...out,action:'paused'};
}else{
 var inspected=[];
 for(const t of canonicalTabs){
  const handle=typeof attachTab==='function'?await attachTab(t.targetId):t;
  inspected.push({tab:t,handle,info:await inspectExistingTab(handle)});
 }
 var sameAccount=inspected.filter(e=>e.info.sameAccount===true);
 var healthy=sameAccount.find(e=>e.info.healthy===true);
 if(healthy){
  out={...out,action:'reused',targetId:healthy.tab.targetId,duplicates:Math.max(0,sameAccount.length-1),badgeHealth:{ok:Boolean(healthy.info.badge&&healthy.info.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...healthy.info.badge}};
 }else if(sameAccount.length>0){
  const cand=sameAccount[0];
  const badgeHealth={ok:Boolean(cand.info.badge&&cand.info.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...cand.info.badge};
  if(readOnly){
   out={...out,action:'observe_broken',targetId:cand.tab.targetId,reason:cand.info.reason||'unhealthy',hasDraft:cand.info.hasDraft,badgeHealth};
  }else if(!owned.has(cand.tab.targetId)){
   out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:'unowned_tab',badgeHealth};
  }else if(cand.tab.active===true||cand.info.active===true){
   out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:'active_tab',badgeHealth};
  }else if(cand.info.hasDraft!==false){
   out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:'draft_present',badgeHealth};
  }else if(before!==await sel()){
   out={...out,action:'reload_refused',targetId:cand.tab.targetId,refusedReason:'focus_changed',badgeHealth,focusPreserved:false};
  }else{
   await cand.handle.reload({waitUntil:'domcontentloaded'});
   await sleep(cfg.waitMs||6900);
   const post=await inspectExistingTab(cand.handle);
   out={...out,action:'reloaded',targetId:cand.tab.targetId,mutated:true,recovered:post.healthy===true,badgeHealth:{ok:Boolean(post.badge&&post.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...post.badge}};
  }
 }else if(readOnly){
  out={...out,action:'observe_missing',...(inspected.length>0?{reason:'wrong_account_tab_present'}:{})};
 }else if(!cfg.extensionId){
  out={...out,action:'restore_aborted',reason:'missing_extension_id'};
 }else if(before!==await sel()){
  out={...out,action:'restore_aborted',reason:'focus_changed',focusPreserved:false};
 }else{
  const popupUrl='chrome-extension://'+cfg.extensionId+'/popup.html';
  let popupTab=null;
  try{
   popupTab=await openTab(popupUrl,{active:false});
   await sleep(cfg.popupWaitMs||500);
   const meta=await popupTab.evaluate(async()=>{
    const m=(typeof chrome!=='undefined'&&chrome.runtime&&chrome.runtime.getManifest)?chrome.runtime.getManifest():{};
    const cur=(typeof chrome!=='undefined'&&chrome.tabs&&chrome.tabs.getCurrent)?await chrome.tabs.getCurrent():null;
    return {
     runtimeId:(typeof chrome!=='undefined'&&chrome.runtime&&chrome.runtime.id)||null,
     name:m.name||null,
     tabActive:cur?cur.active:null
    };
   });
   const liveTabs=await listBrowserTabs();
   const popupEntry=liveTabs.find(t=>t.targetId===popupTab.targetId)||popupTab;
   const asideInactive=popupEntry.active===false;
   if(meta.runtimeId!==cfg.extensionId){
    out={...out,action:'restore_aborted',reason:'popup_runtime_id_mismatch',popupClosed:true};
   }else if(meta.name!==cfg.extensionName){
    out={...out,action:'restore_aborted',reason:'popup_name_mismatch',popupClosed:true};
   }else if(meta.tabActive!==false||!asideInactive){
    out={...out,action:'restore_aborted',reason:'popup_not_inactive',popupClosed:true};
   }else if(before!==await sel()){
    out={...out,action:'restore_aborted',reason:'focus_changed',popupClosed:true,focusPreserved:false};
   }else{
    const preCreateIds=new Set((await listBrowserTabs()).map(t=>t.targetId));
    const created=await popupTab.evaluate((url)=>chrome.tabs.create({url,active:false}),cfg.canonicalUrl);
    const chromeTabId=(created&&typeof created.id==='number')?created.id:null;
    await sleep(cfg.waitMs||6900);
    const postTabs=await listBrowserTabs();
    const added=postTabs.filter(t=>!preCreateIds.has(t.targetId)&&t.targetId!==popupTab.targetId&&t.active===false&&t.url===cfg.canonicalUrl);
    if(added.length!==1){
     out={...out,action:'restore_unverified',reason:'new_target_count_'+added.length,chromeTabId,extensionId:cfg.extensionId,popupUrl,popupClosed:true,mutated:true};
    }else{
     const boundTargetId=added[0].targetId;
     const newHandle=typeof attachTab==='function'?await attachTab(boundTargetId):added[0];
     const verified=await inspectExistingTab(newHandle);
     const badgeHealth={ok:Boolean(verified.badge&&verified.badge.present),selector:cfg.badgeSelector||'${BADGE_SELECTOR}',...verified.badge};
     if(!verified.sameAccount){
      out={...out,action:'restore_unverified',reason:'identity_mismatch',targetId:boundTargetId,chromeTabId,extensionId:cfg.extensionId,popupUrl,popupClosed:true,mutated:true,badgeHealth};
     }else if(!badgeHealth.ok){
      out={...out,action:'restore_unverified',reason:'badge_missing_after_restore',targetId:boundTargetId,chromeTabId,extensionId:cfg.extensionId,popupUrl,popupClosed:true,mutated:true,badgeHealth};
     }else{
      out={...out,action:'restored',targetId:boundTargetId,chromeTabId,extensionId:cfg.extensionId,popupUrl,popupClosed:true,mutated:true,badgeHealth};
     }
    }
   }
  }finally{
   if(popupTab&&typeof popupTab.close==='function')await popupTab.close();
  }
 }
}
out.focusPreserved=(before===await sel())&&out.focusPreserved!==false;
console.log('TAB_HEALTH_RECEIPT '+JSON.stringify(out));
`.trim();
}
