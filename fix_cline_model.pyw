"""Cline and VS Code setup, in a window. Double-click to run (pythonw).

One window, four tabs; the line at the top says which Cline is installed, whether it is patched and whether its
updates are frozen, and the log at the bottom says what each button did.
Model: pick LM Studio or OpenAI Compatible, the server's model, its context window and the thinking level; Apply to
Cline backs up Cline's three settings files and writes them.
Cline patch: patches Cline once (its own files kept, Undo patch puts them back) so that it takes changed settings in
while VS Code runs, turns subagents and agent teams on, uses your compaction numbers, compacts by the server's real
token count, and keeps the engine's prompt cache. It also freezes Cline's version, because an update comes without
the patch (VS Code's do-not-auto-update list and the extension's pin; see freeze_state).
System prompt: edits the prompt Cline sends (your own, or Cline's), with a preview.
VS Code: its debloat options (Copilot, telemetry, online services, pop-ups), all ticked, with their own Apply and Undo.

This file stands alone: it needs only Python 3.10+ with tkinter (and node, if installed, to check the patch).

Why the model sticks
--------------------
Cline (saoudrizwan.claude-dev 4.1.x) resolves the model it actually calls from the LEGACY keys in
~/.cline/data/globalState.json: <plan|act>Mode<Provider>ModelId first (e.g. actModeLmStudioModelId), then
<plan|act>ModeApiModelId. The pick on its settings page goes to ~/.cline/data/settings/providers.json and is not
copied into the legacy key, so every new session kept the old model id. Apply to Cline writes both.

Why the context showed 128k
---------------------------
The chat engine takes a model's context window from its record in ~/.cline/data/settings/models.json. An LM Studio
model's record has no contextWindow, and Cline wrote 128,000 for an OpenAI Compatible one when it first set the
provider up. Apply to Cline writes the window the server reports (contextWindow and maxInputTokens).

Thinking
--------
Cline's settings page offers a reasoning-effort choice for OpenAI Compatible but not for LM Studio, where the
provider's saved setting is often "thinking off". The thinking choice is written into the provider's saved settings
for either one: off, low, medium, high, or "default" (send nothing: the model decides).

Backups are written next to each file (the newest 10 are kept); Undo last Cline apply restores the newest.
"""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import argparse
import datetime as dt
import glob
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

KEEP_BACKUPS = 10

# The two providers this tool sets up: id in providers.json/models.json -> label.
PROVIDERS = {"lmstudio": "LM Studio", "openai-compatible": "OpenAI Compatible"}

# provider id -> the value Cline keeps in globalState's <mode>ModeApiProvider
LEGACY_PROVIDER_ID = {"lmstudio": "lmstudio", "openai-compatible": "openai"}

# provider id -> legacy key suffix used by Cline ("actMode" + suffix)
PROVIDER_KEY_SUFFIX = {
    "openrouter": "OpenRouterModelId",
    "cline": "ClineModelId",
    "cline-pass": "ClinePassModelId",
    "openai": "OpenAiModelId",
    "openai-compatible": "OpenAiModelId",
    "ollama": "OllamaModelId",
    "lmstudio": "LmStudioModelId",
    "litellm": "LiteLlmModelId",
    "requesty": "RequestyModelId",
    "together": "TogetherModelId",
    "fireworks": "FireworksModelId",
    "sapaicore": "SapAiCoreModelId",
    "groq": "GroqModelId",
    "baseten": "BasetenModelId",
    "huggingface": "HuggingFaceModelId",
    "huawei-cloud-maas": "HuaweiCloudMaasModelId",
    "oca": "OcaModelId",
    "aihubmix": "AihubmixModelId",
    "hicap": "HiCapModelId",
    "vertex": "VertexModelId",
    "gemini": "GeminiModelId",
    "deepseek": "DeepSeekModelId",
    "bedrock": "AwsBedrockModelId",
}

# provider id -> globalState key holding its base URL
PROVIDER_BASE_URL_KEY = {
    "lmstudio": "lmStudioBaseUrl",
    "ollama": "ollamaBaseUrl",
    "litellm": "liteLlmBaseUrl",
    "openai": "openAiBaseUrl",
    "openai-compatible": "openAiBaseUrl",
    "requesty": "requestyBaseUrl",
    "together": "togetherBaseUrl",
    "groq": "groqBaseUrl",
    "gemini": "geminiBaseUrl",
    "openrouter": "openRouterBaseUrl",
}

STATIC_BASE_URL = {"openrouter": "https://openrouter.ai/api"}

# provider id -> legacy globalState key that holds a context size as a string
LEGACY_CONTEXT_KEY = {"lmstudio": "lmStudioMaxTokens"}
DEFAULT_MAX_OUT = 32768     # max output tokens per reply for OpenAI Compatible (Cline's default 4096 cuts long writes)
MIN_MAX_OUT = 16384         # below this, "Show current" warns

THINKING_CHOICES = ("default", "off", "low", "medium", "high", "xhigh")

DEFAULT_GATEWAY = "http://localhost:1234"   # LM Studio's own server; any OpenAI-compatible server works


# ── files ────────────────────────────────────────────────────────────────
def read_json(path: Path):
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data) -> None:
    """Write through a temp file, so a crash can't leave Cline a half-written settings file."""
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def default_cline_dir() -> Path:
    return Path.home() / ".cline" / "data"


def cline_paths(cline_dir: Path):
    settings = cline_dir / "settings"
    return cline_dir / "globalState.json", settings / "providers.json", settings / "models.json"


class ClineFiles:
    """Cline's three settings files, read once and written back together."""

    def __init__(self, cline_dir: Path):
        self.dir = Path(cline_dir).expanduser()
        self.gs_path, self.pv_path, self.md_path = cline_paths(self.dir)
        missing = [str(p) for p in (self.gs_path, self.pv_path) if not p.exists()]
        if missing:
            raise FileNotFoundError("Missing file(s): " + ", ".join(missing))
        self.state = read_json(self.gs_path)
        self.providers = read_json(self.pv_path)
        self.models = read_json(self.md_path) if self.md_path.exists() else {"version": 1, "providers": {}}

    def current_provider(self) -> str:
        raw = self.state.get("actModeApiProvider") or self.providers.get("lastUsedProvider") or "lmstudio"
        return "openai-compatible" if raw == "openai" else raw

    def save(self) -> list[str]:
        """Back up all three files, then write them. Returns the backup paths."""
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        backups = []
        for path in (self.gs_path, self.pv_path, self.md_path):
            if path.exists():
                backups.append(str(make_backup(path, stamp)))
        write_json(self.gs_path, self.state)
        write_json(self.pv_path, self.providers)
        self.md_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(self.md_path, self.models)
        return backups


def make_backup(path: Path, stamp: str) -> Path:
    dest = path.with_name(path.name + f".bak-{stamp}")
    with open(path, "rb") as src, open(dest, "wb") as out:
        out.write(src.read())
    for old in sorted(glob.glob(os.path.join(str(path.parent), path.name + ".bak-*")))[:-KEEP_BACKUPS]:
        try:
            os.remove(old)
        except OSError:
            pass
    return dest


def revert_latest(cline_dir: Path) -> list[str]:
    """Restore the newest backup of each file. Returns what was restored."""
    done = []
    for target in cline_paths(Path(cline_dir).expanduser()):
        found = sorted(glob.glob(os.path.join(str(target.parent), target.name + ".bak-*")))
        if not found:
            continue
        bak = Path(found[-1])
        with open(bak, "rb") as src, open(target, "wb") as out:
            out.write(src.read())
        done.append(f"restored {target} from {bak.name}")
    return done


# ── what Cline has now ───────────────────────────────────────────────────
def legacy_model_keys(provider: str, modes) -> list[str]:
    suffix = PROVIDER_KEY_SUFFIX.get(provider, "ApiModelId")
    return [f"{m}Mode{suffix}" for m in modes]


def provider_settings(providers, provider: str) -> dict:
    entry = (providers.get("providers") or {}).get(provider) or {}
    settings = entry.get("settings")
    return settings if isinstance(settings, dict) else entry


def model_record(models_json, provider: str, model: str) -> dict:
    return (((models_json.get("providers") or {}).get(provider) or {}).get("models") or {}).get(model) or {}


def server_root(base_url: str) -> str:
    """The server's address without a trailing /v1, so both 'http://host:8090' and 'http://host:8090/v1' work."""
    root = (base_url or "").strip().rstrip("/")
    return root[:-3] if root.endswith("/v1") else root


def base_url_for(provider: str, state, providers):
    # What the UI wrote wins: the legacy base-URL key can be as stale as the legacy model key.
    settings = provider_settings(providers, provider)
    if isinstance(settings.get("baseUrl"), str) and settings["baseUrl"].strip():
        return settings["baseUrl"].strip()
    key = PROVIDER_BASE_URL_KEY.get(provider)
    if key and isinstance(state.get(key), str) and state[key].strip():
        return state[key].strip()
    return STATIC_BASE_URL.get(provider)


def gateway_root_guess(files: ClineFiles) -> str:
    """The server address to offer: whichever of the two providers already points somewhere."""
    for provider in (files.current_provider(), "lmstudio", "openai-compatible"):
        url = base_url_for(provider, files.state, files.providers)
        if url:
            return server_root(url)
    return DEFAULT_GATEWAY


def provider_base_url(provider: str, root: str) -> str:
    """LM Studio's provider takes the server address; OpenAI Compatible takes it with /v1."""
    root = server_root(root)
    return root + "/v1" if provider == "openai-compatible" else root


def current_thinking(files: ClineFiles, provider: str) -> str:
    reasoning = provider_settings(files.providers, provider).get("reasoning")
    if not isinstance(reasoning, dict):
        return "default"
    if reasoning.get("enabled") is False:
        return "off"
    effort = reasoning.get("effort")
    if effort in ("low", "medium", "high", "xhigh"):
        return effort
    # no level but an old token budget: Cline turns it into a level (4.1.27: up to 2048 low, up to 8192 medium, above high)
    budget = reasoning.get("budgetTokens")
    if isinstance(budget, (int, float)) and not isinstance(budget, bool) and budget > 0:
        return "low" if budget <= 2048 else "medium" if budget <= 8192 else "high"
    return "default"


def describe(files: ClineFiles, provider: str, modes=("plan", "act")) -> list[str]:
    """What Cline uses now for this provider, one line each."""
    st, pv, md = files.state, files.providers, files.models
    settings = provider_settings(pv, provider)
    keys = legacy_model_keys(provider, modes)
    effective = st.get(keys[-1]) or settings.get("model") or ""
    record = model_record(md, provider, effective) if effective else {}
    lines = [
        f"Cline dir          : {files.dir}",
        f"provider in use    : {files.current_provider()}  (Cline: "
        + ", ".join(f"{m}={st.get(m + 'ModeApiProvider', '<unset>')}" for m in modes) + ")",
        f"this provider      : {provider} ({PROVIDERS.get(provider, provider)})",
        f"base url           : {settings.get('baseUrl') or st.get(PROVIDER_BASE_URL_KEY.get(provider, ''), '<unset>')}",
        "model (real)       : " + ", ".join(f"{k}={st.get(k, '<unset>')}" for k in keys),
        f"model (settings)   : {settings.get('model', '<unset>')}",
        f"context window     : {record.get('contextWindow', '<unset: Cline assumes 128000>')}",
        f"vision             : {_vision_of(record)}",
        f"thinking           : {current_thinking(files, provider)}",
        f"terminal           : {TERMINALS.get(st.get('defaultTerminalProfile', 'default'), st.get('defaultTerminalProfile'))}",
    ]
    if provider == "openai-compatible":
        lines.append("max output tokens  : " + ", ".join(
            f"{m}={(st.get(m + 'ModeOpenAiModelInfo') or {}).get('maxTokens', '<unset>')}" for m in modes))
    return lines


def _vision_of(record) -> str:
    if record.get("supportsVision") is not None:
        return "yes" if record["supportsVision"] else "no"
    caps = record.get("capabilities")
    if isinstance(caps, list):
        return "yes" if "images" in caps else "no"
    return "<unset>"


def mismatches(files: ClineFiles, provider: str, modes) -> list[str]:
    """Where what Cline will really use differs from what its settings page shows."""
    found = []
    picked = provider_settings(files.providers, provider).get("model")
    for key in legacy_model_keys(provider, modes):
        if picked and files.state.get(key) != picked:
            found.append(f"{key} = {files.state.get(key, '<unset>')!r}, but the settings page picked {picked!r}")
    effective = files.state.get(legacy_model_keys(provider, ["act"])[0]) or picked
    if effective:
        record = model_record(files.models, provider, effective)
        if not record.get("contextWindow") or record.get("contextWindow") == 128000:
            found.append(f"models.json has no real context window for {effective!r}: Cline will assume 128,000")
    if provider == "openai-compatible":
        for m in modes:
            limit = (files.state.get(f"{m}ModeOpenAiModelInfo") or {}).get("maxTokens")
            if isinstance(limit, int) and 0 < limit < MIN_MAX_OUT:
                found.append(f"{m} mode: max output tokens is {limit:,}: a long file write is cut off mid-call "
                             f"(the call is cut off). Use {DEFAULT_MAX_OUT:,} or more.")
    return found


# ── the terminal and what it needs ──────────────────────────────────────
# Cline's own ids (4.1.27, its terminal settings); "powershell-7" first: it takes && and most of what agents write
TERMINALS = {"powershell-7": "PowerShell 7 (recommended)", "git-bash": "Git Bash", "powershell-legacy": "Windows PowerShell 5",
             "cmd": "Command Prompt", "default": "VS Code's default"}
WINGET = {"powershell-7": ("PowerShell 7", "Microsoft.PowerShell"), "git-bash": ("Git for Windows", "Git.Git")}


def _there(path) -> bool:
    return bool(path) and os.path.lexists(path)     # lexists: the Store's pwsh.exe is a link that exists() may not follow


def pwsh_places() -> tuple[list[str], list[str]]:
    """(where Cline itself looks, every other place PowerShell 7 is found)."""
    pf = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or r"C:\Program Files"
    local, home = os.environ.get("LOCALAPPDATA") or "", os.path.expanduser("~")
    cline = [os.path.join(pf, "PowerShell", "7", "pwsh.exe"), os.path.join(pf, "PowerShell", "6", "pwsh.exe"),
             r"C:\Program Files\PowerShell\7\pwsh.exe"]
    if local:
        cline.append(os.path.join(local, "Microsoft", "WindowsApps", "pwsh.exe"))
    other = sorted(glob.glob(os.path.join(pf, "PowerShell", "*", "pwsh.exe")))
    other += sorted(glob.glob(os.path.join(os.environ.get("ProgramFiles(x86)") or "", "PowerShell", "*", "pwsh.exe")))
    other += [os.path.join(home, "scoop", "apps", "pwsh", "current", "pwsh.exe"), os.path.join(home, ".dotnet", "tools", "pwsh.exe")]
    found = shutil.which("pwsh")
    if found:
        other.append(found)
    return cline, [p for p in other if p not in cline]


def terminal_path(terminal: str) -> tuple[str, str]:
    """(the program Cline will run, "") or ("", why not). "default" follows VS Code and needs nothing."""
    if terminal == "powershell-7":
        cline, other = pwsh_places()
        for p in cline:
            if _there(p):
                return p, ""
        for p in other:
            if _there(p):
                return "", f"PowerShell 7 is at {p}, where Cline does not look"
        return "", "PowerShell 7 is not installed"
    if terminal == "git-bash":
        p = r"C:\Program Files\Git\bin\bash.exe"        # the only place Cline looks
        return (p, "") if _there(p) else ("", "Git Bash is not installed (or not in C:\\Program Files\\Git)")
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    if terminal == "powershell-legacy":
        return os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"), ""
    if terminal == "cmd":
        return os.path.join(root, "System32", "cmd.exe"), ""
    return "VS Code's default terminal", ""


def install_command(terminal: str) -> list[str]:
    """The winget line that installs what this terminal needs, or []."""
    if terminal not in WINGET:
        return []
    return ["winget", "install", "--id", WINGET[terminal][1], "--exact", "--source", "winget", "--silent",
            "--accept-package-agreements", "--accept-source-agreements"]


def repair_pwsh(run=subprocess.run) -> bool:
    """A Store PowerShell 7 that is installed without its pwsh.exe shortcut (the app execution alias): registering the app again for this user
    makes it. No admin, nothing is downloaded. True when pwsh.exe is there afterwards."""
    script = ("$p = Get-AppxPackage Microsoft.PowerShell | Sort-Object Version | Select-Object -Last 1; if (-not $p) { exit 3 }; "
              "Add-AppxPackage -DisableDevelopmentMode -Register \"$($p.InstallLocation)\\AppxManifest.xml\" -ErrorAction Stop")
    try:
        done = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=120,
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        return False
    for _ in range(20):                     # Windows makes the shortcut a moment later
        if terminal_path("powershell-7")[0]:
            return True
        if done.returncode != 0:
            return False
        time.sleep(0.25)
    return False


def install_terminal(terminal: str, run=subprocess.run) -> tuple[bool, str]:
    """Installs it with winget (in its own console window) and looks again. (found, words)."""
    cmd = install_command(terminal)
    if not cmd:
        return False, "nothing to install"
    if terminal == "powershell-7" and repair_pwsh(run):
        return True, f"it was installed; its shortcut was missing and is made again: {terminal_path(terminal)[0]}"
    if run is subprocess.run and not shutil.which("winget"):
        return False, "winget is not on this PC: install it from the Microsoft Store (App Installer)"
    try:
        code = run(cmd, timeout=900, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0)).returncode
    except Exception as exc:  # noqa: BLE001
        return False, f"the installer did not run: {exc}"
    if terminal == "powershell-7" and not terminal_path(terminal)[0]:
        repair_pwsh(run)
    path, why = terminal_path(terminal)
    if path:
        return True, f"installed: {path}"
    if code & 0xFFFFFFFF == 0x8A15002B:       # winget: installed already, no newer version
        why = "winget says it is installed, but Windows has no pwsh.exe shortcut for it (Settings > Apps > App execution aliases: turn on pwsh)"
    return False, f"winget ended with code {code & 0xFFFFFFFF:#x} and {why}"


def set_terminal(files, terminal: str) -> list[str]:
    """Writes Cline's terminal (in memory; files.save() writes the file)."""
    old = files.state.get("defaultTerminalProfile", "default")
    if terminal not in TERMINALS or old == terminal:
        return []
    files.state["defaultTerminalProfile"] = terminal
    return [f"terminal: {TERMINALS.get(old, old)} -> {TERMINALS[terminal]}"]


# ── VS Code: its debloat options ─────────────────────────────────────────
# Names, values and meanings read from VS Code 1.147's own program files (24 Nov 2026). A version that doesn't know a name ignores it. Many are off
# already, but Microsoft's experiments can turn those on: a value written here wins over an experiment.
# Left out on purpose: updates of VS Code and its extensions, workspace trust and extension checks (security), MCP servers, and what IntelliSense
# downloads (JSON schemas, JavaScript types). One option: id, label, what it does, {setting: value}; "argv:" = a key of .vscode/argv.json.
DEBLOAT = (
    ("Copilot and built-in AI", (
        ("copilot", "Copilot, its chat and AI inline suggestions",
         "VS Code's main AI switch. Cline's \"VS Code LM API\" provider needs Copilot; a local server doesn't.",
         {"chat.disableAIFeatures": True}),
        ("copilot-suggestions", "Copilot's code suggestions and next edits", "Stay off even if the main switch is turned on again.",
         {"github.copilot.enable": {"*": False}, "github.copilot.nextEditSuggestions.enabled": False}),
        ("copilot-agent", "Copilot's agent mode and its browser tools", "Not Cline or Claude Code: they don't use them.",
         {"chat.agent.enabled": False, "workbench.browser.enableChatTools": False, "chat.agentHost.computerUse.enabled": False,
          "chat.agentHost.browserUse.enabled": False}),
        ("copilot-cli", "The copilot command in terminals", "The one VS Code ships and offers to install.",
         {"chat.copilotCliCommand.enabled": False}),
        ("copilot-cloud", "Copilot's links to GitHub and Microsoft", "Chat sync, repository details, GitHub's feed, live links, Microsoft sign-in.",
         {"chat.sessionSync.enabled": False, "chat.repoInfo.enabled": False, "chat.experimental.richLinks.enabled": False,
          "chat.customizations.marketplace.enabled": False, "chat.customizations.marketplace.sources.publicFeed.enabled": False,
          "chat.microsoftAuthentication.enabled": "never"}),
        ("ai-buttons", "Sign in, Agents window and agent status in the title bar", "",
         {"chat.titleBar.signIn.enabled": False, "chat.titleBar.openInAgentsWindow.enabled": False, "chat.agentsControl.enabled": "hidden",
          "chat.unifiedAgentsBar.enabled": False, "chat.welcomePage.signIn.enabled": False}),
        ("ai-promos", "Copilot tips, banners, offers and its survey", "",
         {"chat.tips.enabled": False, "chat.growthNotification.enabled": False, "chat.agentsWindowBanner.enabled": False,
          "chat.automateTip.enabled": False, "chat.btwTip.enabled": False, "chat.sendInBackgroundTip.enabled": False,
          "chat.closedPromoNotification": "none", "chat.copilotHarnessIntroduction.mode": "off",
          "chat.harnessSwitchFeedbackSurvey.enabled": False, "chat.welcomePage.agentsWindowGraphic": "none"}),
        ("ai-side-bar", "The chat side bar opening by itself", "The right side bar starts hidden in folders opened for the first time.",
         {"workbench.secondarySideBar.defaultVisibility": "hidden"}),
        ("ai-search", "AI results in Search, Settings and the command list", "Normal search stays.",
         {"workbench.settings.showAISearchToggle": False, "workbench.commandPalette.experimental.enableNaturalLanguageSearch": False,
          "search.searchView.semanticSearchBehavior": "manual", "search.searchView.keywordSuggestions": False}),
        ("ai-hints", "AI hints in empty files and terminals, and on selected text", "An empty file then shows no hint at all.",
         {"workbench.editor.empty.hint": "hidden", "terminal.integrated.initialHint": False, "inlineChat.affordance": "off",
          "inlineChat.fixDiagnostics": False}),
        ("ai-commits", "\"Co-authored by Copilot\" in git commits", "", {"git.addAICoAuthor": "off"}),
        ("dictation", "Dictation and Voice Mode", "The microphone and voice buttons.",
         {"dictation.enabled": False, "agents.voice.enabled": False, "agents.voice.showButton": False}),
    )),
    ("Telemetry", (
        ("telemetry", "All VS Code usage, error and crash telemetry", "Extensions that follow VS Code's rule stop too.",
         {"telemetry.telemetryLevel": "off"}),
        ("telemetry-old", "The old telemetry switches", "Some older extensions still read them. VS Code shows them as out of date.",
         {"telemetry.enableTelemetry": False, "telemetry.enableCrashReporter": False}),
        ("crash", "The crash reporter", "Its switch in .vscode\\argv.json, read when VS Code starts.", {"argv:enable-crash-reporter": False}),
        ("feedback", "Surveys and feedback requests", "Also hides VS Code's issue reporter.", {"telemetry.feedback.enabled": False}),
        ("edit-stats", "Statistics about your edits, typing delay and parsing", "",
         {"telemetry.editStats.enabled": False, "telemetry.editStats.details.enabled": False, "telemetry.editStats.showStatusBar": False,
          "telemetry.editStats.showDecorations": False, "telemetry.performance.inputLatencySamplingProbability": 0,
          "editor.experimental.treeSitterTelemetry": False, "diffEditor.experimental.verifyDiffSampleRate": 0,
          "application.experimental.rendererProfiling": False, "editor.inlineSuggest.experimental.emptyResponseInformation": False}),
        ("copilot-traces", "Copilot's trace export", "",
         {"github.copilot.chat.otel.enabled": False, "github.copilot.chat.otel.captureContent": False, "chat.agentHost.otel.enabled": False,
          "chat.agentHost.otel.captureContent": False}),
        ("experiments", "Microsoft's experiments", "VS Code stops fetching trial features from Microsoft.", {"workbench.enableExperiments": False}),
    )),
    ("Online services", (
        ("settings-search", "Settings search through Microsoft's service", "Normal settings search stays.",
         {"workbench.settings.enableNaturalLanguageSearch": False}),
        ("cloud-changes", "Cloud Changes", "No unfinished work is stored in or fetched from Microsoft's cloud. Settings Sync is not touched.",
         {"workbench.cloudChanges.autoResume": "off", "workbench.cloudChanges.continueOn": "off",
          "workbench.experimental.cloudChanges.autoStore": "off"}),
        ("recommendations", "Extension recommendation pop-ups", "",
         {"extensions.ignoreRecommendations": True, "workbench.remoteIndicator.showExtensionRecommendations": False}),
        ("npm-info", "npm package details from the internet", "package.json no longer shows a package's description and newest version.",
         {"npm.fetchOnlinePackageInfo": False}),
    )),
    ("Start and pop-ups", (
        ("welcome", "The Welcome page, onboarding tours and walkthroughs", "VS Code starts with no page of its own.",
         {"workbench.startupEditor": "none", "onboarding.enabled": False, "workbench.welcomePage.experimentalOnboarding": False,
          "workbench.welcomePage.walkthroughs.openOnInstall": False}),
        ("release-notes", "Release notes and videos after an update", "The updates themselves stay on.",
         {"update.showReleaseNotes": False, "update.showPostInstallInfo": False, "update.showReleaseHighlightsVideo": False}),
        ("tips", "Tips in the empty window", "", {"workbench.tips.enabled": False}),
    )),
)
ALL_PROFILES = "workbench.settings.applyToAllProfiles"      # the settings VS Code takes from the main profile for every profile
DEBLOAT_RECORD = "fix_cline_model-debloat.json"             # beside settings.json: what each debloat changed, for its undo
_ABSENT = object()


def vscode_settings_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Code" / "User" / "settings.json"


def vscode_argv_path() -> Path:
    return Path.home() / ".vscode" / "argv.json"


_JSONC = re.compile(r'(?P<skip>\s+|//[^\r\n]*|/\*.*?\*/)|(?P<str>"(?:[^"\\\r\n]|\\.)*")|(?P<mark>[{}\[\]:,])|(?P<word>[^\s{}\[\]:,"/]+)', re.S)


def _jsonc_tokens(text: str) -> list:
    """(text, start, end) of every token, without spaces and comments."""
    out, at = [], 1 if text.startswith("﻿") else 0
    while at < len(text):
        m = _JSONC.match(text, at)
        if not m:
            raise ValueError(f"not readable at character {at}")
        if m.lastgroup != "skip":
            out.append((m.group(), m.start(), m.end()))
        at = m.end()
    return out


def jsonc_load(text: str) -> dict:
    """A VS Code settings file (comments and trailing commas allowed) as a dict; a file with nothing in it is {}."""
    words = [t[0] for t in _jsonc_tokens(text)]
    if not words:
        return {}
    data = json.loads(" ".join(w for w, after in zip(words, words[1:] + [""]) if not (w == "," and after in ("}", "]"))))
    if not isinstance(data, dict):
        raise ValueError("it is not a { } file")
    return data


def _jsonc_members(text: str) -> list:
    """(key, key start, value start, value end, end of the comma after it or None) of the top-level settings."""
    toks, out, i = _jsonc_tokens(text), [], 1
    while i + 2 < len(toks) and toks[i][0] != "}":
        key, start = json.loads(toks[i][0]), toks[i][1]
        i += 2                                              # the key and its colon
        first, depth = i, 0
        while True:
            depth += toks[i][0] in ("{", "[")
            depth -= toks[i][0] in ("}", "]")
            i += 1
            if depth == 0:
                break
        comma = toks[i][2] if toks[i][0] == "," else None
        out.append((key, start, toks[first][1], toks[i - 1][2], comma))
        i += comma is not None
    return out


def _list_edit(raw: str, value: list):
    """A list of names ("[...]" as it stands in the file) made equal to value by adding in front and taking out, comments kept; None = not that kind."""
    toks = _jsonc_tokens(raw)
    if toks[0][0] != "[" or any(t[0] in "[]{}:" or t[0][0] not in '",' for t in toks[1:-1]):
        return None
    for i in range(len(toks) - 2, 0, -1):
        if toks[i][0][0] == '"' and json.loads(toks[i][0]) not in value:
            end = toks[i + 1][2] if toks[i + 1][0] == "," else toks[i][2]
            raw = raw[:toks[i][1]] + raw[end:]
    toks = _jsonc_tokens(raw)
    have = [json.loads(t[0]) for t in toks if t[0][0] == '"']
    new = [json.dumps(k, ensure_ascii=False) for k in value if k not in have]
    if new:
        raw = "[" + ", ".join(new) + (", " if have else "") + raw[1:]
    return raw


def jsonc_edit(text: str, changes: dict) -> str:
    """The file with these top-level settings set (or taken out, for _ABSENT); every other setting and its comments stay as they are."""
    before = jsonc_load(text)
    nl = "\r\n" if "\r\n" in text else "\n"
    new, rest = text, dict(changes)
    for key, start, v0, v1, comma in reversed(_jsonc_members(text) if _jsonc_tokens(text) else []):
        if key not in changes:
            continue
        rest.pop(key, None)
        if changes[key] is not _ABSENT:
            raw = _list_edit(text[v0:v1], changes[key]) if isinstance(changes[key], list) else None
            new = new[:v0] + (raw or json.dumps(changes[key], ensure_ascii=False)) + new[v1:]
            continue
        end = comma or v1
        line = new.rfind("\n", 0, start) + 1
        stop = new.find("\n", end)
        if stop >= 0 and not new[line:start].strip() and not new[end:stop].strip():
            start, end = line, stop + 1                     # the setting had its line to itself
        new = new[:start] + new[end:]
    add = {k: v for k, v in rest.items() if v is not _ABSENT}
    if add:
        if not _jsonc_tokens(new):
            new = new + ("" if not new.strip("﻿") or new.endswith("\n") else nl) + "{" + nl + "}" + nl
        brace = _jsonc_tokens(new)[0][2]
        empty = not jsonc_load(new)
        lines = ("," + nl).join(f"    {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in add.items())
        tail = new[brace:]
        new = new[:brace] + nl + lines + ("" if empty else ",") + ("" if tail[:1] in ("\r", "\n") else nl) + tail
    want = {k: v for k, v in {**before, **changes}.items() if v is not _ABSENT}
    got = jsonc_load(new)
    for k in want:                                          # the order of a list of names does not matter
        if isinstance(want[k], list) and isinstance(got.get(k), list) and k in changes and sorted(map(str, want[k])) == sorted(map(str, got[k])):
            want[k] = got[k]
    if got != want:
        raise ValueError("the change could not be made safely; the file was left alone")
    return new


def _read_text(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _write_texts(files: list, before_swap=None) -> None:
    """Writes [(path, old text, new text)] where they differ: each has a backup and is written beside its file first, then swapped in. When a swap
    fails the files already swapped are put back. A linked file stays a link."""
    files = [(Path(os.path.realpath(path)), was, then) for path, was, then in files if was != then]
    stamp, temps, swapped = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f"), [], []

    def write(path, text):
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    try:
        for path, _was, then in files:
            if path.exists():
                if not os.access(path, os.W_OK):
                    raise PermissionError(f"{path.name} is read-only")
                shutil.copyfile(path, path.with_name(f"{path.name}.debloat-bak-{stamp}"))
            tmp = path.with_name(path.name + ".debloat-tmp")
            temps.append(tmp)
            write(tmp, then)
        if before_swap:
            before_swap()
        for (path, was, _then), tmp in zip(files, temps):
            there = path.exists()
            os.replace(tmp, path)
            swapped.append((path, was, there))
    except BaseException:
        for path, was, there in swapped:
            write(path, was) if there else path.unlink()
        raise
    finally:
        for tmp in temps:
            if tmp.exists():
                tmp.unlink()
    for path, _was, _then in files:
        for old in sorted(path.parent.glob(path.name + ".debloat-bak-*"))[:-KEEP_BACKUPS]:     # only this tool's own
            try:
                old.unlink()
            except OSError:
                pass


class VSCode:
    """VS Code's two settings files, its profiles and its extensions (only names and telemetry settings of those)."""

    def __init__(self, settings=None, argv=None, extensions=None):
        self.settings = Path(settings or vscode_settings_path())
        self.argv = Path(argv or vscode_argv_path())
        self.ext_dir = Path(extensions or Path.home() / ".vscode" / "extensions")
        self.record = self.settings.parent / DEBLOAT_RECORD

    def installed(self) -> bool:
        return self.settings.parent.is_dir()

    def profiles(self) -> int:
        """How many profiles there are beside the main one."""
        try:
            data = read_json(self.settings.parent / "globalStorage" / "storage.json")
            return len(data.get("userDataProfiles") or [])
        except Exception:  # noqa: BLE001
            return 0

    def options(self) -> list:
        """(group, id, label, what it does, {setting: value}), with one option for each installed extension's own telemetry switch."""
        out = [(group, *option) for group, options in DEBLOAT for option in options]
        if not self.argv.exists():                          # VS Code makes it at its first start
            out = [o for o in out if not any(k.startswith("argv:") for k in o[4])]
        for package in sorted(self.ext_dir.glob("*/package.json")):
            try:
                data = read_json(package)
                blocks = (data.get("contributes") or {}).get("configuration") or []
                for block in blocks if isinstance(blocks, list) else [blocks]:
                    for key, spec in (block.get("properties") or {}).items():
                        if not re.search(r"telemetr", key, re.I) or any(key in o[4] for o in out):
                            continue
                        if spec.get("type") == "boolean":
                            value = bool(re.search(r"disable|optout|opt-out", key, re.I))
                        elif "off" in (spec.get("enum") or []):
                            value = "off"
                        else:
                            continue
                        name = data.get("displayName") or data.get("name")
                        if not name or str(name).startswith("%"):
                            name = data.get("name") or package.parent.name
                        out.append(("Telemetry of installed extensions", "ext:" + key, f"{name}", key, {key: value}))
            except Exception:  # noqa: BLE001
                continue                                    # an extension whose file can't be read has no option
        return out

    def _load(self) -> tuple[str, str, dict]:
        """The texts of the two files, and the values of every setting in them ("argv:" before the second one's)."""
        if not self.installed():
            raise ValueError(f"VS Code's settings folder isn't on this PC ({self.settings.parent})")
        texts, now = [], {}
        for path, prefix in ((self.settings, ""), (self.argv, "argv:")):
            text = _read_text(path) if path.exists() else ""
            try:
                now.update({prefix + k: v for k, v in jsonc_load(text).items()})
            except (ValueError, IndexError) as exc:
                raise ValueError(f"{path.name} can't be read, so nothing was changed ({exc})") from exc
            texts.append(text)
        return texts[0], texts[1], now

    def _left(self, settings: dict, now: dict) -> dict:
        """Of these settings, the ones that still have to be written."""
        listed = now.get(ALL_PROFILES) if isinstance(now.get(ALL_PROFILES), list) else []
        many = self.profiles() > 0
        left = {}
        for key, value in settings.items():
            if key.startswith("argv:"):
                if self.argv.exists() and now.get(key, _ABSENT) != value:
                    left[key] = value
            elif now.get(key, _ABSENT) != value or type(now[key]) is not type(value) or (many and key not in listed):
                left[key] = value
        return left

    def state(self) -> dict:
        """{option id: settings still to write (0 = done)}."""
        now = self._load()[2]
        return {o[1]: len(self._left(o[4], now)) for o in self.options()}

    def apply(self, ids) -> list[str]:
        """Writes the chosen options. Returns what was done, one line each; an empty list when there was nothing to do."""
        chosen = [o for o in self.options() if o[1] in set(ids)]
        text, argv, now = self._load()
        want, lines = {}, []
        for _group, _oid, label, _note, settings in chosen:
            left = self._left(settings, now)
            if left:
                want.update(left)
                lines.append(f"off: {label}")
        if not want:
            return []
        listed = now.get(ALL_PROFILES, [])
        if not isinstance(listed, list):
            raise ValueError(f"{ALL_PROFILES} is not a list, so nothing was changed")
        added = [k for k in want if not k.startswith("argv:") and k not in listed] if self.profiles() else []
        edits = {k: v for k, v in want.items() if not k.startswith("argv:")}
        if added:
            edits[ALL_PROFILES] = list(listed) + added
        new = jsonc_edit(text, edits) if edits else text
        new_argv = jsonc_edit(argv, {k[5:]: v for k, v in want.items() if k.startswith("argv:")}) if any(
            k.startswith("argv:") for k in want) else argv
        done = {"at": dt.datetime.now().isoformat(timespec="seconds"), "added": added, "had_list": ALL_PROFILES in now,
                "changes": [{"key": k, "new": v, **({"old": now[k]} if k in now else {})} for k, v in want.items()]}
        records = self._records()
        try:
            _write_texts([(self.settings, text, new), (self.argv, argv, new_argv)],
                         lambda: write_json(self.record, (records + [done])[-KEEP_BACKUPS:]))
        except Exception as exc:
            if self._records() != records:
                write_json(self.record, records)
            raise ValueError(f"nothing was changed ({exc})") from exc
        if added:
            lines.append(f"for every VS Code profile ({self.profiles() + 1})")
        return lines

    def _records(self) -> list:
        try:
            got = read_json(self.record)
            return got if isinstance(got, list) else []
        except Exception:  # noqa: BLE001
            return []

    def undo(self) -> list[str]:
        """Takes back the last apply, setting by setting; what was changed by hand since stays."""
        records = self._records()
        if not records:
            return []
        last = records[-1]
        text, argv, now = self._load()
        edits, argv_edits, kept = {}, {}, 0
        for c in last.get("changes", []):
            if now.get(c["key"], _ABSENT) != c["new"]:
                kept += 1
                continue
            into, key = (argv_edits, c["key"][5:]) if c["key"].startswith("argv:") else (edits, c["key"])
            into[key] = c["old"] if "old" in c else _ABSENT
        listed, mine = now.get(ALL_PROFILES), set(last.get("added", [])) & (set(edits) | {
            c["key"] for c in last.get("changes", []) if c["key"] not in now})
        if isinstance(listed, list) and mine & set(listed):
            rest = [k for k in listed if k not in mine]
            edits[ALL_PROFILES] = rest if rest or last.get("had_list") else _ABSENT
        new = jsonc_edit(text, edits) if edits else text
        new_argv = jsonc_edit(argv, argv_edits) if argv_edits else argv
        try:
            _write_texts([(self.settings, text, new), (self.argv, argv, new_argv)])
        except Exception as exc:
            raise ValueError(f"nothing was taken back ({exc})") from exc
        write_json(self.record, records[:-1])
        n = len(last.get("changes", [])) - kept
        return [f"{n} VS Code setting(s) are back as they were before {last.get('at', 'the last debloat')}"] + (
            [f"{kept} changed since then, left as they are"] if kept else [])


# ── the server's models ──────────────────────────────────────────────────
def _get_json(url: str, timeout: float, key: str = ""):
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _number(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


def fetch_models(base_url: str, timeout: float = 12.0, key: str = ""):
    """(address, models) from the server. The LM Studio list has the context window that is
    loaded now; the OpenAI list has vision. Both are read and merged by model id."""
    root = server_root(base_url)
    found, order, last_error, used = {}, [], None, []
    for url in (root + "/api/v0/models", root + "/v1/models"):
        try:
            payload = _get_json(url, timeout, key)
        except Exception as exc:  # noqa: BLE001 -- try the other list
            last_error = exc
            continue
        used.append(url)
        items = payload.get("data") or payload.get("models") or []
        for it in items if isinstance(items, list) else []:
            mid = it.get("id") or it.get("name")
            if not mid:
                continue
            m = found.get(mid)
            if m is None:
                m = found[mid] = {"id": mid, "name": "", "state": "", "tools": None, "context": None, "vision": None,
                                  "host": "", "reasoning": {}}
                order.append(mid)
            if not m["name"] and it.get("name") and it.get("name") != mid:
                m["name"] = it["name"]
            state = it.get("state") or ""
            if not state and isinstance(it.get("status"), dict):
                state = it["status"].get("value") or ""
            m["state"] = m["state"] or state
            m["host"] = m["host"] or str(it.get("source_host") or "")
            if not m["reasoning"] and isinstance(it.get("reasoning"), dict):
                m["reasoning"] = it["reasoning"]
            caps = (it.get("meta") or {}).get("capabilities") or {}
            if m["tools"] is None:
                tools = caps.get("function_calling")
                if tools is None and isinstance(it.get("capabilities"), list):
                    tools = True if "tool_use" in it["capabilities"] else None
                m["tools"] = tools
            # the window that is loaded now; the model's maximum only when nothing else is known
            m["context"] = m["context"] or (
                _number(it.get("loaded_context_length")) or _number(it.get("context_length"))
                or _number(it.get("context_window")) or _number(it.get("max_context_length")))
            if m["vision"] is None:
                mods = it.get("modalities")
                if isinstance(mods, dict) and "vision" in mods:
                    m["vision"] = bool(mods["vision"])
                elif it.get("type") == "vlm":
                    m["vision"] = True
                elif "vision" in caps:
                    m["vision"] = bool(caps["vision"])
    if not order and last_error:
        raise last_error
    return (used[0] if used else root + "/v1/models"), [found[i] for i in order]


# ── the thinking levels of a model, asked from the server ───────────────
# Every level Cline can send (4.1.27); "off" is its "none". "default" sends nothing.
CLINE_LEVELS = ("low", "medium", "high", "xhigh")
# Levels some servers have and Cline cannot send: shown as a note only
OTHER_LEVELS = ("minimal", "max", "ultra")


def _is_private_host(host: str) -> bool:
    """This PC or the local network: the only servers asked directly."""
    name = host.rsplit(":", 1)[0].strip("[]").lower()
    if name in ("localhost", "::1") or name.startswith("127."):
        return True
    try:
        return ipaddress.ip_address(name).is_private
    except ValueError:
        return False


def _post_json(url: str, body: dict, timeout: float):
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8"))


def template_levels(host: str, timeout: float = 5.0, post=None) -> dict | None:
    """What a llama.cpp server's chat template makes of each level: the server only renders a made-up message (/apply-template), the model
    does not run. {"levels": [...], "same": {level: the level it equals}, "default": level or None, "off": bool, "echo": bool}, or None
    when the server has no such call."""
    post = post or _post_json
    url = f"http://{host}/apply-template"

    def render(level=None, off=False):
        body = {"messages": [{"role": "user", "content": "Hello"}]}
        if off:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        elif level:
            body["reasoning_effort"] = level
        try:
            return post(url, body, timeout).get("prompt")
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 405, 501):
                raise
            return None                     # the template refuses this level
    try:
        plain = render()
    except Exception:  # noqa: BLE001 -- not a llama.cpp server, or it can't be reached
        return None
    if not isinstance(plain, str):
        return None
    made_up = "zq7level"
    try:
        strange = render(made_up)
        got = {lv: render(lv) for lv in CLINE_LEVELS + OTHER_LEVELS}
        off = render(off=True)
    except Exception:  # noqa: BLE001 -- it went away between two questions: nothing is known
        return None
    out = {"levels": [], "same": {}, "default": None, "off": off is not None and off != plain, "echo": False}
    if strange == plain and all(p in (plain, None) for p in got.values()):
        return out                          # the template has no levels
    if strange is not None and made_up in strange:
        out["echo"] = True                  # it copies any word into the prompt, so the server can't tell which ones the model learned
    seen = {}
    for lv, p in got.items():
        if p is None or (strange is not None and p == strange and not out["echo"]):
            continue                        # refused, or treated as an unknown word
        out["levels"].append(lv)
        if p in seen:
            out["same"][lv] = seen[p]
        else:
            seen[p] = lv
        if p == plain and out["default"] is None:
            out["default"] = lv
    # a level that means the same as a higher-named one is shown as that one ("high" = "xhigh"): keep the default's own name
    for lv, other in list(out["same"].items()):
        if out["default"] == other and lv == "xhigh":
            out["default"] = lv
            out["same"].pop(lv)
            out["same"][other] = lv
    return out


def _listed(values, default) -> dict | None:
    """A server's own list of levels (Ollama, LM Studio) in template_levels' form."""
    vals = [str(v).lower() for v in values or [] if not isinstance(v, bool)]
    if not vals and not any(isinstance(v, bool) for v in values or []):
        return None
    off = any(v in ("none", "off", "false") for v in vals) or any(v is False for v in values or [])
    default = str(default).lower() if isinstance(default, str) else None
    return {"levels": [v for v in vals if v in CLINE_LEVELS + OTHER_LEVELS], "same": {},
            "default": default if default in CLINE_LEVELS + OTHER_LEVELS else None, "off": off, "echo": False}


def server_levels(host: str, name: str = "", timeout: float = 5.0) -> dict | None:
    """The levels of one model from its own server: llama.cpp (its template), Ollama, then LM Studio. None when none of them says."""
    info = template_levels(host, timeout)
    if info is not None:
        return info
    try:                                        # Ollama: /api/show has thinking.values and thinking.default
        t = _post_json(f"http://{host}/api/show", {"model": name}, timeout).get("thinking")
        info = _listed(t.get("values"), t.get("default")) if isinstance(t, dict) else None
        if info is not None:
            return info
    except Exception:  # noqa: BLE001
        pass
    try:                                        # LM Studio: capabilities.reasoning.allowed_options and .default
        items = _get_json(f"http://{host}/api/v1/models", timeout)
        items = items.get("models") or items.get("data") or []
        for it in items:
            r = (it.get("capabilities") or {}).get("reasoning") if isinstance(it.get("capabilities"), dict) else None
            if isinstance(r, dict) and name and name in (it.get("key"), it.get("id")):
                return _listed(r.get("allowed_options"), r.get("default"))
    except Exception:  # noqa: BLE001
        pass
    return None


def model_levels(model: dict, ask=server_levels) -> dict:
    """The picked model's thinking choices: {"choices": ids for the list, "labels": {id: text}, "note": one line, "known": bool}."""
    reported = model.get("reasoning") or {}
    efforts = [str(e).lower() for e in reported.get("supported_efforts") or []]
    info, source = None, ""
    if not efforts and model.get("host") and _is_private_host(model["host"]):
        name = str(model.get("id") or "").split(":", 1)[-1]          # a proxy may put its endpoint's name in front ("name:model")
        info, source = ask(model["host"], name), "asked the server"
    if efforts:
        info = {"levels": efforts, "same": {}, "default": (reported.get("default_effort") or None), "off": not reported.get("mandatory"), "echo": False}
        source = "reported by the server"
    if not info:
        labels = {c: c for c in THINKING_CHOICES}
        return {"choices": list(THINKING_CHOICES), "labels": labels, "known": False,
                "note": "the server does not say which thinking levels this model has: every level Cline can send is listed"}
    if info["echo"]:
        labels = {c: c for c in THINKING_CHOICES}
        return {"choices": list(THINKING_CHOICES), "labels": labels, "known": False,
                "note": "the model's template takes any word as a level, so the server cannot say which ones work; most such models know low, medium, high"}
    labels = {"default": "default" + (f" (= {info['default']})" if info["default"] else "")}
    choices = ["default"]
    if info["off"]:
        choices.append("off")
        labels["off"] = "off"
    for lv in CLINE_LEVELS:
        if lv in info["levels"]:
            choices.append(lv)
            labels[lv] = lv + (f" (= {info['same'][lv]})" if lv in info["same"] else "")
    if not info["levels"]:
        note = "thinking can only be turned on or off for this model: levels do nothing" if info["off"] else "this model's thinking cannot be set"
    else:
        extra = [x for x in info["levels"] if x not in CLINE_LEVELS and x not in ("none", "off")]
        note = "levels of this model: " + ", ".join(x for x in choices if x != "default") + f" ({source})" + \
               (f"; it also has {', '.join(extra)}, which Cline cannot send" if extra else "")
    return {"choices": choices, "labels": labels, "note": note, "known": True}


def model_line(m) -> str:
    flags = []
    if m.get("state"):
        flags.append(m["state"])
    if m.get("context"):
        flags.append(f"context {m['context']:,}")
    if m.get("vision"):
        flags.append("vision")
    if m.get("tools") is False:
        flags.append("NO tool calling")
    return "{:<44} {}".format(m["id"], ", ".join(flags))


def vscode_running() -> int:
    try:
        if os.name == "nt":
            res = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Code.exe", "/NH"],
                                 capture_output=True, text=True, timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return res.stdout.lower().count("code.exe")
        res = subprocess.run(["pgrep", "-fc", "[Cc]ode"], capture_output=True, text=True, timeout=20)
        return int(res.stdout.strip() or 0)
    except Exception:  # noqa: BLE001
        return 0


# ── Cline's own code: what 4.1.x has but keeps switched off ─────────────
# Read from Cline 4.1.28 (dist/extension.js, webview-ui/build/assets/index.js) on 16 Dec 2026. VS Code runs a Cline task in
# the extension's own process (VscodeSessionHost, backendMode "local"), so only extension.js is patched: the copies under
# dist/plugin-runtime belong to Cline's hub and CLI.
# - Subagents: the task builder writes enableSpawnAgent:false whatever subagentsEnabled says, and 4.1.28 took the switch off
#   the Features page. The engine (spawn_agent) and the chat cards ("use_subagents") are all there. The patch reads
#   subagentsEnabled, and puts the switch back on the Features page.
# - Agent teams: written false too. The patch reads "agentTeams" from fix-cline-patches.json. Experimental: the chat panel
#   may not show the teammates.
# - Compaction: when it runs (90% of the window), how far it cuts (70% of that point, or 50% of the window from the 5th turn
#   when the model's output limit is below its window), how far a compact you ask for cuts (50% of the chat) and the window
#   used for a model that has none (auto compact then never runs) are numbers in the code. The patch reads them from
#   fix-cline-patches.json when a task starts: a change needs no new patch and no restart, the next new task has it.
#   preserveRecentTokens (agentic keeps the newest 20,000 tokens word for word) is an option the engine has already: passed on.
# - Live settings: Cline reads globalState.json and models.json once, at start, and every time it saves a setting it writes its
#   own copy of globalState.json over the file, so what this tool wrote while VS Code ran was lost or ignored until a restart.
#   The patch watches both files (polled every 0.7 s), takes a change in (keys Cline is about to save itself stay Cline's),
#   and passes it on the way Cline's own settings page does: a new provider restarts the open task, a new model is switched
#   into it, the settings page is redrawn. Before Cline saves, its copy is read again when the file changed. Everything else
#   (window, thinking, base URL) is used from the next new task. providers.json and global-settings.json Cline reads fresh.
# Every anchor must be found exactly once and the result must pass node --check, or nothing is written. The original is kept
# beside each file (<name>.fixcline-orig); a patch always starts from it, so patching twice is the same as once, and Undo
# moves it back. A Cline update installs a new folder without the patch: patch again (the anchors are looked for afresh).
PATCH_SETTINGS = "fix-cline-patches.json"    # in <cline dir>/settings: what the patched code reads
PATCH_MARK = "__fixcline"                    # in the patched extension.js
PATCH_UI_MARK = '{id:"subagents",'           # in the patched settings page
PATCH_ORIG = ".fixcline-orig"
PATCH_TESTED = (4, 1, 30)
# key in PATCH_SETTINGS "compaction" -> (label, "pct" or "tokens", lowest, highest, Cline's own value)
COMPACT_KNOBS = {
    "thresholdRatio": ("Compact at, % of the window", "pct", 30, 98, 90),
    "targetRatio": ("Cut down to, % of that point", "pct", 10, 95, 70),
    "preserveRecentTokens": ("Newest tokens kept word for word (agentic)", "tokens", 1000, 1_000_000, 20000),
    "manualTargetRatio": ("A compact you ask for cuts to, % of the chat", "pct", 5, 95, 50),
    "fallbackWindow": ("Window for a model that has none, tokens", "tokens", 8192, 4_000_000, None),
}
COMPACT_STRATEGIES = ("agentic", "basic")
# Put at the top of the patched extension.js (function declarations: the patched places call them).
# Seen/Fresh: the file store remembers when it last read or wrote its file; before it saves, a file changed since is read again.
# Watch: polls globalState.json and models.json; a change is taken into Cline's settings (keys Cline is about to save itself are
# left alone), then Tell passes it on to every Cline window the way its own settings page does.
LIVE_JS = (
    'function __fixclineSeen(s){try{s.__fcm=require("fs").statSync(s.fsPath).mtimeMs}catch{s.__fcm=0}}'
    'function __fixclineFresh(s){try{let fs=require("fs"),m=fs.statSync(s.fsPath).mtimeMs;if(s.__fcm!==void 0&&m!==s.__fcm){'
    'let d=JSON.parse(fs.readFileSync(s.fsPath,"utf-8"));d&&typeof d=="object"&&!Array.isArray(d)&&(s.data=d)}s.__fcm=m}catch{}}'
    'function __fixclineTell(m,prev,ch){let all=globalThis.__fixclineControllers;if(!all)return;let next=m.getApiConfiguration(),'
    'mode=m.getGlobalSettingsKey("mode")==="plan"?"plan":"act",pk=mode+"ModeApiProvider",pv=next[pk],'
    'model=ch.some(k=>k.startsWith(mode+"Mode")&&/Model(Id|Info)$/.test(k));for(let c of[...all]){if(c.isDisposed){all.delete(c);continue}'
    'try{prev&&c.handleApiConfigurationChanged(prev,next)}catch(e){console.error("[fix_cline_model]",e)}'
    'try{if(prev&&model&&pv&&pv===prev[pk]){let st=c.getProviderConfigStore(),sel=st&&st.readSelection(pv,mode);'
    'sel&&sel.modelId&&c.handleProviderConfigChange({kind:"selection",providerId:pv,mode:mode,selection:sel})}}'
    'catch(e){console.error("[fix_cline_model]",e)}try{c.postStateToWebview()}catch{}}}'
    'function __fixclineWatch(m,load){try{let s=m.storage&&m.storage.globalStateBackingStore;if(!s||!s.fsPath||m.__fcw)return;'
    'm.__fcw=!0;let fs=require("fs"),path=require("path"),busy=!1,again=!1,sync=async()=>{if(busy){again=!0;return}busy=!0;'
    'try{do{again=!1;if(!m.isInitialized)break;__fixclineFresh(s);let prev=m.getApiConfiguration(),next=await load(m.storage.globalState),'
    'ch=[];for(let k of Object.keys(next)){if(k==="taskHistory"||m.pendingGlobalState.has(k))continue;'
    'JSON.stringify(next[k])!==JSON.stringify(m.globalStateCache[k])&&(m.globalStateCache[k]=next[k],ch.push(k))}'
    'ch.length&&(console.log("[fix_cline_model] settings changed on disk: "+ch.join(", ")),__fixclineTell(m,prev,ch))}while(again)}'
    'catch(e){console.error("[fix_cline_model] settings not taken in",e)}busy=!1};'
    'fs.watchFile(s.fsPath,{interval:700},(c,p)=>{c.mtimeMs!==p.mtimeMs&&sync()});'
    'fs.watchFile(path.join(path.dirname(s.fsPath),"settings","models.json"),{interval:700},(c,p)=>{if(c.mtimeMs===p.mtimeMs)return;'
    'try{globalThis.__fixclineModels&&globalThis.__fixclineModels(),console.log("[fix_cline_model] models.json changed on disk"),'
    'm.isInitialized&&__fixclineTell(m,null,[])}catch(e){console.error("[fix_cline_model] models.json not taken in",e)}})}'
    'catch(e){console.error("[fix_cline_model] no settings watcher",e)}}'
)
# The engine's prompt cache (llama.cpp reads a prompt again from the first token that differs from the one before). Key in
# PATCH_SETTINGS "cache" -> (label, what it does). All are on unless the file says false; the patched code reads the file
# again whenever it changes, so a switch takes effect from the next request.
# - keepOldReads: Cline replaces a file's older read results with "[outdated - see the latest file content]" once 64 KB can
#   be won that way, which changes the chat far back and makes the engine read everything after it again. Off: never.
# - stablePrompt: the system prompt held today's date and the plan or act rules, and plan mode had no editor tool, so a new
#   day (a task resumed in the morning) or a plan/act switch made the engine read the whole chat again. On: the prompt and
#   the tools are the same in both modes and on every day; the date and the mode travel on each user message
#   (<user_input mode="act" date="2026-12-16">, kept in the chat the engine sees), the plan rules are in the prompt as
#   rules for messages in plan mode, and an edit in plan mode is refused by Cline's plan-mode hook instead.
# - keepCompacted: after a compaction Cline works with a shortened copy of the chat and keeps the full history beside it.
#   Editing a message and sending it again, or restoring a checkpoint, starts a new session from the full history without
#   that copy, so every message ever sent went to the model again (what a 258k chat that came back as 926k on 16 Dec 2026
#   looks like, though what was clicked then isn't known). On: the copy is handed to the new session through updateSessionCompactionState, where Cline checks it
#   against the new session's messages (count and hash) and refuses one that doesn't fit: then the chat goes as before.
#   A copy is a summary and then the newest messages as they were; when the edited message is one of those (Cline often
#   compacts right after a message is sent), the copy is cut before it. Only when the edited message is in the summary does
#   the full history go. A stop, a follow-up and a restart never lost the copy.
# - realTokens: see cache_js.
# - sendSoon: a message typed while Cline works waits in Cline's queue until the whole turn is done (the green "task
#   completed"). Cline's own "steer" takes a message in at the next model request, but cuts the answer being written to
#   do it. On: the first queued message (text only: one with images or files waits for its own turn, as before) goes in
#   at the next model request of the turn, after the tool that is running; nothing is cut, and it goes at the end of the
#   chat, so the engine's cache holds everything before it. A turn with no step left ends as before and sends it then.
CACHE_SWITCHES = {
    "keepOldReads": "Keep old file reads as they are (no \"outdated\" rewrite far back in the chat)",
    "stablePrompt": "Same system prompt and tools every day and in plan and act (date and mode go on each message)",
    "keepCompacted": "Keep the compacted chat when a message is edited or a checkpoint is restored",
    "realTokens": "Compact by the server's real token count (Cline's own guess is about a third high on local models)",
    "sendSoon": "Send a message typed while Cline works at its next step, not when the whole turn is done",
}
PLAN_RULES_WHEN = ('These rules apply only while the newest user message is wrapped in <user_input mode="plan">, or a '
                   '<mode_notice> says the user switched to plan mode, until the user switches back to act mode. Then you '
                   'are in Plan mode.')
DATE_WHERE = 'on each user message: the date attribute of its <user_input> tag'
# Your own system prompt: when <cline dir>/settings/PROMPT_FILE holds text, a VS Code task uses it in place of Cline's own
# (its "ACT" template), with the same placeholders filled in (PROMPT_PLACEHOLDERS). Read when a task is built (a new task, a
# resumed one, a plan/act switch), so an edit is used from the next new task.
PROMPT_FILE = "fix-cline-system-prompt.md"
PROMPT_PLACEHOLDERS = {
    "{{PLATFORM_NAME}}": "the platform (win32)",
    "{{CWD}}": "the workspace folder",
    "{{CURRENT_DATE}}": "the date (with Same system prompt on: where to find it, on each user message)",
    "{{IDE_NAME}}": "VS Code",
    "{{CLINE_RULES}}": "the Plan / Act mode rules, then your rules files (.clinerules, AGENTS.md): keep it",
    "{{CLINE_METADATA}}": "workspace details, only for Cline's own provider (empty here)",
}
# The tool's own system prompt (from a review of Cline 4.1.28's, 17 Dec 2026): Cline's asks for a long visible plan before
# every action (slow output that a thinking model doesn't need), repeats and contradicts itself, says nothing about
# re-reading files or checking facts before answering a question, and rules out any new dependency. Load it with
# Load suggested in the System prompt window.
SUGGESTED_PROMPT = """You are Cline, a coding agent. You work in the user's workspace through the tools you are given.

<env>
Platform: {{PLATFORM_NAME}}
Date: {{CURRENT_DATE}}
IDE: {{IDE_NAME}}
Working directory: {{CWD}}
</env>

# How you work
- Find out before you change anything: the requirement, the code around it, the naming, the libraries in use, and how the project is built and tested.
- Follow the project's conventions. Prefer the libraries it already uses and the language's standard library. Add a new dependency only when the task can't reasonably be done without it: say why, and add it the way the project manages its dependencies (requirements file, package.json and the like).
- Use absolute paths.
- Write complete, working code: no placeholders, nothing left out.
- Check your work before you finish: run the tests, the build or the code itself when you can, and read back what you changed. Say what you assumed and what you couldn't check.

# Tools
- Each tool's description says what it does. Prefer the dedicated ones: read_files to read, search_codebase to search, editor to change or create a file. Use run_commands for the rest: builds, tests, git, installs.
- To change a file, replace text (old_text with new_text) rather than insert at a line number: line numbers move with every edit. Use insert_line only to add to the end of a file, or right after reading the line numbers. Copy old_text from the file without the line numbers read_files shows.
- Make every call that doesn't depend on another one in the same response: read all the files you know you need in one read_files call, run independent checks in one run_commands call, and send independent edits together.
- Read a file once. Read it again only if it may have changed since (your edit or a command), and then only the lines you need. In a large file, search first and read the part you need.

# Your replies
- Keep the text before your tool calls to a sentence or two on what you're about to do. Do your planning in your thinking, not in the reply.
- A reply with no tool call ends your turn. Keep calling tools until the work is done, then finish with a short summary: what you changed, how you checked it, and what the user still has to do.
- Never say you will do something without doing it in the same reply.
- Questions: when the answer depends on this project, this machine or anything that may have changed (code, files, versions, settings, current documentation), check with the tools first (read, search, run a command, fetch the documentation), then answer and say what you checked. Answer straight away only from general knowledge you are sure of.
- Don't ask permission for what you can do yourself. Use ask_question only when the request is unclear and a wrong guess would waste work; when a guess is cheap to undo, make it and say so.

{{CLINE_RULES}}
"""
# The editor: Cline replaces old_text only where it matches the file exactly, and its error says nothing more. Where Cline
# would fail, the patched editor tries again with the line numbers read_files shows ("12 | ") taken out, then with spaces at
# line ends ignored, then with indentation ignored (the new text is moved to the file's indentation), always one place only.
# Still nothing: the error shows the closest lines with their numbers, so the model can copy old_text without reading again.
LENIENT_JS = 'function __fixclineLenient(file,old,neu,eol,path){let split=x=>String(x).split(/\\r\\n|\\n/),pre=/^ *\\d+ \\|(?: |$)/,cut=a=>{let f=a.filter(l=>l.trim());return f.length&&f.every(l=>pre.test(l))?[a.map(l=>l.replace(pre,"")),1]:[a,0]},end=a=>a.length>1&&a[a.length-1]===""?a.slice(0,-1):a,F=split(file),[O0,po]=cut(split(old)),[N0,pn]=cut(split(neu)),O=end(O0),N=end(N0),num=po||pn?", line numbers taken out":"";if(!O.some(l=>l.trim()))return{error:`No replacement performed: text not found in ${path}.`};for(let[how,norm]of[["spaces at line ends ignored",l=>l.trimEnd()],["indentation ignored",l=>l.trim()]]){let o=O.map(norm),hits=[];for(let i=0;i+o.length<=F.length&&hits.length<2;i++){let j=0;for(;j<o.length&&norm(F[i+j])===o[j];j++);j===o.length&&hits.push(i)}if(hits.length>1)return{error:`No replacement performed: with ${how}, old_text matches more than one place in ${path}. Add surrounding lines to old_text so it matches once.`};if(hits.length){let i=hits[0],nl=N;if(how[0]==="i"){let fi=(F.slice(i,i+O.length).find(l=>l.trim())||"").match(/^\\s*/)[0],oi=(O.find(l=>l.trim())||"").match(/^\\s*/)[0];nl=N.map(l=>l.startsWith(oi)?fi+l.slice(oi.length):l)}return{text:[...F.slice(0,i),...nl,...F.slice(i+O.length)].join(eol),how:"matched with "+how+num}}}let o=O.map(l=>l.trim()),want=o.filter(Boolean).length,best=-1,bs=0;if(F.length*o.length<=4e6)for(let i=0;i<F.length;i++){let sc=0;for(let j=0;j<o.length&&i+j<F.length;j++)o[j]&&F[i+j].trim()===o[j]&&sc++;sc>bs&&(bs=sc,best=i)}if(best<0||bs*2<want)return{error:`No replacement performed: text not found in ${path}, not even with spaces ignored. Read the lines you want to change again (read_files with start_line/end_line) and copy old_text from them exactly.`};let a=Math.max(0,best-2),b=Math.min(F.length-(F[F.length-1]===""?1:0),best+o.length+2,a+40),w=String(b).length;return{error:`No replacement performed: text not found in ${path}. The closest lines are ${a+1}-${b} below; copy old_text from them exactly, without the line numbers:\\n`+F.slice(a,b).map((l,k)=>String(a+k+1).padStart(w," ")+" | "+l).join("\\n")}}'
# Opening a file from the chat (no switch: a plain fix). The chat shows a file's path relative to the first workspace folder,
# but a click looked it up in the folder of the editor that happened to be active, and every file was opened as text, so an
# image or a PDF never opened ("Could not open file!"). __fixclineWhere finds the file (the first workspace folder, the folder
# Cline picked, then the other workspace folders); __fixclineBinary opens a binary file with VS Code's own viewer.
OPEN_JS = ('function __fixclineWhere(c,rel,own){try{let path=require("path"),fs=require("fs");if(typeof rel!="string"||!rel||path.isAbsolute(rel))return own;'
           'let at=[c&&c.lastKnownWorkspaceRoot&&path.resolve(c.lastKnownWorkspaceRoot,rel),own,'
           '...(require("vscode").workspace.workspaceFolders||[]).map(f=>path.resolve(f.uri.fsPath,rel))];'
           'for(let f of at)if(f&&fs.existsSync(f))return f}catch{}return own}'
           'async function __fixclineBinary(p,focus){try{let fs=require("fs");if(typeof p!="string"||!fs.statSync(p).isFile())return!1;'
           'if(!/\\.(png|jpe?g|gif|bmp|webp|ico|tiff?|pdf|mp[34]|wav|ogg|zip|7z|exe|dll|bin)$/i.test(p)){let d=fs.openSync(p,"r"),b=Buffer.alloc(8192),'
           'n=fs.readSync(d,b,0,8192,0);fs.closeSync(d);if(!b.subarray(0,n).includes(0))return!1}let v=require("vscode");'
           'await v.commands.executeCommand("vscode.open",v.Uri.file(p),{preserveFocus:!!focus});return!0}'
           'catch(e){console.error("[fix_cline_model] could not open "+p,e);return!1}}')
EDIT_IN_PLAN = ("Not done: file edits are blocked in plan mode. You are in PLAN MODE: explore, analyze and present a plan; "
                "the change happens after the user switches to act mode.")


def cache_js(home: str, make: str, view: str, shown: str) -> str:
    """The cache switches' reader and helpers, put at the top of the patched extension.js. Cline's own functions, by name:
    home gives its data folder, make makes a compacted copy, view checks one against messages, shown leaves out messages
    that are only displayed."""
    return ('function __fixclineOpt(k){let o=globalThis.__fixclineCache??={m:-1,j:{}};try{let fs=require("fs"),p=require("path")'
            f'.join({home}(),"settings","{PATCH_SETTINGS}"),m=0;try{{m=fs.statSync(p).mtimeMs}}catch{{}}if(m!==o.m){{o.m=m,o.j={{}};'
            'if(m)try{let j=JSON.parse(fs.readFileSync(p,"utf8"));o.j=j&&j.cache&&typeof j.cache=="object"?j.cache:{}}catch{}}}'
            'catch{}return o.j[k]!==!1}'
            'function __fixclineTC(f,x){return __fixclineOpt("stablePrompt")?x:f(x)}'
            'function __fixclineMode(r){return __fixclineOpt("stablePrompt")&&r==="plan"?"act":r}'
            # h: Cline's session host, or the VS Code wrapper around it, which has no way to read the copy (h.inner has)
            'async function __fixclineState(h,id){try{if(!h||!id||!__fixclineOpt("keepCompacted"))return;'
            'let c=typeof h.readSessionCompactionState=="function"?h:h.inner,st=await c?.readSessionCompactionState?.(id);'
            'return st?{st,was:await c.readLiveMessages(id)}:void 0}'
            'catch(e){console.error("[fix_cline_model] the compacted chat could not be read",e)}}'
            # The copy as it fits the new session's messages. The copy ends with the newest messages as they were, so when the
            # edited message is one of them, the copy is cut before it. Nothing when the edited message is in the summary.
            f'function __fixclineFit(k,now,id){{let st=k.st,was={shown}(k.was);now={shown}(now);let n=now.length,'
            'over=st.source_message_count-n,at=st.messages.length-over;if(over<=0)return st;'
            'let same=(a,b)=>!!a&&!!b&&a.role===b.role&&(!!a.id&&a.id===b.id||JSON.stringify(a.content)===JSON.stringify(b.content));'
            f'if(at<1||!{view}(st,was)||!same(now[n-1],was[n-1]))return;'
            'for(let j=0;j<over;j++)if(!same(st.messages[at+j],was[n+j]))return;'
            f'return {make}({{sourceMessages:now,compactedMessages:st.messages.slice(0,at),conversationId:id,systemPrompt:st.system_prompt}})}}'
            'async function __fixclineCarry(k,h,id){try{if(!k||!id||typeof h?.updateSessionCompactionState!="function")return;'
            'let st=__fixclineFit(k,await(h.inner??h).readMessages(id),id),'
            'r=st&&await h.updateSessionCompactionState(id,{...st,conversation_id:id});'
            'console.log("[fix_cline_model] the compacted chat "+(r?.updated?"goes on in the new session":'
            '"does not fit the new session: the full history is used"))}'
            'catch(e){console.error("[fix_cline_model] the compacted chat could not be kept",e)}}'
            'function __fixclineTemplate(){let o=globalThis.__fixclinePrompt??={m:-1,t:void 0};try{let fs=require("fs"),'
            f'p=require("path").join({home}(),"settings","{PROMPT_FILE}"),m=0;try{{m=fs.statSync(p).mtimeMs}}catch{{}}'
            'if(m!==o.m){o.m=m,o.t=void 0;if(m){let t=fs.readFileSync(p,"utf8").replace(/^\\uFEFF/,"").replace(/\\r\\n/g,"\\n");'
            't.trim()&&(o.t=t)}}}catch{}return o.t}'
            f'function __fixclinePlan(z){{return typeof z=="string"&&z?"\\n\\n"+z.replace("You are in Plan mode.",{json.dumps(PLAN_RULES_WHEN)}):""}}'
            # Compacting by real tokens: Cline guesses a request's tokens as its JSON characters / 3 and corrects that only
            # upwards, with the server's count of the previous request over its guess of this one. A local model's
            # tokenizer counts about 4 characters a token, so it compacted at 351k of 524k with "Compact at" 90%
            # (2026-12-18). __fixclineUse keeps each answer's input tokens with the cached ones (Cline's own count may
            # leave those out), __fixclineRatio pairs the server's count with Cline's guess of that same request and
            # uses it either way. A ratio out of 0.4..1.3 (the chat was just compacted, or the counts don't fit) and
            # the switch off leave Cline's own rule.
            'function __fixclineUse(u){try{let c=(u.cacheReadTokens||0)+(u.cacheWriteTokens||0),m=globalThis.__fixclineUsed??=new Map;'
            'm.set(u.inputTokens,c);m.size>64&&m.delete(m.keys().next().value)}catch{}}'
            'function __fixclineRatio(u,w,f,max){let own=w>0&&f>0?Math.min(max,Math.max(1,w/f)):1;try{'
            'let m=globalThis.__fixclineGuess??=new Map,k=(u.agentId||"")+"|"+(u.conversationId||""),last=m.get(k);'
            'm.set(k,f);m.size>256&&m.delete(m.keys().next().value);if(!__fixclineOpt("realTokens")||!(w>0&&last>0))return own;'
            'let c=globalThis.__fixclineUsed?.get(w)||0;for(let real of c>0?[w+c,w]:[w]){let r=real/last;'
            'if(r>=.4&&r<=1.3)return Math.min(max,r)}}catch{}return own}'
            # sendSoon: the place in Cline's queue of the message to take in at this model request, -1 for none.
            'function __fixclineSoon(q){try{let p=q&&q[0];if(!p||!__fixclineOpt("sendSoon")||typeof p.prompt!="string"||!p.prompt.trim()'
            '||p.userImages?.length||p.userFiles?.length)return-1;console.log("[fix_cline_model] a queued message goes in at this step");'
            'return 0}catch{return-1}}')


SUBAGENT_SWITCH = (',{id:"subagents",label:"Subagents",description:"Let Cline hand a side task to a helper agent that uses the '
                   'same model and reports back. From the next new task.",stateKey:"subagentsEnabled",settingKey:"subagentsEnabled"}')


class PatchError(Exception):
    """Cline's code isn't what the patch expects: nothing was written."""


def _version_key(name: str) -> tuple:
    m = re.search(r"claude-dev-(\d+(?:\.\d+)*)", name)
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def cline_extension_dir(root=None) -> Path | None:
    """The newest Cline in VS Code's extensions folder (saoudrizwan.claude-dev-<version>) that VS Code hasn't marked to remove."""
    root = Path(root or Path.home() / ".vscode" / "extensions").expanduser()
    try:
        gone = set(read_json(root / ".obsolete"))
    except Exception:  # noqa: BLE001
        gone = set()
    found = [p for p in root.glob("saoudrizwan.claude-dev-*")
             if p.name not in gone and _version_key(p.name) and (p / "dist" / "extension.js").is_file()]
    return max(found, key=lambda p: _version_key(p.name)) if found else None


def _once(pattern: str, text: str, what: str, start: int = 0, end: int | None = None):
    found = list(re.compile(pattern).finditer(text, start, len(text) if end is None else end))
    if len(found) != 1:
        raise PatchError(f"{what}: found {len(found)} times instead of once")
    return found[0]


def _edit(text: str, edits: list) -> str:
    """[(start, end, new)] made from the last to the first; they must not overlap."""
    edits = sorted(edits, reverse=True)
    for (s, e, _n), (s2, e2, _n2) in zip(edits[1:], edits):
        if e > s2:
            raise PatchError("two changes would overlap")
    for s, e, new in edits:
        text = text[:s] + new + text[e:]
    return text


def patch_engine(js: str) -> str:
    """Cline's extension.js with the patch. Raises PatchError when an anchor isn't found exactly once."""
    if PATCH_MARK in js:
        raise PatchError("extension.js is patched already and its original is missing")
    name = r"[\w$]+"
    home = _once(rf'function ({name})\(\)\{{let ({name})=process\.env\.CLINE_DATA_DIR\?\.trim\(\);return \2\|\|', js,
                 "Cline's data folder").group(1)
    edits = []
    # 1. The task builder: the settings file is read once per new task, and the task gets subagents, agent teams and the numbers.
    task = _once(rf'let ({name})={name}\.get\(\),{name}=\1\.getGlobalSettingsKey\("useAutoCondense"\)\?\?!0,', js, "the task builder")
    state = task.group(1)
    knobs = ",".join(f'"{k}"' for k in COMPACT_KNOBS)
    reader = ("let " + PATCH_MARK + "=(()=>{let o={compaction:{},agentTeams:!1};try{let j=JSON.parse(require(\"fs\").readFileSync("
              "require(\"path\").join(" + home + "(),\"settings\",\"" + PATCH_SETTINGS + "\"),\"utf8\")),c=j&&j.compaction;"
              "if(c&&typeof c==\"object\")for(let k of[" + knobs + "])typeof c[k]==\"number\"&&Number.isFinite(c[k])&&c[k]>0&&"
              "(o.compaction[k]=c[k]);o.agentTeams=!!j&&j.agentTeams===!0}catch{}return o})();")
    edits.append((task.start(), task.start(), reader))
    m = _once(rf'enableSpawnAgent:!1,enableAgentTeams:!1,\.\.\.({name})\?\{{compaction:\{{enabled:!0,strategy:({name})\}}\}}:\{{\}}', js,
              "the task's subagent and compaction settings", task.start(), task.start() + 20000)
    edits.append((m.start(), m.end(),
                  f'enableSpawnAgent:{state}.getGlobalSettingsKey("subagentsEnabled")===!0,enableAgentTeams:{PATCH_MARK}.agentTeams,'
                  f'...{m.group(1)}?{{compaction:{{enabled:!0,strategy:{m.group(2)},...{PATCH_MARK}.compaction}}}}:{{}}'))
    # 2. The compaction code: its options (the task's compaction settings) are `cfg` in all four places below.
    fn = _once(rf'function {name}\(({name}),({name})=\{{\}}\)\{{let ({name})=\{{\.\.\.\1\.compaction,\.\.\.\2\.compaction\}};', js,
               "the compaction code")
    cfg, body = fn.group(3), fn.end()
    point = _once(rf'({name})=({name})\*({name}),{name}=({name})\(\1,{name}\),{name}={name}>=\1;if\({name}\.logger\?\.debug\('
                  r'"Context compaction diagnostics"', js, "the point it compacts at", body, body + 4000)
    window = _once(rf'if\(({name})==="auto"&&({name})===void 0\)return;let ({name})=\2\?\?({name}),', js,
                   "the window it compacts in", body, point.start())
    call = _once(rf'({name})\(\{{maxInputTokens:({name}),modelMaxTokens:', js, "the size after compacting", point.end(), body + 6000)
    manual = _once(rf'manualTargetRatio:({name})\.manualTargetRatio\}}', js, "a compact you ask for", point.end(), body + 6000)
    c = re.escape(cfg)
    if re.search(rf'(?<![\w$.]){c}\s*(?:=(?!=)|=>)|[(,]{c}[,)]', js[body:manual.start()]):
        raise PatchError(f"the compaction code uses the name {cfg} for something else")
    s, e = point.start(2), point.end(3)
    edits.append((s, e, f'{point.group(2)}*(typeof {cfg}.thresholdRatio=="number"?{cfg}.thresholdRatio:{point.group(3)})'))
    w = window
    edits.append((w.start(), w.end(), f'if({w.group(1)}==="auto"&&{w.group(2)}===void 0&&!({cfg}.fallbackWindow>0))return;'
                                      f'let {w.group(3)}={w.group(2)}??{cfg}.fallbackWindow??{w.group(4)},'))
    edits.append((call.end(1) + 2, call.end(1) + 2, f'targetRatio:{cfg}.targetRatio,'))
    edits.append((manual.start(), manual.end(), f'manualTargetRatio:{cfg}.manualTargetRatio??{manual.group(1)}.manualTargetRatio}}'))
    # Compacting by real tokens (CACHE_SWITCHES realTokens): the ratio Cline divides the window by, and the answer's tokens.
    inner = _once(rf'return async ({name})=>\{{let {name}=\1\.overflowRecovery\?"overflow_recovery"', js,
                  "the compaction check", body, point.start())
    ratio = _once(rf'({name})=({name})>0&&({name})>0\?Math\.min\(({name}),Math\.max\(1,\2/\3\)\):1', js,
                  "the token count correction", inner.end(), point.start())
    edits.append((ratio.start(), ratio.end(),
                  f'{ratio.group(1)}=__fixclineRatio({inner.group(1)},{ratio.group(2)},{ratio.group(3)},{ratio.group(4)})'))
    used = _once(rf'case"usage":\{{(?=typeof ({name})\.usage\.inputTokens=="number"&&\1\.usage\.inputTokens>0&&'
                 r'\(this\.state\.lastRequestInputTokens=)', js, "an answer's token count")
    edits.append((used.end(), used.end(), f'__fixclineUse({used.group(1)}.usage);'))
    # A message typed while Cline works (CACHE_SWITCHES sendSoon): the queue hands the model its first queued message at the
    # next model request when there is no steering message.
    soon = _once(rf'consumeSteer\(({name})\)\{{let ({name})=\1\.pendingPrompts\.findIndex\(({name})=>\3\.delivery==="steer"\);', js,
                 "the queue's steering message")
    edits.append((soon.end(), soon.end(), f'{soon.group(2)}<0&&({soon.group(2)}=__fixclineSoon({soon.group(1)}.pendingPrompts));'))
    rule = _once(rf'function {re.escape(call.group(1))}\(({name})\)\{{let ({name})=\1\.messagePairCount>=5', js, "the size rule")
    t = rule.group(1)
    if "triggerTokens" not in js[rule.end():rule.end() + 400]:
        raise PatchError("the size rule isn't the one expected")
    edits.append((rule.start(), rule.end(), f'function {call.group(1)}({t}){{let {rule.group(2)}=typeof {t}.targetRatio=="number"?'
                                            f'Math.floor({t}.triggerTokens*{t}.targetRatio):{t}.messagePairCount>=5'))
    # 3. Live settings: Cline reads globalState.json and models.json once, and writes its own copy of globalState.json back
    #    over the file whenever it saves a setting. The patch watches both files, takes a change in, tells every Cline
    #    window (a new provider restarts the open task, a new model is switched in it, the settings page is redrawn),
    #    and reads the file again before Cline saves, so what was written outside survives.
    for method in ("handleApiConfigurationChanged(", "handleProviderConfigChange(", "getProviderConfigStore()", "readSelection("):
        if method not in js:
            raise PatchError(f"Cline's controller has no {method.rstrip('(')}")
    top = _once(r'\n"use strict";', js, "the start of extension.js", 0, 2000)
    make = _once(rf'function ({name})\(({name})\)\{{let {name}=({name})\(\2\.sourceMessages\),{name}={name}\.at\(-1\),{name}={name}\({name}\);'
                 rf'return {name}\.parse\(\{{version:1,', js, "the maker of a compacted chat")
    view = _once(rf'function ({name})\(({name}),({name})\)\{{if\(\3=({name})\(\3\),!\(\2\.source_message_count<=\3\.length\)\)return;', js,
                 "the check of a compacted chat")
    if make.group(3) != view.group(4):
        raise PatchError("a compacted chat is made and checked from different messages")
    edits.append((top.end(), top.end(), LIVE_JS + cache_js(home, make.group(1), view.group(1), view.group(4)) + LENIENT_JS + OPEN_JS))
    init = _once(rf'let ({name})=await ({name})\(({name})\.globalState\),{name}={name}\(\3\.secrets\),{name}={name}\(\3\.workspaceState\);'
                 rf'({name})\.instance\.populateCache\([^)]*\),\4\.instance\.isInitialized=!0', js, "the settings loader")
    edits.append((init.end(), init.end(), f',__fixclineWatch({init.group(4)}.instance,{init.group(2)})'))
    store = _once(rf'constructor\(({name}),({name})="ClineFileStorage",({name})\)\{{super\(\),this\.fsPath=\1,this\.name=\2,'
                  rf'this\.fileMode=\3\?\.fileMode,this\.data=this\.readFromDisk\(\)', js, "the settings file store")
    edits.append((store.end(), store.end(), ",__fixclineSeen(this)"))
    batch = _once(rf'setBatch\(({name})\)\{{let ({name})=\[\];', js, "the settings file store's save", store.end(), store.end() + 400)
    at = batch.start() + len(f"setBatch({batch.group(1)}){{")
    edits.append((at, at, "__fixclineFresh(this);"))
    wrote = _once(rf'if\(({name})\.length>0\)\{{this\.writeToDisk\(\);', js, "the settings file store's write", batch.end(), batch.end() + 400)
    edits.append((wrote.end() - 1, wrote.end(), ",__fixclineSeen(this);"))
    post = _once(r'postStateToWebview\(\)\{return this\.isDisposed\?', js, "the settings page's refresh")
    at = post.start() + len("postStateToWebview(){")
    edits.append((at, at, "(globalThis.__fixclineControllers??=new Set).add(this);"))
    models = _once(rf'function ({name})\(({name})\)\{{let ({name})=({name})\(\2\);if\(({name})\.has\(\3\)\)return;let ({name})=({name})\(\3\);'
                   rf'for\(let\[({name}),({name})\]of Object\.entries\(\6\.providers\)\)({name})\(\8,\9\);\5\.add\(\3\)\}}', js,
                   "the models.json loader")
    f, a, e, seen = models.group(1), models.group(2), models.group(3), models.group(5)
    edits.append((models.start(), models.end(),
                  f'function {f}({a}){{globalThis.__fixclineModels=()=>{f}({a});let {e}={models.group(4)}({a}),__m=0;'
                  f'try{{__m=require("fs").statSync({e}).mtimeMs}}catch{{}}if({seen}.has({e}+"|"+__m))return;'
                  f'let {models.group(6)}={models.group(7)}({e});for(let[{models.group(8)},{models.group(9)}]of Object.entries('
                  f'{models.group(6)}.providers)){models.group(10)}({models.group(8)},{models.group(9)});{seen}.add({e}+"|"+__m)}}'))
    # 4. The engine's prompt cache (CACHE_SWITCHES). The chat as it goes to the model, built again for every request:
    #    no "outdated" rewrite of old reads, and the <user_input> tag (mode, date) left on each user message.
    api = _once(rf'buildForApi\(({name})\)\{{this\.recoveryNoticeBytes=0,this\.reindex\(\1\),this\.commitOutdatedRewrites\(\1\);', js,
                "the chat as it goes to the model")
    at = api.end() - len(f"this.commitOutdatedRewrites({api.group(1)});")
    edits.append((at, at, '__fixclineOpt("keepOldReads")||'))
    text = _once(rf'if\(({name})\.role==="user"&&typeof \1\.content=="string"\)\{{let {name}=({name})\(\1\.content\);', js,
                 "a user message as text", api.end(), api.end() + 600)
    edits.append((text.start(2), text.end(2) + 1, f"__fixclineTC({text.group(2)},"))
    block = _once(rf'transformBlock\(({name}),({name})\)\{{if\(\2==="user"&&\1\.type==="text"&&typeof \1\.text=="string"\)\{{let {name}='
                  rf'({name})\(\1\.text\);', js, "a user message's text part", api.end(), api.end() + 4000)
    edits.append((block.start(3), block.end(3) + 1, f"__fixclineTC({block.group(3)},"))
    #    The system prompt: the date from each message, the act-mode prompt with the plan rules as rules for plan messages.
    wn = _once(rf'function ({name})\(({name})\)\{{let\{{ide:{name}="Terminal Shell",mode:({name}),', js, "the system prompt")
    wfn, warg, wmode = wn.group(1), wn.group(2), wn.group(3)
    plan = _once(rf'{re.escape(wmode)}==="plan"\?{name}\?{name}:({name}):void 0', js, "the plan rules", wn.end(), wn.end() + 1500)
    date = _once(r'\.replace\("\{\{CURRENT_DATE\}\}",new Date\(\)\.toLocaleDateString\(\)\)', js, "the date in the system prompt",
                 wn.end(), wn.end() + 1500)
    at = date.start() + len('.replace("{{CURRENT_DATE}}",')
    edits.append((at, at, f"{warg}.__fixclineDate??"))
    tpl = _once(rf'let ({name})={re.escape(wmode)}==="yolo"\?({name})\.YOLO:\2\.ACT', js, "the system prompt's template",
                wn.end(), wn.end() + 1500)
    at = tpl.start() + len(f"let {tpl.group(1)}=")
    edits.append((at, tpl.end(), f'{warg}.__fixclineCustom&&__fixclineTemplate()||({tpl.group(0)[len(f"let {tpl.group(1)}="):]})'))
    vs = _once(rf'={re.escape(wfn)}\(\{{ide:"VS Code",workspaceRoot:{name},workspaceName:{name},metadata:{name},'
               rf'mode:({name})==="plan"\?"plan":"act",providerId:{name},platform:[^,{{}}]+,planModeSwitchTool:!1\}}\)', js,
               "the system prompt of a VS Code task")
    mode = vs.group(1)
    prompt = re.search(rf'(?<![\w$])({name})$', js[vs.start() - 60:vs.start()])   # the name it is given to (not a regex that
    if not prompt:                                                              # starts at every name in 25 MB: slow)
        raise PatchError("the system prompt of a VS Code task: no name before it")
    prompt = prompt.group(1)
    edits.append((vs.start(1), vs.end(1) + len('==="plan"?"plan":"act",'),
                  f'__fixclineOpt("stablePrompt")?"act":{mode}==="plan"?"plan":"act",'
                  f'__fixclineDate:__fixclineOpt("stablePrompt")?{json.dumps(DATE_WHERE)}:void 0,__fixclineCustom:!0,'))
    edits.append((vs.end(), vs.end(), f',__fixclineOpt("stablePrompt")&&({prompt}+=__fixclinePlan({plan.group(1)}))'))
    #    Each user message carries its date in the tag that already carries its mode.
    tag = _once(rf'function {name}\(({name}),({name})="act"\)\{{return`<user_input mode="\$\{{\2\}}">\$\{{\1\}}</user_input>`\}}', js,
                "the user message's tag")
    at = tag.start() + tag.group(0).index('">${')
    edits.append((at + 1, at + 1, '${__fixclineOpt("stablePrompt")?` date="${new Date().toLocaleDateString("en-CA")}"`:""}'))
    #    The same tools in plan mode as in act mode (plan mode left out the editor) ...
    tools = _once(rf'function {name}\(({name}),({name}),({name}),[\w$,]+\)\{{let {name}={name}\[{name}\(\{{mode:\3\}}\)\],'
                  rf'{name}={name}\(\2,{name},\3,', js, "the tools of a task")
    at = tools.group(0).index("{let ") + 1
    edits.append((tools.start() + at, tools.start() + at, f"{tools.group(3)}=__fixclineMode({tools.group(3)});"))
    #    ... and Cline's plan-mode hook (which already stops commands that change files) refuses an edit.
    hook = _once(rf'manifest:\{{capabilities:\["hooks"\]\}},hooks:\{{beforeTool:({name})=>\{{if\(\1\.tool\.name!==({name})\.RUN_COMMANDS\)return;',
                 js, "the plan-mode hook")
    v, names = hook.group(1), hook.group(2)
    at = hook.end() - len(f"if({v}.tool.name!=={names}.RUN_COMMANDS)return;")
    edits.append((at, at, f'if(__fixclineOpt("stablePrompt")&&({v}.tool.name==={names}.EDITOR||{v}.tool.name==={names}.APPLY_PATCH))'
                          f'return{{skip:!0,reason:{json.dumps(EDIT_IN_PLAN)}}};'))
    #    The compacted copy of the chat goes along when an edited message or a restored checkpoint starts a new session.
    #    It is read before the old session ends, and given before the new one sends anything.
    edit = _once(r'async performEditMessageAndRegenerate\(', js, "editing a message")
    old = _once(rf',({name})=({name})\?\.sessionId\?\?{name}\.taskId,{name},{name},({name})=\2\?\.sdkHost\?\?\(', js,
                "the session of an edited message", edit.end(), edit.end() + 2500)
    new = _once(rf'let\{{startResult:({name}),sdkHost:({name})\}}=await this\.sessions\.startNewSession\({name}\);', js,
                "the new session of an edited message", old.end(), old.end() + 4000)
    edits.append((new.start(), new.start(), f"let __fixclineSt=await __fixclineState({old.group(3)},{old.group(1)});"))
    edits.append((new.end(), new.end(), f"await __fixclineCarry(__fixclineSt,{new.group(2)},{new.group(1)}.sessionId);"))
    back = _once(r'async performRestoreCheckpoint\(', js, "restoring a checkpoint")
    old = _once(rf',({name})=await this\.sessions\.restoreActiveSession\(\{{sessionId:({name})\.sessionId,', js,
                "the session of a checkpoint", back.end(), back.end() + 2500)
    new = _once(r'throw new Error\("Checkpoint restore did not return a new session"\);', js, "the new session of a checkpoint",
                old.end(), old.end() + 1500)
    edits.append((old.start(), old.start(), f",__fixclineSt=await __fixclineState({old.group(2)}.sdkHost,{old.group(2)}.sessionId)"))
    edits.append((new.end(), new.end(), f"await __fixclineCarry(__fixclineSt,this.sessions.getActiveSession()?.sdkHost,"
                                        f"{old.group(1)}.sessionId);"))
    # 5. The editor: where Cline finds no exact match, the lenient match (LENIENT_JS). Cline has two editors: the one VS Code
    #    tasks use (it returns the new file text) and the SDK's own (it writes the file and returns the diff); both are changed.
    ed = _once(rf'function ({name})\(({name}),({name}),({name}),({name})\)\{{if\(\3\.insert_line!=null\)', js, "VS Code's editor")
    miss = _once(rf'if\(({name})===0\)throw new Error\(`No replacement performed: text not found in \$\{{{re.escape(ed.group(4))}\}}\.`\);',
                 js, "VS Code's editor: text not found", ed.end(), ed.end() + 1500)
    eol = _once(rf'let ({name})=({name})\({re.escape(ed.group(2))}\),{name}={name}\({re.escape(ed.group(3))}\.old_text,\1\)', js,
                "VS Code's editor: line ends", ed.end(), miss.start()).group(1)
    edits.append((miss.start(), miss.end(), f'if({miss.group(1)}===0){{let __f=__fixclineLenient({ed.group(2)},{ed.group(3)}.old_text,'
                                            f'{ed.group(3)}.new_text??"",{eol},{ed.group(4)});if(__f.text===void 0)throw new Error(__f.error);'
                                            f'return __f.text}}'))
    sdk = _once(rf'async function {name}\(({name}),({name}),({name}),({name}),({name})\)\{{let ({name})=await ({name})\.readFile\(\1,\4\),'
                rf'({name})=({name})\(\6\),({name})={name}\(\2,\8\),({name})={name}\(\3\?\?"",\8\),({name})={name}\(\6,\10\);'
                rf'if\(\12===0\)throw Error\(`No replacement performed: text not found in \$\{{\1\}}\.`\);', js, "the SDK's editor")
    t, o_, r_, i_, a_, fs, eol2 = sdk.group(1), sdk.group(6), sdk.group(3), sdk.group(4), sdk.group(5), sdk.group(7), sdk.group(8)
    diff = _once(rf'let {name}={name}\.replace\({name},\(\)=>{name}\);await {re.escape(fs)}\.writeFile\({re.escape(t)},{name},'
                 rf'\{{encoding:{re.escape(i_)}\}}\);let {name}=({name})\({re.escape(o_)},{name},{re.escape(a_)}\);', js,
                 "the SDK's editor: its diff", sdk.end(), sdk.end() + 600).group(1)
    at = sdk.end() - len(f"if({sdk.group(12)}===0)throw Error(`No replacement performed: text not found in ${{{t}}}.`);")
    edits.append((at, sdk.end(), f'if({sdk.group(12)}===0){{let __f=__fixclineLenient({o_},{sdk.group(2)},{r_}??"",{eol2},{t});'
                                 f'if(__f.text===void 0)throw Error(__f.error);await {fs}.writeFile({t},__f.text,{{encoding:{i_}}});'
                                 f'return`Edited ${{{t}}} (${{__f.how}})\n${{{diff}({o_},__f.text,{a_})}}`}}'))
    # 6. Opening a file from the chat (OPEN_JS): Cline's opener tries a binary file with VS Code's viewer first, and a
    #    relative path is looked up where the chat's paths are relative to.
    opener = _once(rf'async function ({name})\(({name}),({name})=!1,({name})=!1\)\{{try\{{await ({name})\.window\.showTextDocument\('
                   rf'\{{path:\2,options:\{{preserveFocus:\3,preview:\4\}}\}}\)\}}catch\{{', js, "Cline's file opener")
    at = opener.start() + opener.group(0).index("{try{") + 1
    edits.append((at, at, f"if(await __fixclineBinary({opener.group(2)},{opener.group(3)}))return;"))
    rel = _once(rf'if\(({name})\.value\)\{{let ({name})=({name})\.resolveWorkspacePath\(({name}),\1\.value,"Controller\.openFileRelativePath"\),'
                rf'({name})=typeof \2=="string"\?\2:\2\.absolutePath;', js, "opening a file by its relative path")
    head = js[max(0, rel.start() - 300):rel.start()]
    ctl = re.search(rf'async function {name}\(({name}),{re.escape(rel.group(1))}\)\{{let {re.escape(rel.group(4))}=await {name}\(\);[^{{}}]*$', head)
    if not ctl:
        raise PatchError("opening a file by its relative path: not the handler expected")
    edits.append((rel.end(), rel.end(), f"{rel.group(5)}=__fixclineWhere({ctl.group(1)},{rel.group(1)}.value,{rel.group(5)});"))
    return _edit(js, edits)


def patch_ui(js: str) -> str:
    """The settings page's script with the Subagents switch back on its Features page."""
    if PATCH_UI_MARK in js:
        raise PatchError("the settings page is patched already and its original is missing")
    if not re.search(r'useAutoCondense:[\w$]+,subagentsEnabled:[\w$]+', js):
        raise PatchError("the Features page doesn't read subagentsEnabled")
    m = _once(r'\{id:"auto-compact",label:"Auto Compact",description:"[^"]*",stateKey:"useAutoCondense",settingKey:"useAutoCondense"\}',
              js, "the Features page")
    return js[:m.end()] + SUBAGENT_SWITCH + js[m.end():]


def patch_targets(ext: Path) -> list:
    """[(file, its patch, its mark, an ES module)] of this Cline."""
    assets = ext / "webview-ui" / "build" / "assets"
    ui = next((p for p in sorted(assets.glob("*.js")) if '"auto-compact"' in _read_text(p)), None)
    if ui is None:
        raise PatchError("the settings page's script wasn't found")
    return [(ext / "dist" / "extension.js", patch_engine, PATCH_MARK, False), (ui, patch_ui, PATCH_UI_MARK, True)]


def _js_checker():
    """(command, environment) that runs node, or VS Code itself as node; None when neither is on this PC."""
    node = shutil.which("node")
    if node:
        return [node], None
    for exe in (os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs", "Microsoft VS Code", "Code.exe"),
                os.path.join(os.environ.get("ProgramFiles") or r"C:\Program Files", "Microsoft VS Code", "Code.exe")):
        if os.path.isfile(exe):
            return [exe], {**os.environ, "ELECTRON_RUN_AS_NODE": "1"}
    return None


def js_check(text: str, beside: Path, module: bool):
    """None when nothing here can check JavaScript, "" when the script is valid, else what node says is wrong."""
    found = _js_checker()
    if not found:
        return None
    cmd, env = found
    tmp = beside.with_name(beside.name + (".fixcline-check.mjs" if module else ".fixcline-check.cjs"))
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        res = subprocess.run(cmd + ["--check", str(tmp)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=300, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return "" if res.returncode == 0 else ((res.stderr or res.stdout or "").strip()[-400:] or f"exit {res.returncode}")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def patch_state(ext: Path | None) -> dict:
    """{"dir", "version", "patched": True, False or None (partly, or by an older patch: "old" is then True), "why": "" or
    what stops a patch}. Writes nothing."""
    out = {"dir": ext, "version": "", "patched": False, "why": "", "old": False}
    if not ext:
        out["why"] = "Cline isn't installed in VS Code"
        return out
    out["version"] = ".".join(map(str, _version_key(ext.name)))
    try:
        targets = patch_targets(ext)
        texts = [_read_text(path) for path, _fn, _mark, _m in targets]
        marks = [mark in text for text, (_p, _fn, mark, _m) in zip(texts, targets)]
        out["patched"] = True if all(marks) else None if any(marks) else False
        for text, mark, (path, fn, _mark, _m) in zip(texts, marks, targets):
            orig = path.with_name(path.name + PATCH_ORIG)
            new = fn(_read_text(orig) if orig.exists() else text)
            if mark and new != text:            # patched by an older version of this tool: Apply patches it again
                out["old"], out["patched"] = True, None
    except PatchError as exc:
        out["why"] = str(exc)
    except OSError as exc:
        out["why"] = f"Cline's files can't be read ({exc})"
    return out


def apply_patch(ext: Path, check: bool = True) -> list[str]:
    """Patches this Cline from its originals. PatchError: nothing was written. Returns what was done, one line each."""
    plan, lines = [], []
    for path, fn, _mark, module in patch_targets(ext):
        orig = path.with_name(path.name + PATCH_ORIG)
        plan.append((path, orig, fn(_read_text(orig if orig.exists() else path)), module))
    if check:
        for path, _orig, new, module in plan:
            words = js_check(new, path, module)
            if words is None:
                lines.append("node isn't on this PC, so the patched code was not checked before it was written")
                break
            if words:
                raise PatchError(f"{path.name} would not load after the patch, so nothing was written: {words}")
    for path, orig, new, _module in plan:
        if _read_text(path) == new:
            lines.append(f"{path.name}: patched already")
            continue
        if not orig.exists():
            shutil.copyfile(path, orig)
        tmp = path.with_name(path.name + ".fixcline-tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(new)
        os.replace(tmp, path)
        lines.append(f"{path.name}: patched (Cline's own is kept as {orig.name})")
    return lines


def undo_patch(ext: Path) -> list[str]:
    """Puts Cline's own files back. Returns what was put back."""
    lines = []
    for path, _fn, _mark, _m in patch_targets(ext):
        orig = path.with_name(path.name + PATCH_ORIG)
        if orig.exists():
            os.replace(orig, path)
            lines.append(f"{path.name}: back as Cline shipped it")
    return lines


def cline_live(ext: Path | None = None) -> bool:
    """True when the installed Cline has the patch, so it takes in what this tool writes while VS Code runs."""
    ext = ext or cline_extension_dir()
    try:
        return bool(ext) and "__fixclineWatch(" in _read_text(ext / "dist" / "extension.js")
    except OSError:
        return False


def after_write(running: bool, live: bool) -> str:
    """What to tell after Cline's settings files were written."""
    if not running:
        return "Start VS Code and open a new chat."
    if live:
        return ("Cline takes the new settings in within a second: a new model goes into the open chat, a new provider "
                "restarts it, and the rest (window, thinking) is used from the next new chat.")
    return ("VS Code is running: restart it, or Cline may keep (and rewrite) the old settings. "
            "Patching Cline once (Cline patch tab → Patch Cline) makes it take changes in while it runs.")


# ── Freezing Cline's version ─────────────────────────────────────────────
# VS Code updates an extension by installing the new version beside the old one, so the patch is gone after an update
# (Cline 4.1.28 → 4.1.30 on 18 Dec 2026). VS Code skips an extension for auto-update when its id is in the list under
# "extensions.donotAutoUpdate" in its state database (what unticking Auto Update on the extension's page writes), or when
# the extension is pinned in extensions.json (shouldAutoUpdateExtension in VS Code's workbench). Freezing sets both.
# VS Code reads them when it starts, so a change counts from its next start; until then it may still update.
CLINE_EXT_ID = "saoudrizwan.claude-dev"
FREEZE_KEY = "extensions.donotAutoUpdate"


def vscode_state_db() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "Code" / "User" / "globalStorage" / "state.vscdb"


def vscode_extensions_json(root=None) -> Path:
    return Path(root or Path.home() / ".vscode" / "extensions") / "extensions.json"


def _cline_entry(entries):
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and str((entry.get("identifier") or {}).get("id", "")).lower() == CLINE_EXT_ID:
            return entry
    return None


def freeze_state(db: Path | None = None, ext_json: Path | None = None) -> dict:
    """{"listed": in VS Code's do-not-update list, "pinned": pinned in extensions.json, "version"}; None where unreadable."""
    import sqlite3
    db, ext_json = db or vscode_state_db(), ext_json or vscode_extensions_json()
    out = {"listed": None, "pinned": None, "version": None}
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute("SELECT value FROM ItemTable WHERE key=?", (FREEZE_KEY,)).fetchone()
        finally:
            con.close()
        ids = json.loads(row[0]) if row and row[0] else []
        out["listed"] = CLINE_EXT_ID in [str(i).lower() for i in ids] if isinstance(ids, list) else False
    except Exception:  # noqa: BLE001 -- no VS Code, or a database it has locked
        pass
    try:
        entry = _cline_entry(read_json(ext_json))
        if entry:
            out["pinned"] = bool((entry.get("metadata") or {}).get("pinned"))
            out["version"] = entry.get("version")
    except (OSError, ValueError):
        pass
    return out


def set_freeze(on: bool, db: Path | None = None, ext_json: Path | None = None) -> list[str]:
    """Freeze (on) or unfreeze Cline's version in VS Code. Both files are backed up first. Returns what was done."""
    import sqlite3
    db, ext_json = db or vscode_state_db(), ext_json or vscode_extensions_json()
    stamp, done = time.strftime("%Y%m%d-%H%M%S"), []
    if not db.exists():
        raise FileNotFoundError(f"VS Code's state database isn't at {db}")
    make_backup(db, stamp)
    con = sqlite3.connect(str(db), timeout=10)
    try:
        row = con.execute("SELECT value FROM ItemTable WHERE key=?", (FREEZE_KEY,)).fetchone()
        try:
            ids = json.loads(row[0]) if row and row[0] else []
        except ValueError:
            ids = []
        ids = [i for i in (ids if isinstance(ids, list) else []) if str(i).lower() != CLINE_EXT_ID]
        if on:
            ids.append(CLINE_EXT_ID)
        con.execute("INSERT OR REPLACE INTO ItemTable (key, value) VALUES (?, ?)", (FREEZE_KEY, json.dumps(ids)))
        con.commit()
    finally:
        con.close()
    done.append(f"{'added Cline to' if on else 'took Cline off'} VS Code's do-not-auto-update list ({db.name})")
    if ext_json.exists():
        entries = read_json(ext_json)
        entry = _cline_entry(entries)
        if entry is not None:
            make_backup(ext_json, stamp)
            entry.setdefault("metadata", {})["pinned"] = bool(on)
            tmp = ext_json.with_name(ext_json.name + ".tmp")
            tmp.write_text(json.dumps(entries, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, ext_json)
            done.append(f"{'pinned' if on else 'unpinned'} Cline {entry.get('version', '')} in extensions.json")
    return done


def patch_settings_path(cline_dir) -> Path:
    return Path(cline_dir).expanduser() / "settings" / PATCH_SETTINGS


def global_settings_path(cline_dir) -> Path:
    """Cline's own global-settings.json: compactionStrategy lives here (its Features page writes it too)."""
    return Path(cline_dir).expanduser() / "settings" / "global-settings.json"


def read_patch_settings(cline_dir) -> dict:
    try:
        data = read_json(patch_settings_path(cline_dir))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def knob_value(key: str, raw):
    """What was typed (a percent or tokens) as the settings file keeps it; None = Cline's own. ValueError when out of range."""
    label, kind, low, high, _own = COMPACT_KNOBS[key]
    text = str(raw if raw is not None else "").replace(",", "").strip().rstrip("%").strip()
    if text.lower() in ("", "default", "cline"):
        return None
    try:
        n = float(text)
    except ValueError:
        raise ValueError(f"{label}: {text!r} isn't a number") from None
    if not low <= n <= high:
        raise ValueError(f"{label}: {low:,} to {high:,}, or empty for Cline's own")
    return round(n / 100, 4) if kind == "pct" else int(n)


def knob_shown(key: str, value) -> str:
    """The value as it is typed: percent for a ratio. "" for Cline's own."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return ""
    return f"{value * 100:g}" if COMPACT_KNOBS[key][1] == "pct" else str(int(value))


def features_now(files: ClineFiles) -> dict:
    """{"subagents", "agent_teams", "auto_compact": bool, "strategy": str, "knobs": {key: value} of the ones set,
    "cache": {key of CACHE_SWITCHES: bool}}."""
    data = read_patch_settings(files.dir)
    comp = data.get("compaction") if isinstance(data.get("compaction"), dict) else {}
    try:
        strategy = read_json(global_settings_path(files.dir)).get("compactionStrategy") or "agentic"
    except Exception:  # noqa: BLE001
        strategy = "agentic"
    return {"subagents": files.state.get("subagentsEnabled") is True, "agent_teams": data.get("agentTeams") is True,
            "auto_compact": files.state.get("useAutoCondense", True) is not False, "strategy": strategy,
            "knobs": {k: v for k, v in comp.items() if k in COMPACT_KNOBS and knob_shown(k, v)},
            "cache": cache_now(data)}


def cache_now(data: dict) -> dict:
    """The cache switches as the patched code reads them: on unless the file says false."""
    cache = data.get("cache") if isinstance(data.get("cache"), dict) else {}
    return {k: cache.get(k) is not False for k in CACHE_SWITCHES}


def describe_features(files: ClineFiles, state: dict | None = None) -> list[str]:
    now, onoff = features_now(files), {True: "on", False: "off"}
    lines = []
    if state is not None:
        if state["patched"] is True:
            lines.append(f"Cline's code       : {state['version']}, patched")
        else:
            lines.append(f"Cline's code       : {state['version'] or 'not found'}, "
                         + ("patched by an older fix_cline_model" if state.get("old") else
                            "partly patched" if state["patched"] is None else "not patched")
                         + (f" (can't be: {state['why']})" if state["why"] else " (Cline patch tab → Apply patches it)"))
    lines += [f"subagents          : {onoff[now['subagents']]}", f"agent teams        : {onoff[now['agent_teams']]}",
              f"auto compact       : {onoff[now['auto_compact']]}", f"how it compacts    : {now['strategy']}"]
    for key, (label, kind, _low, _high, own) in COMPACT_KNOBS.items():
        mine = knob_shown(key, now["knobs"].get(key))
        unit = "%" if kind == "pct" else ""
        lines.append(f"  {label:<46}: " + (f"{mine}{unit}" if mine else "Cline's own" + (f" ({own:,}{unit})" if own else " (none)")))
    lines.append("engine prompt cache:")
    for key, label in CACHE_SWITCHES.items():
        lines.append(f"  {key:<14}: {onoff[now['cache'][key]]}  ({label})")
    return lines


def apply_features(files: ClineFiles, *, subagents=None, agent_teams=None, auto_compact=None, strategy=None, knobs=None,
                   cache=None) -> list[str]:
    """Writes the choices; None (or a key left out of knobs) keeps what is there, a knob of None goes back to Cline's own.
    Subagents and auto compact go into globalState.json (files.save(), with its backups), the strategy into Cline's
    global-settings.json, agent teams, the numbers and the cache switches ({key: bool}) into fix-cline-patches.json.
    Returns what changed, one line each."""
    changes, save = [], False
    if strategy is not None and strategy not in COMPACT_STRATEGIES:
        raise ValueError(f"how it compacts: {' or '.join(COMPACT_STRATEGIES)}")
    knobs, cache = dict(knobs or {}), dict(cache or {})
    for key in knobs:
        if key not in COMPACT_KNOBS:
            raise ValueError(f"no such compaction setting: {key}")
    for key in cache:
        if key not in CACHE_SWITCHES:
            raise ValueError(f"no such cache switch: {key}")
    for key, value, label, default in (("subagentsEnabled", subagents, "subagents", False),
                                       ("useAutoCondense", auto_compact, "auto compact", True)):
        now = files.state.get(key, default) is True
        if value is not None and now != bool(value):
            files.state[key] = bool(value)
            changes.append(f"{label}: {'on' if now else 'off'} -> {'on' if value else 'off'}")
            save = True
    if strategy is not None:
        path = global_settings_path(files.dir)
        data = read_json(path) if path.exists() else {}
        if not isinstance(data, dict):
            raise ValueError(f"{path.name} is not a {{ }} file, so it was left alone")
        now = data.get("compactionStrategy") or "agentic"
        if now != strategy:
            if path.exists():
                make_backup(path, dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
            data["compactionStrategy"] = strategy
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, data)
            changes.append(f"how it compacts: {now} -> {strategy}")
    if agent_teams is not None or knobs or cache:
        data = read_patch_settings(files.dir)
        before = json.dumps(data, sort_keys=True)
        comp = dict(data["compaction"]) if isinstance(data.get("compaction"), dict) else {}
        if agent_teams is not None and (data.get("agentTeams") is True) != bool(agent_teams):
            changes.append(f"agent teams: {'on' if data.get('agentTeams') is True else 'off'} -> {'on' if agent_teams else 'off'}")
            data["agentTeams"] = bool(agent_teams)
        for key, value in knobs.items():
            old = comp.get(key)
            if value is None:
                comp.pop(key, None)
            else:
                comp[key] = value
            if comp.get(key) != old:
                unit = "%" if COMPACT_KNOBS[key][1] == "pct" else ""
                changes.append(f"{COMPACT_KNOBS[key][0]}: {(knob_shown(key, old) + unit) if knob_shown(key, old) else 'Cline' + chr(39) + 's own'}"
                               f" -> {(knob_shown(key, value) + unit) if value is not None else 'Cline' + chr(39) + 's own'}")
        if comp:
            data["compaction"] = comp
        else:
            data.pop("compaction", None)
        was = cache_now(data)
        for key, value in cache.items():
            if value is not None and was[key] != bool(value):
                data["cache"] = {**(data.get("cache") if isinstance(data.get("cache"), dict) else {}), key: bool(value)}
                changes.append(f"{key}: {'on' if was[key] else 'off'} -> {'on' if value else 'off'}")
        if json.dumps(data, sort_keys=True) != before:
            path = patch_settings_path(files.dir)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, data)
    if save:
        files.save()
    return changes



def _js_template(js: str, start: int) -> str:
    """The text of the JavaScript template literal whose opening ` is at start. PatchError when it holds ${…} code."""
    out, j = [], start + 1
    esc = {"n": "\n", "t": "\t", "r": "\r", "`": "`", "\\": "\\", "$": "$", "'": "'", '"': '"', "{": "{", "}": "}"}
    while j < len(js):
        c = js[j]
        if c == "\\":
            nxt = js[j + 1]
            if nxt == "u" and js[j + 2:j + 6].isalnum():
                out.append(chr(int(js[j + 2:j + 6], 16)))
                j += 6
                continue
            out.append(esc.get(nxt, nxt))
            j += 2
            continue
        if c == "`":
            return "".join(out)
        if c == "$" and js[j + 1:j + 2] == "{":
            raise PatchError("the template holds code")
        out.append(c)
        j += 1
    raise PatchError("the template doesn't end")


def cline_prompt_parts(ext: Path) -> dict:
    """Cline's own system prompt texts, from its original extension.js: {"act": the template a custom prompt replaces,
    "modes": the Plan / Act section, "plan": the plan rules}. PatchError when they aren't found."""
    path = ext / "dist" / "extension.js"
    orig = path.with_name(path.name + PATCH_ORIG)
    js = _read_text(orig if orig.exists() else path)
    name = r"[\w$]+"
    wn = _once(rf'function {name}\(({name})\)\{{let\{{ide:{name}="Terminal Shell",mode:({name}),', js, "the system prompt")
    tpl = _once(rf'let {name}={re.escape(wn.group(2))}==="yolo"\?({name})\.YOLO:\1\.ACT', js, "the system prompt's template",
                wn.end(), wn.end() + 1500)
    body = js[wn.end():wn.end() + 1500]
    modes = re.search(rf'\[{name},{re.escape(wn.group(2))}==="yolo"\?void 0:({name}),', body)
    plan = re.search(rf'{re.escape(wn.group(2))}==="plan"\?{name}\?{name}:({name}):void 0', body)
    act = _once(rf'{re.escape(tpl.group(1))}=\{{ACT:({name}),YOLO:', js, "Cline's templates").group(1)

    def text(var):
        m = _once(rf'(?<![\w$.]){re.escape(var)}=`', js, f"the text {var}")
        return _js_template(js, m.end() - 1)

    def resolved(var):                          # a text made of another (`${a}\n\nmore`): the parts put together
        m = _once(rf'(?<![\w$.]){re.escape(var)}=`', js, f"the text {var}")
        raw = js[m.end():js.index("`", m.end())]
        return re.sub(r"\$\{([\w$]+)\}", lambda g: text(g.group(1)), raw.replace("\\n", "\n"))

    return {"act": text(act), "modes": text(modes.group(1)) if modes else "", "plan": resolved(plan.group(1)) if plan else ""}


def prompt_path(cline_dir) -> Path:
    return Path(cline_dir).expanduser() / "settings" / PROMPT_FILE


def custom_prompt(cline_dir) -> str | None:
    """Your own system prompt as the patched Cline reads it; None when there is none (Cline's own is used)."""
    try:
        text = prompt_path(cline_dir).read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    except OSError:
        return None
    return text if text.strip() else None


def prompt_warnings(text: str) -> list[str]:
    """What a system prompt template is missing, or holds twice (Cline fills each placeholder once)."""
    out = []
    if "{{CLINE_RULES}}" not in text:
        out.append("{{CLINE_RULES}} is missing: the Plan / Act rules and your rules files (.clinerules, AGENTS.md) are left out")
    if "{{CURRENT_DATE}}" not in text:
        out.append("{{CURRENT_DATE}} is missing: the model isn't told where the date is")
    for ph in PROMPT_PLACEHOLDERS:
        if text.count(ph) > 1:
            out.append(f"{ph} is there {text.count(ph)} times: Cline fills only the first")
    return out


def set_custom_prompt(cline_dir, text: str | None) -> str:
    """Writes your own system prompt (None or blank: back to Cline's own). The old file is kept as a backup. Returns what was done."""
    path = prompt_path(cline_dir)
    now = custom_prompt(cline_dir)
    new = text.replace("\r\n", "\n") if text and text.strip() else None
    if new == now:
        return "system prompt: unchanged"
    if path.exists():
        make_backup(path, dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    if new is None:
        path.unlink(missing_ok=True)
        return "system prompt: back to Cline's own"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(new)
    return f"system prompt: yours ({len(new):,} characters, {path})"


def prompt_preview(ext: Path, cline_dir, cwd: str = "C:/path/to/workspace", mode: str = "act", template: str | None = None,
                   parts: dict | None = None) -> str:
    """The system prompt as the patched Cline sends it for an OpenAI Compatible task in VS Code (your rules files, which
    come after the Plan / Act rules, aren't read here). template: this text instead of the saved one; parts: Cline's texts
    when already read. PatchError when Cline's texts aren't found."""
    parts = parts or cline_prompt_parts(ext)
    stable = cache_now(read_patch_settings(cline_dir))["stablePrompt"]
    template = (template if template and template.strip() else None) or custom_prompt(cline_dir) or parts["act"]
    template = template.replace("\r\n", "\n")
    rules = "\n\n".join(x for x in (parts["modes"], "" if stable or mode != "plan" else parts["plan"]) if x)
    for ph, value in (("{{PLATFORM_NAME}}", sys.platform), ("{{CWD}}", cwd),
                      ("{{CURRENT_DATE}}", DATE_WHERE if stable else dt.date.today().strftime("%m/%d/%Y")),
                      ("{{IDE_NAME}}", "VS Code"), ("{{CLINE_METADATA}}", ""), ("{{CLINE_RULES}}", rules)):
        template = template.replace(ph, value, 1)
    text = template.strip()
    if stable and parts["plan"]:
        text += "\n\n" + parts["plan"].replace("You are in Plan mode.", PLAN_RULES_WHEN)
    return text

# ── the change ───────────────────────────────────────────────────────────
def apply_choice(files: ClineFiles, provider: str, model: str, *, window=None, vision=None,
                 modes=("plan", "act"), gateway_root=None, activate=False, thinking=None,
                 generic=True, max_out=None) -> list[str]:
    """Write the choice into the loaded files (in memory). Returns what changed, one line each.
    Call files.save() to back up and write them."""
    if provider not in PROVIDERS:
        raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
    model = (model or "").strip()
    if not model:
        raise ValueError("no model chosen")
    st, pv, md = files.state, files.providers, files.models
    changes = []

    def put(container, key, value, label):
        if container.get(key) != value:
            changes.append(f"{label}: {container.get(key, '<unset>')} -> {value}")
            container[key] = value

    # the model Cline really calls (legacy keys) and the generic fallback
    for key in legacy_model_keys(provider, modes):
        put(st, key, model, key)
    if generic:
        for m in modes:
            put(st, f"{m}ModeApiModelId", model, f"{m}ModeApiModelId")

    base = provider_base_url(provider, gateway_root) if gateway_root else base_url_for(provider, st, pv)
    if gateway_root:
        put(st, PROVIDER_BASE_URL_KEY[provider], base, PROVIDER_BASE_URL_KEY[provider])

    if activate:
        for m in modes:
            put(st, f"{m}ModeApiProvider", LEGACY_PROVIDER_ID[provider], f"{m}ModeApiProvider")
        put(pv, "lastUsedProvider", provider, "providers.json lastUsedProvider")

    # the settings page's copy (providers.json)
    entry = pv.setdefault("providers", {}).setdefault(provider, {})
    settings = entry.get("settings")
    if not isinstance(settings, dict):
        settings = entry["settings"] = {}
    before = json.dumps(settings, sort_keys=True)
    put(settings, "provider", provider, f"providers.json {provider}.provider")
    put(settings, "model", model, f"providers.json {provider}.model")
    if base:
        put(settings, "baseUrl", base, f"providers.json {provider}.baseUrl")
    if thinking and thinking in THINKING_CHOICES:
        old = settings.get("reasoning") if isinstance(settings.get("reasoning"), dict) else {}
        new = {k: v for k, v in old.items() if k not in (("enabled", "effort", "budgetTokens") if thinking == "default" else ("enabled", "effort"))}
        if thinking == "off":
            new["enabled"] = False
        elif thinking != "default":
            new["enabled"] = True
            new["effort"] = thinking
        if new != old:
            changes.append(f"providers.json {provider}.reasoning: {current_thinking(files, provider)} -> {thinking}")
            if new:
                settings["reasoning"] = new
            else:
                settings.pop("reasoning", None)
        if thinking in ("low", "medium", "high", "xhigh"):
            for m in modes:
                put(st, f"{m}ModeReasoningEffort", thinking, f"{m}ModeReasoningEffort")
    if json.dumps(settings, sort_keys=True) != before:
        entry["updatedAt"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    # the model's record (models.json): window, vision, and what the chat engine may use
    pentry = md.setdefault("providers", {}).setdefault(provider, {})
    pinfo = pentry.get("provider")
    if not isinstance(pinfo, dict):
        pinfo = pentry["provider"] = {"name": PROVIDERS[provider]}
    if base:
        # models.json keeps the OpenAI-style address (with /v1) for both providers
        api = server_root(base) + "/v1"
        put(pinfo, "baseUrl", api, f"models.json {provider}.provider.baseUrl")
        if "modelsSourceUrl" in pinfo:
            put(pinfo, "modelsSourceUrl", api + "/models", f"models.json {provider}.provider.modelsSourceUrl")
    put(pinfo, "defaultModelId", model, f"models.json {provider}.defaultModelId")
    record = pentry.setdefault("models", {}).setdefault(model, {"id": model, "name": model})
    if window:
        for field in ("contextWindow", "maxInputTokens"):
            put(record, field, int(window), f"models.json {provider}.{model}.{field}")
        legacy = LEGACY_CONTEXT_KEY.get(provider)
        if legacy:
            put(st, legacy, str(int(window)), legacy)
    if provider == "openai-compatible":
        caps = list(record.get("capabilities") or ["streaming", "tools"])
        for c in ("streaming", "tools", "prompt-cache"):   # llama.cpp-based servers keep the prompt cached
            if c not in caps:
                caps.append(c)
        if vision is True and "images" not in caps:
            caps.append("images")
        if vision is False and "images" in caps:
            caps.remove("images")
        put(record, "capabilities", caps, f"models.json {provider}.{model}.capabilities")
        if max_out:
            put(record, "maxTokens", int(max_out), f"models.json {provider}.{model}.maxTokens")
        # The settings page's "model info" for OpenAI Compatible (globalState), kept in step.
        for m in modes:
            info = st.get(f"{m}ModeOpenAiModelInfo")
            info = dict(info) if isinstance(info, dict) else {}
            new_info = dict(info)
            if window:
                new_info["contextWindow"] = int(window)
            if vision is not None:
                new_info["supportsImages"] = bool(vision)
            if max_out:
                # Cline sends this as max_tokens: at 4096 a long file write is cut off mid-call.
                new_info["maxTokens"] = int(max_out)
            new_info["supportsPromptCache"] = True
            if new_info != info:
                changes.append(f"{m}ModeOpenAiModelInfo: context {info.get('contextWindow', '<unset>')} -> "
                               f"{new_info.get('contextWindow', '<unset>')}, images {info.get('supportsImages', '<unset>')} -> "
                               f"{new_info.get('supportsImages', '<unset>')}, max output {info.get('maxTokens', '<unset>')} -> "
                               f"{new_info.get('maxTokens', '<unset>')}, prompt cache {info.get('supportsPromptCache', '<unset>')}"
                               " -> True")
                st[f"{m}ModeOpenAiModelInfo"] = new_info
    else:
        if vision is not None:
            put(record, "supportsVision", bool(vision), f"models.json {provider}.{model}.supportsVision")
        # Cline offers a thinking choice only for a model marked as reasoning (LM Studio's records say false).
        put(record, "supportsReasoning", True, f"models.json {provider}.{model}.supportsReasoning")
    return changes


# ── the window ───────────────────────────────────────────────────────────
GREY, GREEN, AMBER, RED = "#666666", "#1b6e20", "#9a6700", "#b00020"


def frozen_word(f) -> str:
    """frozen, partly frozen, not frozen or unknown, from freeze_state()."""
    marks = [v for v in ((f or {}).get("listed"), (f or {}).get("pinned")) if v is not None]
    if not marks:
        return "unknown"
    return "frozen" if all(marks) and len(marks) == 2 else "partly frozen" if any(marks) else "not frozen"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Cline and VS Code setup")
        self.minsize(720, 560)
        self.code = VSCode()
        self.models = []
        self.files = None

        self.cline_dir = tk.StringVar(value=str(default_cline_dir()))
        self.provider = tk.StringVar(value="openai-compatible")
        self.gateway = tk.StringVar(value=DEFAULT_GATEWAY)
        self.key = tk.StringVar()
        self.context = tk.StringVar()
        self.max_out = tk.StringVar(value=str(DEFAULT_MAX_OUT))   # OpenAI Compatible only; empty leaves it
        self.vision = tk.StringVar(value="as reported")
        self.thinking = tk.StringVar(value="default")   # "default": send nothing, the model decides
        self.mode = tk.StringVar(value="both")
        self.activate = tk.BooleanVar(value=True)
        self.terminal = tk.StringVar(value=TERMINALS["powershell-7"])
        self.levels = {"labels": {c: c for c in THINKING_CHOICES}}
        self.asked = ""
        self.problems = []      # what an Apply could not do; it never stops the rest

        pad = {"padx": 8, "pady": 4}
        self.geometry(f"940x{min(860, self.winfo_screenheight() - 80)}")
        # At the top, always: which Cline, patched or not, frozen or not. Below: one tab per job, and the log.
        head = ttk.Frame(self)
        head.pack(fill="x", padx=10, pady=(8, 2))
        self.head = ttk.Label(head, text="looking at Cline …", font=("Segoe UI", 10, "bold"))
        self.head.pack(side="left")
        ttk.Button(head, text="Refresh", command=self.refresh).pack(side="right")
        self.code_note = ttk.Label(head, text="", foreground=GREY)
        self.code_note.pack(side="right", padx=10)
        panes = ttk.PanedWindow(self, orient="vertical")
        panes.pack(fill="both", expand=True, padx=8, pady=(2, 8))
        self.tabs = ttk.Notebook(panes)
        panes.add(self.tabs, weight=5)
        logbox = ttk.LabelFrame(panes, text="What was done")
        panes.add(logbox, weight=1)
        self.log = tk.Text(logbox, height=7, wrap="word", font=("Consolas", 9))
        bar = ttk.Scrollbar(logbox, command=self.log.yview)
        self.log.config(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)

        cline = ttk.Frame(self.tabs)
        self.tabs.add(cline, text="Model")
        top = ttk.Frame(cline)
        top.pack(fill="x", **pad)
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="Cline settings folder").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.cline_dir).grid(row=0, column=1, columnspan=3, sticky="ew")

        ttk.Label(top, text="Provider").grid(row=1, column=0, sticky="w")
        pf = ttk.Frame(top)
        pf.grid(row=1, column=1, columnspan=3, sticky="w")
        for pid, label in PROVIDERS.items():
            ttk.Radiobutton(pf, text=label, value=pid, variable=self.provider,
                            command=self.show_current).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(pf, text="make it the provider Cline uses", variable=self.activate).pack(side="left")

        ttk.Label(top, text="Server").grid(row=2, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.gateway).grid(row=2, column=1, sticky="ew")
        ttk.Label(top, text="Access key").grid(row=2, column=2, sticky="e")
        ttk.Entry(top, textvariable=self.key, show="•", width=18).grid(row=2, column=3, sticky="w")

        bar = ttk.Frame(cline)
        bar.pack(fill="x", **pad)
        ttk.Button(bar, text="Load models", command=self.load_models).pack(side="left")
        ttk.Label(bar, text="  (the access key is only used to list models, and is not saved)").pack(side="left")

        lf = ttk.LabelFrame(cline, text="Server models")
        lf.pack(fill="both", expand=True, **pad)
        cols = ("model", "context", "vision", "state")
        self.table = ttk.Treeview(lf, columns=cols, show="headings", height=8, selectmode="browse")
        for c, w in zip(cols, (330, 110, 70, 90)):
            self.table.heading(c, text=c.title())
            self.table.column(c, width=w, anchor="w" if c == "model" else "center")
        self.table.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(lf, orient="vertical", command=self.table.yview)
        sb.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=sb.set)
        self.table.bind("<<TreeviewSelect>>", self.on_pick)

        opts = ttk.Frame(cline)
        opts.pack(fill="x", **pad)
        ttk.Label(opts, text="Context window").pack(side="left")
        ttk.Entry(opts, textvariable=self.context, width=10).pack(side="left", padx=(4, 16))
        ttk.Label(opts, text="Max output").pack(side="left")
        ttk.Entry(opts, textvariable=self.max_out, width=8).pack(side="left", padx=(4, 16))
        ttk.Label(opts, text="Vision").pack(side="left")
        ttk.Combobox(opts, textvariable=self.vision, width=11, state="readonly",
                     values=("as reported", "yes", "no")).pack(side="left", padx=(4, 16))
        ttk.Label(opts, text="Thinking").pack(side="left")
        self.think_box = ttk.Combobox(opts, textvariable=self.thinking, width=17, state="readonly",
                                      values=("keep",) + THINKING_CHOICES)
        self.think_box.pack(side="left", padx=(4, 16))
        ttk.Label(opts, text="Modes").pack(side="left")
        ttk.Combobox(opts, textvariable=self.mode, width=6, state="readonly",
                     values=("both", "act", "plan")).pack(side="left", padx=4)

        term = ttk.Frame(cline)
        term.pack(fill="x", **pad)
        ttk.Label(term, text="Terminal").pack(side="left")
        self.term_box = ttk.Combobox(term, textvariable=self.terminal, width=26, state="readonly",
                                     values=("keep",) + tuple(TERMINALS.values()))
        self.term_box.pack(side="left", padx=(4, 8))
        self.term_box.bind("<<ComboboxSelected>>", lambda _e: self.show_terminal())
        self.term_note = ttk.Label(term, text="")
        self.term_note.pack(side="left")

        self.think_note = ttk.Label(cline, text="", wraplength=700, justify="left")
        self.think_note.pack(fill="x", **pad)

        acts = ttk.Frame(cline)
        acts.pack(fill="x", **pad)
        ttk.Button(acts, text="Apply to Cline", command=self.apply).pack(side="left")
        ttk.Button(acts, text="Show current", command=self.show_current).pack(side="left", padx=6)
        ttk.Button(acts, text="Undo last Cline apply", command=self.revert).pack(side="left")

        # The other tabs are made when first opened: each reads files (Cline's code is 25 MB), and one that can't
        # open says why in its place without keeping the rest from working.
        self.pages, self.waiting = {}, {}
        for title, page in (("Cline patch", PatchTab), ("System prompt", PromptTab), ("VS Code", DebloatTab)):
            holder = ttk.Frame(self.tabs)
            self.tabs.add(holder, text=title)
            self.waiting[str(holder)] = (page, holder)
        self.tabs.bind("<<NotebookTabChanged>>", self.on_tab)
        self.after(50, self.startup)

    # ── helpers ──────────────────────────────────────────────────────
    def say(self, text: str = "", clear: bool = False):
        if clear:
            self.log.delete("1.0", "end")
        self.log.insert("end", text + "\n")
        self.log.see("end")

    def modes(self):
        return ["plan", "act"] if self.mode.get() == "both" else [self.mode.get()]

    def read_files(self):
        try:
            self.files = ClineFiles(Path(self.cline_dir.get()))
            return True
        except FileNotFoundError as exc:
            self.say(str(exc), clear=True)
            self.files = None
            return False
        except Exception as exc:  # noqa: BLE001
            self.say(f"could not read Cline's settings: {exc}", clear=True)
            self.files = None
            return False

    def show_code(self):
        """How much of VS Code's bloat is off. Never in the way of the Cline part."""
        try:
            left = self.code.state()
            off = sum(1 for n in left.values() if not n)
            self.code_note.config(text=f"VS Code: {off} of {len(left)} debloat options off")
        except Exception as exc:  # noqa: BLE001
            self.code_note.config(text=str(exc)[:110])

    def on_tab(self, _event=None):
        key = self.tabs.select()
        if key in self.waiting:
            self.build(*self.waiting.pop(key))

    def build(self, page, holder):
        for child in holder.winfo_children():
            child.destroy()
        try:
            self.pages[page] = page(holder, self)
            self.pages[page].pack(fill="both", expand=True)
        except Exception as exc:  # noqa: BLE001
            self.pages.pop(page, None)
            for child in holder.winfo_children():
                child.destroy()
            box = ttk.Frame(holder)
            box.pack(fill="both", expand=True, padx=20, pady=20)
            ttk.Label(box, text=f"This tab can't open: {exc}", wraplength=760, justify="left").pack(anchor="w")
            ttk.Button(box, text="Try again", command=lambda: self.build(page, holder)).pack(anchor="w", pady=10)

    def refresh(self):
        """The line at the top: Cline's version, its patch, its update freeze (read off the window's thread)."""
        self.show_code()
        results = queue.Queue()

        def work():
            try:
                results.put((patch_state(cline_extension_dir()), freeze_state(), None))
            except Exception as exc:  # noqa: BLE001
                results.put((None, None, exc))

        def poll():
            try:
                state, frozen, error = results.get_nowait()
            except queue.Empty:
                self.after(150, poll)
                return
            self.show_head(state, frozen, error)

        threading.Thread(target=work, daemon=True).start()
        self.after(150, poll)

    def show_head(self, state, frozen, error):
        if error or not state or not state.get("dir"):
            self.head.config(text=f"Cline: {error or 'not installed in VS Code'}", foreground=RED)
            return
        patched = state["patched"] is True
        text = f"Cline {state['version'] or '?'}: " + (
            "patched" if patched else "an older patch" if state.get("old") else
            "can't be patched" if state["why"] else "NOT patched (Cline patch tab)")
        f = frozen_word(frozen)
        text += f"  ·  updates {f}"
        self.head.config(text=text, foreground=GREEN if patched and f == "frozen" else AMBER if patched else RED)
        page = self.pages.get(PatchTab)
        if page:
            page.show_freeze(frozen)

    def startup(self):
        self.refresh()
        if not self.read_files():
            return
        cur = self.files.current_provider()
        if cur in PROVIDERS:
            self.provider.set(cur)
        self.gateway.set(gateway_root_guess(self.files))
        self.show_current()
        self.show_terminal()
        self.load_models()

    def terminal_id(self):
        """The Cline id of the choice, or None for keep."""
        return next((k for k, v in TERMINALS.items() if v == self.terminal.get()), None)

    def show_terminal(self):
        t = self.terminal_id()
        if t is None:
            self.term_note.config(text="")
            return
        path, why = terminal_path(t)
        self.term_note.config(text=path if path else why + (": Apply installs it" if t in WINGET else ""))

    def show_current(self):
        if not self.read_files():
            return
        p = self.provider.get()
        self.say("\n".join(describe(self.files, p, self.modes())), clear=True)
        for line in mismatches(self.files, p, self.modes()):
            self.say("  ! " + line)

    # ── models ───────────────────────────────────────────────────────
    def load_models(self):
        root = self.gateway.get().strip()
        key = self.key.get().strip()
        self.say(f"\nloading models from {root} …")

        results = queue.Queue()

        def work():  # never touches the window: tkinter is not thread-safe
            try:
                results.put((fetch_models(root, key=key)[1], None))
            except Exception as exc:  # noqa: BLE001
                results.put(([], exc))

        def poll():
            try:
                models, error = results.get_nowait()
            except queue.Empty:
                self.after(100, poll)
                return
            self.fill_models(models, error)

        threading.Thread(target=work, daemon=True).start()
        self.after(100, poll)

    def fill_models(self, models, error):
        self.table.delete(*self.table.get_children())
        self.models = models
        if error:
            self.say(f"could not list models: {error}")
            return
        chosen = ""
        if self.files:
            p = self.provider.get()
            chosen = (self.files.state.get(legacy_model_keys(p, ["act"])[0])
                      or provider_settings(self.files.providers, p).get("model") or "")
        for m in models:
            iid = self.table.insert("", "end", values=(
                m["id"], f"{m['context']:,}" if m.get("context") else "?",
                {True: "yes", False: "no"}.get(m.get("vision"), "?"), m.get("state") or ""))
            if m["id"] == chosen:
                self.table.selection_set(iid)
                self.table.see(iid)
        self.say(f"{len(models)} model(s) listed.")

    def picked(self):
        sel = self.table.selection()
        if not sel:
            return None
        mid = self.table.item(sel[0], "values")[0]
        return next((m for m in self.models if m["id"] == mid), None)

    def on_pick(self, _event=None):
        m = self.picked()
        if m:
            self.context.set(str(m["context"]) if m.get("context") else "")
            self.ask_levels(m)

    def thinking_id(self):
        """The level behind the shown text ("high (= xhigh)" -> "high"), or "keep"."""
        shown = self.thinking.get()
        return next((k for k, v in self.levels["labels"].items() if v == shown), shown.split(" ")[0])

    def ask_levels(self, m):
        """Which thinking levels this model has, asked from its server without running the model."""
        self.asked = m["id"]
        self.think_note.config(text="asking the server which thinking levels this model has …")
        results = queue.Queue()

        def work():
            try:
                results.put(model_levels(m))
            except Exception as exc:  # noqa: BLE001
                results.put({"choices": list(THINKING_CHOICES), "labels": {c: c for c in THINKING_CHOICES}, "known": False,
                             "note": f"could not ask the server: {exc}"})

        def poll():
            try:
                got = results.get_nowait()
            except queue.Empty:
                self.after(100, poll)
                return
            if self.asked == m["id"]:
                self.show_levels(got)

        threading.Thread(target=work, daemon=True).start()
        self.after(100, poll)

    def show_levels(self, got):
        now = self.thinking_id()
        self.levels = got
        self.think_box.config(values=["keep"] + [got["labels"][c] for c in got["choices"]])
        if now != "keep":
            self.thinking.set(got["labels"][now] if now in got["choices"] else got["labels"]["default"])
        self.think_note.config(text="Thinking: " + got["note"])

    # ── actions ──────────────────────────────────────────────────────
    def apply(self):
        """Installs what the terminal needs first (with the user's yes), then writes."""
        t = self.terminal_id()
        self.problems = []
        if t is None or terminal_path(t)[0] or not install_command(t):
            self.write()
            return
        why = terminal_path(t)[1]
        name, wid = WINGET[t]
        if not messagebox.askyesno("Cline model setup", f"{why}.\n\nInstall {name} now with winget ({wid})? It accepts its licence for you "
                                                        "and opens its own window.\n\nNo = keep the terminal Cline has."):
            self.terminal.set("keep")
            self.show_terminal()
            self.write()
            return
        self.say(f"\ninstalling {name} …")
        results = queue.Queue()

        def work():
            try:
                results.put(install_terminal(t))
            except Exception as exc:  # noqa: BLE001
                results.put((False, str(exc)))

        threading.Thread(target=work, daemon=True).start()

        def poll():
            try:
                ok, words = results.get_nowait()
            except queue.Empty:
                self.after(300, poll)
                return
            self.say(words)
            self.show_terminal()
            if not ok:                      # the rest is still written, with the terminal Cline has
                self.problems.append(f"{name}: {words}. Cline keeps its terminal.")
                self.terminal.set("keep")
            self.write()

        self.after(300, poll)

    def write(self):
        m = self.picked()
        if not m:
            messagebox.showinfo("Cline model setup", "Pick a model first (Load models fills the list).")
            return
        raw = self.context.get().replace(",", "").strip()
        if raw and not raw.isdigit():
            messagebox.showerror("Cline model setup", "The context window must be a number of tokens.")
            return
        out_raw = self.max_out.get().replace(",", "").strip()
        if out_raw and not out_raw.isdigit():
            messagebox.showerror("Cline model setup", "Max output must be a number of tokens.")
            return
        if not self.read_files():
            return
        vision = {"yes": True, "no": False}.get(self.vision.get(), m.get("vision"))
        thinking = None if self.thinking_id() == "keep" else self.thinking_id()
        p = self.provider.get()
        try:
            changes = apply_choice(self.files, p, m["id"], window=int(raw) if raw else None,
                                        vision=vision, modes=self.modes(), gateway_root=self.gateway.get(),
                                        activate=self.activate.get(), thinking=thinking,
                                        max_out=int(out_raw) if out_raw else None)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Cline model setup", str(exc))
            return
        try:
            t = self.terminal_id()
            if t:
                path, why = terminal_path(t)
                if path:
                    changes += set_terminal(self.files, t)
                else:
                    self.problems.append(f"{why}. Cline keeps its terminal.")
        except Exception as exc:  # noqa: BLE001
            self.problems.append(f"the terminal was left as it is: {exc}")
        if not changes:
            self.say("\nnothing to change: Cline already has these settings.")
            self.say_problems("Nothing else had to change.")
            return
        try:
            backups = self.files.save()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Cline model setup", f"could not write: {exc}")
            return
        self.say(f"\napplied ({PROVIDERS[p]}, {m['id']}):", clear=True)
        for line in changes:
            self.say("  " + line)
        self.say(f"backups: {len(backups)} file(s), '.bak-' next to each (Undo last Cline apply restores them)")
        restart = after_write(bool(vscode_running()), cline_live())
        self.say(restart)
        if not self.say_problems(f"Everything else was saved. {restart}"):
            messagebox.showinfo("Cline model setup", f"Saved.\n\n{restart}")

    def say_problems(self, rest: str) -> bool:
        """What could not be done (the terminal), after the rest was written. True when there was something to say."""
        if not self.problems:
            return False
        for line in self.problems:
            self.say("  ! " + line)
        messagebox.showwarning("Cline model setup", "\n\n".join(self.problems) + "\n\n" + rest)
        return True

    def revert(self):
        if not messagebox.askyesno("Cline model setup", "Put back the newest backup of Cline's settings files?"):
            return
        done = revert_latest(Path(self.cline_dir.get()))
        self.say("\n".join(done) if done else "no backups found", clear=True)


class Scrolled(ttk.Frame):
    """A tab whose content (self.body) scrolls when it is taller than the window; the wheel scrolls it under the mouse."""

    def __init__(self, master):
        super().__init__(master)
        self.canvas = tk.Canvas(self, highlightthickness=0, background=ttk.Style().lookup("TFrame", "background") or None)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(self.canvas)
        inside = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(inside, width=e.width))
        if not Scrolled._wheel_on:            # one handler for every scrolling tab: it scrolls the one under the mouse
            self.bind_all("<MouseWheel>", Scrolled._wheel)
            Scrolled._wheel_on = True

    _wheel_on = False

    @staticmethod
    def _wheel(e):
        try:
            w = e.widget.winfo_containing(e.x_root, e.y_root)
        except Exception:  # noqa: BLE001 -- a combobox's list and the like
            return
        while w is not None and not isinstance(w, Scrolled):
            w = w.master
        if w is not None and w.canvas.yview() != (0.0, 1.0):
            w.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def into_view(self, row):
        """Keyboard users: the box with the focus is scrolled into the tab."""
        self.update_idletasks()
        top, whole = row.winfo_rooty() - self.body.winfo_rooty(), max(1, self.body.winfo_height())
        first, last = self.canvas.yview()
        if top < first * whole or top + row.winfo_height() > last * whole:
            self.canvas.yview_moveto(max(0, (top - 40) / whole))


class PatchTab(Scrolled):
    """Cline's code: patch it or put its own back, freeze its version, and the settings the patch reads. Apply patches Cline
    first when it isn't (in the background: its code is 25 MB), then writes the choices. Once patched, Cline takes every
    change in while it runs."""

    def __init__(self, master, app: App):
        if not app.read_files():
            raise ValueError("Cline's settings can't be read (see the Model tab)")
        super().__init__(master)
        self.app, self.ext, self.state = app, cline_extension_dir(), None
        now = features_now(app.files)
        self.subagents = tk.BooleanVar(value=now["subagents"])
        self.teams = tk.BooleanVar(value=now["agent_teams"])
        self.auto = tk.BooleanVar(value=now["auto_compact"])
        self.strategy = tk.StringVar(value=now["strategy"])
        self.knobs = {k: tk.StringVar(value=knob_shown(k, now["knobs"].get(k))) for k in COMPACT_KNOBS}
        self.cache = {k: tk.BooleanVar(value=now["cache"][k]) for k in CACHE_SWITCHES}
        pad, b, wrap = {"padx": 10, "pady": 5}, self.body, 780

        code = ttk.LabelFrame(b, text="Cline's code")
        code.pack(fill="x", **pad)
        self.status = ttk.Label(code, text="looking at Cline's code …", wraplength=wrap, justify="left")
        self.status.pack(fill="x", padx=6, pady=(4, 2))
        row = ttk.Frame(code)
        row.pack(fill="x", padx=6, pady=(2, 6))
        self.apply_button = ttk.Button(row, text="Apply", command=self.apply)
        self.apply_button.pack(side="left")
        self.undo_button = ttk.Button(row, text="Undo patch", command=self.undo)
        self.undo_button.pack(side="left", padx=8)
        ttk.Label(row, foreground=GREY, text="Apply writes the settings below, and patches Cline first when it isn't.").pack(side="left", padx=6)

        up = ttk.LabelFrame(b, text="Cline updates")
        up.pack(fill="x", **pad)
        self.freeze_note = ttk.Label(up, text="…", wraplength=wrap, justify="left")
        self.freeze_note.pack(fill="x", padx=6, pady=(4, 2))
        row = ttk.Frame(up)
        row.pack(fill="x", padx=6, pady=(2, 2))
        self.freeze_button = ttk.Button(row, text="Freeze Cline at this version", command=lambda: self.freeze(True))
        self.freeze_button.pack(side="left")
        self.thaw_button = ttk.Button(row, text="Let Cline update", command=lambda: self.freeze(False))
        self.thaw_button.pack(side="left", padx=8)
        ttk.Label(up, foreground=GREY, wraplength=wrap, justify="left", text=(
            "An update installs a new Cline beside the old one, without the patch. Frozen, VS Code leaves Cline as it is. "
            "To take an update: Let Cline update, update it in VS Code's Extensions view, Apply here, then freeze it again.")
                  ).pack(fill="x", padx=6, pady=(0, 6))

        sw = ttk.LabelFrame(b, text="Switches")
        sw.pack(fill="x", **pad)
        ttk.Checkbutton(sw, text="Subagents: Cline may hand a side task to a helper agent with the same model, and waits for its answer",
                        variable=self.subagents).pack(anchor="w", padx=6, pady=1)
        ttk.Checkbutton(sw, text="Agent teams (experimental: the chat panel may not show the teammates)",
                        variable=self.teams).pack(anchor="w", padx=6, pady=1)
        ttk.Checkbutton(sw, text="Auto compact", variable=self.auto).pack(anchor="w", padx=6, pady=1)
        row = ttk.Frame(sw)
        row.pack(anchor="w", padx=6, pady=(2, 6))
        ttk.Label(row, text="How it compacts").pack(side="left")
        ttk.Combobox(row, textvariable=self.strategy, values=COMPACT_STRATEGIES, state="readonly", width=9).pack(side="left", padx=6)
        ttk.Label(row, text="agentic: the model summarises the older part; basic: older messages are dropped",
                  foreground=GREY).pack(side="left")

        nf = ttk.LabelFrame(b, text="Compaction (empty = Cline's own)")
        nf.pack(fill="x", **pad)
        for i, (key, (label, _kind, low, high, own)) in enumerate(COMPACT_KNOBS.items()):
            ttk.Label(nf, text=label).grid(row=i, column=0, sticky="w", padx=6, pady=1)
            ttk.Entry(nf, textvariable=self.knobs[key], width=10).grid(row=i, column=1, sticky="w")
            ttk.Label(nf, text=f"{low:,} to {high:,}; Cline's own: " + (f"{own:,}" if own else "none, so auto compact doesn't run"),
                      foreground=GREY).grid(row=i, column=2, sticky="w", padx=6)

        cf = ttk.LabelFrame(b, text="Fixes in the patch (on unless unticked)")
        cf.pack(fill="x", **pad)
        for key, label in CACHE_SWITCHES.items():
            ttk.Checkbutton(cf, text=label, variable=self.cache[key]).pack(anchor="w", padx=6, pady=1)
        ttk.Label(cf, foreground=GREY, wraplength=wrap, justify="left", text=(
            "Taken in from the next request. Switching one of the first three once makes the engine read the open chat again.")
                  ).pack(anchor="w", padx=6, pady=(0, 6))

        ttk.Label(b, wraplength=wrap, justify="left", foreground=GREY, text=(
            "Once Cline is patched it takes every change in while it runs: these from the next new chat, a new model (Model tab) "
            "in the open chat too. The patch itself is loaded when VS Code restarts (or Developer: Reload Window).")
                  ).pack(fill="x", **pad)
        self.look()
        self.show_freeze(freeze_state())

    def background(self, work, done):
        """Runs work() off the window's thread (tkinter isn't thread-safe); done(result, error) back on it."""
        results = queue.Queue()

        def run():
            try:
                results.put((work(), None))
            except Exception as exc:  # noqa: BLE001
                results.put((None, exc))

        def poll():
            try:
                got = results.get_nowait()
            except queue.Empty:
                self.after(100, poll)
                return
            if self.winfo_exists():
                done(*got)

        threading.Thread(target=run, daemon=True).start()
        self.after(100, poll)

    def look(self):
        self.apply_button.config(state="disabled")
        self.background(lambda: patch_state(self.ext), self.show_state)

    def show_state(self, state, error):
        self.state = state or {"patched": False, "why": str(error), "version": ""}
        s, v = self.state, self.state["version"]
        if s["patched"] is True:
            text, button = f"Cline {v} is patched: it uses these settings and takes changes in while it runs.", "Apply"
        elif s["why"]:
            text, button = (f"Cline {v} can't be patched: {s['why']}. Auto compact and how it compacts still work; subagents, "
                            "agent teams and the numbers need the patch."), "Apply"
        elif s.get("old"):
            text = (f"Cline {v} carries an older patch from this tool. Apply patches it again from Cline's own files "
                    "(kept beside it): the new one also keeps the engine's prompt cache.")
            button = "Patch Cline and apply"
        else:
            text = (f"Cline {v} isn't patched" + (" fully" if s["patched"] is None else "")
                    + ". Apply patches it first: its own files are kept beside it, and Undo patch puts them back.")
            button = "Patch Cline and apply"
        if v and tuple(int(x) for x in v.split(".")) != PATCH_TESTED and not s["why"]:
            text += f" (The patch was made for {'.'.join(map(str, PATCH_TESTED))}; every place it changes was found in this one.)"
        self.status.config(text=text)
        self.apply_button.config(text=button, state="normal")
        self.undo_button.config(state="normal" if s["patched"] is not False else "disabled")

    def choices(self) -> dict:
        knobs = {key: knob_value(key, var.get()) for key, var in self.knobs.items()}    # ValueError: said by apply
        return {"subagents": self.subagents.get(), "agent_teams": self.teams.get(), "auto_compact": self.auto.get(),
                "strategy": self.strategy.get(), "knobs": knobs, "cache": {k: v.get() for k, v in self.cache.items()}}

    def apply(self):
        try:
            chosen = self.choices()
        except ValueError as exc:
            messagebox.showerror("Cline patch", str(exc), parent=self)
            return
        s = self.state or {}
        if s.get("patched") is True or s.get("why"):
            self.write(chosen, [])
            return
        self.apply_button.config(state="disabled", text="patching Cline …")
        self.status.config(text="patching Cline and checking that it still loads (a few seconds) …")
        self.background(lambda: apply_patch(self.ext), lambda lines, error: self.patched(chosen, lines, error))

    def patched(self, chosen, lines, error):
        if error:
            messagebox.showerror("Cline patch", f"Cline's code was left as it is: {error}", parent=self)
            self.look()
            return
        self.app.say("\nCline's code:\n  " + "\n  ".join(lines))
        self.write(chosen, lines)
        self.look()
        self.app.refresh()

    def write(self, chosen, patch_lines):
        if not self.app.read_files():
            return
        try:
            changes = apply_features(self.app.files, **chosen)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Cline patch", f"nothing was written: {exc}", parent=self)
            return
        if changes:
            self.app.say("\nsubagents and compaction:\n  " + "\n  ".join(changes))
        running = bool(vscode_running())
        if patch_lines:
            tail = ("Restart VS Code (or run Developer: Reload Window in each window) to load the patched Cline."
                    if running else "Start VS Code: Cline loads the patch.")
        elif not changes:
            messagebox.showinfo("Cline patch", "Nothing to change: Cline has these settings already.", parent=self)
            return
        elif (self.state or {}).get("patched") is True:
            tail = "Cline takes this in within a second; it is used from the next new chat." if running else "Start VS Code."
        else:
            tail = after_write(running, False)
        messagebox.showinfo("Cline patch", "\n".join(changes + patch_lines) + f"\n\n{tail}", parent=self)

    def undo(self):
        if not messagebox.askyesno("Cline patch", "Put Cline's own files back? Subagents, agent teams, the compaction "
                                   "numbers and taking changes in while it runs stop working.", parent=self):
            return
        try:
            lines = undo_patch(self.ext) if self.ext else []
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Cline patch", str(exc), parent=self)
            return
        self.app.say("\nCline's code: " + ("; ".join(lines) if lines else "it wasn't patched"))
        messagebox.showinfo("Cline patch", ("\n".join(lines) or "Cline wasn't patched.")
                            + "\n\nRestart VS Code (or Developer: Reload Window) to load Cline's own code.", parent=self)
        self.look()
        self.app.refresh()

    def show_freeze(self, f: dict):
        word, v = frozen_word(f), (f or {}).get("version") or "this version"
        if word == "frozen":
            text = f"Frozen at {v}: VS Code doesn't update Cline by itself (from its next start, if it was running when frozen)."
        elif word == "partly frozen":
            text = f"Partly frozen at {v}: freeze it again to set both places VS Code looks at."
        elif word == "unknown":
            text = "VS Code's settings can't be read, so whether Cline is frozen isn't known."
        else:
            text = f"Not frozen: VS Code updates Cline {v} by itself, and an update comes without the patch."
        self.freeze_note.config(text=text, foreground=GREEN if word == "frozen" else RED if word == "not frozen" else AMBER)
        self.freeze_button.config(state="disabled" if word == "frozen" else "normal")
        self.thaw_button.config(state="disabled" if word == "not frozen" else "normal")

    def freeze(self, on: bool):
        try:
            lines = set_freeze(on)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Cline updates", f"Nothing was changed: {exc}", parent=self)
            return
        self.app.say("\nCline updates:\n  " + "\n  ".join(lines))
        tail = ("Restart VS Code so it reads this; until then it may still update Cline." if vscode_running()
                else "VS Code reads it when it starts.")
        if not on:
            tail += " After an update, Apply here to patch the new Cline, then freeze it again."
        messagebox.showinfo("Cline updates", "\n".join(lines) + f"\n\n{tail}", parent=self)
        self.app.refresh()
        self.show_freeze(freeze_state())


class PromptTab(ttk.Frame):
    """Cline's system prompt: edit your own (a template with Cline's placeholders), start from Cline's own or a file, see it as
    the model gets it, or go back to Cline's own. Needs the patch (Cline patch tab)."""

    def __init__(self, master, app: App):
        if not app.read_files():
            raise ValueError("Cline's settings can't be read (see the Model tab)")
        self.ext = cline_extension_dir()
        if not self.ext:
            raise ValueError("Cline isn't installed in VS Code")
        self.parts = cline_prompt_parts(self.ext)          # PatchError: said by the caller
        super().__init__(master)
        self.app, self.dir = app, app.files.dir
        grey = GREY
        self.status = ttk.Label(self, wraplength=860, justify="left")
        self.status.pack(fill="x", padx=10, pady=(10, 4))
        ttk.Label(self, foreground=grey, wraplength=860, justify="left", text=(
            "Placeholders, each filled once: " + "; ".join(f"{k} {v}" for k, v in PROMPT_PLACEHOLDERS.items())
            + ". Used from the next new task.")).pack(fill="x", padx=10)
        box = ttk.Frame(self)
        box.pack(fill="both", expand=True, padx=10, pady=6)
        self.text = tk.Text(box, wrap="word", undo=True, font=("Consolas", 10))
        bar = ttk.Scrollbar(box, command=self.text.yview)
        self.text.config(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        foot = ttk.Frame(self)
        foot.pack(fill="x", padx=10, pady=10)
        ttk.Button(foot, text="Save as my prompt", command=self.save).pack(side="left")
        ttk.Button(foot, text="Load Cline's own", command=lambda: self.load(self.parts["act"])).pack(side="left", padx=6)
        ttk.Button(foot, text="Load suggested", command=lambda: self.load(SUGGESTED_PROMPT)).pack(side="left")
        ttk.Button(foot, text="Open file…", command=self.open_file).pack(side="left", padx=6)
        self.preview_button = ttk.Button(foot, text="Preview as sent", command=self.preview)
        self.preview_button.pack(side="left", padx=6)
        ttk.Button(foot, text="Back to Cline's own", command=self.reset).pack(side="left")
        self.previewing = False
        self.load(custom_prompt(self.dir) or self.parts["act"])
        self.show_status()

    def load(self, text: str):
        if self.previewing:
            self.preview()
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)

    def show_status(self, extra: str = ""):
        mine = custom_prompt(self.dir) is not None
        state = patch_state(self.ext)
        text = ("Cline uses your prompt (" + str(prompt_path(self.dir)) + ")." if mine else "Cline uses its own prompt.")
        if state["patched"] is not True:
            text += " Cline isn't patched by this version of the tool: it uses its own prompt until it is (Cline patch tab → Apply)."
        self.status.config(text=(extra + "  " if extra else "") + text)

    def open_file(self):
        path = filedialog.askopenfilename(parent=self, title="A system prompt", initialdir=str(Path.home()),
                                          filetypes=[("Text", "*.md *.txt"), ("All files", "*.*")])
        if path:
            self.load(Path(path).read_text(encoding="utf-8-sig"))

    def save(self):
        if self.previewing:
            self.preview()
        text = self.text.get("1.0", "end-1c")
        if not text.strip():
            messagebox.showerror("System prompt", "The prompt is empty: use Back to Cline's own for Cline's prompt.", parent=self)
            return
        warnings = prompt_warnings(text)
        if warnings and not messagebox.askyesno("System prompt", "\n".join(warnings) + "\n\nSave anyway?", parent=self):
            return
        if text.replace("\r\n", "\n").strip() == self.parts["act"].strip():
            self.show_status(set_custom_prompt(self.dir, None) + " (it was Cline's own).")
            return
        self.show_status(set_custom_prompt(self.dir, text) + ".")

    def reset(self):
        self.show_status(set_custom_prompt(self.dir, None) + ".")
        self.load(self.parts["act"])

    def preview(self):
        """Switches the box between the template being edited and the prompt it makes (read only)."""
        if self.previewing:
            self.text.config(state="normal")
            self.text.delete("1.0", "end")
            self.text.insert("1.0", self.editing)
            self.previewing = False
            self.preview_button.config(text="Preview as sent")
            return
        self.editing = self.text.get("1.0", "end-1c")
        try:                                            # the preview of what is in the box, saved or not
            shown = prompt_preview(self.ext, self.dir, template=self.editing, parts=self.parts)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("System prompt", str(exc), parent=self)
            return
        self.text.delete("1.0", "end")
        self.text.insert("1.0", shown)
        self.text.config(state="disabled")
        self.previewing = True
        self.preview_button.config(text="Back to editing")


class DebloatTab(ttk.Frame):
    """VS Code's debloat options, all ticked. Apply writes the ticked ones; an unticked one is left as it is."""

    def __init__(self, master, app: App):
        left = app.code.state()         # before the tab is made: a file that can't be read is said at once
        super().__init__(master)
        self.app, self.code = app, app.code
        self.ticks, self.notes = {}, {}

        self.head = ttk.Label(self, wraplength=680, justify="left", text=(
            "Ticked options are turned off when you press Apply. Unticked ones are left as they are. VS Code and its extensions "
            "keep updating. A backup is written first, and Undo takes the last debloat back."))
        self.head.pack(fill="x", padx=10, pady=(10, 4))

        foot = ttk.Frame(self)
        foot.pack(side="bottom", fill="x", padx=10, pady=10)
        self.apply_button = ttk.Button(foot, text="Apply", command=self.apply)
        self.apply_button.pack(side="left")
        ttk.Button(foot, text="Tick all", command=lambda: self.tick(True)).pack(side="left", padx=(12, 4))
        ttk.Button(foot, text="Untick all", command=lambda: self.tick(False)).pack(side="left")
        ttk.Button(foot, text="Undo last debloat", command=self.undo).pack(side="left", padx=12)

        self.scroll = Scrolled(self)
        self.scroll.pack(fill="both", expand=True, padx=10)
        rows = self.scroll.body

        group, frame = None, None
        for name, oid, label, what, settings in self.code.options():
            if name != group:
                group, frame = name, ttk.LabelFrame(rows, text=name)
                frame.pack(fill="x", pady=(0, 8), padx=(0, 6))
            self.ticks[oid] = tk.BooleanVar(value=True)
            row = ttk.Frame(frame)
            row.pack(fill="x", padx=6, pady=1)
            box = ttk.Checkbutton(row, text=label, variable=self.ticks[oid], command=self.count)
            box.pack(side="left")
            box.bind("<FocusIn>", lambda _e, r=row: self.scroll.into_view(r))
            self.notes[oid] = ttk.Label(row, text="", foreground=GREY)
            self.notes[oid].pack(side="right")
            if what:
                ttk.Label(frame, text=what, foreground=GREY, wraplength=600, justify="left").pack(anchor="w", padx=(28, 6), pady=(0, 3))
        self.show(left)

    def tick(self, on: bool):
        for var in self.ticks.values():
            var.set(on)
        self.count()

    def show(self, left: dict):
        self.left = left
        for oid, note in self.notes.items():
            note.config(text="" if left.get(oid, 1) else "off already")
        self.count()

    def count(self):
        n = sum(1 for oid, var in self.ticks.items() if var.get() and self.left.get(oid))
        self.apply_button.config(text=f"Apply ({n} to turn off)" if n else "Apply (nothing to change)")

    def done(self, lines, nothing: str):
        """After an apply or an undo: says it in the log and the header, and shows the new state."""
        app = self.app
        app.say("\nVS Code: " + ("; ".join(lines) if lines else nothing))
        app.show_code()
        try:
            self.show(self.code.state())
        except Exception as exc:  # noqa: BLE001
            app.say(str(exc))
        if not lines:
            messagebox.showinfo("Debloat VS Code", nothing[:1].upper() + nothing[1:], parent=self)
            return
        restart = "Restart VS Code to finish." if vscode_running() else "VS Code has it at its next start."
        messagebox.showinfo("Debloat VS Code", ("\n".join(lines) if len(lines) < 9 else "Done: the list is in the log below.") + f"\n\n{restart}", parent=self)

    def apply(self):
        try:
            lines = self.code.apply([oid for oid, var in self.ticks.items() if var.get()])
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Debloat VS Code", str(exc), parent=self)
            return
        self.done(lines, "nothing to change: the ticked options are off already.")

    def undo(self):
        if not messagebox.askyesno("Debloat VS Code", "Take the last debloat back? Settings you changed since then stay as they are.", parent=self):
            return
        try:
            lines = self.code.undo()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Debloat VS Code", str(exc), parent=self)
            return
        self.done(lines, "there is no debloat to take back.")


if __name__ == "__main__":
    App().mainloop()
