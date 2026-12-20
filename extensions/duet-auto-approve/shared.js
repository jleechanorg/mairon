'use strict';

// Duet Auto-Approve 1.0.0 - shared settings shape, button classification and decision rules.
// Pure functions so the same rules run in the content script, the popup and node --test.
const DAA = (() => {
  const VERSION = '1.0.0';
  const SETTINGS_DEFAULTS = {
    enabled: true,
    mode: 'all',          // 'all' = approve safe approval cards; 'strict' = only cards with explicit approval wording
    preferAlways: true,   // click "Always allow" when the card offers it
    cooldownMs: 1500,     // minimum gap between two automatic clicks anywhere on the page
  };
  const LIMITS = { cooldownMin: 250, cooldownMax: 60000 };

  const INVISIBLE_RE = /[\u200b-\u200f\u2060\u2066-\u2069\ufeff]/g;
  function cleanText(text) {
    return String(text == null ? '' : text).replace(INVISIBLE_RE, '').replace(/\s+/g, ' ').trim();
  }
  // Button labels can carry keyboard hints or trailing punctuation ("Confirm ⏎").
  function cleanLabel(text) {
    return cleanText(text).replace(/[\u21b5\u23ce\u2318\u2303\u21e7\u2325]/g, '').replace(/\s+/g, ' ').replace(/[.!]+$/, '').trim();
  }

  const ALWAYS_RE = /^(always allow|allow always|always approve|always permit|always confirm|always|remember( and allow)?)$/i;
  // Claude's session-scoped grant: persistent for this chat, but narrower than "Always allow".
  const CHAT_RE = /^(allow for this (chat|conversation|session|task)|allow (in|during) this (chat|conversation|session|task)|allow for (the )?(chat|conversation|session))$/i;
  const ONCE_RE = /^(allow once|approve once|allow this time|allow this once|only this time|just this once|once)$/i;
  const ALLOW_RE = /^(allow|approve|confirm|authorize|authorise|grant( access)?|accept|yes,? (allow|approve|confirm|continue)|allow access|approve action|confirm action|allow action|allow tool|allow claude)$/i;
  // Weaker labels only count when the card clearly talks about approval / permission.
  const WEAK_RE = /^(continue|proceed|run|run command|run anyway|yes|ok|okay|submit)$/i;
  const DENY_RE = /^(deny|decline|reject|cancel|not now|no|nope|don['\u2019]?t allow|do not allow|skip|dismiss|deny once|always deny|never allow|block|close|stop)$/i;

  function classifyLabel(label) {
    const l = cleanLabel(label);
    if (!l || l.length > 40) return '';
    if (DENY_RE.test(l)) return 'deny';
    if (ALWAYS_RE.test(l)) return 'always';
    if (CHAT_RE.test(l)) return 'chat';
    if (ONCE_RE.test(l)) return 'once';
    if (ALLOW_RE.test(l)) return 'allow';
    if (WEAK_RE.test(l)) return 'weak';
    return '';
  }

  // Card text that marks a real approval / permission / confirmation prompt.
  const APPROVAL_CONTEXT_RE = /(approv|permission|allow .{0,60}(to|access)|wants? to|would like to|is asking|asks? (for|to)|request(s|ing)? (access|permission|approval)|confirm (this |the )?(action|request|tool|command|operation)|connector|connect to|authori[sz]e|grant|access to|tool call|run (this )?command|execute|do you want|let .{0,40} (use|access|run|connect)|needs? (your )?(approval|permission)|elicitation|\bmcp\b|computer use|use (this |the )?(tool|connector|integration)|permission to)/i;

  // Strict safety denylist: these cards are never auto-approved.
  const DENY_RULES = [
    ['purchase', /\b(purchase|purchases|buy|buying|checkout|check out|payment|payments|pay|paying|billing|billed|subscribe|subscription|upgrade (to )?(plus|pro|team|business)|add (a )?(payment|card)|credit card|debit card|stripe|paypal|invoice|pricing|place (an )?order|order now|wallet|top[- ]?up|add credits)\b/i],
    ['destructive', /\b(delete|deletes|deleting|deletion|remove|removes|removing|erase|erases|destroy|reset|wipe|trash|permanently|archive all|clear (all|history)|drop (table|database)|truncate)\b/i],
    ['sign-out', /\b(sign[ -]?out|log[ -]?out|signing out|logging out|log out of|sign out of)\b/i],
    ['revoke', /\b(revok\w*|disconnect\w*|unlink|deauthori[sz]e|remove access)\b/i],
    ['external-send', /\b(send|sends|sending|publish|publishes|publishing|post|posts|posting|tweet|share publicly|submit (the |an |this )?(email|form|message)|e-?mail (to|send)|direct message|\bdm\b|reply to|forward)\b/i],
    ['account-security', /\b(change password|password|two[- ]factor|2fa|api key|secret key|security settings)\b/i],
    ['destructive-command', /(\brm\s+(-[a-z]+\s+)*-[a-z]*r|\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f|push\b[^\n]*\s(--force(?!-with-lease)\b|-f\b))|\bforce[\s-]?push|\bsudo\b|\bmkfs\b|\bdd\s+if=|\bshutdown\b|\breboot\b|\bkubectl\s+delete\b)/i],
  ];

  function denylistReason(text) {
    const t = cleanText(text);
    for (const [name, re] of DENY_RULES) {
      const m = t.match(re);
      if (m) return name + ': ' + m[0];
    }
    return null;
  }

  function hasApprovalContext(text) {
    return APPROVAL_CONTEXT_RE.test(cleanText(text));
  }

  // buttons: [{ label, role }] for the clickable buttons inside one card.
  // Returns { target: index, role } or { hold: reason } or null when the card is not an approval.
  function chooseTarget(cardText, buttons, settings) {
    const s = sanitizeSettings(settings);
    const roles = buttons.map(b => b.role || classifyLabel(b.label));
    const positives = roles.map((r, i) => ({ r, i })).filter(x => x.r && x.r !== 'deny');
    if (!positives.length) return null;
    const hasDeny = roles.includes('deny');
    const strong = positives.some(x => x.r !== 'weak');
    const context = hasApprovalContext(cardText);
    // A card is an approval prompt when it pairs an allow-type button with a deny/cancel button,
    // or when it has an allow-type button and explicit approval wording.
    if (!(strong && (hasDeny || context)) && !(positives.length && hasDeny && context)) return null;
    if (!s.enabled) return { hold: 'disabled', pending: true };
    const deny = denylistReason(cardText + ' ' + buttons.map(b => cleanLabel(b.label)).join(' '));
    if (deny) return { hold: deny, pending: true };
    if (s.mode === 'strict' && !context) return { hold: 'strict mode: no explicit approval wording', pending: true };
    const pick = (role) => { const x = positives.find(p => p.r === role); return x ? x.i : -1; };
    let idx = -1;
    if (s.preferAlways) {
      idx = pick('always');
      if (idx < 0) idx = pick('chat');
      if (idx < 0) idx = pick('allow');
      if (idx < 0) idx = pick('once');
    } else {
      idx = pick('once');
      if (idx < 0) idx = pick('allow');
      // preferAlways=false never grants a persistent "Always allow" or "Allow for this chat".
    }
    if (idx < 0 && hasDeny && context) idx = pick('weak');
    if (idx < 0) return { hold: 'no safe approve button', pending: true };
    return { target: idx, role: roles[idx] };
  }

  function sanitizeSettings(raw) {
    const out = { ...SETTINGS_DEFAULTS };
    if (!raw || typeof raw !== 'object') return out;
    if (typeof raw.enabled === 'boolean') out.enabled = raw.enabled;
    if (typeof raw.preferAlways === 'boolean') out.preferAlways = raw.preferAlways;
    if (['all', 'strict'].includes(raw.mode)) out.mode = raw.mode;
    const c = Number(raw.cooldownMs);
    if (Number.isFinite(c) && raw.cooldownMs !== null && raw.cooldownMs !== '') out.cooldownMs = Math.min(LIMITS.cooldownMax, Math.max(LIMITS.cooldownMin, Math.round(c)));
    return out;
  }

  // Stable per-card key: card text without button labels, whitespace-normalized.
  function cardKey(cardText) {
    return cleanText(cardText).toLowerCase().slice(0, 400);
  }

  return {
    VERSION, SETTINGS_DEFAULTS, LIMITS, DENY_RULES,
    ALWAYS_RE, CHAT_RE, ONCE_RE, ALLOW_RE, WEAK_RE, DENY_RE, APPROVAL_CONTEXT_RE,
    cleanText, cleanLabel, classifyLabel, denylistReason, hasApprovalContext, chooseTarget, sanitizeSettings, cardKey,
  };
})();

if (typeof module !== 'undefined' && module.exports) module.exports = DAA;
