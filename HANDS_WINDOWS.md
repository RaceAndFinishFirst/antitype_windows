# Computer control on Windows

Antitype can take screenshots, move the mouse and type on Windows. **This is off by default**, in both the local and the cloud version, and it has not been tried on a real PC yet.

## What protects you

- **Emergency stop: Ctrl+Alt+Backspace.** It works in any window. A separate small program holds these keys, so the stop does not depend on Antitype itself. If Antitype does not react within two seconds, that program closes it and releases any held key or mouse button. If the stop program is not running, Antitype cannot click, type or take screenshots.
- **Blocked apps.** Antitype refuses to click or type in them, and paints them black in screenshots. Password managers are listed in the config files, where you can add more. Terminals, consoles, Task Manager, the registry editor, Windows' password and administrator prompts, and the lock screen are always blocked. So is any program whose name Windows won't reveal.
- **No typed commands.** In the Start menu, File Explorer and file dialogs, Antitype can type a plain name and press a few keys such as Enter and the arrows. It cannot paste, right-click or drag there, or name a script or program file. This means it can't rename or move files either.
- **Blocked shortcuts.** Win+R, Win+X, Win+L, Win+V and Ctrl+Shift+Esc are never pressed.
- **Approval.** The local version asks before every step and names the app that will receive it, unless you start it with `-Auto`. If another window comes to the front while you decide, the step is skipped.

These are guard rails, not a sealed box. An allowed app that can run code itself, or a script already on your PC, can still do harm. Keep the step-by-step approval on, and use `-Auto` only while you watch.

Other limits:

- Blocked apps are recognized by program name. A password manager running inside your browser is not recognized, so close it first.
- A terminal inside another program, such as a code editor, is not recognized either. Add that program to `blocked_apps`, for example `"Code"`.
- Only the main display is used.
- Programs running as administrator ignore Antitype's input.

## Try it on your PC

Each stage does a little more than the one before. Close anything private first.

1. **Check the screenshot and emergency stop.** Nothing is clicked or typed, and no model is needed:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\start-hands.ps1 -Check
   ```

2. **Get the vision model** (about 6 GB) with `ollama pull qwen3-vl:8b-instruct`. Then set `enabled = true` under `[hands]` in `antitype-local.toml`.
3. **See its first idea without acting:**

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\start-hands.ps1 -Task "Open Notepad" -DryRun
   ```

4. **Let it act, one approved step at a time.** Leave out `-DryRun`. During the five-second countdown, minimize the terminal and click the window you want it to use. The terminal is a blocked app, so it would hide part of the screen.

To turn it off again, set `enabled = false`.

## Can a local model drive it well enough?

Not on its own yet. Models that fit a 12 GB RTX 3060 can finish short, simple tasks, but they often don't notice whether a step worked, so someone has to watch.

We let three models drive GitHub's throwaway Windows machine without approval, and checked the outcome rather than the model's word. This was one try per task on December 22, 2026:

| Task | `qwen3-vl:4b-instruct` | `qwen3-vl:8b-instruct` | `qwen3.5:9b` |
| --- | --- | --- | --- |
| Click Save in a form | Passed | Passed | Passed |
| Fill in one field and save | Passed | Failed | Passed |
| Fill in the whole form and save | Failed | Passed | Failed |
| Open Notepad and write a line | Passed | Passed | Failed |
| **Total** | **3 of 4** | **3 of 4** | **2 of 4** |

- An earlier version of the tool did worse with the two `qwen3-vl` models: each passed one of the three form tasks. With so few tries, expect results to vary.
- Many steps clicked the right place, then repeated it because the model missed the change on screen. Asked only to click Save, the 4B model also typed a made-up name into the form. In the earlier run, two models said the whole form was done when it was not.
- Each decision took 35 to 107 seconds without a graphics card. Speed on the RTX 3060 has not been measured.

Published tests of longer desktop tasks show a much wider gap to cloud models:

| Model | Size suits a 12 GB card | Tasks finished in [OpenComputer](https://arxiv.org/html/2605.19769) |
| --- | --- | ---: |
| GPT-5.4 | No, cloud | 68.3% |
| Claude Sonnet 4.6 | No, cloud | 64.4% |
| Qwen3.5 9B | Yes | 7.8% |
| GUI-Owl 1.5 8B | Yes | 5.7% |

## The cloud version

`[windows.hands] enabled = true` in `antitype.toml` lets `spawn` run without `--no-hands`. Claude then drives the same controller, and screenshots are sent to Anthropic. It does **not** ask before each step. This path has never been run end to end on Windows, so try the local stages above first.

## Tests

`tests/test_windows_hands.py` runs on every pull request. On GitHub's throwaway Windows machine it really clicks, types, takes screenshots, blocks an app, presses the emergency stop, and freezes a program to check that the stop still ends it. Those parts are skipped unless `ANTITYPE_DESKTOP_TESTS=1` is set. Don't set it on a PC you are using, because the tests take over the mouse and keyboard.

`tests/evaluate_hands_model.py` scores a model. Start it from the "Hands model evaluation" workflow in the repository's Actions tab.
