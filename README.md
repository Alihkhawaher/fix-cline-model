# fix-cline-model

A small Windows app that sets up and patches the [Cline](https://github.com/cline/cline) extension for VS Code so it
works well with a **local model**: LM Studio, llama.cpp's `llama-server`, or any OpenAI-compatible server.

It fixes the settings Cline gets wrong for local models, and it patches Cline's code to stop it throwing away the
model's prompt cache. A local model then doesn't read a 300k-token chat again from the start, which takes minutes.
Every change can be undone.

> Not affiliated with or endorsed by the Cline project. It edits the copy of Cline installed on your own PC.
> Tested with **Cline 4.1.30**, VS Code on **Windows 10/11**.

![The Model tab: models listed from the server, with their context window](docs/screenshots/model.png)

## What it provides

One window with four tabs. A line at the top shows which Cline is installed, whether it is patched and whether its
updates are frozen, and a log at the bottom shows what each button did.

### Model tab: point Cline at your server

- **Load models** from your server (LM Studio's API or any `/v1/models` endpoint, with an optional access key) and
  pick one.
- **The model sticks.** Cline reads the model it really calls from older settings keys than the ones its settings
  page writes, so a new chat could keep using the old model. *Apply to Cline* writes both.
- **The real context window.** Cline assumes 128,000 tokens for a model whose record has no window. The tool writes
  the window your server reports, or the one you type in.
- **Thinking level**: default (send nothing), off, low, medium, high, xhigh. The server is asked which levels the
  model has. Cline offers no thinking setting for LM Studio; this works for both providers.
- **Max output tokens** for OpenAI Compatible (default 32,768). Cline's own 4,096 cuts a long file write off midway.
- **Vision** on or off, **plan and act modes** together or one of them, and the **terminal** Cline runs commands in
  (PowerShell 7 recommended; it can be installed through winget).
- **Show current** reports what Cline will actually use and warns about settings that cause trouble.
- Cline's settings files are backed up before every write (the newest 10 are kept). *Undo last Cline apply* restores
  the newest backup.

### Cline patch tab: fixes in Cline's code

![The Cline patch tab: patched, frozen, and the switches](docs/screenshots/patch.png)

*Apply patch* edits Cline's `dist/extension.js` and its settings page script. The originals stay beside them as
`*.fixcline-orig`, and *Undo patch* puts them back.

Always part of the patch:

| Fix | What it changes |
|---|---|
| Live settings | Cline reads its settings files once, then writes its own copy back over them. Changes made while VS Code runs (by this tool, or by hand) were lost. Now they're taken in at once: a new provider restarts the open task, and a new model is switched into it. |
| Subagents and agent teams | The *Subagents* switch is back on Cline's Features page, and agent teams can be turned on. Cline had both switched off in VS Code, whatever the setting said. |
| Compaction settings | When Cline compacts (% of the window), how far it cuts, how many recent tokens it keeps word for word, how far a compaction you ask for cuts, a window for models that report none, and the strategy (agentic or basic). Leave a field empty for Cline's own value. |
| Forgiving edits | When the model's `old_text` doesn't match the file exactly, the editor tries again: without the `12 \| ` line numbers copied from a read, then ignoring spaces at line ends, then ignoring indentation. It only accepts a single match. If that fails too, the error shows the closest lines, so the model can copy the text without reading the file again. |
| Your own system prompt | See the System prompt tab. |
| Opening files from the chat | A file in "Cline read 1 file: …" opens when clicked. Cline looked the path up in the wrong workspace folder, and opened images and PDFs as text, which always failed. |

Switches, on by default (*Fixes in the patch*). They take effect from the next request, with no restart:

![The Cline patch tab: switches, compaction settings and the fixes in the patch](docs/screenshots/patch-switches.png)

| Switch | What it fixes |
|---|---|
| Keep old file reads | Cline rewrote earlier file reads to `[outdated …]`. That changed the chat far back, so the server read everything after that point again. |
| Same system prompt every day and in both modes | The prompt held today's date, and plan and act mode used different prompts and tools. A new day, or a switch between plan and act, meant reading the whole chat again. The date and mode now travel on each user message instead. |
| Keep the compacted chat | Editing a message or restoring a checkpoint threw away the compacted chat and sent the full history again. |
| Compact by real tokens | Cline guesses tokens as characters ÷ 3 and only ever corrects the guess upwards, so it compacted at about two-thirds of the window. It now scales by the server's real count. |
| Send typed messages at the next step | A message typed while Cline works used to wait until the whole turn was done. Now it goes into the model's next request, after the tool that's running. The reply in progress isn't cut off. |

**Freeze Cline's version.** A Cline update installs a fresh copy without the patch. *Freeze Cline at this version*
puts Cline on VS Code's do-not-auto-update list and pins it (both files are backed up first). To update: *Let Cline
update*, update Cline, *Apply patch*, freeze again.

### System prompt tab

Write your own system prompt in place of Cline's long default, or start from Cline's own (*Load Cline's own*) or
from the tool's shorter one (*Load suggested*). The suggested prompt asks for short text before tool calls, with the
planning done in the model's thinking, and says to read each file once. Cline's placeholders (`{{CWD}}`,
`{{CLINE_RULES}}`, …) are filled as Cline fills them. *Preview as sent* shows the exact text Cline will send. *Back
to Cline's own* removes yours. Needs the patch, and applies from the next new task.

![The System prompt tab with the suggested prompt loaded](docs/screenshots/prompt.png)

### VS Code tab: debloat

26 options in four groups, plus one for each installed extension's own telemetry switch. All are ticked to start with. Untick any you want to keep, then *Apply*:

- **Copilot and built-in AI**: the main AI switch, suggestions, agent mode, title-bar buttons, promos, AI search and
  hints, the "Co-authored by Copilot" line in commits, dictation.
- **Telemetry**: usage and crash telemetry, surveys, edit statistics, Copilot traces, Microsoft's experiments.
- **Online services**: Microsoft's settings search, Cloud Changes, extension recommendation pop-ups, npm package
  info.
- **Start and pop-ups**: the Welcome page and walkthroughs, release notes after an update, tips.

Updates to VS Code and its extensions, workspace trust and MCP servers are deliberately left alone. *Undo last
debloat* restores what the last *Apply* changed.

![The VS Code tab: debloat options, all ticked to start with](docs/screenshots/vscode.png)

## Requirements

- Windows, VS Code with Cline installed.
- Python 3.10 or newer with tkinter (included in the python.org installer).
- Node.js (optional): when present, the patched code is checked with `node --check` before anything is written.

## Run it

Download `fix_cline_model.pyw` and double-click it (it runs with `pythonw`), or run `python fix_cline_model.pyw`. The
whole tool is that one file.

Restart VS Code after *Apply patch* or a freeze. Settings applied from the Model tab are taken in while VS Code runs
once the patch is on.

## How the patch stays safe

- It always starts from Cline's original files, so patching twice gives the same result as patching once.
- Every change is anchored to a piece of Cline's code that must appear exactly once. If any anchor is missing (a
  different Cline version), nothing is written and the tool says which one.
- The result must pass `node --check` (when Node.js is installed) before it replaces Cline's file.
- *Undo patch* restores Cline's files byte for byte.

## Tests

```
python tests/test_cline_patch.py
```

The tests patch the installed Cline in memory and check that every change is made once. They apply and undo the
patch on a copy of Cline, and run the patched code in Node.js. That includes Cline's own session engine against a
fake model server, which checks what reaches the model. Tests that need Node.js or an installed Cline are skipped
without them.

`python tools/screenshots.py` takes the pictures above again, in a made-up profile (made-up settings and
models), so nothing from your own PC shows in them.

`docs/cline-internals.md` describes what was found in Cline's code and why each fix is built the way it is.

## License

MIT. See [LICENSE](LICENSE).
