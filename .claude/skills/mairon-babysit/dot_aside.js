async ({url, pinned, front, expected, limit, message, attachment = null}) => {
  const fail = code => { throw new Error(code); };
  const result = data => console.log("MAIRON_DOT=" + JSON.stringify(data));
  const count = (h, s) => s ? h.split(s).length - 1 : 0;
  const selection = async () => JSON.stringify((await listBrowserTabs())
    .filter(t => t.active).map(t => [t.targetId, t.focusedWindow]));
  const before = await selection();
  let stage = "OPEN";
  let draftSubmitted = false;
  let attachmentMode = null;
  let effectiveMessage = message;
  let attached = [];
  let clearAttached = async () => {};
  const unchanged = async () => {
    if (before !== await selection()) fail("FOCUS_CHANGED");
  };
  const field = '[contenteditable="true"][aria-label="Message"]';
  const fileInput = 'input[data-role="file-input"]';
  const chipSelector = '[data-composer-attachments] button[aria-label^="Remove "]';
  const sizeBanner = "Attachments must be 20 MB or smaller";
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
    const inspect = async (action, target = effectiveMessage, preCount = 0, onSubmit = null) => {
      stage = action.toUpperCase();
      if (before !== await selection()) return {error:"FOCUS_CHANGED",unsent:!draftSubmitted && action !== "receipt"};
      if (onSubmit) onSubmit();
      const state = await tab.evaluate(({field, fileInput, chipSelector, sizeBanner, expected, url, pinned, action, target, limit, preCount, attached, file, banners}) => {
        const here = location.href;
        if (pinned && here !== pinned) return {error:"DESTINATION"};
        if (here !== url && !/^https:\/\/chatgpt\.com\/dots\/[a-f0-9-]{36}~[a-f0-9]{32}$/.test(here))
          return {error:"DESTINATION"};
        const fields = [...document.querySelectorAll(field)].filter(e => e.getClientRects().length);
        if (fields.length !== 1) return {error:"COMPOSER"};
        const editor = fields[0];
        const draft = editor.innerText.trim();
        const full = document.body.innerText.trim();
        const prevVis = editor.style.visibility;
        let history;
        try { editor.style.visibility = "hidden"; history = document.body.innerText.trim(); }
        finally { editor.style.visibility = prevVis; }
        const occ = (h, s) => s ? h.split(s).length - 1 : 0;
        const nonEd = s => occ(full, s) - occ(draft, s);
        if (!history.split("\n").slice(-6).some(line => line.trim() === expected))
          return {error:"IDENTITY"};
        const chipButtons = [...document.querySelectorAll(chipSelector)];
        const chips = chipButtons.map(b => b.getAttribute("aria-label").slice(7));
        if (action === "attach_inject") {
          const inputs = [...document.querySelectorAll(fileInput)];
          if (inputs.length === 0) return {error:"ATTACH_INPUT_MISSING"};
          if (inputs.length > 1) return {error:"ATTACH_INPUT_AMBIGUOUS"};
          if (chips.length) return {error:"ATTACH_STALE"};
          const bytes = Uint8Array.from(atob(file.base64), c => c.charCodeAt(0));
          const transfer = new DataTransfer();
          transfer.items.add(new File([bytes], file.name, {type:file.type}));
          inputs[0].files = transfer.files;
          inputs[0].dispatchEvent(new Event("change", {bubbles:true}));
          return {ok:true, banners:occ(full, sizeBanner)};
        }
        if (action === "attach_verify") {
          if (occ(full, sizeBanner) > banners) return {error:"ATTACH_SIZE_ERROR"};
          const busy = document.querySelector('[data-composer-attachments] :is([data-loading-indicator],circle,[role="progressbar"],[aria-busy="true"])');
          return {ready:!busy && chips.length === 1 && chips[0] === attached[0]};
        }
        if (action === "attach_clear") {
          chipButtons.forEach(b => b.click());
          return {left:chipButtons.length};
        }
        const editorRich = !!editor.querySelector("img,video,[contenteditable=false]");
        const rich = editorRich || chips.join("\n") !== attached.join("\n");
        if (action === "read") return {text:history.slice(-limit), destination:here};
        if (action === "classify") {
          if (rich) return {error:"DRAFT"};
          if (nonEd(target) > 0) return {error:"ALREADY_PRESENT"};
          return {mode:!draft ? "empty" : draft === target ? "same" : "different", draft, preMsgCount:nonEd(target)};
        }
        if (action === "prepare") {
          if (draft || rich) return {error:"DRAFT_CHANGED"};
          if (nonEd(target) > preCount) return {error:"ALREADY_PRESENT"};
          editor.focus({preventScroll:true});
          if (document.activeElement !== editor) return {error:"COMPOSER"};
        }
        if (action === "submit") {
          const buttons = [...document.querySelectorAll('button[aria-label="Send"]')]
            .filter(b => b.getClientRects().length && !b.disabled);
          if (rich || draft !== target || buttons.length !== 1) return {error:"DRAFT_UNVERIFIED"};
          buttons[0].click();
          return {preCount:nonEd(target)};
        }
        return {sent:!draft && !editorRich && !chips.length && nonEd(target) > preCount};
      }, {field, fileInput, chipSelector, sizeBanner, expected, url, pinned, action, target, limit, preCount, attached, file: action === "attach_inject" ? attachment : null, banners: attachment?.banners ?? 0});
      await unchanged();
      return state;
    };
    let ready = await inspect("read");
    for (let i=0; ready.error && i<12; i++) {
      await sleep(500);
      ready = await inspect("read");
    }
    if (ready.error || message === null) return result({...ready,unsent:true});
    if (attachment && attachment.fallbackText && !attachment.base64) {
      effectiveMessage = message + "\n\n" + attachment.fallbackText;
      attachmentMode = "signed_gcs_link";
    }
    const plan = await inspect("classify", effectiveMessage);
    if (plan.error) return result({...plan,unsent:true,...(attachmentMode ? {attachmentMode} : {})});
    let msgPreCount = plan.preMsgCount;
    if (plan.mode === "different") {
      const sentDraft = await inspect("submit", plan.draft, 0, () => { draftSubmitted = true; });
      if (sentDraft.error) {
        draftSubmitted = false;
        return result({...sentDraft,unsent:true,...(attachmentMode ? {attachmentMode} : {})});
      }
      await sleep(2500);
      const draftReceipt = await inspect("receipt", plan.draft, sentDraft.preCount);
      if (draftReceipt.error || draftReceipt.sent !== true)
        return result({error:draftReceipt.error || "DRAFT_SEND_UNVERIFIED",draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
      msgPreCount += count(plan.draft, effectiveMessage);
    }
    if (attachment && attachment.base64) {
      clearAttached = async () => {
        const first = await inspect("attach_clear");
        if (!first.left) return !first.error;
        await sleep(500);
        return (await inspect("attach_clear")).left === 0;
      };
      const injected = await inspect("attach_inject");
      let attachErr = injected.error || null;
      if (!attachErr) {
        attachment.banners = injected.banners;
        attached = [attachment.name];
        for (let i=0, ready=0; ready < 2 && !attachErr; i++) {
          if (i === 80) { attachErr = "ATTACH_UNCONFIRMED"; break; }
          await sleep(500);
          const state = await inspect("attach_verify");
          attachErr = state.error || null;
          ready = state.ready ? ready + 1 : 0;
        }
      }
      if (attachErr === "FOCUS_CHANGED") fail("FOCUS_CHANGED");
      if (attachErr) {
        if (injected.error !== "ATTACH_STALE" && !(await clearAttached()))
          return result({error:"ATTACH_CLEANUP",unsent:!draftSubmitted,draftSubmitted});
        attached = [];
        if (!attachment.fallbackText || injected.error === "ATTACH_STALE" || plan.mode === "same")
          return result({error:attachErr,unsent:!draftSubmitted,draftSubmitted});
        effectiveMessage = message + "\n\n" + attachment.fallbackText;
        attachmentMode = "signed_gcs_fallback";
      } else {
        attachmentMode = "upload";
      }
    }
    if (plan.mode !== "same") {
      const prepared = await inspect("prepare", effectiveMessage, msgPreCount);
      if (prepared.error) {
        await clearAttached();
        return result({...prepared,unsent:!draftSubmitted,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
      }
      stage = "INSERT";
      await tab.keyboard.insertText(effectiveMessage);
    }
    const submitted = await inspect("submit", effectiveMessage);
    if (submitted.error) {
      await clearAttached();
      return result({...submitted,unsent:!draftSubmitted,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
    }
    await sleep(2500);
    result({...(await inspect("receipt", effectiveMessage, submitted.preCount)),draftMode:plan.mode,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
  } catch (e) {
    const code = ["AMBIGUOUS_TAB","FOREGROUND","FOCUS_CHANGED"].includes(e.message) ? e.message : stage + "_FAILED";
    const unsent = !draftSubmitted && ["OPEN","READ","ATTACH_INJECT","ATTACH_VERIFY","ATTACH_CLEAR","CLASSIFY","PREPARE"].includes(stage);
    if (!["SUBMIT","RECEIPT"].includes(stage)) await clearAttached().catch(() => false);
    result({error:code,unsent,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
  }
}
