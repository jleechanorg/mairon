"""Exercise Mairon's actual Aside statement against a CSS-aware in-memory DOM."""
import json, os, subprocess, sys, unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/".claude/skills/mairon-babysit"))
import cloud, dot_aside as dot
sys.path.pop(0)

TAB = """
const test = JSON.parse(process.env.CASE);
const url = "https://chatgpt.com/dots/home";
let body = test.body ?? "history", clicks=0, inserts=0, focus=false;
const sentTexts = [];
const editor={innerText:test.draft||"",style:{visibility:""},getClientRects:()=>[1],
  querySelector:()=>test.rich?{}:null,
  focus(){document.activeElement=editor}};
const button={getClientRects:()=>[1],click(){
  clicks++;
  const txt=editor.innerText;
  sentTexts.push(txt);
  if(!(test.noReceiptOn===clicks)) body+="\\n"+txt;
  if(!(test.stickDraftOn===clicks)) editor.innerText="";
  if(test.focusAfterClick===clicks) focus=true;
}};
const render=nodes=>nodes.filter(n=>!n.hidden&&n.style?.visibility!=="hidden")
  .map(n=>Array.isArray(n.inline)?n.inline.map(s=>s.text).join(""):n.text).filter(Boolean).join("\\n");
const document={
  body:{get innerText(){return render([
    {text:body},
    ...(test.inlineNodes?[{inline:test.inlineNodes}]:[]),
    {text:editor.innerText,style:editor.style},
    {text:test.seat||"worker"},
    {text:'{"props":{"script":true}}',hidden:true},
  ])}},
  querySelectorAll:s=>s.startsWith("button")?[button]:s.startsWith("[data-composer")?[]:[editor]};
const location={href:test.redirect||url};
const listBrowserTabs=async()=>[{url,active:focus,focusedWindow:focus,targetId:"test"}];
const sleep=async()=>{};
const attachBrowserTab=async()=>{if(test.stale) throw Error("timeout");focus=!!test.focus;return {
  evaluate:(fn,args)=>{
    if(test.mutateDraftOnAction===args.action) editor.innerText=test.mutatedDraft;
    const out=fn(args);
    if(test.focusAfterAction===args.action) focus=true;
    return out;
  },
  keyboard:{insertText:async text=>{inserts++;editor.innerText=text;}}}};
const openTab=async()=>({evaluate:(fn,args)=>fn(args)});
"""


class AsideDot(unittest.TestCase):
    def probe(self, msg="run task", **case):
        def run(*args, script):
            self.assertEqual(args, ("repl","--account","u2","--profile","profile"))
            self.assertEqual(len(script.splitlines()),1)
            node = subprocess.run(["node","--input-type=module","-"],input=TAB+script+
                                  'console.log(JSON.stringify([clicks,editor.innerText,inserts,sentTexts,editor.style.visibility]))',
                                  capture_output=True,text=True,check=True,
                                  env=dict(os.environ,CASE=json.dumps({} if ('"pinned": null' in script and (msg is not None or case.get("stale"))) else case)))
            self.effects=json.loads(node.stdout.splitlines()[-1])
            self.assertEqual(self.effects[4],"")
            if case.get("lost") and self.effects[0] >= case.get("lost"):
                raise SystemExit("DOT_ASIDE_CLI_UNAVAILABLE")
            return node.stdout
        with TemporaryDirectory() as tmp, patch.object(dot,"STATE",Path(tmp)), \
                patch.object(dot,"binding",return_value=("u2","profile","worker","https://chatgpt.com/dots/home")), \
                patch.object(dot,"frontmost_app",return_value="cmux"),patch.object(dot,"aside",run):
            if msg is not None or case.get("stale"):
                dot.invoke("test",None,1000)
            try:
                return dot.invoke("test",msg,1000)
            finally:
                if case.get("retry_after_unsent"):
                    case.clear()
                    self.assertEqual(dot.invoke("test",msg,1000),"DOT_SENT_VERIFIED")
                    self.assertEqual(self.effects[:3],[1,"",1])
                if case.get("expect_replay_blocked"):
                    with self.assertRaisesRegex(SystemExit,"ALREADY_ATTEMPTED"):
                        dot.invoke("test",msg,1000)

    def test_read_is_non_mutating_and_excludes_script_and_draft(self):
        out = self.probe(None,draft="unsent note")
        self.assertEqual(out,"history\nworker")
        self.assertNotIn("script",out)
        self.assertEqual(self.effects[:3],[0,"unsent note",0])

    def test_send_empty_same_different_and_inline_spans(self):
        self.assertEqual(self.probe('hello "test"\nsecond line',expect_replay_blocked=True),"DOT_SENT_VERIFIED")
        self.assertEqual(self.effects[:4],[1,"",1,['hello "test"\nsecond line']])
        self.assertEqual(self.probe("run task",draft="run task",expect_replay_blocked=True),"DOT_SENT_VERIFIED")
        self.assertEqual(self.effects[:4],[1,"",0,["run task"]])
        self.assertEqual(self.probe("run task",draft="prior draft",expect_replay_blocked=True),"DOT_SENT_VERIFIED")
        self.assertEqual(self.effects[:4],[2,"",1,["prior draft","run task"]])
        self.assertEqual(self.probe("run task",draft="do not run task",expect_replay_blocked=True),"DOT_SENT_VERIFIED")
        self.assertEqual(self.effects[:4],[2,"",1,["do not run task","run task"]])
        inline=[{"text":"hello "},{"text":"world"}]
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_ALREADY_PRESENT"):
            self.probe("hello world",inlineNodes=inline)
        self.assertEqual(self.effects[0],0)
        self.assertEqual(self.probe("run task",inlineNodes=inline,expect_replay_blocked=True),"DOT_SENT_VERIFIED")
        self.assertEqual(self.effects[:4],[1,"",1,["run task"]])

    def test_no_effect_on_mismatch_or_rich_draft(self):
        for reason,case in [("IDENTITY",dict(seat="other")),
                            ("IDENTITY",dict(seat="other",draft="worker",body="\n".join(["worker"]+[f"l{i}" for i in range(6)]))),
                            ("DRAFT",dict(rich=True,draft="img")),("FOCUS_CHANGED",dict(focus=True)),
                            ("ALREADY_PRESENT",dict(body="run task")),
                            ("ALREADY_PRESENT",dict(body="run task",draft="run task")),
                            ("DESTINATION",dict(redirect="https://chatgpt.com/dots/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa~bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"))]:
            with self.subTest(reason=reason,case=case),self.assertRaisesRegex(SystemExit,"DOT_ASIDE_"+reason):
                self.probe(**case)
            self.assertEqual(self.effects[0],0)

    def test_draft_change_and_partial_failure_safety(self):
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_DRAFT_UNVERIFIED"):
            self.probe("run task",draft="prior",mutateDraftOnAction="submit",mutatedDraft="changed",retry_after_unsent=True)
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_FOCUS_CHANGED"):
            self.probe("run task",draft="prior",focusAfterAction="classify",retry_after_unsent=True)
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_DRAFT_SEND_UNVERIFIED"):
            self.probe("run task",draft="prior",noReceiptOn=1,expect_replay_blocked=True)
        self.assertEqual(self.effects[0],1)
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_DRAFT_SEND_UNVERIFIED"):
            self.probe("run task",draft="prior",body="history prior",noReceiptOn=1,expect_replay_blocked=True)
        self.assertEqual(self.effects[0],1)
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_DRAFT_SEND_UNVERIFIED"):
            self.probe("run task",draft="prior",stickDraftOn=1,expect_replay_blocked=True)
        self.assertEqual(self.effects[0],1)
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_DRAFT_CHANGED"):
            self.probe("run task",draft="prior",mutateDraftOnAction="prepare",mutatedDraft="new draft",expect_replay_blocked=True)
        self.assertEqual(self.effects[:3],[1,"new draft",0])
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_FOCUS_CHANGED"):
            self.probe("run task",draft="prior",focusAfterClick=1,expect_replay_blocked=True)
        self.assertEqual(self.effects[0],1)
        with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_FOCUS_CHANGED"):
            self.probe("run task",focusAfterClick=1,expect_replay_blocked=True)
        self.assertEqual(self.effects[0],1)

    def test_stale_attachment_and_lost_receipts(self):
        self.assertEqual(self.probe(None,stale=True),"history\nworker")
        with self.assertRaisesRegex(SystemExit,"ATTACH_FAILED"):
            self.probe(stale=True)
        self.assertEqual(self.effects[:2],[0,""])
        for n in (1,2):
            with self.subTest(lost_on=n),self.assertRaisesRegex(SystemExit,"CLI_UNAVAILABLE"):
                self.probe("run task",draft="prior" if n==2 else "",lost=n,expect_replay_blocked=True)
            self.assertEqual(self.effects[0],n)

    def test_account_selection_ignores_signed_out_default_and_rejects_ambiguity(self):
        with TemporaryDirectory() as tmp, patch.object(Path,"home",return_value=Path(tmp)), patch.object(dot,"STATE",Path(tmp)), patch.object(dot,"aside") as cli:
            (Path(tmp)/"identities.json").write_text('{"test":"worker"}')
            cfg=Path(tmp)/".config/dot/config.json"; cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps({"accounts":{"test":{"url":"https://chatgpt.com/dots/home"}},"aliases":{"worker@example.org":"test"}}))
            for count in (0,1,2):
                cli.side_effect=["* u0 Local Account signed out\n  u3 worker@example.org signed in  profiles: P", json.dumps({"profiles":[dict(profileId=str(i),connected=True) for i in range(count)]})]
                if count==1: self.assertEqual(dot.binding("test")[:2],("u3","0"))
                else:
                    with self.assertRaisesRegex(SystemExit,"DOT_ASIDE_PROFILE_"): dot.binding("test")

    def test_frontmost_app_timeout_emits_focus_unverified(self):
        err = subprocess.TimeoutExpired("osascript", 8)
        with patch.object(cloud.subprocess, "run", side_effect=err): self.assertIsNone(cloud.frontmost_app())
        with TemporaryDirectory() as tmp, patch.object(dot, "STATE", Path(tmp)), patch.object(dot, "binding", return_value=("u2", "profile", "worker", "https://chatgpt.com/dots/home")), patch.object(dot.subprocess, "run", side_effect=err), patch.object(dot, "aside") as cli, patch.object(sys, "argv", ["dot_aside.py", "--account", "test", "read", "5"]):
            with self.assertRaisesRegex(SystemExit, "^DOT_ASIDE_FOCUS_UNVERIFIED$"): dot.main()
            cli.assert_not_called()
