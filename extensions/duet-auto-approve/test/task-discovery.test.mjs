import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { discover } = createRequire(import.meta.url)("../task-discovery.js");

const link = (id, status, title = "Check CI", href = "/duet?task=" + id + "&pane=tasks") => ({
  href: new URL(href, "https://claude.ai").href,
  innerText: [title, "4d", status + " ·", "Some question"].join("\n"),
  querySelectorAll: () => [{ textContent: status + " ·" }],
  click() { throw Error("Discovery must not click"); },
});
const doc = (...rows) => ({
  querySelectorAll: () => rows,
  getElementById: () => ({ dataset: { pending: "0" } }),
});
const nav = { href: "https://claude.ai/duet?pane=tasks&full=on", innerText: "Tasks\n11 need input" };

test("Duet reports 11, mounts six distinct questions and no permissions", () => {
  const rows = Array.from({length: 6}, (_, i) => link("task-" + i, "Needs input"));
  const result = discover(doc(nav, ...rows, rows[1], link("other", "Ready for review")));
  assert.equal(result.reported, 11);
  assert.equal(result.tasks.length, 6);
  assert.equal(result.tasks[0].title, "Check CI");
  assert.equal(result.tasks[0].href, "https://claude.ai/duet?task=task-0&pane=tasks");
  assert.equal(result.pending, 0);
});

test("conversation quotes, malformed destinations and foreign origins are excluded", () => {
  const rows = ["https://example.org/duet?task=x&pane=tasks", "javascript:void(0)",
    "/duet?task=&pane=tasks", "/duet?task=a&task=b&pane=tasks", "/chat?task=x",
    "/duet?task=spoof&pane=other"].map(href => link("", "Needs input", "Bad link", href));
  const quote = link("quote", "Ready for review", "Needs input");
  assert.deepEqual(discover(doc(...rows, quote)).tasks, []);
  assert.equal(discover(doc()).reported, null);
});

test("task metadata is never treated as a permission or approval", () => {
  const task = link("a", "Needs input", "Approve");
  const result = discover(doc(nav, task));
  assert.equal(result.tasks[0].title, "Approve");
  assert.equal(result.pending, 0);
  assert.equal(discover(doc(nav)).tasks.length, 0);
});

test("background scanner refreshes inactive tabs, clears stale rows and leaves other Claude routes alone", () => {
  const { watch } = createRequire(import.meta.url)("../task-discovery.js");
  let tick, listener, detached = false;
  const badge = {dataset:{pending:"2"}};
  const env = {
    location: new URL("https://claude.ai/duet?pane=tasks"),
    document: {...doc(nav,link("a","Needs input")), hidden:true, getElementById:()=>badge},
    setInterval(f) { tick=f; return 4; },
    clearInterval(id) { assert.equal(id,4); detached=true; },
    chrome:{ runtime:{id:"test",onMessage:{
      addListener(f) {listener=f;},
      removeListener(f) {assert.equal(listener,f);listener=null;},
    }}},
  };
  const read = () => {
    let result;
    listener({type:"duet:tasks"}, {}, value=>{result=value;});
    return result;
  };
  const stop=watch(env);
  assert.equal(badge.dataset.discoveredTasks,"1");
  assert.equal(read().tasks.length,1);
  assert.equal(read().pending,2);
  env.document.querySelectorAll=()=>[nav];
  tick();
  assert.equal(badge.dataset.discoveredTasks,"0");
  assert.equal(read().tasks.length,0);
  env.location=new URL("https://claude.ai/chat/abc");
  tick();
  assert.equal(badge.dataset.discoveredTasks,undefined);
  assert.equal(read(),null);
  stop();
  assert.ok(detached);
  assert.equal(listener,null);
});

test("popup merges background windows without waiting for frozen tabs or exposing private windows", async () => {
  const { readFileSync } = await import("node:fs");
  const { runInNewContext } = await import("node:vm");
  const popup = readFileSync(new URL("../popup.js", import.meta.url), "utf8");
  const element = () => ({ children: [], appendChild(child) { this.children.push(child); } });
  const taskSummary = element(), taskLinks = element(), calls = [];
  const tabs = {
    query: async filter => {
      assert.equal(filter.currentWindow, undefined);
      return [1, 2, 3, 4, 5].map(id => ({id, windowId:id, incognito:id===5}));
    },
    sendMessage: async (id, msg) => {
      calls.push(id);
      assert.equal(msg.type, "duet:tasks");
      if (id === 1) return new Promise(() => {});
      if (id === 2) throw Error("not Claude");
      return discover(doc(nav, link("abc", "Needs input", "<img>")));
    },
  };
  await runInNewContext(popup, {
    chrome: {tabs, extension: {inIncognitoContext:false}},
    document: {getElementById:id=>({taskSummary,taskLinks})[id], createElement:element},
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls,[1,2,3,4]);
  assert.equal(taskLinks.children.length,1);
  assert.equal(taskLinks.children[0].children[0].textContent,"<img>");
  assert.match(taskSummary.textContent,/11.*1 distinct.*0, 0/);
});
