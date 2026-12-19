"""Takes the README's screenshots: docs/screenshots/*.png.

    python tools/screenshots.py

The app runs in a made-up profile (.screens-home, ignored by git): a copy of the Cline installed on this PC, patched,
with made-up Cline settings, an empty VS Code profile and a made-up model list in place of a real server. Nothing from
the PC's own settings, models or prompts can show up in a picture. Windows only (it grabs the window off the screen):
keep the window uncovered while it runs.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import importlib.machinery
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = ROOT / ".screens-home"
OUT = ROOT / "docs" / "screenshots"
SERVER = "http://localhost:1234"

# LM Studio's own lists, with public models
MODELS_V0 = {"data": [
    {"id": "qwen/qwen3-coder-30b", "type": "llm", "state": "loaded", "loaded_context_length": 131072,
     "max_context_length": 262144, "capabilities": ["tool_use"]},
    {"id": "openai/gpt-oss-20b", "type": "llm", "state": "not-loaded", "max_context_length": 131072,
     "capabilities": ["tool_use"]},
    {"id": "google/gemma-3-27b", "type": "vlm", "state": "not-loaded", "max_context_length": 131072},
    {"id": "mistralai/devstral-small-2507", "type": "llm", "state": "not-loaded", "max_context_length": 131072,
     "capabilities": ["tool_use"]},
]}
MODELS_V1 = {"models": [
    {"key": "openai/gpt-oss-20b", "capabilities": {"reasoning": {"allowed_options": ["low", "medium", "high"],
                                                                  "default": "medium"}}},
]}
PICK = "qwen/qwen3-coder-30b"


def made_up_profile(real_ext: Path):
    if HOME.exists():
        shutil.rmtree(HOME)
    ext = HOME / ".vscode" / "extensions" / real_ext.name
    shutil.copytree(real_ext, ext, ignore=shutil.ignore_patterns("*.fixcline-check.*"))
    user = HOME / "AppData" / "Roaming" / "Code" / "User"
    user.mkdir(parents=True)
    (user / "settings.json").write_text("{}\n", encoding="utf-8")
    (user / "globalStorage").mkdir()
    import sqlite3
    con = sqlite3.connect(str(user / "globalStorage" / "state.vscdb"))
    con.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    con.commit()
    con.close()
    # VS Code writes argv.json on its first start; the crash reporter's switch is in it
    (HOME / ".vscode" / "argv.json").write_text(json.dumps({
        "enable-crash-reporter": True, "crash-reporter-id": "00000000-0000-0000-0000-000000000000"}, indent=1),
        encoding="utf-8")
    version = real_ext.name.rsplit("-", 1)[-1]
    (ext.parent / "extensions.json").write_text(json.dumps([{
        "identifier": {"id": "saoudrizwan.claude-dev"}, "version": version, "relativeLocation": real_ext.name,
        "metadata": {}}]), encoding="utf-8")
    (HOME / "AppData" / "Local").mkdir(parents=True)
    data = HOME / ".cline" / "data"
    (data / "settings").mkdir(parents=True)
    state = {"actModeApiProvider": "openai", "planModeApiProvider": "openai", "openAiBaseUrl": SERVER + "/v1",
             "actModeOpenAiModelId": PICK, "planModeOpenAiModelId": PICK, "actModeApiModelId": PICK,
             "planModeApiModelId": PICK, "mode": "act"}
    (data / "globalState.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    providers = {"version": 1, "lastUsedProvider": "openai-compatible", "modes": {}, "providers": {
        "openai-compatible": {"settings": {"provider": "openai-compatible", "model": PICK, "baseUrl": SERVER + "/v1"},
                              "updatedAt": "2026-01-01T00:00:00.000Z", "tokenSource": "manual"}}}
    (data / "settings" / "providers.json").write_text(json.dumps(providers, indent=2), encoding="utf-8")
    return ext


def load_tool():
    loader = importlib.machinery.SourceFileLoader("fix_cline_model", str(ROOT / "fix_cline_model.pyw"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def fake_server(mod):
    def get(url, timeout, key=""):
        if url.endswith("/api/v0/models"):
            return MODELS_V0
        if url.endswith("/v1/models") and "/api/" not in url:
            return {"data": [{"id": m["id"]} for m in MODELS_V0["data"]]}
        if url.endswith("/api/v1/models"):
            return MODELS_V1
        raise OSError("not on this made-up server")

    def post(url, body, timeout):
        raise OSError("not on this made-up server")

    mod._get_json, mod._post_json = get, post
    # where PowerShell 7 is on this PC would show the PC's user folder
    real = mod.terminal_path
    mod.terminal_path = lambda t: (r"C:\Program Files\PowerShell\7\pwsh.exe", "") if t == "powershell-7" else real(t)


def window_box(app):
    """The window on screen, title bar included, without Windows 10's invisible borders."""
    hwnd = int(app.wm_frame(), 16)
    rect = ctypes.wintypes.RECT()
    ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def main():
    from PIL import ImageGrab

    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    real = load_tool().cline_extension_dir()
    if not real:
        sys.exit("Cline isn't installed in VS Code on this PC")
    ext = made_up_profile(real)
    for var, path in (("USERPROFILE", HOME), ("HOME", HOME), ("APPDATA", HOME / "AppData" / "Roaming"),
                      ("LOCALAPPDATA", HOME / "AppData" / "Local")):
        os.environ[var] = str(path)
    mod = load_tool()                     # again, now that it sees the made-up profile
    fake_server(mod)
    print("\n".join(mod.apply_patch(ext)))
    print("\n".join(mod.set_freeze(True)))
    OUT.mkdir(parents=True, exist_ok=True)

    app = mod.App()
    app.geometry("+30+30")
    app.attributes("-topmost", True)
    steps = []

    def shot(name):
        def take():
            app.update_idletasks()
            app.update()
            ImageGrab.grab(window_box(app), all_screens=True).save(OUT / f"{name}.png", optimize=True)
            print("took", name)
        return take

    def tab(i):
        return lambda: app.tabs.select(i)

    def pick():
        for iid in app.table.get_children():
            if app.table.item(iid, "values")[0] == PICK:
                app.table.selection_set(iid)
                app.on_pick()
        app.cline_dir.set(r"C:\Users\you\.cline\data")   # shown: the usual place, not the made-up profile's

    def back():
        app.cline_dir.set(str(HOME / ".cline" / "data"))   # the other tabs read the folder from it

    def down():
        page = app.pages.get(mod.PatchTab)
        if page:
            page.update_idletasks()
            page.canvas.yview_moveto(1.0)

    def suggested():
        page = app.pages.get(mod.PromptTab)
        if page:
            page.load(mod.SUGGESTED_PROMPT)

    steps += [(3000, pick), (1500, shot("model")), (10, back),
              (100, tab(1)), (6000, shot("patch")), (100, down), (800, shot("patch-switches")),
              (100, tab(2)), (2000, suggested), (1000, shot("prompt")),
              (100, tab(3)), (2000, shot("vscode")),
              (100, app.destroy)]

    def run(i=0):
        if i < len(steps):
            wait, do = steps[i]

            def go():
                do()
                run(i + 1)
            app.after(wait, go)

    run()
    app.mainloop()


if __name__ == "__main__":
    main()
