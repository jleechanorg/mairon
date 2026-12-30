'use strict';

// Inventory only. Task questions and permission cards have different lifecycles.
function discover(doc) {
  const found = new Map();
  let reported = null;
  for (const a of doc.querySelectorAll('a[href*="pane=tasks"]')) {
    let url;
    try { url = new URL(a.href); } catch { continue; }
    if (url.origin !== 'https://claude.ai' || url.pathname !== '/duet' ||
        url.searchParams.get('pane') !== 'tasks') continue;
    const ids = url.searchParams.getAll('task');
    if (!ids.length) {
      const count = a.innerText.match(/\b(\d+)\s+needs? input\b/i);
      if (count) reported = Number(count[1]);
      continue;
    }
    if (ids.length !== 1 || !ids[0].trim() || found.has(ids[0])) continue;
    // Match the status span, never a question containing these words.
    if (![...a.querySelectorAll('span')].some(el => /^Needs input\s*·$/.test(el.textContent.trim()))) continue;
    const title = a.innerText.split('\n').map(x => x.trim()).find(Boolean);
    const href = 'https://claude.ai/duet?task=' + encodeURIComponent(ids[0]) + '&pane=tasks';
    found.set(ids[0], { title: title || 'Duet task', href });
  }
  const pending = doc.getElementById('duet-auto-approve-badge')?.dataset.pending;
  return { reported, tasks: [...found.values()], pending: pending == null ? null : Number(pending) };
}

function watch(env) {
  const messages = env.chrome.runtime.onMessage;
  const scan = () => {
    if (!env.chrome.runtime.id) { stop(); return null; }
    const { document: doc, location } = env;
    const badge = doc.getElementById('duet-auto-approve-badge');
    if (location.origin !== 'https://claude.ai' || !/^\/duet(?:\/|$)/.test(location.pathname)) {
      if (badge?.dataset.discoveredTasks != null) delete badge.dataset.discoveredTasks;
      return null;
    }
    const result = discover(doc);
    const count = String(result.tasks.length);
    if (badge && badge.dataset.discoveredTasks !== count) badge.dataset.discoveredTasks = count;
    return result;
  };
  const onMessage = (message, sender, reply) => {
    if (message?.type === 'duet:tasks') reply(scan());
  };
  const timer = env.setInterval(scan, 15000);
  function stop() {
    env.clearInterval(timer);
    messages.removeListener(onMessage);
  }
  messages.addListener(onMessage);
  scan();
  return stop;
}

if (typeof module !== 'undefined') module.exports = { discover, watch };
else {
  globalThis.stopDuetDiscovery?.();
  globalThis.stopDuetDiscovery = watch(globalThis);
}
