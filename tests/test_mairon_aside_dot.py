"""Exercise Mairon's actual Aside statement against a disposable in-memory tab."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1]/".claude/skills/mairon-babysit"
sys.path.insert(0, str(SKILL))
import cloud
import dot_aside as dot
sys.path.pop(0)

TAB = """
const test = JSON.parse(process.env.CASE);
const url = "https://chatgpt.com/dots/home";
let body = test.body ?? "history", clicks=0, focus=false;
const editor={innerText:test.draft||"",getClientRects:()=>[1],querySelector:()=>null,
  focus(){document.activeElement=editor}};
const button={getClientRects:()=>[1],click(){clicks++;body+="\\n"+editor.innerText;editor.innerText=""}};
const document={body:{get innerText(){return body+"\\n"+(test.seat||"worker")}},
  querySelectorAll:s=>s.startsWith("button")?[button]:[editor]};
const location={href:test.redirect||url};
const listBrowserTabs=async()=>[{url,active:focus,focusedWindow:focus,targetId:"test"}];
const sleep=async()=>{};
const attachBrowserTab=async()=>{if(test.stale) throw Error("timeout");focus=!!test.focus;return {evaluate:(fn,args)=>fn(args),
  keyboard:{insertText:async text=>{editor.innerText=text;}}}};
const openTab=async()=>({evaluate:(fn,args)=>fn(args)});
"""

class AsideDot(unittest.TestCase):
    def probe(self, msg="run task", **case):
        def run(*args, script):
            self.assertEqual(args, ("repl","--account","u2","--profile","profile"))
            self.assertEqual(len(script.splitlines()),1)
            node = subprocess.run(["node","--input-type=module","-"],input=TAB+script+
                                  'console.log(JSON.stringify([clicks,editor.innerText]))',
                                  capture_output=True,text=True,check=True,
                                  env=dict(os.environ,CASE=json.dumps(case if '"pinned": null' not in script else {})))
            self.effects=json.loads(node.stdout.splitlines()[-1])
            if case.get("lost") and self.effects[0]:
                raise SystemExit("DOT_ASIDE_CLI_UNAVAILABLE")
            return node.stdout
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp, patch.object(dot,"STATE",Path(tmp)), \
                patch.object(dot,"binding",return_value=("u2","profile","worker","https://chatgpt.com/dots/home")), \
                patch.object(dot,"frontmost_app",return_value="cmux"),patch.object(dot,"aside",run):
            if msg is not None or case.get("stale"):
                dot.invoke("test",None,1000)
            try:
                return dot.invoke("test",msg,1000)
            finally:
                if case.get("draft"):
                    self.assertEqual(self.effects,[0,case["draft"]])
                    case.clear()
                    self.assertEqual(dot.invoke("test",msg,1000),"DOT_SENT_VERIFIED")
                    self.assertEqual(self.effects,[1,""])
                if msg is not None and (not case or case.get("lost")):
                    with self.assertRaisesRegex(SystemExit,"ALREADY_ATTEMPTED"):
                        dot.invoke("test",msg,1000)

    def test_read_and_exact_send(self):
        self.assertEqual(self.probe(None),"history\nworker")
        self.assertEqual(self.effects,[0,""])
        self.assertEqual(self.probe('hello "test"\nsecond line'),"DOT_SENT_VERIFIED")
        self.assertEqual(self.effects,[1,""])

    def test_no_effect_on_mismatch_or_occupied_composer(self):
        for reason,case in [("IDENTITY",dict(seat="other")),("DRAFT",dict(draft="keep")),
                            ("FOCUS_CHANGED",dict(focus=True)),("ALREADY_PRESENT",dict(body="run task")),
                            ("DESTINATION",dict(redirect="https://chatgpt.com/dots/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa~bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"))]:
            with self.subTest(reason=reason),self.assertRaisesRegex(SystemExit,"DOT_ASIDE_"+reason):
                self.probe(**case)
            if not case.get("draft"):
                self.assertEqual(self.effects,[0,""])

    def test_stale_attachment_can_read_but_never_send_via_a_new_tab(self):
        self.assertEqual(self.probe(None,stale=True),"history\nworker")
        with self.assertRaisesRegex(SystemExit,"ATTACH_FAILED"):
            self.probe(stale=True)
        self.assertEqual(self.effects,[0,""])

    def test_lost_receipt_does_not_send_twice(self):
        with self.assertRaisesRegex(SystemExit,"CLI_UNAVAILABLE"):
            self.probe(lost=True)
        self.assertEqual(self.effects,[1,""])

    def test_account_selection_ignores_signed_out_default_and_rejects_ambiguity(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp, patch.object(Path,"home",return_value=Path(tmp)), \
                patch.object(dot,"STATE",Path(tmp)),patch.object(dot,"aside") as cli:
            (Path(tmp)/"identities.json").write_text('{"test":"worker"}')
            config=Path(tmp)/".config/dot/config.json"
            config.parent.mkdir(parents=True)
            config.write_text(json.dumps({"accounts":{"test":{"url":"https://chatgpt.com/dots/home"}},
                                          "aliases":{"worker@example.org":"test"}}))
            for count in (0,1,2):
                rows=[dict(profileId=str(i),connected=True) for i in range(count)]
                cli.side_effect=["* u0 Local Account signed out\n  u3 worker@example.org signed in  profiles: P",
                                 json.dumps({"profiles":rows})]
                if count==1:
                    self.assertEqual(dot.binding("test")[:2],("u3","0"))
                else:
                    with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_PROFILE_"):
                        dot.binding("test")

    def test_frontmost_app_timeout_returns_none_and_emits_focus_unverified(self):
        from tempfile import TemporaryDirectory
        with patch.object(
            cloud.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd="osascript", timeout=8),
        ):
            self.assertIsNone(cloud.frontmost_app())
        with (
            TemporaryDirectory() as tmp,
            patch.object(dot, "STATE", Path(tmp)),
            patch.object(
                dot,
                "binding",
                return_value=("u2", "profile", "worker", "https://chatgpt.com/dots/home"),
            ),
            patch.object(
                dot.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(cmd="osascript", timeout=8),
            ),
            patch.object(dot, "aside") as cli,
            patch.object(sys, "argv", ["dot_aside.py", "--account", "test", "read", "5"]),
        ):
            with self.assertRaises(SystemExit) as ctx:
                dot.main()
            self.assertEqual(ctx.exception.code, "DOT_ASIDE_FOCUS_UNVERIFIED")
            cli.assert_not_called()
