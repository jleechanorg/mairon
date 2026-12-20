'use strict';

// Shared payment hold: cards about real payment/billing actions are held (not clicked).
// Deliberately does NOT match a bare "checkout": a git "clean checkout of main" is not a purchase.
// A real checkout flow is matched as "proceed to checkout" / "checkout page|screen|now".
// Classic script: exposes PaymentHold on globalThis and module.exports for node --test.
const PaymentHold = (() => {
  const PAYMENT_RE = /(?:\b(?:purchase|purchases|purchasing|buy|buying|payment|payments|billing|billed|subscribe|subscription|stripe|paypal|invoice|credit card|debit card|pay now|pay with|place (?:an )?order|order now|wallet|top[- ]?up|add credits|upgrade (?:to )?(?:plus|pro|team|business))\b|(?:proceed|go)\s+to\s+checkout\b|\bcheckout\s+(?:page|screen|now|and pay)\b|結帳|下訂單|購買|结账|结帐|下单|购买|想买|購入|注文|決済|支払|チェックアウト|買う)/i;

  function paymentMatch(text) {
    const s = String(text == null ? '' : text);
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
