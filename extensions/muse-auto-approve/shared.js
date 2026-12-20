'use strict';

// Muse Auto-Approve 2.0.0 — shared settings shape and decision rules.
// Setting keys and defaults follow the installed "Auto Approve for Muse" 1.6.0 storage layout
// (chrome.storage.sync: enabled, mode, preferAlways, openBackground, includeActions, sites, chats, actions;
//  chrome.storage.local: allowOnce), so an exported 1.6.0 settings file can be imported as-is.
// Difference: fresh installs default to mode "all" with includeActions true, so approvals just work.
const MAA = (() => {
  const VERSION = '2.0.0';
  const SETTINGS_DEFAULTS = {
    enabled: true, mode: 'all', preferAlways: true, openBackground: true, includeActions: true,
    sites: [], chats: [], actions: [],
  };
  const LOCAL_DEFAULTS = { allowOnce: [], maaDenyPatterns: null, maaApprovals: 0 };

  const INVISIBLE_RE = /[\u200e\u200f\u2066-\u2069]/g;
  const HOST_RE = /(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}/i;
  const CHAT_RES = [
    /此任務來自([^。]*)。/, /此任务来自([^。]*)。/, /這是針對排定的([^。]*)任務。/, /这是预定任务([^。]*)。/,
    /this task (?:is |comes |came )?from ([^.]*)\./i, /this is for the scheduled task ([^.]*)\./i,
    /このタスクは([^。]*)から/, /このタスクは([^。]*)のため/, /これは([^。]*)という予定/,
    /(?:予定|スケジュール)されたタスク[「『“"]([^」』”"]+)[」』”"]/,
  ];
  const QUOTED_RE = /[「『“"]([^」』”"]+)[」』”"]/;
  const ACCESS_RE = /(存取|訪問|访问|開啟|打開|打开|前往|瀏覽|浏览|アクセス|閲覧|接続|開く|開きます|\b(?:access|visit|open|browse)\b)/i;
  const UPLOAD_POLICY = 'connector.browser.page.upload';
  const PURCHASE_RE = /(結帳|下訂單|購買|结账|结帐|下单|购买|想买|購入|注文|決済|支払|チェックアウト|買う|(?<!git )check ?out|place (?:an )?order|purchase|\bbuy\b|\bpayment\b|\bbilling\b|\bpay (?:now|with)\b|credit card|debit card|\bstripe\b|\bpaypal\b)/i;

  // Always-allow labels (en / zh-TW / zh-CN / ja). Broad "always allow all web access" style labels are excluded.
  const ALWAYS_RE = /^(?:一律允許|永久允許|總是允許|始終允許|永遠允許|一律允许|永久允许|总是允许|始终允许|always allow|allow always)|^(?!.*すべて).*常に許可(?:する)?$/i;
  const ONCE_RE = /^(?:(?:允許|允许|allow|approve)(?: ?(?:一次|本次|此次|once|this time))?|許可(?:する)?|(?:1|一)回だけ許可(?:する)?|今回(?:だけ|のみ)?許可(?:する)?|一度だけ許可(?:する)?)$/i;
  const DENY_RE = /^(?:拒絕|拒绝|不允許|不允许|不要|不发|封鎖|阻擋|deny|reject|block|decline|don['’]t |do not |(?:この(?:サイト|タスク)を)?(?:許可|承認)しない|却下(?:する)?|拒否(?:する)?)/i;
  const CONTEXT_RE = /(網域|域名|網路|网络|網站|网站|連線|连接|存取|访问|外聯|外联|請求|请求|審批|审批|核准|批准|權限|权限|瀏覽器|浏览器|許可|承認|アクセス|サイト|ウェブ|ブラウザ|接続|権限|リクエスト|ドメイン|ネットワーク|読み取り|書き込み|approv|domain|network|website|egress|request|access|permission|browser|https?:\/\/)/i;
  const APPROVALS_TAB_RE = /^(?:核可工具|批准|approvals|承認(?:待ち)?)$/i;

  const ALWAYS_SCOPES = ['destination', 'destination_domain'];
  const BROAD_LABEL_KINDS = ['allow_all_web_access_for_this_task'];
  const BROAD_SCOPES = ['connector_all_actions'];

  // Extra configurable holds on top of purchases (destructive shell / git actions).
  const DEFAULT_DENY_PATTERNS = [
    '\\brm\\s+(-[a-z]+\\s+)*-[a-z]*r', '\\brm\\s+--recursive\\b',
    '\\bgit\\s+checkout\\s+(-f|--force)\\b', '\\bgit\\s+reset\\s+--hard\\b', '\\bgit\\s+clean\\s+-[a-z]*f',
    '\\bgit\\s+branch\\s+-D\\b', '\\bgit\\s+push\\b[^\\n]*\\s(--force(?!-with-lease)\\b|-f\\b)', '\\bforce[\\s-]?push',
    '\\bmkfs\\b', '\\bdd\\s+if=', '\\bdrop\\s+(table|database)\\b', '\\btruncate\\s+table\\b',
  ];

  function optionRole({ kind, labelKind, scope } = {}) {
    if (kind === 'deny' || kind === 'deny_always') return 'deny';
    if (BROAD_LABEL_KINDS.includes(labelKind) || BROAD_SCOPES.includes(scope)) return '';
    if (kind === 'allow_always') {
      if (labelKind === 'allow_always' && !scope) return 'always';
      if (labelKind === 'allow_always_scoped' && ALWAYS_SCOPES.includes(scope)) return 'always';
      return '';
    }
    if (kind === 'allow_once' && (!scope || ALWAYS_SCOPES.includes(scope))) return 'once';
    return '';
  }

  function pickAllowButtons(candidates, state = '') {
    let always = null, once = null, primary = null;
    for (const c of candidates) {
      if (c.menu) { if (!always && ALWAYS_RE.test(c.text)) always = c.el; continue; }
      if (state) {
        if (!c.kind) { if (!once && c.primary) primary = primary || c.el; continue; }
        const role = optionRole(c);
        if (!always && role === 'always' && state === 'clean') always = c.el;
        else if (!once && role === 'once') once = c.el;
      } else if (!always && ALWAYS_RE.test(c.text)) always = c.el;
      else if (!once && (ONCE_RE.test(c.text) || c.primary)) once = c.el;
    }
    if (!once && primary && state === 'anomalous') once = null; // anomalous: only a confirmed once
    if (!once && !always && primary && !state) once = primary;
    return always || once ? { always, once, data: !!state, state } : null;
  }

  function takesTextRules({ state, policy, menu, buttons }) {
    if (state !== 'clean' || policy !== 'tool.web_fetch' || menu || !buttons.length) return false;
    const grants = buttons.filter(b => b.kind === 'allow_once' && b.labelKind === 'allow_all_web_access_for_this_task' && !b.scope);
    return grants.length === 1 && buttons.every(b => grants.includes(b) || optionRole(b) === 'deny');
  }

  function clickTarget(buttons, preferAlways) {
    if (!buttons) return null;
    if (preferAlways) return buttons.always || buttons.once;
    return buttons.once || (buttons.data ? null : buttons.always);
  }

  function samePick(before, after, target) {
    if (!after || after.state !== before.state) return false;
    const role = b => (target === b.always ? 'always' : target === b.once ? 'once' : '');
    return !!role(before) && role(before) === role(after);
  }

  function cleanText(text) {
    return (text || '').replace(INVISIBLE_RE, '').replace(/\s+/g, ' ').trim();
  }

  function normalizeHost(input) {
    let s = cleanText(input).toLowerCase().replace(/^\*\./, '');
    if (/^[a-z][a-z0-9+.-]*:\/\//.test(s)) {
      try { s = new URL(s).hostname; } catch { return ''; }
    }
    s = s.split(/[/?#]/)[0].split(':')[0].replace(/\.$/, '');
    const m = s.match(HOST_RE);
    return m && m[0] === s ? s : '';
  }

  const bareHost = host => host.replace(/^www\./, '');

  function hostMatches(rule, host) {
    const r = bareHost(rule.host), h = bareHost(host);
    return h === r || (!!rule.sub && h.endsWith('.' + r));
  }

  function parseCard(text, heading, policy, site) {
    const t = cleanText(text);
    const title = (heading ? cleanText(heading) : t.split(/[？?]/)[0]).slice(0, 120);
    const hostMatch = ACCESS_RE.test(title) ? title.match(HOST_RE) : null;
    let chat = '';
    for (const re of CHAT_RES) {
      const m = t.match(re);
      if (!m) continue;
      const quoted = m[1].match(QUOTED_RE);
      chat = cleanText(quoted ? quoted[1] : m[1]);
      break;
    }
    const host = hostMatch ? hostMatch[0].toLowerCase() : '';
    const uploadSite = !host && policy === UPLOAD_POLICY ? normalizeHost(site) : '';
    return { host, chat, title, action: host ? '' : title, policy: host ? '' : policy || '', site: uploadSite };
  }

  function cardKey(card) {
    const subject = card.host || card.policy || card.action || '';
    return (card.site ? subject + '@' + card.site : subject) + '|' + (card.chat || '');
  }

  function isTrusted(settings, card) {
    if (card.chat && (settings.chats || []).some(c => c.on !== false && c.name === card.chat)) return true;
    const scoped = rule => rule.on !== false && (!(rule.chats || []).length || rule.chats.includes(card.chat));
    if (card.host) return (settings.sites || []).some(s => scoped(s) && hostMatches(s, card.host));
    const sameSite = a => !a.site || hostMatches({ host: a.site, sub: !!a.sub }, card.site || '');
    const sameAction = a => sameSite(a) && ((!!a.title && a.title === card.action) || (!!a.policy && a.policy === card.policy));
    return !!card.action && (settings.actions || []).some(a => scoped(a) && sameAction(a));
  }

  function isPurchase(card) {
    if (card.purchase) return true;
    return PURCHASE_RE.test(card.title || card.action || '') || (!card.host && PURCHASE_RE.test(card.text || ''));
  }

  function compilePatterns(list) {
    const out = [];
    for (const p of Array.isArray(list) ? list : []) {
      try { out.push(new RegExp(p, 'i')); } catch (_) { /* skip invalid */ }
    }
    return out;
  }

  function denyMatch(text, patterns) {
    const t = cleanText(text);
    for (const re of patterns) { const m = t.match(re); if (m) return m[0]; }
    return null;
  }

  // Decide whether a card may be clicked automatically. Returns { ok, reason }.
  // onceOnly: the user pressed "just this once" for this key in the popup (purchases allowed then, as in 1.6.0).
  function decide(settings, card, onceOnly, denyPatterns) {
    if (!settings.enabled) return { ok: false, reason: 'disabled' };
    if (onceOnly) return { ok: true, reason: 'once' };
    if (isPurchase(card) || card.attrs?.['data-maa-purchase']) return { ok: false, reason: 'purchase' };
    if (card.attrs?.['data-maa-deny']) return { ok: false, reason: 'denylist (data-maa-deny)' };
    const hit = denyMatch(card.text || card.title || '', denyPatterns || compilePatterns(DEFAULT_DENY_PATTERNS));
    if (hit) return { ok: false, reason: 'denylist match: ' + hit };
    const website = !!(card.host || card.site);
    const inMode = (settings.mode === 'all' && (website || settings.includeActions)) || isTrusted(settings, card);
    return inMode ? { ok: true, reason: settings.mode } : { ok: false, reason: 'not trusted' };
  }

  function sanitizeSettings(raw) {
    const out = { ...SETTINGS_DEFAULTS, sites: [], chats: [], actions: [] };
    if (!raw || typeof raw !== 'object') return out;
    for (const k of ['enabled', 'preferAlways', 'openBackground', 'includeActions']) if (typeof raw[k] === 'boolean') out[k] = raw[k];
    if (['all', 'trusted'].includes(raw.mode)) out.mode = raw.mode;
    if (Array.isArray(raw.sites)) out.sites = raw.sites.filter(s => s && typeof s.host === 'string').map(s => ({ ...s, host: normalizeHost(s.host) || s.host }));
    if (Array.isArray(raw.chats)) out.chats = raw.chats.filter(c => c && typeof c.name === 'string');
    if (Array.isArray(raw.actions)) out.actions = raw.actions.filter(a => a && typeof a === 'object');
    return out;
  }

  return {
    VERSION, SETTINGS_DEFAULTS, LOCAL_DEFAULTS, DEFAULT_DENY_PATTERNS,
    ALWAYS_RE, ONCE_RE, DENY_RE, CONTEXT_RE, APPROVALS_TAB_RE, PURCHASE_RE, UPLOAD_POLICY,
    optionRole, pickAllowButtons, takesTextRules, clickTarget, samePick, cleanText, normalizeHost, hostMatches,
    parseCard, cardKey, isTrusted, isPurchase, compilePatterns, denyMatch, decide, sanitizeSettings,
  };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = MAA;
