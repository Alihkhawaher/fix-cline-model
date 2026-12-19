# fix-cline-model: notes for working on it

This repository is **public**. Nothing personal goes in it: no names, emails, machine names, local paths, server
addresses other than localhost examples, or notes about a particular setup.

- `fix_cline_model.pyw` is the whole tool and must keep running on its own (standard library and tkinter only).
- Each Cline change sits in `patch_engine` / `patch_ui`, behind an anchor that must match exactly once, with a comment
  above it saying what Cline does and why it's changed. Write the same finding in `docs/cline-internals.md`.
- A new patch switch goes in `CACHE_SWITCHES`. The patched code reads it through `__fixclineOpt`, so it's on unless
  the settings file says false.
- Bump `PATCH_TESTED` when the patch is checked on a new Cline version, and add a `CHANGELOG.md` entry for every
  change.
- Run `python tests/test_cline_patch.py` before every commit: it needs Node.js and an installed Cline to run fully.
  Test the patched code in Node.js, and for behaviour of Cline's engine use `tests/cline_session_run.js` (Cline's
  own session engine against a fake model server).
