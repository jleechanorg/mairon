import crypto from "node:crypto";
import path from "node:path";

export const DEFAULT_EXTENSION_NAME = "Gemini Agent Auto-Approve";
export const BADGE_SELECTOR = "#gemini-agent-auto-approve-badge";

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

export function resolveExtensionId({ extensionId = null, extensionPath = null } = {}) {
  if (extensionId) {
    if (!EXT_ID_RE.test(extensionId)) {
      throw new Error(`invalid_extension_id:${extensionId}`);
    }
    return extensionId;
  }
  if (extensionPath) {
    return deriveUnpackedExtensionId(extensionPath);
  }
  throw new Error("missing_extension_id_or_path");
}

export function focusSnapshot(tabs) {
  return JSON.stringify(
    (tabs || []).filter((t) => t.active).map((t) => [t.targetId, t.focusedWindow ?? null]),
  );
}

/**
 * Classify profile tabs for a canonical Agent URL.
 * Tab counts are shared across the entire profile; ephemeral query-string probes
 * are tracked separately from persistent canonical tabs.
 */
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
 * Ensure a persistent background Gemini Agent tab exists and is healthy:
 * - Reuses a healthy existing canonical same-account tab (no duplicates).
 * - Reloads ONLY a broken, owned, inactive, same-account tab with NO drafts.
 * - Preserves active focus, user tabs, pauses, and observe-only mode.
 * - Restores a missing tab by opening the inactive extension popup, verifying
 *   runtime.id, name, and inactive state, creating the canonical tab with
 *   active: false, and closing ONLY the owned popup.
 */
export async function ensurePersistentTab({
  agent,
  canonicalUrl,
  extensionId = null,
  extensionPath = null,
  extensionName = DEFAULT_EXTENSION_NAME,
  ownedTargetIds = new Set(),
  observeOnly = false,
  paused = false,
  probeUrl = null,
  probeBadge = null,
  listBrowserTabs,
  inspectTab,
  reloadTab,
  openPopup,
}) {
  const canonical = canonicalAgentUrl(canonicalUrl);
  const initialTabs = await listBrowserTabs();
  const beforeFocus = focusSnapshot(initialTabs);
  const classified = classifyProfileTabs(initialTabs, canonical);
  const owned = ownedTargetIds instanceof Set ? ownedTargetIds : new Set(ownedTargetIds);

  const base = {
    agent,
    canonicalUrl: canonical,
    profileTabCount: classified.profileTabCount,
    agentTabCount: classified.agentTabCount,
    probeTabCount: classified.probeTabs.length,
    duplicates: Math.max(0, classified.canonicalTabs.length - 1),
  };

  if (paused) {
    return {
      ...base,
      action: "paused",
      mutated: false,
      focusPreserved: true,
    };
  }

  const inspected = [];
  for (const tab of classified.canonicalTabs) {
    const info = await inspectTab(tab);
    inspected.push({ tab, info: info || {} });
  }

  const sameAccount = inspected.filter((e) => e.info.sameAccount === true);
  const healthy = sameAccount.find((e) => e.info.healthy === true);
  if (healthy) {
    const badgeHealth = evaluateBadgeHealth({
      canonicalBadge: healthy.info.badge,
      probeBadge,
      probeUrl,
    });
    const afterFocus = focusSnapshot(await listBrowserTabs());
    return {
      ...base,
      action: "reused",
      targetId: healthy.tab.targetId,
      mutated: false,
      focusPreserved: beforeFocus === afterFocus,
      duplicates: Math.max(0, sameAccount.length - 1),
      badgeHealth,
    };
  }

  if (sameAccount.length > 0) {
    const candidate = sameAccount[0];
    const badgeHealth = evaluateBadgeHealth({
      canonicalBadge: candidate.info.badge,
      probeBadge,
      probeUrl,
    });
    if (observeOnly) {
      const afterFocus = focusSnapshot(await listBrowserTabs());
      return {
        ...base,
        action: "observe_broken",
        targetId: candidate.tab.targetId,
        mutated: false,
        focusPreserved: beforeFocus === afterFocus,
        reason: candidate.info.reason || "unhealthy",
        badgeHealth,
      };
    }

    const isOwned = owned.has(candidate.tab.targetId);
    const isInactive = candidate.tab.active !== true && candidate.info.active !== true;
    const isDraftFree = candidate.info.hasDraft === false;

    let refusedReason = null;
    if (!isOwned) refusedReason = "unowned_tab";
    else if (!isInactive) refusedReason = "active_tab";
    else if (!isDraftFree) refusedReason = "draft_present";

    if (refusedReason) {
      const afterFocus = focusSnapshot(await listBrowserTabs());
      return {
        ...base,
        action: "reload_refused",
        targetId: candidate.tab.targetId,
        mutated: false,
        refusedReason,
        focusPreserved: beforeFocus === afterFocus,
        badgeHealth,
      };
    }

    if (focusSnapshot(await listBrowserTabs()) !== beforeFocus) {
      return {
        ...base,
        action: "reload_refused",
        targetId: candidate.tab.targetId,
        mutated: false,
        refusedReason: "focus_changed",
        focusPreserved: false,
        badgeHealth,
      };
    }

    await reloadTab(candidate.tab);
    const postInfo = (await inspectTab(candidate.tab)) || {};
    const postBadge = evaluateBadgeHealth({
      canonicalBadge: postInfo.badge,
      probeBadge,
      probeUrl,
    });
    const afterFocus = focusSnapshot(await listBrowserTabs());
    return {
      ...base,
      action: "reloaded",
      targetId: candidate.tab.targetId,
      mutated: true,
      recovered: postInfo.healthy === true,
      focusPreserved: beforeFocus === afterFocus,
      badgeHealth: postBadge,
    };
  }

  if (inspected.length > 0 && sameAccount.length === 0 && observeOnly) {
    const afterFocus = focusSnapshot(await listBrowserTabs());
    return {
      ...base,
      action: "observe_missing",
      mutated: false,
      focusPreserved: beforeFocus === afterFocus,
      reason: "wrong_account_tab_present",
    };
  }

  if (observeOnly) {
    const afterFocus = focusSnapshot(await listBrowserTabs());
    return {
      ...base,
      action: "observe_missing",
      mutated: false,
      focusPreserved: beforeFocus === afterFocus,
    };
  }

  const extId = resolveExtensionId({ extensionId, extensionPath });
  const prePopupFocus = focusSnapshot(await listBrowserTabs());
  if (prePopupFocus !== beforeFocus) {
    return {
      ...base,
      action: "restore_aborted",
      reason: "focus_changed",
      mutated: false,
      popupClosed: false,
      focusPreserved: false,
    };
  }

  const popupUrl = `chrome-extension://${extId}/popup.html`;
  let popup = null;
  try {
    popup = await openPopup(popupUrl, { active: false });
    const meta = (await popup.verify()) || {};
    if (meta.runtimeId !== extId) {
      return {
        ...base,
        action: "restore_aborted",
        reason: "popup_runtime_id_mismatch",
        extensionId: extId,
        mutated: false,
        popupClosed: true,
        focusPreserved: beforeFocus === focusSnapshot(await listBrowserTabs()),
      };
    }
    if (meta.name !== extensionName) {
      return {
        ...base,
        action: "restore_aborted",
        reason: "popup_name_mismatch",
        extensionId: extId,
        mutated: false,
        popupClosed: true,
        focusPreserved: beforeFocus === focusSnapshot(await listBrowserTabs()),
      };
    }
    if (meta.active !== false) {
      return {
        ...base,
        action: "restore_aborted",
        reason: "popup_not_inactive",
        extensionId: extId,
        mutated: false,
        popupClosed: true,
        focusPreserved: beforeFocus === focusSnapshot(await listBrowserTabs()),
      };
    }
    if (focusSnapshot(await listBrowserTabs()) !== beforeFocus) {
      return {
        ...base,
        action: "restore_aborted",
        reason: "focus_changed",
        extensionId: extId,
        mutated: false,
        popupClosed: true,
        focusPreserved: false,
      };
    }

    const created = await popup.createTab({ url: canonical, active: false });
    const afterTabs = await listBrowserTabs();
    const afterFocus = focusSnapshot(afterTabs);
    const afterClassified = classifyProfileTabs(afterTabs, canonical);
    return {
      ...base,
      action: "restored",
      targetId: created?.targetId ?? created?.id ?? null,
      extensionId: extId,
      popupUrl,
      popupClosed: true,
      mutated: true,
      focusPreserved: beforeFocus === afterFocus,
      profileTabCount: afterClassified.profileTabCount,
      agentTabCount: afterClassified.agentTabCount,
    };
  } finally {
    if (popup && typeof popup.close === "function") {
      await popup.close();
    }
  }
}

/**
 * Build the self-contained Aside REPL script invoked by check.sh on scheduled
 * ticks so missing or broken persistent Gemini Agent tabs are actually repaired
 * in the real Aside browser context (respecting observeOnly, paused, focus,
 * user tabs, owned targets, and drafts).
 */
export function buildRepairScript() {
  return `
var sel=async()=>JSON.stringify((await listBrowserTabs()).filter(t=>t.active).map(t=>[t.targetId,t.focusedWindow??null]));
var probeBadgeInTab=async(t)=>{
 if(!t||typeof t.evaluate!=='function')return {present:false,text:null,version:null,waitingCount:null};
 return await t.evaluate((selector)=>{
  const el=document.querySelector(selector);
  if(!el)return {present:false,text:null,version:null,waitingCount:null};
  return {
   present:true,
   text:(el.textContent||'').trim(),
   version:(el.dataset&&el.dataset.version)||el.getAttribute('data-version')||null,
   waitingCount:el.getAttribute('data-sidebar-waiting')!==null?Number(el.getAttribute('data-sidebar-waiting')):null
  };
 },cfg.badgeSelector||'${BADGE_SELECTOR}');
};
var inspectExistingTab=async(t)=>{
 const info=await t.evaluate((c)=>{
  const urlMatch=location.origin+location.pathname.replace(/\\/+$/,'')===c.canonicalUrl;
  const hasEmail=!c.email||[...document.querySelectorAll('[aria-label*="Google Account"]')].some(e=>(e.ariaLabel||'').includes(c.email));
  const box=document.querySelector('[contenteditable=true][aria-label="Ask Gemini"]');
  const hasDraft=!!(box&&(box.innerText||'').trim().length>0);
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
  if(cfg.observeOnly||cfg.recovery){
   out={...out,action:'observe_broken',targetId:cand.tab.targetId,reason:cand.info.reason||'unhealthy',badgeHealth};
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
 }else if(cfg.observeOnly||cfg.recovery){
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
   const meta=await popupTab.evaluate(()=>{
    const m=(typeof chrome!=='undefined'&&chrome.runtime&&chrome.runtime.getManifest)?chrome.runtime.getManifest():{};
    return {runtimeId:(typeof chrome!=='undefined'&&chrome.runtime&&chrome.runtime.id)||null,name:m.name||null};
   });
   const liveTabs=await listBrowserTabs();
   const popupEntry=liveTabs.find(t=>t.targetId===popupTab.targetId)||popupTab;
   const isInactive=popupEntry.active===false;
   if(meta.runtimeId!==cfg.extensionId){
    out={...out,action:'restore_aborted',reason:'popup_runtime_id_mismatch',popupClosed:true};
   }else if(meta.name!==cfg.extensionName){
    out={...out,action:'restore_aborted',reason:'popup_name_mismatch',popupClosed:true};
   }else if(!isInactive){
    out={...out,action:'restore_aborted',reason:'popup_not_inactive',popupClosed:true};
   }else if(before!==await sel()){
    out={...out,action:'restore_aborted',reason:'focus_changed',popupClosed:true,focusPreserved:false};
   }else{
    const created=await popupTab.evaluate((url)=>chrome.tabs.create({url,active:false}),cfg.canonicalUrl);
    await sleep(cfg.waitMs||6900);
    out={...out,action:'restored',targetId:(created&&(created.targetId||created.id))||null,extensionId:cfg.extensionId,popupUrl,popupClosed:true,mutated:true};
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
