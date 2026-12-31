async ({url, pinned, front, expected, limit, message}) => {
  const fail = code => { throw new Error(code); };
  const result = data => console.log("MAIRON_DOT=" + JSON.stringify(data));
  const count = (h, s) => s ? h.split(s).length - 1 : 0;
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
    const inspect = async (action, target = message, preCount = 0, onSubmit = null) => {
      stage = action.toUpperCase();
      if (before !== await selection()) return {error:"FOCUS_CHANGED",unsent:!draftSubmitted};
      if (onSubmit) onSubmit();
      const state = await tab.evaluate(({field, expected, url, pinned, action, target, limit, preCount}) => {
        const here = location.href;
        if (pinned && here !== pinned) return {error:"DESTINATION"};
        if (here !== url && !/^https:\/\/chatgpt\.com\/dots\/[a-f0-9-]{36}~[a-f0-9]{32}$/.test(here))
          return {error:"DESTINATION"};
        const fields = [...document.querySelectorAll(field)].filter(e => e.getClientRects().length);
        if (fields.length !== 1) return {error:"COMPOSER"};
        const editor = fields[0];
        const parts = [];
        const walk = document.createTreeWalker(document.body, 4);
        let n;
        while ((n = walk.nextNode())) {
          if (!editor.contains(n)) parts.push(n.nodeValue);
        }
        const history = parts.join("\n").trim();
        const occ = (h, s) => s ? h.split(s).length - 1 : 0;
        if (!history.split("\n").slice(-6).some(line => line.trim() === expected))
          return {error:"IDENTITY"};
        const draft = editor.innerText.trim();
        const rich = !!editor.querySelector("img,video,[contenteditable=false]");
        if (action === "read") return {text:history.slice(-limit), destination:here};
        if (action === "classify") {
          if (rich) return {error:"DRAFT"};
          if (occ(history, target) > 0) return {error:"ALREADY_PRESENT"};
          return {mode:!draft ? "empty" : draft === target ? "same" : "different",
            draft, preDraftCount:occ(history, draft), preMsgCount:occ(history, target)};
        }
        if (action === "prepare") {
          if (draft || rich) return {error:"DRAFT_CHANGED"};
          if (occ(history, target) > preCount) return {error:"ALREADY_PRESENT"};
          editor.focus({preventScroll:true});
          if (document.activeElement !== editor) return {error:"COMPOSER"};
        }
        if (action === "submit") {
          const buttons = [...document.querySelectorAll('button[aria-label="Send"]')]
            .filter(b => b.getClientRects().length && !b.disabled);
          if (rich || draft !== target || buttons.length !== 1) return {error:"DRAFT_UNVERIFIED"};
          buttons[0].click();
          return {preCount:occ(history, target)};
        }
        return {sent:!draft && !rich && occ(history, target) > preCount};
      }, {field, expected, url, pinned, action, target, limit, preCount});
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
    let msgPreCount = plan.preMsgCount;
    if (plan.mode === "different") {
      const sentDraft = await inspect("submit", plan.draft, 0, () => { draftSubmitted = true; });
      if (sentDraft.error) {
        draftSubmitted = false;
        return result({...sentDraft,unsent:true});
      }
      await sleep(2500);
      const draftReceipt = await inspect("receipt", plan.draft, sentDraft.preCount);
      if (draftReceipt.error || draftReceipt.sent !== true)
        return result({error:draftReceipt.error || "DRAFT_SEND_UNVERIFIED",draftSubmitted});
      msgPreCount += count(plan.draft, message);
    }
    if (plan.mode !== "same") {
      const prepared = await inspect("prepare", message, msgPreCount);
      if (prepared.error) return result({...prepared,unsent:!draftSubmitted,draftSubmitted});
      stage = "INSERT";
      await tab.keyboard.insertText(message);
    }
    const submitted = await inspect("submit", message, msgPreCount);
    if (submitted.error) return result({...submitted,unsent:!draftSubmitted,draftSubmitted});
    await sleep(2500);
    result({...(await inspect("receipt", message, submitted.preCount)),draftMode:plan.mode,draftSubmitted});
  } catch (e) {
    const code = ["AMBIGUOUS_TAB","FOREGROUND","FOCUS_CHANGED"].includes(e.message) ? e.message : stage + "_FAILED";
    const unsent = !draftSubmitted && ["OPEN","READ","CLASSIFY","PREPARE"].includes(stage);
    result({error:code,unsent,draftSubmitted});
  }
}
