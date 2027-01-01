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
  const unchanged = async () => {
    if (before !== await selection()) fail("FOCUS_CHANGED");
  };
  const field = '[contenteditable="true"][aria-label="Message"]';
  const fileInput = 'input[data-role="file-input"]';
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
      const state = await tab.evaluate(({field, fileInput, sizeBanner, expected, url, pinned, action, target, limit, preCount}) => {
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
        if (action === "attach_probe") {
          const inputs = [...document.querySelectorAll(fileInput)];
          if (inputs.length === 0) return {error:"ATTACH_INPUT_MISSING"};
          if (inputs.length > 1) return {error:"ATTACH_INPUT_AMBIGUOUS"};
          return {ok:true};
        }
        if (action === "attach_verify") {
          if (full.includes(sizeBanner)) return {error:"ATTACH_SIZE_ERROR"};
          const inputs = [...document.querySelectorAll(fileInput)];
          if (inputs.length !== 1) return {error:"ATTACH_INPUT_MISSING"};
          const filesLen = inputs[0].files ? inputs[0].files.length : 0;
          if (filesLen !== 1) return {error:"ATTACH_EMPTY_FILES"};
          return {ok:true, filesLen};
        }
        const rich = !!editor.querySelector("img,video,[contenteditable=false]");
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
        return {sent:!draft && !rich && nonEd(target) > preCount};
      }, {field, fileInput, sizeBanner, expected, url, pinned, action, target, limit, preCount});
      await unchanged();
      return state;
    };
    let ready = await inspect("read");
    for (let i=0; ready.error && i<12; i++) {
      await sleep(500);
      ready = await inspect("read");
    }
    if (ready.error || message === null) return result({...ready,unsent:true});
    if (attachment && attachment.path) {
      let attachErr = null;
      const probe = await inspect("attach_probe");
      if (probe.error) {
        attachErr = probe.error;
      } else if (typeof tab.setInputFiles !== "function") {
        attachErr = "ATTACH_UNAVAILABLE";
      } else {
        stage = "ATTACH";
        try {
          await tab.setInputFiles(fileInput, attachment.path);
          await unchanged();
          const verified = await inspect("attach_verify");
          if (verified.error) attachErr = verified.error;
        } catch (err) {
          attachErr = err?.message === "FOCUS_CHANGED" ? "FOCUS_CHANGED" : "ATTACH_FAILED";
        }
      }
      if (attachErr === "FOCUS_CHANGED") fail("FOCUS_CHANGED");
      if (attachErr) {
        if (attachment.fallbackText) {
          effectiveMessage = message + "\n\n" + attachment.fallbackText;
          attachmentMode = "signed_gcs_fallback";
        } else {
          return result({error:attachErr,unsent:true,draftSubmitted});
        }
      } else {
        attachmentMode = "upload";
      }
    } else if (attachment && attachment.fallbackText) {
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
    if (plan.mode !== "same") {
      const prepared = await inspect("prepare", effectiveMessage, msgPreCount);
      if (prepared.error) return result({...prepared,unsent:!draftSubmitted,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
      stage = "INSERT";
      await tab.keyboard.insertText(effectiveMessage);
    }
    const submitted = await inspect("submit", effectiveMessage);
    if (submitted.error) return result({...submitted,unsent:!draftSubmitted,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
    await sleep(2500);
    result({...(await inspect("receipt", effectiveMessage, submitted.preCount)),draftMode:plan.mode,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
  } catch (e) {
    const code = ["AMBIGUOUS_TAB","FOREGROUND","FOCUS_CHANGED"].includes(e.message) ? e.message : stage + "_FAILED";
    const unsent = !draftSubmitted && ["OPEN","READ","ATTACH","ATTACH_PROBE","ATTACH_VERIFY","CLASSIFY","PREPARE"].includes(stage);
    result({error:code,unsent,draftSubmitted,...(attachmentMode ? {attachmentMode} : {})});
  }
}
