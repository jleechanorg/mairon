'use strict';

// Shared payment hold: cards about real payment/billing actions are held (not clicked).
// Never matches "checkout" (a git checkout is not a purchase) or bare "wallet" (e.g. "wallet cap").
// Classic script: exposes PaymentHold on globalThis and module.exports for node --test.
const PaymentHold = (() => {
  const PAYMENT_RE = /(?:\b(?:purchase|purchases|purchasing|buy|buying|payment|payments|billing|billed|subscribe|subscription|stripe|paypal|invoice|credit card|debit card|pay now|pay with|place (?:an )?order|order now|wallet (?:top[- ]?up|charge|payment|deposit|reload|refill|purchase|billing)|fund(?:ing)? (?:the |my |your )?wallet|add (?:funds |money )?to (?:the |my |your )?wallet|top[- ]?up|add credits|upgrade (?:to )?(?:plus|pro|team|business))\b|結帳|下訂單|購買|结账|结帐|下单|购买|想买|購入|注文|決済|支払|買う)/i;

  // Read-only audit cards explicitly allowlisted by the operator (Jeffrey 2026-12-25 18:32 PT).
  // Matched case-insensitively on the card title only; never widens PAYMENT_RE.
  const READ_ONLY_ALLOW = /^\s*payment contract failure audit\b/i;

  function paymentMatch(text) {
    const s = String(text == null ? '' : text);
    if (READ_ONLY_ALLOW.test(s)) return null;
    const m = s.match(PAYMENT_RE);
    return m ? m[0] : null;
  }
  function isPaymentText(text) {
    return paymentMatch(text) !== null;
  }
  return { PAYMENT_RE, paymentMatch, isPaymentText };
})();

if (typeof globalThis !== 'undefined') globalThis.PaymentHold = PaymentHold;
if (typeof module !== 'undefined' && module.exports) module.exports = PaymentHold;
