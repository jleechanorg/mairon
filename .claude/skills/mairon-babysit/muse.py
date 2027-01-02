"""One heartbeat in a previously verified, private Muse conversation only."""
import json
from pathlib import Path
from urllib.parse import urlsplit

from cloud import aside_call, frontmost_app


def probe(binding, tag, message=None):
    # No navigation, guessed selectors, fallback chat or draft replacement.
    return "const b=" + json.dumps(binding) + ",tag=" + json.dumps(tag) + ",msg=" + json.dumps(message) + r""";
const matches = (await listBrowserTabs()).filter(t => t.url === b.url);
if (matches.length !== 1) throw Error("ambiguous tab");
await attachBrowserTab(matches[0].targetId || matches[0].id);
const result = await page.evaluate(({b, tag, msg}) => {
  const one = selector => {
    const els = document.querySelectorAll(selector);
    return els.length === 1 && els[0].getClientRects().length ? els[0] : null;
  };
  if (location.href !== b.url || one(b.identity)?.innerText.trim() !== b.account ||
      one(b.heading)?.innerText.trim() !== b.thread) return "UNVERIFIED identity";
  const history = one(b.history);
  if (!history) return "UNVERIFIED history";
  if (history.innerText.includes(tag)) return history.innerText.slice(-1000);
  const field = one(b.composer);
  if (!(field instanceof HTMLTextAreaElement) || field.disabled || field.readOnly ||
      field.value !== "") return "UNVERIFIED unavailable or occupied composer";
  if (!msg) return "READY";
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(field, msg);
  field.dispatchEvent(new Event("input", {bubbles:true}));
  const button = one(b.send);
  if (!button || button.disabled || field.value !== msg) return "UNVERIFIED draft";
  button.click();
  return "PENDING";
}, {b, tag, msg});
console.log("MUSE_RESULT=" + JSON.stringify(result));
"""


def heartbeat(state, tag, text, status):
    config = state / "muse.json"
    if (state / "aside-focus-changed").exists() or not config.is_file():
        return "UNVERIFIED focus hold or no verified Muse binding"
    binding = json.loads(config.read_text())
    url = urlsplit(binding["url"])
    if url.scheme != "https" or url.netloc != "muse.ai" or url.query or url.fragment:
        return "UNVERIFIED Muse route"
    if not all(binding.get(k) for k in ("identity", "account", "heading", "thread",
                                       "history", "composer", "send")):
        return "UNVERIFIED incomplete binding"
    focus = frontmost_app()
    if not focus or focus == "Aside" or not Path("cloud").is_file():
        return "UNVERIFIED background access"
    if "Muse: relevant existing tab found (tabs=1;" not in Path("cloud").read_text():
        return "UNVERIFIED no unique Muse tab"

    def invoke(message=None):
        data, error = aside_call(["aside", "repl", "--account", "u0",
                                  probe(binding, tag, message)], focus)
        if error or not data or "MUSE_RESULT=" not in data:
            return "UNVERIFIED " + (error or "no result")
        return json.JSONDecoder().raw_decode(data.split("MUSE_RESULT=", 1)[1])[0]

    result = invoke()
    path = Path(tag + ".request")
    if result == "READY" and not status and not path.exists():
        with path.open("x") as f:
            f.write(text)
        result = invoke(text)
    return result if result != "READY" else "UNVERIFIED no matching receipt"
