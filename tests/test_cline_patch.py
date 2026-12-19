"""
Tests for the Cline patch in fix_cline_model.pyw:

  * The installed Cline is patched in memory: every anchor once, node --check passes.
  * apply_patch / undo_patch on a copy of Cline's two files: the original kept, twice = once, undo = byte for byte.
  * An anchor that isn't there: PatchError, and nothing is written.
  * The patched code, run in node:
      - the settings reader (the task's compaction numbers and agent teams) takes numbers only;
      - the size rule takes targetRatio;
      - live settings: Cline's real file store (cut from the bundle) with the watcher. A value written from outside is
        taken in, survives Cline's next save of another key, and a model change reaches the open window
        (provider change, model selection, page redraw). models.json changes call the models reload.
      - the prompt-cache switches: on without a file, off once the file says so (read again when it changes); the user
        message's tag carries the date; plan mode builds act mode's tools; the plan rules are made conditional.
      - your own system prompt: Cline's own prompt function, cut from the bundle, uses the file when the VS Code task asks
        for it and the file holds text, and fills the placeholders in it.
  * The tool's preview of the system prompt matches what Cline's own code builds.
  * knob_value, apply_features and features_now on a made-up Cline folder; a model written for OpenAI Compatible is
    marked as prompt-caching.

Needs node for the JavaScript parts and an installed Cline (VS Code extensions folder) for the parts on its code;
those tests are skipped without them.

Run with:
  python tests/test_cline_patch.py
"""

import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


fcm = _load("fix_cline_model", ROOT / "fix_cline_model.pyw")
NODE = shutil.which("node")
EXT = fcm.cline_extension_dir()


def _node(script: str, cwd: Path, timeout: int = 60) -> str:
    js = cwd / "run.js"
    js.write_text(script, encoding="utf-8")
    res = subprocess.run([NODE, str(js)], capture_output=True, text=True, encoding="utf-8", timeout=timeout, cwd=cwd)
    if res.returncode != 0:
        raise AssertionError(f"node failed:\n{res.stdout}\n{res.stderr}")
    return res.stdout


@unittest.skipUnless(EXT, "Cline is not installed in VS Code")
class OnInstalledCline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.targets = fcm.patch_targets(EXT)
        cls.engine_src = fcm._read_text(cls.targets[0][0].with_name("extension.js" + fcm.PATCH_ORIG)
                                        if cls.targets[0][0].with_name("extension.js" + fcm.PATCH_ORIG).exists()
                                        else cls.targets[0][0])
        cls.engine = fcm.patch_engine(cls.engine_src)
        ui = cls.targets[1][0]
        orig = ui.with_name(ui.name + fcm.PATCH_ORIG)
        cls.ui = fcm.patch_ui(fcm._read_text(orig if orig.exists() else ui))

    def test_every_change_is_made_once(self):
        for piece in ("let __fixcline=", "__fixclineWatch(t.instance", "__fixclineFresh(this);", "__fixclineControllers??=new Set",
                      "globalThis.__fixclineModels=", 'thresholdRatio=="number"', "targetRatio:r.targetRatio,", "manualTargetRatio:r.",
                      "r.fallbackWindow??", 'getGlobalSettingsKey("subagentsEnabled")===!0', "...__fixcline.compaction"):
            self.assertEqual(self.engine.count(piece), 1, piece)
        for piece in ('__fixclineOpt("keepOldReads")||this.commitOutdatedRewrites(', ".__fixclineDate??new Date()",
                      "+=__fixclinePlan(", 'date="${new Date().toLocaleDateString("en-CA")}"', "=__fixclineMode(",
                      'APPLY_PATCH))return{skip:!0,reason:', '__fixclineDate:__fixclineOpt("stablePrompt")?'):
            self.assertEqual(self.engine.count(piece), 1, piece)
        self.assertEqual(self.engine.count("__fixclineTC("), 3)
        self.assertEqual(self.engine.count("__fixclineCustom&&__fixclineTemplate()||("), 1)
        self.assertEqual(self.engine.count("__fixclineCustom:!0,"), 1)      # the helper, a text message, a message's text part
        for helper in ("__fixclineState(", "__fixclineCarry("):      # the helper, an edited message, a restored checkpoint
            self.assertEqual(self.engine.count(helper), 3, helper)
        self.assertEqual(self.engine.count("__fixclineFit("), 2)
        self.assertEqual(self.engine.count("=__fixclineSoon("), 1)          # the queue's steering message
        self.assertEqual(self.ui.count(fcm.PATCH_UI_MARK), 1)

    def test_patching_twice_is_refused_without_the_original(self):
        with self.assertRaises(fcm.PatchError):
            fcm.patch_engine(self.engine)
        with self.assertRaises(fcm.PatchError):
            fcm.patch_ui(self.ui)

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_patched_files_are_valid_javascript(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(fcm.js_check(self.engine, Path(d) / "extension.js", False), "")
            self.assertEqual(fcm.js_check(self.ui, Path(d) / "index.js", True), "")

    def test_apply_and_undo_on_a_copy(self):
        with tempfile.TemporaryDirectory() as d:
            ext = Path(d) / EXT.name
            for path, *_ in self.targets:
                dest = ext / path.relative_to(EXT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                orig = path.with_name(path.name + fcm.PATCH_ORIG)
                shutil.copyfile(orig if orig.exists() else path, dest)
            before = {p: p.read_bytes() for p in ext.rglob("*.js")}
            self.assertIs(fcm.patch_state(ext)["patched"], False)
            fcm.apply_patch(ext, check=bool(NODE))
            state = fcm.patch_state(ext)
            self.assertIs(state["patched"], True)
            self.assertEqual(state["why"], "")
            once = {p: p.read_bytes() for p in before}
            self.assertTrue(all("patched already" in line for line in fcm.apply_patch(ext, check=False)))
            self.assertEqual(once, {p: p.read_bytes() for p in before})
            self.assertEqual(len(fcm.undo_patch(ext)), 2)
            self.assertEqual(before, {p: p.read_bytes() for p in before})
            self.assertFalse(list(ext.rglob("*" + fcm.PATCH_ORIG)))

    def test_a_missing_anchor_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            ext = Path(d) / EXT.name
            (ext / "dist").mkdir(parents=True)
            (ext / "dist" / "extension.js").write_text(self.engine_src.replace("Context compaction diagnostics", "x"), encoding="utf-8")
            assets = ext / "webview-ui" / "build" / "assets"
            assets.mkdir(parents=True)
            ui_src = self.targets[1][0]
            orig = ui_src.with_name(ui_src.name + fcm.PATCH_ORIG)
            shutil.copyfile(orig if orig.exists() else ui_src, assets / "index.js")
            before = {p: p.read_bytes() for p in ext.rglob("*.js")}
            with self.assertRaises(fcm.PatchError):
                fcm.apply_patch(ext, check=False)
            self.assertEqual(before, {p: p.read_bytes() for p in ext.rglob("*")if p.is_file()})
            self.assertIn("point it compacts at", fcm.patch_state(ext)["why"])

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_settings_reader_takes_numbers_only(self):
        reader = re.search(r"let __fixcline=\(\(\)=>\{.*?return o\}\)\(\);", self.engine).group(0)
        home = re.search(r'require\("path"\)\.join\(([\w$]+)\(\)', reader).group(1)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings").mkdir()
            (Path(d) / "settings" / fcm.PATCH_SETTINGS).write_text(json.dumps({
                "agentTeams": True, "compaction": {"thresholdRatio": 0.8, "targetRatio": "0.5", "preserveRecentTokens": 30000,
                                                   "fallbackWindow": -1, "other": 3}}), encoding="utf-8")
            out = _node(f"function {home}(){{return {json.dumps(d)}}}\n{reader}\nconsole.log(JSON.stringify(__fixcline))", Path(d))
        self.assertEqual(json.loads(out), {"compaction": {"thresholdRatio": 0.8, "preserveRecentTokens": 30000}, "agentTeams": True})

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_size_rule_takes_target_ratio(self):
        rule = re.search(r'function ([\w$]+)\(t\)\{let e=typeof t\.targetRatio=="number".*?\}', self.engine)
        names = {n: "0.5" for n in re.findall(r"\*([\w$]+)\)", rule.group(0))}
        consts = "".join(f"var {n}={v};" for n, v in names.items())
        with tempfile.TemporaryDirectory() as d:
            out = _node(consts + rule.group(0) + f"""
console.log(JSON.stringify([
  {rule.group(1)}({{maxInputTokens:100000,triggerTokens:90000,messagePairCount:1,targetRatio:0.4}}),
  {rule.group(1)}({{maxInputTokens:100000,triggerTokens:90000,messagePairCount:1}})]))""", Path(d))
        self.assertEqual(json.loads(out), [36000, 45000])

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_compacting_by_real_tokens(self):
        self.assertEqual(self.engine.count("=__fixclineRatio(u,"), 1)
        self.assertEqual(self.engine.count("__fixclineUse("), 2)       # the helper, an answer's usage
        top = self.engine[:20000]
        helpers = top[top.index("function __fixclineOpt("):top.index("function __fixclineTC(")]
        ratio = top[top.index("function __fixclineUse("):top.index("function __fixclineLenient(")]
        home = re.search(r'\.join\(([\w$]+)\(\),"settings"', helpers).group(1)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings").mkdir()
            out = _node(f"""function {home}(){{return {json.dumps(d)}}}
{helpers}{ratio}
const fs=require("fs"),p={json.dumps(str(Path(d) / "settings" / fcm.PATCH_SETTINGS))},u={{agentId:"a",conversationId:"c"}},o=[];
o.push(__fixclineRatio(u,0,1000,4));                                  // the first request: nothing to go by
__fixclineUse({{inputTokens:50,cacheReadTokens:700}});                // a count without the cached tokens: 750 in all
o.push(__fixclineRatio(u,50,1100,4));                                 // 750 real for the 1,000 guessed
__fixclineUse({{inputTokens:760,cacheReadTokens:700}});               // a count with them
o.push(__fixclineRatio(u,760,1200,4));                                // 760 for 1,100
o.push(__fixclineRatio(u,200,300,4));                                 // just compacted: 200 for 1,200 is no ratio
o.push(__fixclineRatio(u,600,500,4));                                 // 600 for 300 is none either: Cline's own rule
o.push(__fixclineRatio({{agentId:"b"}},50,1000,4));                   // another task's first request
fs.writeFileSync(p,JSON.stringify({{cache:{{realTokens:false}}}}));
__fixclineRatio(u,0,1000,4);
o.push(__fixclineRatio(u,750,1100,4));                                // switched off
console.log(JSON.stringify(o))""", Path(d))
        got = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(got[:2], [1, 0.75])
        self.assertAlmostEqual(got[2], 760 / 1100)
        self.assertEqual(got[3:], [1, 1.2, 1, 1])

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_cache_switches(self):
        tag = re.search(r'function ([\w$]+)\(t,e="act"\)\{return`<user_input mode=.*?</user_input>`\}', self.engine)
        top = self.engine[:5000]
        helpers = top[top.index("function __fixclineOpt("):top.index("function __fixclinePlan(")]
        plan = self.engine[self.engine.index("function __fixclinePlan("):]
        plan = plan[:plan.index("}") + 1]
        home = re.search(r'\.join\(([\w$]+)\(\),"settings"', helpers).group(1)
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings").mkdir()
            out = _node(f"""function {home}(){{return {json.dumps(d)}}}
{helpers}{plan}{tag.group(0)}
const fs=require("fs"),p={json.dumps(str(Path(d) / "settings" / fcm.PATCH_SETTINGS))},o=[];
o.push(__fixclineOpt("keepOldReads"),__fixclineOpt("stablePrompt"),{tag.group(1)}("hi","plan"),__fixclineMode("plan"),
  __fixclineTC(x=>"stripped","raw"),__fixclinePlan("# Plan Mode\\n\\nYou are in Plan mode. Your role"));
fs.writeFileSync(p,JSON.stringify({{cache:{{stablePrompt:false}}}}));
o.push(__fixclineOpt("keepOldReads"),__fixclineOpt("stablePrompt"),{tag.group(1)}("hi","act"),__fixclineMode("plan"),
  __fixclineTC(x=>"stripped","raw"),__fixclineMode("act"));
console.log(JSON.stringify(o))""", Path(d))
        got = json.loads(out.strip().splitlines()[-1])
        today = time.strftime("%Y-%m-%d")
        self.assertEqual(got[:5], [True, True, f'<user_input mode="plan" date="{today}">hi</user_input>', "act", "raw"])
        self.assertTrue(got[5].startswith("\n\n# Plan Mode\n\nThese rules apply only while"), got[5])
        self.assertEqual(got[6:], [True, False, '<user_input mode="act">hi</user_input>', "plan", "stripped", "act"])

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_an_edited_message_keeps_the_compacted_chat(self):
        """Cline's own session engine with made-up messages and a fake model server: see cline_session_run.js."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            js, home = Path(d) / "patched.js", Path(d) / "home"
            home.mkdir()
            js.write_text(self.engine, encoding="utf-8", newline="")
            res = subprocess.run([NODE, str(Path(__file__).with_name("cline_session_run.js")), str(js), str(EXT), str(home)],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        got = json.loads(res.stdout.strip().splitlines()[-1]) if res.stdout.strip() else {"error": res.stderr[-800:]}
        self.assertNotIn("error", got)
        self.assertTrue(got["compacted"])
        self.assertTrue(got["afterCompaction"]["summary"])
        for key in ("editedStock", "restoredStock", "switchedOff"):          # Cline as it is: the full history again
            self.assertEqual((got[key]["messages"], got[key]["summary"], got[key]["same"]), (9, False, 1), key)
        for key in ("edited", "editedTwice", "restored"):                    # the compacted chat, all of it in the engine's cache
            self.assertEqual((got[key]["messages"], got[key]["summary"], got[key]["same"]), (4, True, 4), key)
            self.assertTrue(got[key]["prompt"], key)
        self.assertEqual((got["editedOlder"]["summary"], got["editedOlder"]["question1"]), (False, True))   # no copy fits: as before
        self.assertEqual((got["resumed"]["summary"], got["resumed"]["question1"]), (True, False))           # also after a restart
        for key in ("own", "ownFamily"):                                     # Cline's own compaction, in a run with tools
            own = got[key]
            self.assertTrue(own["midRun"] and own["inCopy"], key)
            self.assertEqual((own["run"]["summaries"], own["next"]["summaries"]), (1, 1), key)
            # The edited message was in the copy: cut before it, nothing summarised again, all before it as the engine has it.
            self.assertEqual((own["edited"]["summaries"], own["edited"]["same"]), (0, own["edited"]["of"] - 1), key)
            self.assertEqual((own["resumed"]["summaries"], own["resumed"]["summary"]), (0, True), key)      # and after a restart
        # A message typed while Cline works: with sendSoon in the turn's next request, after the running tool's result,
        # once, and the turn needs no extra request; off: Cline's own way, after the turn's last answer.
        self.assertEqual(got["typedSoon"], {"requests": 3, "at": 1, "after": "tool", "once": True})
        self.assertEqual(got["typedLate"], {"requests": 4, "at": 3, "after": "assistant", "once": True})
        self.assertIn("[fix_cline_model] a queued message goes in at this step", got["said"])

    def _prompt_js(self, d: str) -> str:
        """Cline's prompt function (patched) with the texts it uses, and the patch's helpers, as one script."""
        e = self.engine
        wn = re.search(r'function ([\w$]+)\(([\w$]+)\)\{let\{ide:[\w$]+="Terminal Shell",mode:', e)
        def fn(name):
            i = e.index(f"function {name}(")
            depth, j = 0, e.index("{", i)
            while True:
                c = e[j]
                if c in "`\"":
                    q, j = c, j + 1
                    while e[j] != q:
                        j += 2 if e[j] == "\\" else 1
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        return e[i:j + 1]
                j += 1
        body = fn(wn.group(1))
        names = set(re.findall(r'(?<![\w$."])([\w$]{3})(?=[.(\[,?:;)}]|$)', body)) - {"let", "var", "ide"}
        def tmpl(at):                           # a template literal's text; ${name} parts filled with that text
            try:
                return fcm._js_template(e, at)
            except fcm.PatchError:
                raw = e[at + 1:e.index("`", at + 1)]
                return re.sub(r"\$\{([\w$]+)\}", lambda g: tmpl(re.search(rf'(?<![\w$.]){re.escape(g.group(1))}=`', e).end() - 1),
                              raw.replace("\\n", "\n"))
        defs = []
        for n in sorted(names):
            m = re.search(rf'(?<![\w$.]){re.escape(n)}=(`|"|\{{ACT:)', e)
            if m and m.group(1) == "`":
                defs.append(f"var {n}={json.dumps(tmpl(m.end() - 1))};")
            elif m and m.group(1) == '"':
                defs.append(f"var {n}={json.dumps(e[m.end():e.index(chr(34), m.end())])};")
            elif m:
                obj = e[m.start():e.index("}", m.end()) + 1]
                for v in re.findall(r":([\w$]+)", obj):
                    v_m = re.search(rf'(?<![\w$.]){re.escape(v)}=`', e)
                    defs.append(f"var {v}={json.dumps(fcm._js_template(e, v_m.end() - 1))};")
                defs.append(f"var {obj};")
            elif f"function {n}(" in e:
                defs.append(fn(n))
        top = e[:6000]
        helpers = top[top.index("function __fixclineOpt("):top.index("function __fixclinePlan(")]
        home = re.search(r'\.join\(([\w$]+)\(\),"settings"', helpers).group(1)
        return f"function {home}(){{return {json.dumps(d)}}}\n" + "\n".join(defs) + "\n" + helpers + "\n" + body, wn.group(1)

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_opening_files_from_the_chat(self):
        self.assertEqual(self.engine.count("){if(await __fixclineBinary("), 1)          # Cline's opener
        self.assertEqual(self.engine.count("=__fixclineWhere("), 1)                     # a relative path
        top = self.engine[:30000]
        helpers = top[top.index("function __fixclineWhere("):]
        end = 'catch(e){console.error("[fix_cline_model] could not open "+p,e);return!1}}'
        helpers = helpers[:helpers.index(end) + len(end)]
        with tempfile.TemporaryDirectory() as d:
            first, other = Path(d) / "first", Path(d) / "other"
            for root in (first, other):
                (root / "build").mkdir(parents=True)
            (first / "build" / "sheet.jpg").write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00")
            (other / "notes.txt").write_text("text only", encoding="utf-8")
            (other / "build" / "blob.dat").write_bytes(b"ab\x00cd")
            out = _node(f"""const Module=require("module"),real=Module._load,opened=[];
Module._load=function(n,...r){{return n==="vscode"?{{workspace:{{workspaceFolders:[{{uri:{{fsPath:{json.dumps(str(other))}}}}},
  {{uri:{{fsPath:{json.dumps(str(first))}}}}}]}},Uri:{{file:p=>({{p}})}},commands:{{executeCommand:async(c,u,o)=>opened.push([c,u.p,o.preserveFocus])}}}}:real.call(this,n,...r)}};
{helpers}
const path=require("path");
(async()=>{{const o=[];
// the chat's path is relative to the first folder; Cline looked in the folder of the active editor ("other")
o.push(__fixclineWhere({{lastKnownWorkspaceRoot:{json.dumps(str(first))}}},"build/sheet.jpg",path.join({json.dumps(str(other))},"build","sheet.jpg")));
o.push(__fixclineWhere({{}},"notes.txt",path.join({json.dumps(str(first))},"notes.txt")));        // found in another folder
o.push(__fixclineWhere({{}},"missing.txt","as Cline had it"));                                       // nowhere: as before
o.push(__fixclineWhere({{}},{json.dumps(str(other / "notes.txt"))},"absolute: as is"));
o.push(await __fixclineBinary(path.join({json.dumps(str(first))},"build","sheet.jpg"),!0));          // an image: VS Code's viewer
o.push(await __fixclineBinary(path.join({json.dumps(str(other))},"build","blob.dat"),!1));           // NUL bytes: binary
o.push(await __fixclineBinary(path.join({json.dumps(str(other))},"notes.txt"),!1));                  // text: Cline's own way
o.push(await __fixclineBinary(path.join({json.dumps(str(other))},"none.png"),!1));
console.log(JSON.stringify({{o,opened}}))}})()""", Path(d))
        got = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(got["o"], [str(first / "build" / "sheet.jpg"), str(other / "notes.txt"), "as Cline had it", "absolute: as is",
                                    True, True, False, False])
        self.assertEqual(got["opened"], [["vscode.open", str(first / "build" / "sheet.jpg"), True],
                                         ["vscode.open", str(other / "build" / "blob.dat"), False]])

    def test_both_editors_get_the_lenient_match(self):
        self.assertEqual(self.engine.count("let __f=__fixclineLenient("), 2)
        self.assertEqual(self.engine.count("function __fixclineLenient("), 1)

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_lenient_match(self):
        crlf = "def a():\r\n    x = 1   \r\n    return x\r\n\r\ndef b():\r\n    return 2\r\n"
        cases = [
            ("trailing", crlf, "    x = 1\n    return x", "    x = 5\n    return x", "\r\n"),
            ("numbers", crlf, "  2 |     x = 1   \n  3 |     return x\n", "    x = 7\n    return x\n", "\r\n"),
            ("indent", "class C:\n    def a(self):\n        return 1\n", "def a(self):\n    return 1", "def a(self):\n    return 9", "\n"),
            ("twice", "  y\nz\n  y\nz\n", "y\nz", "q", "\n"),
            ("hint", "one\ntwo\nthree\nfour\n", "two\nTHREE\nfour", "x", "\n"),
            ("nothing", "one\ntwo\n", "zzz\nyyy", "x", "\n"),
        ]
        js = self.engine[self.engine.index("function __fixclineLenient("):]
        depth, j = 0, js.index("{")
        while True:                                     # the function's end: its braces balance (no braces in its strings)
            depth += {"{": 1, "}": -1}.get(js[j], 0)
            if depth == 0:
                break
            j += 1
        js = js[:j + 1]
        with tempfile.TemporaryDirectory() as d:
            out = _node(js + "\nconsole.log(JSON.stringify(" + json.dumps(
                {c[0]: c[1:] for c in cases}) + ".constructor===Object?Object.fromEntries(Object.entries(" + json.dumps(
                {c[0]: c[1:] for c in cases}) + ").map(([k,[f,o,n,e]])=>[k,__fixclineLenient(f,o,n,e,'F')])):0))", Path(d))
        got = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(got["trailing"]["text"], crlf.replace("    x = 1   ", "    x = 5"))
        self.assertIn("spaces at line ends", got["trailing"]["how"])
        self.assertEqual(got["numbers"]["text"], crlf.replace("    x = 1   ", "    x = 7"))
        self.assertIn("line numbers taken out", got["numbers"]["how"])
        self.assertEqual(got["indent"]["text"], "class C:\n    def a(self):\n        return 9\n")
        self.assertIn("more than one place", got["twice"]["error"])
        self.assertIn("closest lines are 1-4", got["hint"]["error"])
        self.assertIn("2 | two", got["hint"]["error"])
        self.assertIn("not even with spaces ignored", got["nothing"]["error"])

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_own_system_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings").mkdir()
            js, wn = self._prompt_js(d)
            args = '{ide:"VS Code",workspaceRoot:"C:/w",mode:"act",providerId:"openai-compatible",platform:"win32"}'
            mine = '{ide:"VS Code",workspaceRoot:"C:/w",mode:"act",providerId:"openai-compatible",platform:"win32",__fixclineCustom:!0}'
            out = _node(js + f"""
const fs=require("fs"),p={json.dumps(str(Path(d) / "settings" / fcm.PROMPT_FILE))},o=[];
o.push({wn}({mine}));
fs.writeFileSync(p,"Mine. Dir {{{{CWD}}}} on {{{{PLATFORM_NAME}}}}.\\n{{{{CLINE_RULES}}}}");
o.push({wn}({mine}),{wn}({args}));
fs.writeFileSync(p,"   ");
o.push({wn}({mine}));
console.log(JSON.stringify(o))""", Path(d))
        got = json.loads(out.strip().splitlines()[-1])
        own = fcm.cline_prompt_parts(EXT)
        self.assertTrue(got[0].startswith(own["act"][:60]), got[0][:80])      # no file: Cline's own
        self.assertTrue(got[1].startswith("Mine. Dir C:/w on win32.\n# Plan / Act Modes"), got[1][:120])
        self.assertTrue(got[2].startswith(own["act"][:60]))                   # a task that doesn't ask: Cline's own
        self.assertEqual(got[3], got[0])                                     # a blank file: Cline's own

    def test_preview_matches_cline(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "settings").mkdir()
            js, wn = self._prompt_js(d)
            plan = self.engine[self.engine.index("function __fixclinePlan("):]
            plan = plan[:plan.index("}") + 1]
            zmu = re.search(r'==="plan"\?[\w$]+\?[\w$]+:([\w$]+):void 0', self.engine).group(1)
            build = (f'{wn}({{ide:"VS Code",workspaceRoot:"C:/w",workspaceName:"w",mode:"act",providerId:"openai-compatible",'
                     f'platform:"win32",planModeSwitchTool:!1,__fixclineCustom:!0,__fixclineDate:{json.dumps(fcm.DATE_WHERE)}}})'
                     f'+__fixclinePlan({zmu})')
            if NODE:
                out = _node(js + plan + f"\nconsole.log(JSON.stringify([{build}]))", Path(d))
                cline = json.loads(out.strip().splitlines()[-1])[0]
                self.assertEqual(fcm.prompt_preview(EXT, d, "C:/w").replace(sys.platform, "win32"), cline)
            (Path(d) / "settings" / fcm.PROMPT_FILE).write_text("Mine {{CWD}}\n\n{{CLINE_RULES}}", encoding="utf-8")
            self.assertTrue(fcm.prompt_preview(EXT, d, "C:/w").startswith("Mine C:/w\n\n# Plan / Act Modes"))
            self.assertTrue(fcm.prompt_preview(EXT, d, "C:/w", template="Other").startswith("Other\n\n# Plan Mode"))

    @unittest.skipUnless(NODE, "node is not on this PC")
    def test_live_settings(self):
        start = self.engine.index('="ClineFileStorage"')
        open_at = self.engine.rindex("class extends", 0, start)
        brace = self.engine.index("{", open_at)
        depth, i = 0, brace
        while True:
            depth += {"{": 1, "}": -1}.get(self.engine[i], 0)
            if depth == 0:
                break
            i += 1
        body = self.engine[brace:i + 1]
        base = re.search(r"class extends ([\w$]+)\{", self.engine[open_at:brace + 1]).group(1)
        fs_name = re.search(r"([\w$]+)\.existsSync\(this\.fsPath\)", body).group(1)
        path_name = re.search(r"([\w$]+)\.dirname\(this\.fsPath\)", body).group(1)
        writer = re.search(r"([\w$]+)\(this\.fsPath,JSON\.stringify", body).group(1)
        log = re.search(r"([\w$]+)\.error\(`\[", body).group(1)
        live = fcm.LIVE_JS
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            (data / "settings").mkdir()
            (data / "globalState.json").write_text(json.dumps({"actModeApiProvider": "openai", "actModeOpenAiModelId": "a",
                                                               "mode": "act", "other": 1}), encoding="utf-8")
            (data / "settings" / "models.json").write_text("{}", encoding="utf-8")
            script = f"""
const {fs_name}=require("fs"),{path_name}=require("path");
const {log}={{error(){{}},log(){{}}}};
function {writer}(f,t){{const tmp=f+".t"+Math.random();{fs_name}.writeFileSync(tmp,t);{fs_name}.renameSync(tmp,f)}}
class {base}{{fireChange(){{}}get(k,d){{const v=this._get(k);return v!==undefined?v:d}}}}
{live}
const Store=class extends {base}{body};
const file={json.dumps(str(data / "globalState.json"))};
const store=new Store(file,"GlobalState");
const m={{storage:{{globalState:store,globalStateBackingStore:store}},isInitialized:true,pendingGlobalState:new Set,
  globalStateCache:{{...store.data}},getApiConfiguration(){{return{{...this.globalStateCache}}}},
  getGlobalSettingsKey(k){{return this.globalStateCache[k]}}}};
const calls=[];let models=0;globalThis.__fixclineModels=()=>{{models++}};
const ctl={{isDisposed:false,handleApiConfigurationChanged(a,b){{calls.push(["provider",a.actModeOpenAiModelId,b.actModeOpenAiModelId])}},
  getProviderConfigStore(){{return{{readSelection(p,mode){{return{{providerId:p,modelId:m.globalStateCache.actModeOpenAiModelId}}}}}}}},
  handleProviderConfigChange(e){{calls.push(["selection",e.selection.modelId])}},postStateToWebview(){{calls.push(["post"])}}}};
(globalThis.__fixclineControllers??=new Set).add(ctl);
__fixclineWatch(m,async s=>({{...s.data}}));
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
(async()=>{{
  await sleep(300);
  const outside=JSON.parse({fs_name}.readFileSync(file,"utf8"));outside.actModeOpenAiModelId="b";
  {writer}(file,JSON.stringify(outside));
  await sleep(50);
  await store.setBatch({{other:2}});                     // Cline saves something else before the watcher has seen the change
  const disk=JSON.parse({fs_name}.readFileSync(file,"utf8"));
  await sleep(2000);
  {fs_name}.writeFileSync({json.dumps(str(data / "settings" / "models.json"))},'{{"version":1,"providers":{{}}}}');
  await sleep(2000);
  console.log(JSON.stringify({{disk,cache:m.globalStateCache,calls,models}}));
  process.exit(0);
}})();
"""
            out = _node(script, data, timeout=60)
        self.assertIn("[fix_cline_model] settings changed on disk: actModeOpenAiModelId", out)
        got = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(got["disk"]["actModeOpenAiModelId"], "b")      # survived Cline's own save
        self.assertEqual(got["disk"]["other"], 2)
        self.assertEqual(got["cache"]["actModeOpenAiModelId"], "b")     # taken in
        self.assertIn(["provider", "a", "b"], got["calls"])
        self.assertIn(["selection", "b"], got["calls"])
        self.assertIn(["post"], got["calls"])
        self.assertEqual(got["models"], 1)


class FreezeUpdates(unittest.TestCase):
    """Freezing Cline's version on made-up copies of VS Code's state database and extensions.json."""

    def setUp(self):
        import sqlite3
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.db, self.ext = d / "state.vscdb", d / "extensions.json"
        con = sqlite3.connect(str(self.db))
        con.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        con.execute("INSERT INTO ItemTable VALUES (?, ?)", (fcm.FREEZE_KEY, json.dumps(["other.ext"])))
        con.commit()
        con.close()
        self.ext.write_text(json.dumps([
            {"identifier": {"id": "other.ext"}, "version": "1.0.0", "metadata": {"pinned": False}},
            {"identifier": {"id": "saoudrizwan.claude-dev", "uuid": "u"}, "version": "4.1.30",
             "metadata": {"pinned": False, "installedTimestamp": 1}}]), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _list(self):
        import sqlite3
        con = sqlite3.connect(str(self.db))
        try:
            return json.loads(con.execute("SELECT value FROM ItemTable WHERE key=?", (fcm.FREEZE_KEY,)).fetchone()[0])
        finally:
            con.close()

    def test_freeze_and_thaw(self):
        state = lambda: fcm.freeze_state(self.db, self.ext)
        self.assertEqual(state(), {"listed": False, "pinned": False, "version": "4.1.30"})
        self.assertEqual(fcm.frozen_word(state()), "not frozen")
        lines = fcm.set_freeze(True, self.db, self.ext)
        self.assertEqual(len(lines), 2)
        self.assertEqual(state(), {"listed": True, "pinned": True, "version": "4.1.30"})
        self.assertEqual(fcm.frozen_word(state()), "frozen")
        self.assertEqual(self._list(), ["other.ext", fcm.CLINE_EXT_ID])
        fcm.set_freeze(True, self.db, self.ext)                       # twice: still listed once
        self.assertEqual(self._list(), ["other.ext", fcm.CLINE_EXT_ID])
        entries = json.loads(self.ext.read_text(encoding="utf-8"))
        self.assertEqual(entries[0]["metadata"], {"pinned": False})   # other extensions as they were
        self.assertEqual(entries[1]["metadata"]["installedTimestamp"], 1)
        self.assertTrue(list(self.db.parent.glob("state.vscdb.bak-*")) and list(self.db.parent.glob("extensions.json.bak-*")))
        fcm.set_freeze(False, self.db, self.ext)
        self.assertEqual(state(), {"listed": False, "pinned": False, "version": "4.1.30"})
        self.assertEqual(self._list(), ["other.ext"])

    def test_unreadable_and_partly(self):
        missing = Path(self.tmp.name) / "none"
        self.assertEqual(fcm.frozen_word(fcm.freeze_state(missing / "state.vscdb", missing / "extensions.json")), "unknown")
        with self.assertRaises(FileNotFoundError):
            fcm.set_freeze(True, missing / "state.vscdb", self.ext)
        self.assertEqual(fcm.frozen_word({"listed": True, "pinned": False}), "partly frozen")


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "settings").mkdir()
        (d / "globalState.json").write_text(json.dumps({"actModeApiProvider": "openai"}), encoding="utf-8")
        (d / "settings" / "providers.json").write_text(json.dumps({"providers": {}}), encoding="utf-8")
        (d / "settings" / "global-settings.json").write_text(json.dumps({"autoUpdateEnabled": True, "telemetryOptOut": True}),
                                                              encoding="utf-8")
        self.files = fcm.ClineFiles(d)

    def tearDown(self):
        self.tmp.cleanup()

    def test_knob_value(self):
        self.assertEqual(fcm.knob_value("thresholdRatio", "85%"), 0.85)
        self.assertEqual(fcm.knob_value("preserveRecentTokens", "30,000"), 30000)
        self.assertIsNone(fcm.knob_value("targetRatio", ""))
        self.assertIsNone(fcm.knob_value("targetRatio", "default"))
        for bad in ("99", "abc", "nan"):
            with self.assertRaises(ValueError):
                fcm.knob_value("thresholdRatio", bad)

    def test_apply_features_round_trip(self):
        lines = fcm.apply_features(self.files, subagents=True, agent_teams=False, auto_compact=False, strategy="basic",
                                   knobs={"thresholdRatio": 0.8, "preserveRecentTokens": 30000})
        self.assertEqual(len(lines), 5)
        files = fcm.ClineFiles(self.files.dir)
        now = fcm.features_now(files)
        self.assertEqual(now, {"subagents": True, "agent_teams": False, "auto_compact": False, "strategy": "basic",
                               "knobs": {"thresholdRatio": 0.8, "preserveRecentTokens": 30000},
                               "cache": {"keepOldReads": True, "stablePrompt": True, "keepCompacted": True, "realTokens": True, "sendSoon": True}})
        gs = json.loads((self.files.dir / "settings" / "global-settings.json").read_text(encoding="utf-8"))
        self.assertEqual(gs, {"autoUpdateEnabled": True, "telemetryOptOut": True, "compactionStrategy": "basic"})
        self.assertEqual(fcm.apply_features(files, subagents=True, strategy="basic", knobs={"thresholdRatio": 0.8}), [])
        fcm.apply_features(files, knobs={"thresholdRatio": None, "preserveRecentTokens": None})
        self.assertNotIn("compaction", fcm.read_patch_settings(files.dir))

    def test_cache_switches(self):
        self.assertEqual(fcm.apply_features(self.files, cache={"keepOldReads": True, "stablePrompt": None}), [])
        self.assertEqual(fcm.apply_features(self.files, cache={"stablePrompt": False}), ["stablePrompt: on -> off"])
        self.assertEqual(fcm.read_patch_settings(self.files.dir)["cache"], {"stablePrompt": False})
        self.assertEqual(fcm.features_now(self.files)["cache"], {"keepOldReads": True, "stablePrompt": False, "keepCompacted": True,
                                                                  "realTokens": True, "sendSoon": True})
        with self.assertRaises(ValueError):
            fcm.apply_features(self.files, cache={"other": True})

    def test_openai_compatible_model_caches_prompts(self):
        fcm.apply_choice(self.files, "openai-compatible", "m", window=65536)
        record = self.files.models["providers"]["openai-compatible"]["models"]["m"]
        self.assertIn("prompt-cache", record["capabilities"])
        self.assertTrue(all(self.files.state[f"{m}ModeOpenAiModelInfo"]["supportsPromptCache"] for m in ("plan", "act")))

    def test_own_prompt_file(self):
        self.assertIsNone(fcm.custom_prompt(self.files.dir))
        self.assertIn("yours", fcm.set_custom_prompt(self.files.dir, "A {{CWD}}\r\n{{CLINE_RULES}}"))
        self.assertEqual(fcm.custom_prompt(self.files.dir), "A {{CWD}}\n{{CLINE_RULES}}")
        self.assertEqual(fcm.set_custom_prompt(self.files.dir, "A {{CWD}}\n{{CLINE_RULES}}"), "system prompt: unchanged")
        self.assertEqual(fcm.set_custom_prompt(self.files.dir, " "), "system prompt: back to Cline's own")
        self.assertFalse(fcm.prompt_path(self.files.dir).exists())
        self.assertEqual(len(fcm.prompt_warnings("{{CWD}} {{CWD}}")), 3)       # no rules, no date, CWD twice
        self.assertEqual(fcm.prompt_warnings(fcm.SUGGESTED_PROMPT), [])

    def test_bad_input_writes_nothing(self):
        with self.assertRaises(ValueError):
            fcm.apply_features(self.files, subagents=True, strategy="smart")
        self.assertNotIn("subagentsEnabled", json.loads((self.files.dir / "globalState.json").read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
