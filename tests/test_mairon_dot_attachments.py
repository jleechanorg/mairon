"""Deterministic offline tests for Dot Aside attachments and signed GCS fallback."""
from datetime import datetime, timezone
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

NOW = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()


def make_v4_url(
    *,
    scheme="https",
    host="storage.googleapis.com",
    path="/mairon-private-handoff/report.png",
    date="20270101T115500Z",
    expires="1800",
    algo="GOOG4-RSA-SHA256",
    extra="",
):
    qs = (
        f"X-Goog-Algorithm={algo}"
        "&X-Goog-Credential=svc%40proj.iam.gserviceaccount.com%2F20270101%2Fauto%2Fstorage%2Fgoog4_request"
        f"&X-Goog-Date={date}"
        f"&X-Goog-Expires={expires}"
        "&X-Goog-SignedHeaders=host"
        "&X-Goog-Signature=deadbeef0123456789"
    )
    if extra:
        qs += "&" + extra
    return f"{scheme}://{host}{path}?{qs}"


def make_v2_url(*, expires=int(NOW + 900), host="storage.googleapis.com"):
    return (
        f"https://{host}/mairon-private/handoff.pdf"
        "?GoogleAccessId=svc%40proj.iam.gserviceaccount.com"
        f"&Expires={expires}"
        "&Signature=abcdef123456"
    )


TAB_ATTACH = """
const test = JSON.parse(process.env.CASE);
const url = "https://chatgpt.com/dots/home";
let body = test.body ?? "history", clicks=0, injects=0, reads=0;
const sentTexts = [], sentChips = [];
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
    if(test.expireAfterTyping){const now=Date.now; Date.now=()=>now()+1e10;}}}});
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

    def test_validate_signed_gcs_url_accepts_v4_v2_and_subdomain(self):
        meta_v4 = att.validate_signed_gcs_url(make_v4_url(), now=NOW)
        self.assertEqual(meta_v4["version"], "v4")
        self.assertEqual(meta_v4["ttl_seconds"], 1800)
        self.assertEqual(meta_v4["remaining_seconds"], 1500)
        self.assertNotIn("deadbeef", json.dumps(meta_v4))

        meta_sub = att.validate_signed_gcs_url(
            make_v4_url(host="my-bucket.storage.googleapis.com", path="/a/b.png"),
            now=NOW,
        )
        self.assertEqual(meta_sub["host"], "my-bucket.storage.googleapis.com")

        meta_v2 = att.validate_signed_gcs_url(make_v2_url(), now=NOW)
        self.assertEqual(meta_v2["version"], "v2")
        self.assertEqual(meta_v2["remaining_seconds"], 900)

    def test_validate_signed_gcs_url_fails_closed(self):
        cases = [
            ("SIGNED_URL_INVALID", ""),
            ("SIGNED_URL_INVALID", make_v4_url() + "\n"),
            ("SIGNED_URL_SCHEME", make_v4_url(scheme="http")),
            ("SIGNED_URL_SCHEME", "file:///tmp/secret.png"),
            ("SIGNED_URL_SCHEME", "gs://bucket/file.png"),
            ("SIGNED_URL_HOST", make_v4_url(host="evil.example.com")),
            ("SIGNED_URL_HOST", make_v4_url(host="storage.googleapis.com:8443")),
            ("SIGNED_URL_INVALID", "https://user:pass@storage.googleapis.com/b/f.png?a=1"),
            ("SIGNED_URL_INVALID", make_v4_url() + "#frag"),
            ("SIGNED_URL_PATH", make_v4_url(path="/")),
            ("SIGNED_URL_PATH", make_v4_url(path="/folder/")),
            ("SIGNED_URL_UNSIGNED", "https://storage.googleapis.com/b/f.png"),
            ("SIGNED_URL_NOT_PRIVATE", make_v4_url(extra="acl=public-read")),
            ("SIGNED_URL_NOT_PRIVATE", make_v4_url(extra="public=true")),
            ("SIGNED_URL_AMBIGUOUS", make_v4_url(extra="X-Goog-Expires=10")),
            ("SIGNED_URL_INVALID", make_v4_url(algo="AWS4-HMAC-SHA256")),
            ("SIGNED_URL_FUTURE", make_v4_url(date="20270101T130000Z")),
            ("SIGNED_URL_TTL_INVALID", make_v4_url(expires="7200")),
            ("SIGNED_URL_EXPIRED", make_v4_url(date="20270101T100000Z", expires="1800")),
            ("SIGNED_URL_EXPIRED", make_v2_url(expires=int(NOW - 1))),
            ("SIGNED_URL_TTL_INVALID", make_v2_url(expires=int(NOW + 7200))),
        ]
        for expected_code, bad_url in cases:
            with self.subTest(expected_code=expected_code, bad_url=bad_url[:60]):
                with self.assertRaises(att.AttachmentError) as ctx:
                    att.validate_signed_gcs_url(bad_url, now=NOW)
                self.assertEqual(ctx.exception.code, expected_code)

    def test_resolve_attachment_plan_modes(self):
        self.assertIsNone(att.resolve_attachment_plan())
        with TemporaryDirectory() as tmp:
            file_path = Path(tmp) / "shot.png"
            file_path.write_bytes(b"pngbytes")
            signed = make_v4_url()

            upload_only = att.resolve_attachment_plan(file_path, None, now=NOW)
            self.assertEqual(upload_only["mode"], "upload_only")
            self.assertIsNone(upload_only["fallbackText"])

            signed_only = att.resolve_attachment_plan(None, signed, now=NOW)
            self.assertEqual(signed_only["mode"], "signed_gcs_link")
            self.assertIsNone(signed_only["path"])
            self.assertIn(signed, signed_only["fallbackText"])

            both = att.resolve_attachment_plan(file_path, signed, now=NOW)
            self.assertEqual(both["mode"], "upload_with_signed_fallback")
            self.assertEqual(both["path"], str(file_path.resolve()))
            self.assertNotIn(both["sha256"], both["fallbackText"])
            self.assertEqual(both["data"], b"pngbytes")
            self.assertIn(signed, both["fallbackText"])


class AsideDotAttachmentFlowTests(unittest.TestCase):
    def run_invoke(self, *, msg="check artifact", attach_file=None, signed_url=None, **case):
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
            signed_file = None
            if signed_url is not None:
                signed_file = Path(tmp) / "signed.url"
                signed_file.write_text(signed_url, encoding="utf-8")
            return dot.invoke(
                "test",
                msg,
                1000,
                attachment_path=attach_file,
                signed_url_file=signed_file,
                now=NOW,
            )

    def assert_unverified_upload(self, **kwargs):
        with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_ATTACHMENT_UNVERIFIED$"):
            self.run_invoke(**kwargs)
        self.assertEqual(self.captured_result["attachmentMode"], "upload")

    def test_upload_is_sent_but_delivery_is_never_claimed(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            self.assert_unverified_upload(attach_file=f, signed_url=make_v4_url())
            self.assertEqual(self.effects[:4], [1, 1, ["check artifact"], [["ok.png"]]])

    def test_upload_that_turns_busy_before_the_click_is_not_sent_or_left_typed(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_ATTACH_NOT_READY$"):
                self.run_invoke(attach_file=f, busyAtClick=True)
            self.assertEqual((self.effects[0], self.effects[5]), (0, ""))

    def test_link_that_expires_before_the_click_is_not_sent_or_left_typed(self):
        with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_SIGNED_URL_EXPIRED$"):
            self.run_invoke(signed_url=make_v4_url(), expireAfterTyping=True)
        self.assertEqual((self.effects[0], self.effects[5]), (0, ""))

    def test_failed_clear_of_typed_text_is_reported(self):
        with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_DRAFT_CLEAR_FAILED$"):
            self.run_invoke(signed_url=make_v4_url(), expireAfterTyping=True, stuckText=True)
        self.assertEqual(self.effects[0], 0)

    def test_older_link_draft_is_never_auto_sent(self):
        for draft in ("old\n\nAttachment (private signed GCS link):\nx", "see " + make_v4_url()):
            for kwargs in (dict(), dict(signed_url=make_v4_url(path="/b/new.png"))):
                with self.subTest(draft=draft[:12], link=bool(kwargs)):
                    with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_STALE_LINK_DRAFT$"):
                        self.run_invoke(draft=draft, **kwargs)
                    self.assertEqual((self.effects[0], self.effects[5]), (0, draft))

    def test_chip_not_proven_ours_is_left_alone_and_blocks_fallback(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for code, case, left in [
                ("ATTACH_CLEANUP", dict(foreignChip="theirs.pdf"), ["theirs.pdf"]),
                ("ATTACH_OWNERSHIP_UNPROVEN", dict(lateChip=True), ["ok.png"]),
            ]:
                with self.subTest(case=case):
                    with self.assertRaisesRegex(SystemExit, f"^DOT_ASIDE_{code}$"):
                        self.run_invoke(attach_file=f, signed_url=make_v4_url(), **case)
                    self.assertEqual(self.effects[0], 0)
                    self.assertEqual(self.effects[4], left)

    def test_nearly_expired_link_is_rejected(self):
        with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_SIGNED_URL_EXPIRED$"):
            self.run_invoke(signed_url=make_v2_url(expires=int(NOW + 200)))

    def test_old_banner_text_in_history_is_not_a_failure(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            self.assert_unverified_upload(attach_file=f, body=att.ATTACHMENT_SIZE_ERROR_TEXT + "\nhistory")

    def test_existing_text_draft_is_sent_without_the_attachment(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            self.assert_unverified_upload(attach_file=f, draft="older draft")
            self.assertEqual(self.effects[2], ["older draft", "check artifact"])
            self.assertEqual(self.effects[3], [[], ["ok.png"]])

    def test_stale_attachment_chip_blocks_every_send(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for kwargs in (dict(), dict(attach_file=f, signed_url=make_v4_url())):
                with self.subTest(upload=bool(kwargs)):
                    with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_DRAFT$"):
                        self.run_invoke(staleChips=["theirs.pdf"], **kwargs)
                    self.assertEqual(self.effects[:2], [0, 0])
                    self.assertEqual(self.effects[4], ["theirs.pdf"])

    def test_failed_upload_sends_nothing_without_fallback(self):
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

    def test_failed_upload_falls_back_to_signed_link_without_a_chip(self):
        signed = make_v4_url()
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for case in [
                dict(ignoreFile=True),
                dict(neverFinishes=True),
                dict(attachBanner=att.ATTACHMENT_SIZE_ERROR_TEXT),
                dict(fileInputCount=0),
            ]:
                with self.subTest(case=case):
                    out = self.run_invoke(attach_file=f, signed_url=signed, **case)
                    self.assertEqual(out, "DOT_SENT_VERIFIED")
                    self.assertEqual(self.captured_result["attachmentMode"], "signed_gcs_fallback")
                    self.assertEqual(self.effects[0], 1)
                    self.assertEqual(self.effects[3], [[]])
                    self.assertIn(signed, self.effects[2][0])

    def test_signed_url_only_skips_file_input(self):
        signed = make_v4_url()
        out = self.run_invoke(signed_url=signed, fileInputCount=0)
        self.assertEqual(out, "DOT_SENT_VERIFIED")
        self.assertEqual(self.captured_result["attachmentMode"], "signed_gcs_link")
        self.assertEqual(self.effects[:2], [1, 0])
        self.assertIn(signed, self.effects[2][0])

    def test_expired_signed_url_rejected_before_cli(self):
        with TemporaryDirectory() as tmp, \
                patch.object(dot, "STATE", Path(tmp)), \
                patch.object(dot, "aside") as cli:
            expired = Path(tmp) / "expired.url"
            expired.write_text(make_v2_url(expires=int(NOW - 5)), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_SIGNED_URL_EXPIRED$"):
                dot.invoke("test", "hello", 1000, signed_url_file=expired, now=NOW)
            cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()
