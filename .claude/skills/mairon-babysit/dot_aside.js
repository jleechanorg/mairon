async ({url, pinned, front, expected, limit, message}) => {
  const fail = code => { throw new Error(code); };
  const result = data => console.log("MAIRON_DOT=" + JSON.stringify(data));
  const selection = async () => JSON.stringify((await listBrowserTabs())
    .filter(t => t.active).map(t => [t.targetId, t.focusedWindow]));
  const before = await selection();
  let stage = "OPEN";
  let draftSubmitted = false;
  const unchanged = async () => {
    if (before !== await selection()) fail("FOCUS_CHANGED");
  };
  const field = '[contenteditable="true"][aria-label="Message"]';
  try {
    const matches = (await listBrowserTabs()).filter(t => t.url === (pinned || url));
    if (matches.length > 1) fail("AMBIGUOUS_TAB");
    if (matches[0]?.active && (matches[0].focusedWindow || front === "Aside")) fail("FOREGROUND");
    if (!matches.length && front === "Aside" && before === "[]") fail("FOREGROUND");
    let tab;
    if (matches.length) {
      try { tab = await attachBrowserTab(matches[0].targetId); }
      catch {
        if (message !== null || !pinned) return result({error:"ATTACH_FAILED",unsent:true});
        await unchanged();
      }
    }
    if (!tab) tab = await openTab(pinned || url);
    await unchanged();
    const inspect = async (action, target = message) => {
      stage = action.toUpperCase();
      await unchanged();
      const state = await tab.evaluate(({field, expected, url, pinned, action, target, limit}) => {
        const here = location.href;
        if (pinned && here !== pinned) return {error:"DESTINATION"};
        if (here !== url && !/^https:\/\/chatgpt\.com\/dots\/[a-f0-9-]{36}~[a-f0-9]{32}$/.test(here))
          return {error:"DESTINATION"};
        const text = document.body.innerText.trim();
        if (!text.split("\n").slice(-6).some(line => line.trim() === expected))
          return {error:"IDENTITY"};
        const fields = [...document.querySelectorAll(field)].filter(e => e.getClientRects().length);
        if (fields.length !== 1) return {error:"COMPOSER"};
        const editor = fields[0];
        const draft = editor.innerText.trim();
        const rich = !!editor.querySelector("img,video,[contenteditable=false]");
        if (action === "read") return {text:text.slice(-limit), destination:here};
        if (action === "classify") {
          if (rich) return {error:"DRAFT"};
          if (text.includes(target)) return {error:"ALREADY_PRESENT"};
          return {mode:!draft ? "empty" : draft === target ? "same" : "different", draft};
        }
        if (action === "prepare") {
          if (draft || rich) return {error:"DRAFT_CHANGED"};
          if (text.includes(target)) return {error:"ALREADY_PRESENT"};
          editor.focus({preventScroll:true});
          if (document.activeElement !== editor) return {error:"COMPOSER"};
        }
        if (action === "submit") {
          const buttons = [...document.querySelectorAll('button[aria-label="Send"]')]
            .filter(b => b.getClientRects().length && !b.disabled);
          if (rich || draft !== target || buttons.length !== 1) return {error:"DRAFT_UNVERIFIED"};
          buttons[0].click();
        }
        return {sent:!draft && !rich && text.includes(target)};
      }, {field, expected, url, pinned, action, target, limit});
      await unchanged();
      return state;
    };
    let ready = await inspect("read");
    for (let i=0; ready.error && i<12; i++) {
      await sleep(500);
      ready = await inspect("read");
    }
    if (ready.error || message === null) return result({...ready,unsent:true});
    const plan = await inspect("classify");
    if (plan.error) return result({...plan,unsent:true});
    if (plan.mode === "different") {
      draftSubmitted = true;
      const sentDraft = await inspect("submit", plan.draft);
      if (sentDraft.error) {
        draftSubmitted = false;
        return result({...sentDraft,unsent:true});
      }
      await sleep(2500);
      const draftReceipt = await inspect("receipt", plan.draft);
      if (draftReceipt.error || draftReceipt.sent !== true)
        return result({error:draftReceipt.error || "DRAFT_SEND_UNVERIFIED",draftSubmitted});
    }
    if (plan.mode !== "same") {
      const prepared = await inspect("prepare");
      if (prepared.error) return result({...prepared,unsent:!draftSubmitted,draftSubmitted});
      stage = "INSERT";
      await tab.keyboard.insertText(message);
    }
    const submitted = await inspect("submit");
    if (submitted.error) return result({...submitted,unsent:!draftSubmitted,draftSubmitted});
    await sleep(2500);
    result({...(await inspect("receipt")),draftMode:plan.mode,draftSubmitted});
  } catch (e) {
    result({error:["AMBIGUOUS_TAB","FOREGROUND","FOCUS_CHANGED"].includes(e.message)
      ? e.message : stage + "_FAILED",draftSubmitted});
  }
}
