// Runs Cline's own session engine, cut out of VS Code, with made-up messages against a fake model server on this PC, and
// prints as JSON what it sends to the model after an edited message. Used by test_cline_patch.py (EditKeepsCompactedChat).
//   node cline_session_run.js <patched extension.js> <Cline's extension folder> <empty folder to use as the home folder>
// Nothing of the real Cline is read but its code: every folder it would look in points to the empty one.
"use strict";
const Module = require("module"), fs = require("fs"), path = require("path"), http = require("http"), { execFileSync } = require("child_process");
const [file, extension, home] = process.argv.slice(2);

for (const k of ["HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "CLINE_DIR"]) process.env[k] = home;
process.env.CLINE_DATA_DIR = path.join(home, "data");
for (const who of ["AUTHOR", "COMMITTER"]) process.env[`GIT_${who}_NAME`] = "made-up", process.env[`GIT_${who}_EMAIL`] = "made-up@example.com";
const said = [];
for (const k of ["log", "info", "warn", "error", "debug"]) console[k] = (...a) => said.push(a.map(String).join(" ").slice(0, 300));
const finish = (out, code) => fs.writeSync(1, JSON.stringify({ ...out, said: said.filter(s => s.includes("fix_cline_model")) }) + "\n") && process.exit(code);
process.on("unhandledRejection", e => finish({ error: String(e && e.stack || e) }, 1));

// The extension with an empty VS Code around it; the names the test needs are handed out at its end.
function load(names) {
  const any = () => new Proxy(function () {}, {
    get: (t, k) => k === Symbol.toPrimitive ? () => "" : k === "then" ? undefined : k === "prototype" ? t.prototype : any(),
    apply: () => any(), construct: () => ({}) });
  // As a prototype: the bundle copies a module's own names into a new object with the same prototype.
  const vscode = Object.create(new Proxy({}, {
    get: (t, k) => typeof k === "symbol" || k === "then" || k === "__esModule" ? undefined : t[k] ??= any() }));
  const real = Module._load;
  Module._load = function (name, ...rest) { return name === "vscode" ? vscode : real.call(this, name, ...rest) };
  const code = fs.readFileSync(file, "utf8") + "\n;globalThis.__cut={" + names.map(n => `get "${n}"(){return ${n}}`).join(",") + "};";
  const where = path.join(extension, "dist", "extension.js"), m = new Module(where);
  m.filename = where;
  m.paths = Module._nodeModulePaths(path.dirname(where));
  m._compile(code, where);
  return globalThis.__cut;
}

// The engine's names in the minified code, found by what they do.
const text = fs.readFileSync(file, "utf8");
const name = (re, what) => { const m = re.exec(text); if (!m) finish({ error: "not found in Cline's code: " + what }, 1); return m[1] };
const CORE = name(/await ([\w$]+)\.create\(\{backendMode:"local"/, "the session engine");
const STATE = name(/function ([\w$]+)\([\w$]+\)\{let [^{}]{0,120}return [\w$]+\.parse\(\{version:1,updated_at:/, "the compacted copy's maker");
const before = text.lastIndexOf("=oe(()=>{", text.indexOf(`await ${CORE}.create({backendMode:"local"`));
const setUp = /([\w$]+)$/.exec(text.slice(before - 40, before))[1];       // the module that uses the engine: running it loads it

(async () => {
  const cut = load([CORE, STATE, setUp, "__fixclineState", "__fixclineCarry"]);
  const sent = [];
  let steps = 0, summaries = 0;           // how many files the fake model still asks for; how often Cline asked for a summary
  let slow = 0;                           // ms the fake model waits before it answers
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", d => body += d);
    req.on("end", () => setTimeout(() => {
      if (!req.url.includes("completions")) return res.end('{"data":[]}');
      const asked = JSON.parse(body), summing = JSON.stringify(asked.messages[0]).includes("Summarize the provided coding session");
      if (summing) summaries++; else sent.push(asked.messages);
      res.writeHead(200, { "content-type": "text/event-stream" });
      const chunk = o => res.write("data: " + JSON.stringify({ id: "1", object: "chat.completion.chunk", model: "made-up", ...o }) + "\n\n");
      const usage = { prompt_tokens: Math.ceil(body.length / 4), completion_tokens: 20 };
      const call = !summing && steps > 0 && asked.tools?.find(t => t.function.name === "read_files");
      if (call) {
        steps--;
        chunk({ choices: [{ index: 0, delta: { role: "assistant", reasoning_content: "made-up thought " + sent.length } }] });
        chunk({ choices: [{ index: 0, delta: { tool_calls: [{ index: 0, id: "call_" + sent.length, type: "function", function: {
          name: "read_files", arguments: JSON.stringify({ files: [{ path: path.join(home, "work", "big.txt") }] }) } }] } }] });
      } else chunk({ choices: [{ index: 0, delta: { role: "assistant", content: summing ? "SUMMARY OF 1 TO 3" : "made-up answer " + sent.length } }] });
      chunk({ choices: [{ index: 0, delta: {}, finish_reason: call ? "tool_calls" : "stop" }], usage: { ...usage, total_tokens: usage.prompt_tokens + 20 } });
      res.end("data: [DONE]\n\n");
    }, slow));
  });
  await new Promise(ok => server.listen(0, "127.0.0.1", ok));
  cut[setUp]();
  const newCore = () => cut[CORE].create({ backendMode: "local" });
  const core = await newCore();
  const cwd = path.join(home, "work");
  fs.mkdirSync(cwd, { recursive: true });
  fs.writeFileSync(path.join(cwd, "a.txt"), "made-up");            // a checkpoint is a git commit of the task's folder
  for (const args of [["init", "-q"], ["add", "a.txt"], ["commit", "-q", "-m", "made-up"]]) execFileSync("git", args, { cwd });
  const config = () => ({ providerId: "openai-compatible", modelId: "made-up", apiKey: "none", cwd, mode: "act", systemPrompt: "made-up",
    checkpoint: { enabled: true },
    baseUrl: `http://127.0.0.1:${server.address().port}/v1`, enableTools: false, enableSpawnAgent: false, enableAgentTeams: false });
  const ask = async (c, sessionId, prompt) => {
    summaries = 0;
    await c.send({ sessionId, prompt });
    const last = sent.at(-1).filter(m => m.role !== "system"), all = JSON.stringify(last);
    return { messages: last.length, summaries, summary: all.includes("SUMMARY OF 1 TO 3"), question1: all.includes("made-up question 1"), prompt: all.includes(prompt) };
  };
  // How many messages at the start are, word for word, what the last request before the edit sent: what the engine has cached.
  const same = before => { const now = sent.at(-1); let n = 0; while (n < now.length && JSON.stringify(now[n]) === JSON.stringify(before[n])) n++; return n };
  const out = {};
  // Four questions; the first three are then compacted; a fifth.
  const first = (await core.start({ config: config(), interactive: true })).sessionId;
  for (let i = 1; i <= 4; i++) out.full = await ask(core, first, `made-up question ${i}`);
  const state = cut[STATE]({ sourceMessages: (await core.readMessages(first)).slice(0, 6), conversationId: first,
    compactedMessages: [{ role: "user", content: [{ type: "text", text: "SUMMARY OF 1 TO 3" }] }] });
  out.compacted = (await core.updateSessionCompactionState(first, state)).updated;
  out.afterCompaction = await ask(core, first, "made-up question 5");
  const cached = sent.at(-1);
  // What performEditMessageAndRegenerate does: a new session from the messages before the edited one. The host is as in
  // VS Code: its wrapper can hand a copy in but not read one.
  const host = c => ({ inner: c, updateSessionCompactionState: (id, st) => c.updateSessionCompactionState(id, st) });
  const edit = async (from, keep, patched) => {
    const before = (await core.readLiveMessages(from)).slice(0, keep);
    const kept = patched ? await cut.__fixclineState(host(core), from) : undefined;
    const id = (await core.start({ config: config(), interactive: true, initialMessages: before, sessionMetadata: { title: "t" } })).sessionId;
    if (patched) await cut.__fixclineCarry(kept, host(core), id);
    return { id, ...await ask(core, id, "made-up question, edited"), same: same(cached) };
  };
  out.editedStock = await edit(first, 8, false);
  out.edited = await edit(first, 8, true);
  out.editedOlder = await edit(first, 4, true);                    // question 3: inside the compacted part
  out.editedTwice = await edit(out.edited.id, 8, true);
  // What performRestoreCheckpoint does: the core makes the new session from the messages before the checkpoint's question.
  const restore = async (run, patched) => {
    const kept = patched ? await cut.__fixclineState(host(core), first) : undefined;
    const id = (await core.restore({ sessionId: first, checkpointRunCount: run, cwd, start: { config: config(), interactive: true },
      restore: { messages: true, workspace: false, omitCheckpointMessageFromSession: true } })).sessionId;
    if (patched) await cut.__fixclineCarry(kept, host(core), id);
    return { id, ...await ask(core, id, "made-up question, restored"), same: same(cached) };
  };
  out.restoredStock = await restore(5, false);
  out.restored = await restore(5, true);
  // The edited chat again after VS Code was closed: the same session id, its messages and its copy from the disk.
  await core.stop(out.edited.id);
  const later = await newCore(), messages = await later.readMessages(out.edited.id);
  await later.start({ config: { ...config(), sessionId: out.edited.id }, interactive: true, initialMessages: messages });
  out.resumed = await ask(later, out.edited.id, "made-up question, after a restart");
  // The same with Cline's own compaction, which runs by itself in the middle of a run with tools and thinking. Its copy is
  // made from the messages in memory, and is checked after a restart against the ones on the disk.
  fs.writeFileSync(path.join(cwd, "big.txt"), "made-up text of a file\n".repeat(700));
  // Sized for Cline's own rule of when to compact: this server counts 4 characters a token, so with realTokens on it
  // would compact later than the run below is built for (that switch has its own test).
  fs.mkdirSync(path.join(process.env.CLINE_DATA_DIR, "settings"), { recursive: true });
  fs.writeFileSync(path.join(process.env.CLINE_DATA_DIR, "settings", "fix-cline-patches.json"), '{"cache":{"realTokens":false}}');
  const own = async family => {
    const model = { id: "made-up", name: "made-up", contextWindow: 30000, maxInputTokens: 30000, maxTokens: 2000, capabilities: ["streaming", "tools"],
      ...family ? { family } : {} };
    const cfg = () => ({ ...config(), enableTools: true, knownModels: { "made-up": model }, compaction: { enabled: true, strategy: "agentic", preserveRecentTokens: 6000 } });
    const id = (await core.start({ config: cfg(), interactive: true })).sessionId, got = {};
    await ask(core, id, "made-up question 1");
    steps = 9;
    got.run = await ask(core, id, "made-up question 2");
    steps = 0;                                                   // from here on it only answers
    const all = await core.readMessages(id), st = await core.readSessionCompactionState(id);
    got.midRun = !!st && st.source_message_count > 3 && st.source_message_count < all.length;
    got.next = await ask(core, id, "made-up question 3");         // compacts again, with this question in the copy
    const before = sent.at(-1), count = (await core.readSessionCompactionState(id)).source_message_count;
    const kept = await cut.__fixclineState(host(core), id), live = await core.readLiveMessages(id);
    got.inCopy = count === live.length - 1;
    const copy = (await core.start({ config: cfg(), interactive: true, initialMessages: live.slice(0, -2), sessionMetadata: { title: "t" } })).sessionId;
    await cut.__fixclineCarry(kept, host(core), copy);
    got.edited = await ask(core, copy, "made-up question 3, edited");
    got.edited.same = same(before), got.edited.of = before.length;
    await core.stop(id);
    const c = await newCore();
    await c.start({ config: { ...cfg(), sessionId: id }, interactive: true, initialMessages: await c.readMessages(id) });
    got.resumed = await ask(c, id, "made-up question, after a restart");
    return got;
  };
  out.own = await own();
  out.ownFamily = await own("made-up-family");
  // A message typed while Cline works (sendSoon): sent while the model writes its first step of three. The answer: in which
  // request it went, and whether it came after a tool's result (in the turn) or after the turn's last answer.
  const sleep = ms => new Promise(ok => setTimeout(ok, ms));
  const typed = async () => {
    const id = (await core.start({ config: { ...config(), enableTools: true }, interactive: true })).sessionId, from = sent.length;
    steps = 2, slow = 400;
    const run = core.send({ sessionId: id, prompt: "made-up question, long" });
    while (sent.length === from) await sleep(10);
    await core.send({ sessionId: id, prompt: "made-up note typed meanwhile", delivery: "queue" });
    await run;
    slow = 0;
    for (let t = 0; t < 500 && !sent.slice(from).some(r => JSON.stringify(r).includes("made-up note")); t++) await sleep(10);
    await sleep(200);
    const mine = sent.slice(from), at = mine.findIndex(r => JSON.stringify(r).includes("made-up note"));
    const note = at < 0 ? -1 : mine[at].findIndex(m => JSON.stringify(m).includes("made-up note"));
    steps = 0;
    return { requests: mine.length, at, after: note > 0 ? mine[at][note - 1].role : "",
      once: mine.slice(at).every(r => JSON.stringify(r).split("made-up note").length === 2) };
  };
  out.typedSoon = await typed();
  fs.writeFileSync(path.join(process.env.CLINE_DATA_DIR, "settings", "fix-cline-patches.json"), '{"cache":{"realTokens":false,"sendSoon":false}}');
  out.typedLate = await typed();
  // The switch in fix-cline-patches.json turned off.
  fs.mkdirSync(path.join(process.env.CLINE_DATA_DIR, "settings"), { recursive: true });
  fs.writeFileSync(path.join(process.env.CLINE_DATA_DIR, "settings", "fix-cline-patches.json"), '{"cache":{"keepCompacted":false}}');
  out.switchedOff = await edit(first, 8, true);
  finish(out, 0);
})().catch(e => finish({ error: String(e && e.stack || e) }, 1));
