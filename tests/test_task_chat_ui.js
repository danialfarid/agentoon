const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.events = {}; this.dataset = {}; this.value = ""; this.selectionStart = 0; this.selectionEnd = 0; this.isConnected = true; this.textContent = ""; this.scrollHeight = 0; this.scrollTop = 0; this.clientHeight = 0; }
  append(...children) { for (const child of children) { child.parent = this; this.children.push(child); if (this.tag === "select" && this.children.length === 1) this.value = child.value; } }
  replaceChildren(...children) { this.children = []; this.append(...children); if (this.tag === "select") this.value = children[0]?.value || ""; }
  setAttribute() {}
  addEventListener(name, fn) { this.events[name] = fn; }
  contains(node) { return this.children.includes(node); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this); this.parent = null; }
  focus() {}
  setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
}
const storage = new Map();
const rows = {one: new Element("div"), two: new Element("div")};
const context = {window: {}, document: {createElement: tag => new Element(tag), querySelector: selector => rows[selector.includes('"one"') ? "one" : "two"]},
  localStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
  location: {origin: "http://test"}, CSS: {escape: value => value}, setInterval: () => 1, console};
vm.runInNewContext(fs.readFileSync("agentoon/static/chat.js", "utf8"), context);
let sends = 0, finish, pending = false;
const board = {registrationName: "fixture", request: async (path, body) => {
  if (path === "chat/read") return {recipient: body.name, online: true, status:"ready", binding:"bound", storage_scope:"root", messages: [], model: "m", effort: "high", choices: {m: ["high"]}, ...(pending ? {pending:{token:"opaque",state:"pending"}} : {})};
  if (path === "chat/send") { sends++; return new Promise(resolve => { finish = resolve; }); }
  return {pending: true, messages: []};
}};
(async () => {
  const chat = new context.window.TaskChat(board);
  chat.toggle({id: "one"}, null);
  await new Promise(resolve => setImmediate(resolve));
  const first = chat.panels.get(chat.active);
  first.input.value = "unsent draft"; first.input.events.input();
  first.messages.scrollHeight = 350; first.messages.scrollTop = 10;
  chat.toggle({id: "two"}, null);
  chat.toggle({id: "one"}, null);
  assert.equal(first.input.value, "unsent draft");
  assert.equal(first.messages.scrollTop, 350);
  const firstSend = chat.send(first); chat.send(first);
  assert.equal(sends, 1);
  pending = true; finish({token: "opaque", recipient: "one"}); await firstSend;
  assert.equal(first.token, "opaque");
  const reloaded = new context.window.TaskChat(board);
  reloaded.toggle({id: "one"}, null);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(reloaded.panels.get(reloaded.active).token, "opaque");
  assert.equal(reloaded.panels.get(reloaded.active).input.value, "");
  chat.toggle({id: "two"}, null);
  assert.equal(chat.panels.get(chat.active).input.value, "");
  let resolveOld;
  const delayedBoard = {registrationName: "second", request: (path, body) => body.name === "one"
    ? new Promise(resolve => { resolveOld = resolve; })
    : Promise.resolve({recipient: "two", online: false, messages: [], choices: {}})};
  const delayed = new context.window.TaskChat(delayedBoard);
  delayed.toggle({id: "one"}, null);
  const oldPanel = delayed.panels.get(delayed.active);
  delayed.toggle({id: "two"}, null);
  resolveOld({recipient: "wrong", online: true, messages: [{role:"assistant", text:"stale"}], choices: {}});
  await new Promise(resolve => setImmediate(resolve));
  assert.notEqual(oldPanel.recipient.textContent, "To: wrong");
  const current = delayed.panels.get(delayed.active);
  rows.two = new Element("div");
  delayed.attach(current);
  assert.equal(rows.two.contains(current.root), true);
  let slowResolve, slowCalls = 0;
  const slow = new context.window.TaskChat({registrationName:"slow", request: () => {
    slowCalls++; return new Promise(resolve => { slowResolve = resolve; });
  }});
  slow.toggle({id:"one"}, null);
  slow.refresh(); slow.refresh();
  assert.equal(slowCalls, 1);
  slowResolve({recipient:"one", online:true, binding:"old", storage_scope:"slowroot", messages:[], choices:{}});
  await new Promise(resolve => setImmediate(resolve));
  const slowPanel = slow.panels.get(slow.active);
  assert.equal(slowPanel.ready, true);
  slowPanel.conversation = [{role:"user", text:"hello"}, {role:"assistant", text:"world"}];
  const merged = slow.merge(slowPanel, [{role:"user", text:"Task: one\n\nhello"}, {role:"assistant", text:"world"}], []);
  assert.equal(merged.length, 2);
  slowPanel.input.value = "draft"; slowPanel.input.events.input();
  slow.refresh();
  slowResolve({recipient:"another", online:true, binding:"new", storage_scope:"slowroot", messages:[], choices:{}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(slowPanel.review.hidden, false);
  assert.equal(slowPanel.send.disabled, true);
  assert.equal(slowPanel.input.value, "draft");
  let modelData = {recipient:"one", online:true, binding:"binding", storage_scope:"models", messages:[],
    model:"m", effort:"high", choices:{chosen:["high"], m:["high"]}};
  let submitted;
  const models = new context.window.TaskChat({registrationName:"models", request: async (path, payload) => {
    if (path === "chat/read") return modelData;
    if (path === "chat/send") { submitted = payload; return {token:"receipt"}; }
    return {pending:true, messages:[]};
  }});
  models.toggle({id:"one"}, null);
  await new Promise(resolve => setImmediate(resolve));
  const modelPanel = models.panels.get(models.active);
  modelPanel.input.value = "message"; modelPanel.input.events.input();
  modelPanel.model.value = "chosen"; modelPanel.model.events.change();
  modelPanel.effort.value = "high"; modelPanel.effort.events.change();
  modelData = {...modelData, choices:{unrelated:["high"], m:["high"]}};
  await models.refresh();
  assert.equal(modelPanel.model.value, "m");
  assert.equal(modelPanel.chosenModel, "");
  await models.send(modelPanel);
  assert.equal(submitted.model, "");
  assert.equal(submitted.effort, "");

  let scopedData = {recipient:"one", online:true, binding:"same", storage_scope:"old-root", messages:[{role:"assistant",text:"old history"}], choices:{}};
  const scoped = new context.window.TaskChat({registrationName:"scope", request: async () => scopedData});
  scoped.toggle({id:"one"}, null);
  await new Promise(resolve => setImmediate(resolve));
  const scopedPanel = scoped.panels.get(scoped.active);
  scopedPanel.input.value = "old draft"; scopedPanel.input.events.input();
  const savedOld = storage.get("agentoon.chat:old-root|one");
  scopedPanel.deferredMessages = [{role:"assistant",text:"old deferred history"}];
  scopedData = {...scopedData, storage_scope:"new-root", recipient:"new recipient", messages:[{role:"assistant",text:"new history"}]};
  await scoped.refresh();
  assert.equal(scopedPanel.scopeMismatch, true);
  assert.equal(scopedPanel.input.value, "");
  assert.equal(scopedPanel.messages.children.length, 0);
  assert.equal(scopedPanel.send.disabled, true);
  scoped.captureSelection();
  assert.equal(scopedPanel.messages.children.length, 0);
  assert.equal(storage.get("agentoon.chat:old-root|one"), savedOld);

  const worker = {item:{id:"one"}, conversation:[{role:"assistant", text:"same"}]};
  const repeated = scoped.merge(worker, [{role:"assistant",text:"same"},{role:"assistant",text:"same"}],
    [{role:"assistant",text:"same"}], false);
  assert.equal(repeated.length, 3);
  const own = {item:{id:"one"}, conversation:[{role:"user",text:"hi"},{role:"assistant",text:"answer"}]};
  const overlap = scoped.merge(own, [{role:"assistant",text:"old"},{role:"user",text:"Task: one\n\nhi"},{role:"assistant",text:"answer"}],
    [{role:"assistant",text:"answer"}], true);
  assert.equal(overlap.length, 3);
  const historical = [{role:"user",text:"Task: one\n\nhi"},{role:"assistant",text:"answer"},
    {role:"assistant",text:"more"}];
  assert.equal(JSON.stringify(scoped.merge(own, historical, [{role:"assistant",text:"answer"}], true)), JSON.stringify(historical));
  const repeatedHistory = [{role:"user",text:"Task: one\n\nhi"},{role:"assistant",text:"answer"},
    {role:"user",text:"Task: one\n\nhi"},{role:"assistant",text:"answer"},{role:"assistant",text:"more"}];
  const repeatedLocal = {item:{id:"one"}, conversation:Array.from({length:3}, () =>
    [{role:"user",text:"hi"},{role:"assistant",text:"answer"}]).flat()};
  const repeatedResult = scoped.merge(repeatedLocal, repeatedHistory, [{role:"assistant",text:"answer"}], true);
  assert.equal(repeatedResult.length, 7);
  assert.equal(JSON.stringify(repeatedResult.slice(-2)), JSON.stringify([{role:"user",text:"hi"},{role:"assistant",text:"answer"}]));
  const partial = scoped.merge(own, [{role:"assistant",text:"earlier"},{role:"user",text:"Task: one\n\nhi"}], [], true);
  assert.equal(partial.length, 3);
  assert.equal(partial[2].text, "answer");

  const noOwner = new context.window.TaskChat({registrationName:"none", request:async () => ({recipient:null, online:false, binding:null, storage_scope:"none", messages:[], choices:{}})});
  noOwner.toggle({id:"two"}, null);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(noOwner.panels.get(noOwner.active).input.readOnly, true);
  assert.equal(noOwner.panels.get(noOwner.active).send.disabled, true);
  const unsupported = new context.window.TaskChat({registrationName:"unsupported", request:async () => ({recipient:"one",online:true,binding:"b",storage_scope:"unsupported",messages:[],model:"retired",effort:"high",choices:{other:["medium"]}})});
  unsupported.toggle({id:"one"}, null);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(unsupported.panels.get(unsupported.active).model.value, "retired");
  assert.equal(unsupported.panels.get(unsupported.active).effort.value, "high");
  const complete = new context.window.TaskChat({registrationName:"complete", request:async path => path === "chat/read" ?
    {recipient:"one",online:true,binding:"b",storage_scope:"complete",messages:[],choices:{},pending:{token:"done",state:"pending"}} :
    {pending:false,messages:[{role:"assistant",text:"done"}]}});
  complete.toggle({id:"one"}, null);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(complete.panels.get(complete.active).clear.hidden, true);
  assert.equal(complete.panels.get(complete.active).token, "");
  console.log("task chat UI fixture passed");
})().catch(error => { console.error(error); process.exitCode = 1; });
