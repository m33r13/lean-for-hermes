# Trying Lean: Public Alpha 1

Use a new local Hermes Desktop chat in a profile with Lean and Skills enabled and the GUI Gateway in the same process. Lean doesn't apply to remote messaging, CLI or TUI sessions.

Use the same profile for installation and chat. The button follows the focused local profile.

Hermes versions before 1.0.8 haven't been tested.

## Install

Lean runs inside Hermes and can inspect model requests. Review the code first. For a fresh install, run this in your terminal with Git available:

```sh
hermes plugins install m33r13/lean-for-hermes --enable
```

Restart Hermes Desktop. In a new chat, send `/lean` on its own. Wait for `Lean activated.` before sending your first task. Run `/lean status` after the reply to see whether Lean matched the request. A match doesn't prove delivery or tell you which skills the model used.

- **Change your mind?** Send `/lean off` before the first task. After that, start a new chat to switch modes.
- **Want the button?** Rescan in **Capabilities → Plugins** and enable the Lean desktop plugin. A blue outline means selected. Use `Control+Shift+L` on Mac or `Ctrl+Alt+Shift+L` on Windows. In split view, use `/lean` in the intended chat.
- **No command?** Run `hermes plugins doctor lean` to check registration. Doctor doesn't check whether a chat matches.

## Compatibility

You choose when to use Lean. It has no list of approved models, providers or endpoints. It recognizes three Hermes request formats: Responses, Chat Completions and Anthropic Messages. A compatible endpoint alone doesn't guarantee a match.

Lean replaces mandatory skill loading and upkeep instructions with a short reminder to use judgment and respect your explicit requests and exclusions. It keeps the catalog and its descriptions intact.

Lean checks that the request belongs to the active chat and matches the agent's current route and cached prompt. Both `skill_view` and `skills_list` must be available. If Lean can't identify the Skills instructions, or if they span a cache boundary, it leaves the original request alone. Check `/lean status` for the reason. Start a new chat to try another setup.

## What we tested

Earlier trials included Hermes 1.0.8 and 1.1.1. Lean does not check the version or commit. Changes to Gateway internals or the Skills template can still affect compatibility.

On macOS 27.2.1 (Apple silicon), we ran the packaged plugin through the Hermes 1.1.2 GUI Gateway in disposable profiles. We compared complete requests with Lean on and off for a custom Chat Completions endpoint, Gemini Flash via OpenRouter, OpenAI Responses and Anthropic Messages. We also checked the original Codex route, including a tool call, a retry and interleaved chats.

These tests used Hermes' request builders and stopped before sending anything to a provider. They don't verify live delivery, model quality, the Desktop UI or Windows compatibility. The advice about smaller models is a suggestion, not a benchmark result.

## Install from a ZIP instead

Use `lean.zip` from the release or [build it from source](#verify-or-build-from-source). For a download, compare its SHA-256 with `SHA256SUMS` first. Extract it outside Hermes. Move the `lean` folder into the selected profile's `plugins/` directory (`~/.hermes/plugins/` by default) without merging it into an existing installation. On Windows, `~` means your user folder.

Check that `lean/plugin.yaml` exists there, then run `hermes plugins enable lean --no-allow-tool-override`. Restart Hermes Desktop and try `/lean` in a new chat.

## Remove or roll back

Disable the desktop control, run `hermes plugins disable lean`, and quit Hermes. Move only that profile's `plugins/lean` folder outside the plugins directory. Restart Hermes and check that Lean is no longer listed as enabled. To restore a previous version, put its folder back instead, enable it, and run Doctor again.

## Verify or build from source

On macOS, use `shasum -a 256 lean.zip`. In PowerShell, use `Get-FileHash .\lean.zip -Algorithm SHA256`. Compare the result with the `lean.zip` line in `SHA256SUMS`. A checksum verifies the file against that list, not the identity of the publisher.

From the extracted source directory, run the following with Python 3.10 or newer (on Windows, replace `python3` with `py -3`). No Hermes installation, API key or third-party Python packages are needed for these tests.

```sh
python3 -ISB tests/test_lean.py
python3 -ISB build.py
```

The build writes `lean.zip` beside `build.py` and prints its checksum. The tests cover the archive, command responses, request eligibility and a synthetic prompt. They don't run Desktop or contact a model.
