import crypto from "node:crypto";
import path from "node:path";

export const DEFAULT_EXTENSION_NAME = "Gemini Agent Auto-Approve";

// Configured routes only — NO hardcoded account emails.
// Live account identity is always verified against the active DOM/config at runtime.
export const CONFIGURED_ROUTES = Object.freeze({
  G1: Object.freeze({
    profile: "u2",
    path: "/u/1/agent",
    canonicalUrl: "https://gemini.google.com/u/1/agent",
  }),
  G2: Object.freeze({
    profile: "u2",
    path: "/agent",
    canonicalUrl: "https://gemini.google.com/agent",
  }),
  G3: Object.freeze({
    profile: "u4",
    path: "/agent",
    canonicalUrl: "https://gemini.google.com/agent",
  }),
});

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
 * Evaluate extension badge health separately from persistent tab health.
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
      canonicalPresent: true,
      probePresent,
      probeMissingExpected,
      waitingCount: canonicalBadge?.waitingCount ?? null,
      note: probeMissingExpected
        ? "canonical_badge_healthy;missing_badge_on_query_probe_expected"
        : "canonical_badge_healthy",
    };
  }

  return {
    ok: false,
    status: "missing_on_canonical",
    canonicalPresent: false,
    probePresent,
    probeMissingExpected,
    waitingCount: null,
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

  // Missing canonical same-account tab.
  if (inspected.length > 0 && sameAccount.length === 0) {
    // A canonical tab exists, but belongs to the wrong account — never reload or hijack it.
    if (observeOnly) {
      const afterFocus = focusSnapshot(await listBrowserTabs());
      return {
        ...base,
        action: "observe_missing",
        mutated: false,
        focusPreserved: beforeFocus === afterFocus,
        reason: "wrong_account_tab_present",
      };
    }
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
  let popupClosed = false;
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
      popupClosed = true;
    }
    void popupClosed;
  }
}
