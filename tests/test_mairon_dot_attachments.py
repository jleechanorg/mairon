"""Deterministic offline tests for Dot Aside attachments."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".claude/skills/mairon-babysit"))
import dot_aside as dot
import dot_aside_attachments as att
sys.path.pop(0)

TAB_ATTACH = """
const test = JSON.parse(process.env.CASE);
const url = "https://chatgpt.com/dots/home";
let body = test.body ?? "history", clicks=0, injects=0, reads=0;
const sentTexts = [], sentChips = [], articles = [];
let seq=0;
const article=(id,author,text,names,age=0,at=new Date(Date.now()-age+(seq++)).toISOString())=>({
  getAttribute:k=>({"data-message-id":id,"data-dot-quote-author":author})[k],
  querySelector:s=>s.startsWith("time")?{getAttribute:()=>at}:{textContent:text},
  querySelectorAll:()=>names.map(n=>({getAttribute:()=>n}))});
if(!test.noHistory) articles.push(article("old","jlc","earlier reply",[],60000));
const node=name=>{const attrs={"aria-label":"Remove "+name};return {name,
  getAttribute:k=>attrs[k]??null, setAttribute:(k,v)=>{attrs[k]=v},
  click(){if(!test.stuckChips) chips=chips.filter(c=>c!==this)}}};
let chips = (test.staleChips ?? []).map(node), uploading = false;
const editor={innerText:test.draft||"",style:{visibility:""},getClientRects:()=>[1],
  querySelector:()=>test.rich?{}:null,
  focus(){document.activeElement=editor}};
const button={getClientRects:()=>[1],click(){
  clicks++;
  sentTexts.push(editor.innerText);
  sentChips.push(chips.map(c=>c.name));
  const names=test.dropAttachment?[]:chips.map(c=>c.name);
  if(test.unrelatedOnly) articles.push(article("u"+clicks,"You",test.unrelatedOnly,["ok.png"],30000));
  else
  articles.push(article("m"+clicks,"You",editor.innerText,names));
  if(test.unrelated) articles.push(article("u"+clicks,...test.unrelated.slice(0,2),["ok.png"],test.unrelated[2]));
  body+="\\n"+editor.innerText;
  editor.innerText="";
  chips=[];
}};
globalThis.DataTransfer=class{constructor(){this.files=[];this.items={add:f=>this.files.push(f)}}};
globalThis.Event=class{constructor(type){this.type=type}};
const fileInputs = Array.from({length: test.fileInputCount ?? 1}, () => ({
  files: [],
  dispatchEvent(){
    injects++;
    if(test.attachThrow) throw new Error("page rejected file");
    if(test.attachBanner) body+="\\n"+test.attachBanner;
    else if(!test.ignoreFile) {
      const name=this.files[0].name, add=()=>{chips.push(node(name)); uploading=true;};
      if(test.foreignChip) { chips.push(node(test.foreignChip)); uploading=true; }
      else if(test.lateChip) queueMicrotask(add); else add();
    }
    this.files=[];
  },
}));
const render=nodes=>nodes.filter(n=>!n.hidden&&n.style?.visibility!=="hidden")
  .map(n=>n.text).filter(Boolean).join("\\n");
const document={
  execCommand:c=>{if(c==="delete" && !test.stuckText) editor.innerText="";},
  body:{get innerText(){return render([
    {text:body},
    {text:editor.innerText,style:editor.style},
    {text:"worker"},
  ])}},
  querySelector:s=>{
    if(!uploading || !s.includes("[data-loading-indicator]")) return null;
    if(test.busyAtClick) return ++reads > 2 ? {} : null;
    if(!test.neverFinishes && ++reads > 1) uploading=false;
    return uploading ? {} : null;
  },
  querySelectorAll:s=>{
    if(s.startsWith("article")) return s.includes("quote-author") ? articles.filter(a=>a.getAttribute("data-dot-quote-author")==="You") : articles;
    if(s.startsWith("button")) return [button];
    if(s.startsWith("[data-composer-attachments]")) return [...chips];
    if(s.includes('data-role="file-input"')) return fileInputs;
    return [editor];
  }};
const location={href:url};
const listBrowserTabs=async()=>[{url,active:false,focusedWindow:false,targetId:"test"}];
const sleep=async()=>{};
const attachBrowserTab=async()=>({
  evaluate:(fn,args)=>fn(args),
  keyboard:{insertText:async text=>{editor.innerText=text;
    if(test.richAfterTyping) test.rich=true;
    if(test.focusLostAfterTyping) editor.focus=()=>{document.activeElement=null};}}});
const openTab=async()=>({evaluate:(fn,args)=>fn(args)});
"""


class AttachmentValidationTests(unittest.TestCase):
    def test_validate_local_attachment_valid_and_boundary(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.txt"
            data = b"hello mairon"
            path.write_bytes(data)
            meta = att.validate_local_attachment(path)
            self.assertEqual(meta["name"], "note.txt")
            self.assertEqual(meta["size"], len(data))
            self.assertEqual(meta["sha256"], hashlib.sha256(data).hexdigest())

            exact = Path(tmp) / "exact.bin"
            with exact.open("wb") as handle:
                handle.truncate(att.MAX_ATTACHMENT_BYTES)
            self.assertEqual(att.validate_local_attachment(exact)["size"], att.MAX_ATTACHMENT_BYTES)

    def test_validate_local_attachment_rejects_invalid_files(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(att.AttachmentError) as ctx:
                att.validate_local_attachment(Path(tmp) / "missing.png")
            self.assertEqual(ctx.exception.code, "ATTACH_MISSING")

            with self.assertRaises(att.AttachmentError) as ctx:
                att.validate_local_attachment(Path(tmp))
            self.assertEqual(ctx.exception.code, "ATTACH_NOT_FILE")

            empty = Path(tmp) / "empty.txt"
            empty.write_bytes(b"")
            with self.assertRaises(att.AttachmentError) as ctx:
                att.validate_local_attachment(empty)
            self.assertEqual(ctx.exception.code, "ATTACH_EMPTY")

            big = Path(tmp) / "big.bin"
            with big.open("wb") as handle:
                handle.truncate(att.MAX_ATTACHMENT_BYTES + 1)
            with self.assertRaises(att.AttachmentError) as ctx:
                att.validate_local_attachment(big)
            self.assertEqual(ctx.exception.code, "ATTACH_TOO_LARGE")

class AsideDotAttachmentFlowTests(unittest.TestCase):
    def run_invoke(self, *, msg="check artifact", attach_file=None, **case):
        self.captured_result = None

        def fake_aside(*args, script):
            self.assertEqual(args, ("repl", "--account", "u2", "--profile", "profile"))
            self.assertEqual(len(script.splitlines()), 1)
            node = subprocess.run(
                ["node", "--input-type=module", "-"],
                input=TAB_ATTACH
                + script
                + "console.log(JSON.stringify([clicks,injects,sentTexts,sentChips,chips.map(c=>c.name),editor.innerText]))",
                capture_output=True,
                text=True,
                check=True,
                env=dict(
                    os.environ,
                    CASE=json.dumps({} if '"pinned": null' in script else case),
                ),
            )
            lines = node.stdout.splitlines()
            for line in lines:
                if line.startswith("MAIRON_DOT="):
                    self.captured_result = json.loads(line[len("MAIRON_DOT=") :])
            self.effects = json.loads(lines[-1])
            return node.stdout

        with TemporaryDirectory() as tmp, \
                patch.object(dot, "STATE", Path(tmp)), \
                patch.object(dot, "binding", return_value=("u2", "profile", "worker", "https://chatgpt.com/dots/home")), \
                patch.object(dot, "frontmost_app", return_value="cmux"), \
                patch.object(dot, "aside", fake_aside):
            dot.invoke("test", None, 1000)
            return dot.invoke("test", msg, 1000, attachment_path=attach_file)

    def assert_upload(self, verified, **case):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            if verified:
                self.assertEqual(self.run_invoke(attach_file=f, **case), "DOT_SENT_VERIFIED")
            else:
                with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_ATTACHMENT_UNVERIFIED$"):
                    self.run_invoke(attach_file=f, **case)
            self.assertEqual(self.captured_result["attachmentMode"], "upload")

    def test_delivery_is_verified_on_the_new_outbound_message(self):
        self.assert_upload(True)
        self.assertEqual(self.effects[:4], [1, 1, ["check artifact"], [["ok.png"]]])

    def test_filename_elsewhere_does_not_verify_a_dropped_attachment(self):
        for unrelated in (None, ["jlc-mini", "check artifact", 0], ["You", "other text", 0],
                          ["You", "check artifact", 3_600_000], ["You", "check artifact", 0]):
            with self.subTest(unrelated=unrelated):
                self.assert_upload(False, dropAttachment=True, unrelated=unrelated)

    def test_receipt_needs_exact_text_newer_message_and_an_anchor(self):
        # The page-wide text receipt passes, but the only new article differs by one space.
        for case in (dict(unrelatedOnly="check  artifact", body="history"), dict(noHistory=True)):
            with self.subTest(case=case):
                self.assert_upload(False, **case)

    def test_upload_that_turns_busy_before_the_click_is_not_sent_or_left_typed(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_ATTACH_NOT_READY$"):
                self.run_invoke(attach_file=f, busyAtClick=True)
            self.assertEqual((self.effects[0], self.effects[5]), (0, ""))

    def test_changed_or_unfocused_composer_is_left_untouched(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for case in (dict(richAfterTyping=True), dict(busyAtClick=True, focusLostAfterTyping=True),
                         dict(busyAtClick=True, stuckText=True)):
                with self.subTest(case=case):
                    with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_DRAFT_CLEAR_FAILED$"):
                        self.run_invoke(attach_file=f, **case)
                    self.assertEqual(self.effects[0], 0)
                    self.assertIn("check artifact", self.effects[5])

    def test_chip_not_proven_ours_is_left_alone_and_blocks_send(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for code, case, left in [
                ("ATTACH_CLEANUP", dict(foreignChip="theirs.pdf"), ["theirs.pdf"]),
                ("ATTACH_OWNERSHIP_UNPROVEN", dict(lateChip=True), ["ok.png"]),
            ]:
                with self.subTest(case=case):
                    with self.assertRaisesRegex(SystemExit, f"^DOT_ASIDE_{code}$"):
                        self.run_invoke(attach_file=f, **case)
                    self.assertEqual(self.effects[0], 0)
                    self.assertEqual(self.effects[4], left)

    def test_old_banner_text_in_history_is_not_a_failure(self):
        self.assert_upload(True, body=att.ATTACHMENT_SIZE_ERROR_TEXT + "\nhistory")

    def test_existing_text_draft_is_sent_without_the_attachment(self):
        self.assert_upload(True, draft="older draft")
        self.assertEqual(self.effects[2], ["older draft", "check artifact"])
        self.assertEqual(self.effects[3], [[], ["ok.png"]])

    def test_stale_attachment_chip_blocks_every_send(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for kwargs in (dict(), dict(attach_file=f)):
                with self.subTest(upload=bool(kwargs)):
                    with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_DRAFT$"):
                        self.run_invoke(staleChips=["theirs.pdf"], **kwargs)
                    self.assertEqual(self.effects[:2], [0, 0])
                    self.assertEqual(self.effects[4], ["theirs.pdf"])

    def test_failed_upload_sends_nothing(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for code, case in [
                ("ATTACH_UNCONFIRMED", dict(ignoreFile=True)),
                ("ATTACH_UNCONFIRMED", dict(neverFinishes=True)),
                ("ATTACH_SIZE_ERROR", dict(attachBanner=att.ATTACHMENT_SIZE_ERROR_TEXT)),
                ("ATTACH_INPUT_MISSING", dict(fileInputCount=0)),
                ("ATTACH_INPUT_AMBIGUOUS", dict(fileInputCount=2)),
                ("ATTACH_INJECT_FAILED", dict(attachThrow=True)),
                ("ATTACH_CLEANUP", dict(neverFinishes=True, stuckChips=True)),
            ]:
                with self.subTest(code=code, case=case):
                    with self.assertRaisesRegex(SystemExit, f"^DOT_ASIDE_{code}$"):
                        self.run_invoke(attach_file=f, **case)
                    self.assertEqual(self.effects[0], 0)
                    if not case.get("stuckChips"):
                        self.assertEqual(self.effects[4], [])


if __name__ == "__main__":
    unittest.main()
