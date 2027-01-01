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
let body = test.body ?? "history", clicks=0, inserts=0, focus=false, setFileCalls=0, plusClicks=0;
const sentTexts = [];
const editor={innerText:test.draft||"",style:{visibility:""},getClientRects:()=>[1],
  querySelector:()=>test.rich?{}:null,
  focus(){document.activeElement=editor}};
const button={getClientRects:()=>[1],click(){
  clicks++;
  const txt=editor.innerText;
  sentTexts.push(txt);
  body+="\\n"+txt;
  editor.innerText="";
}};
const fileInputs = Array.from({length: test.fileInputCount ?? 1}, () => ({
  files: [],
  setAttribute(){},
}));
const render=nodes=>nodes.filter(n=>!n.hidden&&n.style?.visibility!=="hidden")
  .map(n=>n.text).filter(Boolean).join("\\n");
const document={
  body:{get innerText(){return render([
    {text:body},
    {text:test.banner||""},
    {text:editor.innerText,style:editor.style},
    {text:"worker"},
  ])}},
  querySelectorAll:s=>{
    if(s.startsWith("button")) return [button];
    if(s.includes('data-role="file-input"')) return fileInputs;
    return [editor];
  }};
const location={href:url};
const listBrowserTabs=async()=>[{url,active:focus,focusedWindow:focus,targetId:"test"}];
const sleep=async()=>{};
const attachBrowserTab=async()=>({
  evaluate:(fn,args)=>fn(args),
  ...(test.noSetInputFiles ? {} : {
    setInputFiles: async (selector, filePath) => {
      setFileCalls++;
      if(test.attachThrow) throw new Error("native chooser blocked");
      if(test.attachBanner) test.banner = test.attachBanner;
      if(!test.leaveEmptyFiles) fileInputs[0].files = [{name: filePath}];
    }
  }),
  keyboard:{insertText:async text=>{inserts++;editor.innerText=text;}}});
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
            self.assertIn("shot.png", both["fallbackText"])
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
                + "console.log(JSON.stringify([clicks,setFileCalls,sentTexts,plusClicks]))",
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

    def test_direct_upload_succeeds_without_fallback(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            out = self.run_invoke(attach_file=f, signed_url=make_v4_url())
            self.assertEqual(out, "DOT_SENT_VERIFIED")
            self.assertEqual(self.captured_result["attachmentMode"], "upload")
            self.assertEqual(self.effects[:2], [1, 1])
            self.assertEqual(self.effects[2], ["check artifact"])

    def test_empty_files_and_size_banner_fail_closed_without_fallback(self):
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for code, case in [
                ("ATTACH_EMPTY_FILES", dict(leaveEmptyFiles=True)),
                ("ATTACH_SIZE_ERROR", dict(attachBanner=att.ATTACHMENT_SIZE_ERROR_TEXT)),
                ("ATTACH_INPUT_MISSING", dict(fileInputCount=0)),
                ("ATTACH_INPUT_AMBIGUOUS", dict(fileInputCount=2)),
                ("ATTACH_UNAVAILABLE", dict(noSetInputFiles=True)),
                ("ATTACH_FAILED", dict(attachThrow=True)),
            ]:
                with self.subTest(code=code):
                    with self.assertRaisesRegex(SystemExit, f"^DOT_ASIDE_{code}$"):
                        self.run_invoke(attach_file=f, **case)
                    self.assertEqual(self.effects[0], 0)
                    self.assertEqual(self.effects[3], 0)

    def test_repro_cases_fall_back_to_signed_gcs_link(self):
        signed = make_v4_url()
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "ok.png"
            f.write_bytes(b"img")
            for label, case in [
                ("empty_files", dict(leaveEmptyFiles=True)),
                ("size_banner", dict(attachBanner=att.ATTACHMENT_SIZE_ERROR_TEXT)),
                ("input_missing", dict(fileInputCount=0)),
            ]:
                with self.subTest(label=label):
                    out = self.run_invoke(attach_file=f, signed_url=signed, **case)
                    self.assertEqual(out, "DOT_SENT_VERIFIED")
                    self.assertEqual(self.captured_result["attachmentMode"], "signed_gcs_fallback")
                    self.assertEqual(self.effects[0], 1)
                    self.assertEqual(self.effects[3], 0)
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
