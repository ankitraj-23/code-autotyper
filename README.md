# Code Autotyper

Code Autotyper types code or text into another window, one key at a time, as if from a keyboard. You control it from a page in your browser, and it runs on Linux, Windows and macOS.

Use it where normal paste isn't available or mangles your code, such as some remote desktop sessions. If paste works, paste is faster and more reliable.

Before it types anything, the app plans every keystroke and its timing. That plan is what produces the duration estimate, the live preview and the progress display, so they all describe the job that will actually run.

Repository: <https://github.com/ankitraj-23/code-autotyper>

> [!IMPORTANT]
> The app types into **whichever window is focused** when the countdown ends, and it cannot see that window. Use it only on computers and accounts you are allowed to control, and always check the result. See [Responsible use](#responsible-use).

## Key features

- **Reliable keystroke typing:**
  - macOS Quartz key codes, Windows `SendInput` scan codes, and X11 via `pynput`, using XTEST key presses when available;
  - Raw mode for plain targets, and a Smart mode that works around editor auto-indent, auto-closing brackets and autocomplete.
- **Natural typing rhythm**, with every setting adjustable:
  - correlated timing variation, typing bursts and thinking pauses;
  - code-aware and prose-aware timing, with automatic content detection;
  - keyboard-aware timing, speed drift with warm-up and fatigue, and variable key hold times;
  - optional mistake simulation with automatic correction.
- **Nine built-in profiles** (Classic, Constant Speed, Natural Balanced, Fast Programmer, Careful Programmer, Thinking While Coding, Casual Writer, Remote Desktop Safe, Custom), plus your own profiles with JSON import and export.
- **Time estimation before you start:**
  - total completion time including the countdown, and the expected finish clock time;
  - a duration breakdown;
  - "Finish within" to find the WPM that meets a deadline;
  - a comparison of all profiles.
- **Live progress while typing:** remaining time worked out from the plan, progress, current speed and characters done.
- **Live Preview:** watch the planned typing inside the page at real time, 2x, 5x, 10x or instantly. It never sends keystrokes.
- **Control:**
  - F8 pause/resume and F9 emergency stop;
  - Stop also works while a job is still being planned;
  - deterministic seeds for reproducible plans.
- **Local only:** the server listens on `127.0.0.1` and rejects requests from other websites. Your code is never stored.
- **Command line and HTTP API** with the same settings and validation as the page.

## Contents

- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [System requirements](#system-requirements)
- [Installation](#installation): [Linux](#linux) · [Windows](#windows) · [macOS](#macos)
- [First typing test](#first-typing-test)
- [Everyday use](#everyday-use)
- [Keyboard shortcuts and controls](#keyboard-shortcuts-and-controls)
- [Raw and Smart modes](#raw-and-smart-modes)
- [Typing behaviour and customisation](#typing-behaviour-and-customisation)
- [Built-in typing profiles](#built-in-typing-profiles)
- [Time estimation and live progress](#time-estimation-and-live-progress)
- [Finish within](#finish-within)
- [Live Preview](#live-preview)
- [Custom profile management](#custom-profile-management)
- [Linux and Wayland compatibility](#linux-and-wayland-compatibility)
- [Target application configuration](#target-application-configuration)
- [Complete settings reference](#complete-settings-reference)
- [Troubleshooting](#troubleshooting)
- [Command-line interface](#command-line-interface)
- [HTTP API reference](#http-api-reference)
- [Architecture and project structure](#architecture-and-project-structure)
- [Development and testing](#development-and-testing)
- [Performance and reliability](#performance-and-reliability)
- [Known limitations](#known-limitations)
- [Privacy and security](#privacy-and-security)
- [Responsible use](#responsible-use)

---

## How it works

1. You start the app. It opens a control page at `http://127.0.0.1:8765`. If that port is busy, it picks a free one and prints the address.
2. You paste your code into that page. The page shows how long typing will take and lets you choose a typing profile.
3. You click **Confirm & Start**. The app plans every keystroke, then runs a countdown that gives you time to click inside the target window.
4. The app types into **whichever window is focused** when the countdown ends.

The app is only reachable from your own computer, and it rejects requests from other websites.

The plan fixes *which* keys are sent and *when*. Profiles and settings change only the timing, never the text. Before a job starts, the plan is replayed on a simulated text box, and the job is refused if the result would differ from your text.

## Quick start

```bash
git clone https://github.com/ankitraj-23/code-autotyper.git
cd code-autotyper
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

On Windows, double-click `Launch-Windows.bat` instead (see [Windows](#windows)). Then run the [first typing test](#first-typing-test) before typing into anything important.

## System requirements

| Requirement | Details |
|---|---|
| Python | 3.9 or newer |
| Linux | `pynput` (installed from `requirements.txt`). Types into X11 and XWayland windows only; see [Linux and Wayland compatibility](#linux-and-wayland-compatibility) |
| Windows | No extra packages. Typing uses Python's built-in `ctypes` with `SendInput`; F8/F9 are read with `GetAsyncKeyState` when `pynput` is not installed |
| macOS | `pyobjc-framework-Quartz`, `pyobjc-framework-ApplicationServices` and `pynput` (from `requirements.txt`), plus Accessibility permission |
| Browser | Any current browser for the control page |
| Development only | Node.js 22 or newer and Chromium for the browser tests; Xvfb, `xdotool` and `python-xlib` for the virtual-display delivery test |

What has been tested, and what has not:

| Area | Status |
|---|---|
| Linux (X11 / XWayland targets) | Used and tested. Real key delivery was measured into a Chromium text box on a private Xvfb display |
| Python 3.9 and 3.14 | The automated test suite passes on both |
| Windows | Supported by the code; not tested after the typing-behaviour and estimation changes |
| macOS | Supported by the code; **not tested in this version** |
| Native Wayland windows | Not supported (they receive nothing) |
| Remote desktop clients, real VS Code | Not part of the automated tests; see the per-app guides for what is known |

## Installation

You need Python 3.9 or newer.

### Linux

Install the build tools. On Arch:

```bash
sudo pacman -S --needed python base-devel linux-api-headers
```

On Ubuntu or Debian:

```bash
sudo apt install python3 python3-venv python3-dev build-essential
```

Then, inside the project folder, run this once:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Start the app each time with:

```bash
.venv/bin/python app.py
```

`launch-linux.sh` does the same in one step:
- if `pynput` is already importable by your system Python, it runs `app.py` directly;
- otherwise it creates `.venv`, installs `pynput` into it, and starts the app from there.

```bash
./launch-linux.sh
```

If your desktop uses Wayland, which is common on current KDE and GNOME, read [Linux and Wayland compatibility](#linux-and-wayland-compatibility) before testing. Check with:

```bash
echo $XDG_SESSION_TYPE
```

The app prints a warning when it detects a Wayland session.

### Windows

1. Install Python. Open `cmd` and run:
   ```bat
   winget install -e --id Python.Python.3.13 --scope user
   ```
   Or download it from [python.org](https://www.python.org/downloads/windows/) and tick **Add python.exe to PATH** in the installer.
2. Open a **new** `cmd` window and check that this prints a version:
   ```bat
   py -3 --version
   ```
3. If you have the project as a zip, right-click it and choose **Extract All**. It won't run from inside the zip.
4. Double-click **`Launch-Windows.bat`**.

Keep the black window open while you use the app. No `pip install` is needed on Windows.

The launcher:
- uses `py -3`, falling back to `python`;
- stops with an explanation if Python or `app.py` is missing;
- waits for a key press when the app stops, so you can read any error.

### macOS

> [!WARNING]
> macOS support has not been tested in this version.

1. Inside the project folder, run this once:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
2. Open **System Settings → Privacy & Security → Accessibility** and enable the app you launch from, such as Terminal. Then restart that app. The control page shows a warning if macOS reports the permission as missing.
3. Start with `.venv/bin/python app.py`, or double-click `Launch-Mac.command`. The launcher uses `.venv/bin/python` if it exists, and `python3` otherwise.
4. When typing into a Mac app, set **Target Machine OS** to **macOS**. The default is Windows / Linux.

## First typing test

`typing-test.html` checks the output for you. It shows PASS, or FAIL with the first line that differs.

1. Start the app.
2. Open `typing-test.html` in a separate browser window. On Linux with Wayland, use these commands so the window can receive typing:
   ```bash
   google-chrome-stable --ozone-platform=x11 --user-data-dir=/tmp/autotyper-chrome --no-first-run --new-window "$PWD/typing-test.html" &
   sleep 4
   google-chrome-stable --user-data-dir=/tmp/autotyper-chrome --new-window http://127.0.0.1:8765
   ```
3. On the test page, click **Copy**.
4. On the autotyper page, click the big box and press **Ctrl+V** (**Cmd+V** on macOS).
5. Set the mode to **Raw Keystrokes** and the speed to **100**.
6. Click **Confirm & Start**, then click inside the empty **right-hand box** on the test page before the countdown ends.
7. Don't touch the mouse or keyboard for about a minute, then read the result.

To check any other app, type the same code there, copy the result, and paste it into the test page's right-hand box. The **Clear** button empties that box for another try.

## Everyday use

1. Paste your code into the big box, or use **Open File** (you can also drag a file onto the box).
2. Choose the mode ([Raw and Smart modes](#raw-and-smart-modes)), the speed and, if you like, a typing profile.
3. Check the duration panel above the Start button: it shows the total time, countdown included, and the expected finish time.
4. Click **Confirm & Start**.
5. Click inside the target, which should be an **empty** file or box.
6. Leave the mouse and keyboard alone until it finishes.
7. Check the result.

**Suggested speeds:** 100 WPM for normal use, 60 WPM through a remote desktop. Raise it only after a clean test.

## Keyboard shortcuts and controls

| Control | What it does |
|---|---|
| **F8** | Pause or resume. Works at any point while typing, including in the middle of a long pause, and resumes with the time that was left |
| **F9** | Emergency stop. Stops within about 20 ms |
| **Pause (F8)** button | Pause |
| **Resume (F8)** button | Waits 5 seconds so you can click back into the target, then resumes |
| **Emergency Stop (F9)** button | Stop. Also cancels a job that is still being planned, before anything is typed |
| **Quit App** or Ctrl+C in the terminal | Close the app |

- **Wayland:** F8 and F9 may only be noticed while an X11-mode window is focused. The page's buttons always work.
- **Planning:** clicking **Confirm & Start** first plans the job; the status badge shows **planning**, and long texts can take a few seconds. Start is disabled at once, so a double click can't start two jobs.
- **During planning:** F8 and F9 only work once typing has started. While a long job is being planned, use the page's Stop button.
- **VS Code:** VS Code also uses F8 and F9; see the [VS Code guide](#vs-code).

## Raw and Smart modes

Most wrong output comes from using the wrong mode.

| Target | Mode |
|---|---|
| Notepad, plain text boxes, comments | **Raw** |
| VS Code with the settings in the [VS Code guide](#vs-code) | **Raw** |
| VS Code with its normal settings | **Smart** (less reliable) |
| KWrite, Kate | **Smart** |
| Code editors on websites | **Smart** |
| Rich text boxes (email, blogs) | **Raw**, then check blank lines |

- **Raw** types exactly what you gave it. If the editor adds its own indentation or brackets, you get them twice.
- **Smart** presses `Esc` before each new line (to close autocomplete popups), clears the editor's automatic indentation, and removes automatic closing brackets. Each of these can be switched off in the settings.
  - It clears indentation with Home, then Shift+End, then Delete. On macOS it uses Cmd+Left, then Cmd+Shift+Right, then Delete.
  - For auto-closed brackets and quotes it presses Delete after each opener, and three Deletes after a triple quote.

> [!CAUTION]
> **Use Smart mode only in an empty file.** It presses Delete after every opening bracket or quote, so it can erase code that follows the cursor.

[Mistake simulation](#mistake-simulation) works in Raw mode only. In Smart mode it is switched off automatically, with a notice.

## Typing behaviour and customisation

By default the page types with a natural rhythm:
- short fast runs;
- small pauses at word and line boundaries;
- the occasional longer pause, as if someone were thinking.

None of this changes *what* is typed, only *when* each key is pressed.

> [!NOTE]
> These are engineering choices that make typing look less mechanical. They are not based on measured human typing data, and the app makes no claim to imitate a real person or to avoid detection.

The **Typing Behaviour** section of the page has a profile selector, seven main controls, and **Advanced typing settings** with ten groups covering all 81 settings. Each setting:
- shows its value and unit, with a short explanation;
- has a ↺ button that puts it back to the profile's value.

Settings that depend on a switched-off feature are greyed out, and each group has its own reset button.

Minimum and maximum values are hard limits: for example, no key is held for less than **Minimum hold time**, even at high speed. If a limit makes typing slower or faster than your WPM, a note says so.

### Main controls

| Control | Meaning |
|---|---|
| Natural timing | Master switch. Off types at an even pace with no pauses; WPM meaning, the minimum and maximum gap and the hold-time settings still apply and stay editable, as do the safety delays. With the Classic profile, this switch turns the original ±25 % timing variation on or off |
| Content type | Auto-detect, Programming code, Natural language or Generic text. Auto picks Generic when unsure |
| WPM meaning | **Base**: WPM is your typing speed and pauses add time. **Target overall**: typing speeds up so the whole job averages your WPM, if that's possible |
| Natural timing strength | How strong the random variation and context effects are. 0 = none, 1 = normal, 2 = double |
| Thinking pause frequency | How often a longer pause happens at a strong boundary, such as a new block or paragraph |
| Burst intensity | How much faster the middle of a fast run is. 1.0 = no bursts |
| Mistake simulation | Off by default. See [Mistake simulation](#mistake-simulation) |

### How WPM is calculated

A "word" is 5 characters, including spaces and line breaks.

| Term | Meaning |
|---|---|
| **Base WPM** | The speed you set. It sets the average speed of ordinary typing. Pauses (thinking, punctuation, between bursts, corrections) and the fixed safety delays for Shift, Enter and editor helpers add time on top |
| **Effective WPM** | Characters ÷ 5 ÷ total predicted minutes, everything included. Normally lower than the base, which is why "actual speed is a little lower" than the speed you set |
| **Active WPM** | Like effective WPM, but leaving out thinking, recovery, contextual and correction pauses |
| **Target overall WPM** | With **WPM meaning = Target overall**, ordinary gaps are sped up or slowed down so the *effective* WPM matches the speed you set |

Limits of the Target overall mode:
- it never shortens the safety delays;
- it never goes past 4x faster or 4x slower than the base speed;
- it keeps every gap within the minimum and maximum gap.

If the target is outside what these limits allow (too fast because of pauses, or too slow because of the maximum gap), the app says which. It shows the slowest and fastest average it can reach and the speed you will actually get.

WPM must be between 1 and 2000.

> [!TIP]
> Profiles control rhythm and pauses, not the base speed. At the same WPM, two profiles differ only by their pauses: Fast Programmer is a little quicker than Natural Balanced because it pauses less, not because it types faster. The WPM you choose has the biggest effect on completion time.

### What each behaviour does

| Behaviour | What it does | Why you might change it |
|---|---|---|
| Timing variation | Varies each gap with a skewed (log-normal) random factor that is bounded and averages close to the base speed | Lower for a steadier rhythm, higher for a looser one |
| Correlated timing | Makes each gap resemble the previous one, so speed changes smoothly instead of jumping | 0 gives independent gaps |
| Typing bursts | Types runs of characters faster, easing in and out over a few characters, with short recovery pauses between runs; bursts can end at word boundaries | Bursts redistribute time without changing the average speed; the recovery pauses add time |
| Thinking pauses | Occasional longer pauses at natural boundaries. In code they fall mostly before new blocks and lines (73–82 % at line starts in a measured sample); in prose, between sentences and paragraphs. Generic text has less structure, so pauses also fall at clause and word boundaries | Frequency, length, spacing and how strongly they prefer meaningful boundaries are all adjustable |
| Code-aware timing | For C/C++, Python, Java, JavaScript/TypeScript, SQL and similar code: fluent keywords and repeated names, slower new identifiers, numbers, operators, brackets and deep nesting, fast indentation, and pauses before statements, blocks, complex lines and after empty lines | Off for an even rhythm in code |
| Prose-aware timing | Pauses at words, commas, sentences and paragraphs, slower capitals, long words, numbers and symbols, faster repeated words. Also used, at half strength, for generic text and for comments in code | Off for an even rhythm in text |
| Content detection | Auto-detect decides between code, prose and generic text, and the programming language, from the text itself | Force a type if detection guesses wrong |
| Keyboard-aware timing | Approximate US QWERTY effort: same finger, hand alternation, distance, Shift and common letter pairs | Timing only; which keys are sent, and other keyboard layouts, are unaffected |
| Speed drift, warm-up and fatigue | Slow wander of speed, a warm-up at the start, occasional slow spells, fatigue that builds up and recovers after long pauses, all within a minimum and maximum speed multiplier | Off for a constant base speed |
| Key dwell | Varies how long each key is held. Shifted characters are held a little longer. Minimum and maximum hold time are hard limits | Raise the minimum for slow remote connections; the page warns if the limits make typing slower or faster than your WPM |
| Mistake simulation | See [below](#mistake-simulation) | Off by default |
| Seeds | Each plan uses a random seed. **New variation** picks another plan with the same settings. After each Start the page picks a new one automatically, so two runs don't look identical | The CLI's `--seed` and the API's `seed` reproduce a plan exactly |

#### Mistake simulation

Mistake simulation is **off by default** and only works in **Raw** mode. When on, the app sometimes:
- types a neighbouring key;
- doubles a letter;
- swaps two letters.

It then pauses as if noticing, presses Backspace and retypes. You can set:
- the mistake rate and which kinds are used;
- how many are noticed straight away and how many after up to a few more letters;
- the recognition delay;
- the Backspace and retype speed.

Limits:
- It only does this inside a word: never near brackets, quotes, indentation or line breaks.
- It never deletes more than it typed itself.
- Before typing starts, the app replays the plan on a simulated text box and refuses to start if the result would differ from your text.

> [!WARNING]
> The app can't see the target window, so:
> - autocomplete, auto-correct, auto-closing brackets or spell checking in the target can turn a correction into wrong text;
> - clicking somewhere else during typing sends the Backspaces to that place;
> - pressing **F9** in the middle of a correction can leave a wrong letter.
>
> Always check the result. Leave mistakes off for anything that matters.

### Compatibility and safety

- Keyboard-aware timing assumes a US QWERTY layout, but only for timing. It doesn't change which keys are sent, so other layouts type exactly as before.
- Shift, Enter, the Newline Delay and the Smart-mode helper keys keep their full safety delays whatever the settings. Modifier keys are always released.
- No pause is longer than **Longest single pause** (8 s by default).
- Requests that don't mention the new settings, and the command line without `--profile`, use the Classic timing, which is the original behaviour.

## Built-in typing profiles

Pick a profile from the **Profile** list. Each one fills in all the settings, which you can then change.

| Profile | Intended use | Typing characteristics | Pauses | Limitations |
|---|---|---|---|---|
| **Classic / Original** | The original behaviour, for comparison or when nothing should change | Every gap varies independently by up to ±25 %; key hold times are random within 75–135 % of the base | None beyond the safety delays | None of the typing-behaviour settings apply |
| **Constant Speed** | Fastest, most even typing | Nearly even rhythm: variation 0.05, no correlation, no bursts, drift, context or keyboard effects | None | Looks mechanical |
| **Natural Balanced** | The default. General-purpose code and text | All natural features at their defaults | Thinking pauses (15 % at strong boundaries, 0.5–2.2 s), burst recovery 60–280 ms, contextual pauses | — |
| **Fast Programmer** | A practised programmer's rhythm | Longer, sharper bursts (1.6×, 8–30 characters), more fluent keywords and repeated names | Fewer and shorter than Natural Balanced: thinking 12 %, 0.4–1.8 s; recovery 50–250 ms | Not faster in active typing: the WPM still sets the speed |
| **Careful Programmer** | Deliberate code | Short bursts (1.1×, 4–12 characters), slower around operators (1.4×), brackets (1.3×), numbers (1.3×) and nesting | Longer pauses before statements, blocks and complex lines; thinking 20 %, 0.7–3 s | Noticeably slower overall |
| **Thinking While Coding** | Code with clear pauses between steps | Default rhythm | Frequent, strongly boundary-bound thinking pauses (45 %, 0.9–4.5 s), long block and statement pauses | The slowest preset in total time |
| **Casual Writer** | Emails, notes, documents | Looser rhythm (variation 0.3), bursts of 5–25 characters, slower capitals | Pauses at words, commas (180 ms), sentences (450 ms) and paragraphs (1.1 s) | Tuned for prose |
| **Remote Desktop Safe** | Typing through a remote desktop | At least 30 ms between keys, gaps at most 1 s, steady holds (15–50 ms), small speed swings (up to 1.15×), weaker keyboard effects | Default pauses; extra newline settle variation | Mistakes stay off. At very high WPM its 15 ms minimum hold makes typing slower than requested (a note says so) |
| **Custom** | Your own starting point | Starts from Natural Balanced; change anything | As configured | — |

The exact values each preset changes are in the [settings reference](#complete-settings-reference).

**Example.** The same file (`sample.py`, 178 characters) at **95 WPM**, Raw mode, seed 42, 10-second countdown, as predicted by the planner:

| Profile | Typing time | With countdown | Effective WPM |
|---|---|---|---|
| Classic / Original | 25.5 s | 35.5 s | 83.9 |
| Constant Speed | 26.9 s | 36.9 s | 79.4 |
| Natural Balanced | 31.6 s | 41.6 s | 67.6 |
| Fast Programmer | 30.4 s | 40.4 s | 70.3 |
| Careful Programmer | 33.8 s | 43.8 s | 63.2 |
| Thinking While Coding | 35.8 s | 45.8 s | 59.6 |
| Casual Writer | 32.2 s | 42.2 s | 66.4 |
| Remote Desktop Safe | 31.2 s | 41.2 s | 68.4 |

Your own text gives different numbers. Use [Compare typing times](#compare-typing-times) to see them.

### Recommended settings

| Situation | Suggestion |
|---|---|
| Code in a local editor | Natural Balanced or Fast Programmer, 80 to 120 WPM |
| Code over a remote desktop | Remote Desktop Safe, around 60 WPM, Raw mode with the settings in the [VS Code guide](#vs-code) |
| Emails, notes, documents | Casual Writer, 60 to 90 WPM |
| Fastest reliable typing | Constant Speed or Classic |

## Time estimation and live progress

### Before you start

The panel just above **Confirm & Start** shows the **total completion time** in large type, together with:
- the estimated typing time, the countdown, and the total of both;
- the expected local finish time if you start now;
- characters, lines, target WPM and predicted effective WPM;
- **Duration breakdown**, with these rows:
  - active typing (key gaps and holds);
  - Shift and modifier settle;
  - thinking pauses;
  - burst recovery pauses;
  - contextual pauses;
  - mistake corrections;
  - newlines and editor helpers.

  Every second is counted in exactly one row. The rows add up to the total typing time, and percentages are shares of the total completion time, countdown included.

When the estimate updates:
- **Automatically**, whenever the text or anything that affects timing changes: typing, pasting, Tab, opening or dropping a file, Clear, WPM, profile, any timing or mistake setting, Raw/Smart mode, newline delay or editor options.
- **Without replanning**, when only the countdown changes: just the totals are recomputed.
- **Visibly**, while it recalculates: the old numbers are dimmed and marked **calculating…** or **outdated**.

The estimate is worked out from the exact plan that Start will type: same text, settings and random seed. It is not an extrapolation, and the started job confirms that its plan matches the estimate.

> [!NOTE]
> It is still an estimate, not a guarantee. Your computer, the keyboard backend, a remote desktop and the target app all add delays of their own.
> - **Measured:** in this project's tests on one Linux machine, real key presses into a private virtual display finished within about ±1.2 % of the estimate, and the live remaining time was never more than about 0.4 s off.
> - **Not measured:** Windows, macOS and remote desktops.

**Worked example** (planner output for `sample.py`, 178 characters in 9 lines, Natural Balanced, Raw mode, 95 WPM, seed 42, 10-second countdown):

| Row | Time | Share of total completion time |
|---|---|---|
| Active typing (key gaps and holds) | 24.5 s | 58.9 % |
| Shift and modifier settle | 3.1 s | 7.5 % |
| Thinking pauses | 0 s | 0.0 % |
| Burst recovery pauses | 1.7 s | 4.2 % |
| Contextual pauses | 0.68 s | 1.6 % |
| Mistake corrections | 0 s | 0.0 % |
| Newlines and editor helpers | 1.6 s | 3.8 % |
| **Total typing time** | **31.6 s** | 76.0 % |
| Countdown | 10 s | 24.0 % |
| **Total completion time** | **41.6 s** | 100 % |

The predicted effective WPM is 67.6, below the 95 base: the gap is the pauses plus the Shift, Enter and other safety delays.

### While typing

Once a job starts, the panel switches to live progress:
- elapsed typing time;
- estimated time remaining;
- progress;
- current effective WPM;
- characters done and remaining;
- the expected finish time.

How the remaining time behaves:
- **It comes from the plan itself**, not from extrapolating the percentage done. It already knows about upcoming long pauses and corrections, and decreases smoothly during a long pause.
- **It adapts gradually:** after a few seconds it is gently corrected by the measured speed (by at most −20 % / +25 %, phased in) if the computer runs slower or faster than planned.
- **Pauses:** paused time is not counted, the remaining time freezes while paused, and the expected finish time moves on.
- **Resume:** the finish time includes the 5-second resume countdown of the **Resume** button.
- **Countdown:** the panel counts down to the expected finish.

When the job finishes, the panel shows the predicted and actual duration and the difference in percent. That summary stays until you change the text or a setting, including any change made while the job was running. A dry run skips all waits, so no error figure is shown for it.

### Compare typing times

**Compare typing times**, below the duration panel, plans your text with every built-in profile at your current WPM and countdown. It:
- shows the typing time, the total with countdown and the effective WPM for each profile;
- highlights the profile you are using;
- lets you switch with **Use**.

It is calculated only when you open it or press **Compare profiles**, and all profiles use the same seed.

### Limits

| Limit | Value |
|---|---|
| Estimate before starting | Up to 300,000 characters (larger texts show their plan once the job starts) |
| Profile comparison and Finish within | Up to 100,000 characters |
| Preview with a timeline | Up to 200,000 characters; the first 60,000 keystrokes are animated, the statistics cover the whole text |
| Request size | 2 MiB |

Planning takes about 1 s per 100,000 characters (about 2 s in overall-WPM mode). Estimates are debounced and cancelled when superseded, so typing in a large text doesn't queue up work. Automatic estimates wait while a job is running, so planning never competes with typing.

### Differences between systems

- The cost model assumes the Shift and modifier settle times of the Quartz and Win32 backends.
- With `pynput` on Linux, real runs finished slightly early (up to about 1 %).
- Slow machines, remote desktop links and busy target apps can add time that the plan cannot know about.

## Finish within

**Finish within…**, below the duration panel, works out the **slowest whole-number WPM** that finishes your text, countdown included, within a time you enter (hours, minutes, seconds). It:
- uses the real planner with your current profile and settings;
- shows the predicted completion time;
- offers **Apply this WPM**.

It never turns features off, bypasses safety limits or changes your text.

- **Not achievable:** if the time is too short, it says why (the countdown alone uses it up, or pauses and safety delays don't get shorter with speed). It also shows the shortest possible time with the current settings.
- **The search is not a simple bisection.** Typing time does not always fall as WPM rises: above 250 WPM keys are held for less time, so with a fixed hold time, 251 WPM can take longer than 250. The search checks the two speed ranges (1–250 and 251–2000 WPM) separately and returns the lowest WPM that fits. The minimum duration it reports is the fastest of both ranges.

**Worked example** (same `sample.py`, Natural Balanced, Raw, seed 42, 10-second countdown):

| Budget | Result |
|---|---|
| 40 s | Required speed **102 WPM**: typing 29.9 s + 10 s countdown = 39.9 s. Fastest possible: 15.5 s at 2000 WPM. 8 plans evaluated |
| 15 s | Not achievable: "Even at the fastest setting (2000 WPM) this text takes about 16s with the current profile, because pauses, newline and safety delays do not get shorter with speed." |

## Live Preview

Click **Preview** (or use the **Live Preview** panel) to watch your text being typed inside the page. You can preview your own text, a code sample or a prose sample at real time, 2x, 5x, 10x or instantly, and pause, resume, restart or stop.

The preview uses exactly the same plan as real typing, including the same random choices, so its numbers match what Start will do. Its timeline lasts exactly as long as the estimate, including the settle delay after the last key.

It shows:
- simulated typos before they are corrected;
- the predicted speed, duration, thinking pauses, corrections and total pause time;
- a small chart of recent gaps between keys, coloured for typing, burst recovery, thinking and mistakes.

It never sends keystrokes. Very long texts show their first 60,000 keystrokes; the statistics always cover the whole text. Clicking Stop while a preview is still being prepared cancels it.

## Custom profile management

- **Save** keeps your changes as your own profile. If a built-in profile is selected, you're asked for a name.
- **Duplicate**, **Rename** and **Delete** work on your own profiles.
- **Reset** undoes unsaved changes. The note under the profile list shows when there are unsaved changes.
- **Export** downloads the profile as a `.autotyper-profile.json` file. **Import** loads one. Broken or incompatible files are rejected with an explanation.

Names can have up to 60 characters. If a name is already used, a free one such as `Name (2)` is picked, and renaming tells you when that happened.

Profiles and your last choice of profile, settings and WPM are kept in this browser's local storage for this page address. Your pasted code is never stored. If the app had to use a port other than 8765, the page address differs and saved profiles appear missing until it runs on the usual port again; Export and Import move them.

An exported file looks like this (shortened; real files list every setting):

```json
{
  "format": "code-autotyper-profile",
  "schema_version": 1,
  "name": "My Fast",
  "base_preset": "fast_programmer",
  "settings": {
    "enabled": true,
    "burst_speed": 1.6,
    "thinking_frequency": 0.12
  }
}
```

How files are checked on import:
- Settings missing from the file are taken from its `base_preset`.
- Unknown settings are ignored with a warning.
- Out-of-range values, a newer `schema_version` or a different `format` are rejected.

The same files work with the command line (`--pacing-config`) and the API (`/pacing/validate`).

## Linux and Wayland compatibility

On Linux the app can only type into X11 windows. Wayland apps receive nothing, but most apps can be opened in X11 mode (XWayland).

**Close the app completely first**, including any tray icon, then start it with one of these:

| Target app | Command |
|---|---|
| Chrome | `google-chrome-stable --ozone-platform=x11` |
| Chromium | `chromium --ozone-platform=x11` |
| Firefox | `MOZ_ENABLE_WAYLAND=0 firefox` |
| VS Code | `code --ozone-platform=x11` |
| KWrite | `QT_QPA_PLATFORM=xcb kwrite` |
| Kate and other Qt apps | `QT_QPA_PLATFORM=xcb kate` |
| RustDesk and other GTK apps | `GDK_BACKEND=x11 rustdesk` |

If the desktop asks to allow remote control or input, allow it.

Only the **target** app needs this. The autotyper page can stay in your normal browser.

Further notes:
- On Wayland, F8 and F9 may only be noticed while an X11-mode window is focused. The page's buttons always work.
- On X11, the `pynput` backend sends real key presses through the XTEST extension when available, including real Shift presses, which remote desktop clients handle better than synthetic characters. It also fixes keyboard layouts where `|` would be typed as `>`.

## Target application configuration

### VS Code

VS Code's autocomplete popup can swallow a line break, and in Smart mode that can delete a whole line. For dependable output, add these to `settings.json` and use **Raw** mode:

```json
"editor.autoIndent": "none",
"editor.autoClosingBrackets": "never",
"editor.autoClosingQuotes": "never",
"editor.autoClosingComments": "never",
"editor.quickSuggestions": { "other": "off", "comments": "off", "strings": "off" },
"editor.suggestOnTriggerCharacters": false,
"editor.acceptSuggestionOnEnter": "off",
"editor.acceptSuggestionOnCommitCharacter": false,
"editor.formatOnType": false,
"editor.detectIndentation": false,
"html.autoClosingTags": false
```

Remove them when you're done, because they turn off features you'll want for normal work. A separate VS Code profile is a tidy way to keep them apart.

VS Code also uses F8 (jump to next error) and F9 (breakpoint). Remove both in **Keyboard Shortcuts**, or pausing can move your cursor.

### KWrite and Kate

Use **Smart** mode in an empty file. On Wayland, open the editor in X11 mode.

### Notepad

Use **Raw** mode in an empty file.

### Websites

- **Code editors on a page:** clear the starter code first, then use **Smart** mode. Tests passed on pages using Monaco, Ace and CodeMirror 5.
- **Plain text boxes:** use **Raw** mode.
- **Chat boxes:** Enter usually sends the message, so type single lines only.
- **Single-line fields:** a line break may submit the form.
- **Fullscreen pages and pop-ups:** Smart mode presses `Esc`, which can close them.

Keep the website and the autotyper page in separate windows.

### RustDesk, from Linux to a Windows PC

Try RustDesk's shared clipboard first: copy on Linux and press Ctrl+V on the Windows PC. If you need typing instead:

1. On Wayland, quit RustDesk fully and start it with `GDK_BACKEND=x11 rustdesk`.
2. Connect. In the session toolbar, open the keyboard menu and choose **Map mode**.
3. On the Windows PC, set the keyboard layout to English (US or India) and turn Caps Lock off.
4. Type a few letters by hand. If they don't arrive, fix RustDesk's keyboard permission first.
5. In the autotyper, set **Target Machine OS** to **Windows / Linux** and the speed to **60**. The **Remote Desktop Safe** profile is a good starting point.
6. Click Start, then click inside the target in the RustDesk window.

You can also run the autotyper directly on the Windows PC, which avoids the remote keyboard entirely.

### Other remote desktop tools

The same rules apply:
- use X11 mode on Wayland;
- send physical keys or scan codes if the tool offers it;
- match the keyboard layouts;
- start slowly.

**Target Machine OS means the computer that receives the typing**, not the one running the app.

## Complete settings reference

### Application settings

These are the controls above the Typing Behaviour section. The defaults are the page's.

| Setting | Default | Meaning |
|---|---|---|
| Speed (WPM) | 95 | Base typing speed; see [How WPM is calculated](#how-wpm-is-calculated). The actual (effective) speed is a little lower because pauses and safety delays add time. Slider 25–2000, number box 15–2000; the API accepts 1–2000 |
| Countdown (seconds) | 10 | Time to click inside the target. The page offers 0–60; the API accepts up to 3600 |
| Target Editor Mode | Smart | See [Raw and Smart modes](#raw-and-smart-modes) |
| Target Machine OS | Windows / Linux | The computer receiving the typing. macOS uses Cmd instead of Home/End in Smart mode |
| Keystroke Backend | Auto | Leave as is. Auto picks Quartz on macOS, Windows SendInput on Windows and `pynput` on Linux |
| Newline Delay (ms) | 160 | Wait after each Enter. Raise it for slow connections (40–600 on the page) |
| Clear editor auto-indent on newlines | On | Smart mode only |
| Strip auto-closed brackets/quotes | On | Smart mode only; empty files only |
| Dismiss autocomplete popup (Esc before Enter) | On | Smart mode only |
| Send literal Tab keys | Off | Turn on for Go and Makefiles; otherwise tabs become 4 spaces |
| Normalize smart quotes & CRLF to plain ASCII | On | Turns curly quotes into plain ones and non-breaking spaces into spaces, and removes zero-width spaces and byte-order marks. Windows line endings are always converted, whatever this setting |

The original "Smooth natural typing cadence" toggle (varies the delay between keys by up to 25 %) is now the **Natural timing** switch in the Typing Behaviour section: with the Classic profile selected, it turns that variation on or off.

> [!NOTE]
> Defaults differ slightly outside the page:
> - **`run.py`:** 95 WPM, 10 s countdown, Smart mode with bracket stripping.
> - **`autotyper.py`:** 16 characters per second (192 WPM) unless `--wpm` is given, a 5 s countdown, a 0.14 s newline delay, and no bracket stripping unless `--eof-strip-autoclose`.
> - **The HTTP API:** 16 characters per second unless `wpm` is sent, a 10 s countdown, a 0.16 s newline delay, and no bracket stripping.
>
> The command line and the API use the Classic timing unless a profile is given.

### Typing behaviour settings

All 81 settings come from the schema in `human_pacing.py`; `GET /pacing/schema` returns the same list. The key is the name used in profile files, `--set KEY=VALUE` and the API's `pacing` object. Times are in milliseconds unless stated; × marks a multiplier.

<details>
<summary><strong>Typing behaviour</strong> (4 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Natural timing (main control) | `enabled` | On | On / Off | — | Master switch. Off: constant gaps and hold times, no pauses. WPM meaning, the minimum/maximum gap and the hold-time settings still apply, as do safety delays. |
| Content type (main control) | `content_type` | `auto` | `auto`, `code`, `prose`, `generic` | — | How the text is analysed. Auto-detect falls back to Generic when unsure. |
| WPM meaning (main control) | `wpm_mode` | `base` | `base`, `overall` | — | Base: WPM sets the typing speed and pauses add extra time. Overall: typing speeds up to make the whole job average the target WPM, if possible. |
| Natural timing strength (main control) | `strength` | 1× | 0–2× | — | Scales random variation, context effects and keyboard effects. 0 = none, 1 = normal. |

</details>

<details>
<summary><strong>Basic timing</strong> (5 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Random variation | `variation_enabled` | On | On / Off | — | Vary each gap with a skewed (log-normal) random factor. |
| Variation spread | `timing_variation` | 0.25 | 0–1 | Random variation | Log-normal sigma. 0.25 keeps most gaps within roughly -40%..+60% of the base. |
| Rhythm correlation | `timing_correlation` | 0.35 | 0–0.95 | Random variation | How much each gap resembles the previous one (0 = independent). |
| Minimum gap | `min_delay_ms` | 0 ms | 0–500 ms | — | Shortest allowed gap between ordinary keys (0 = only the built-in safety floor). |
| Maximum gap | `max_delay_ms` | 1200 ms | 20–5000 ms | — | Longest ordinary gap before pauses are added. |

</details>

<details>
<summary><strong>Burst behaviour</strong> (8 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Typing bursts | `burst_enabled` | On | On / Off | — | Type runs of characters faster, separated by short recovery pauses. |
| Burst intensity (main control) | `burst_speed` | 1.3× | 1–3× | Typing bursts | Speed-up inside a burst. 1.0 = no speed-up. |
| Shortest burst | `burst_min_chars` | 6 chars | 2–200 chars | Typing bursts | Minimum characters in one burst. |
| Longest burst | `burst_max_chars` | 22 chars | 2–400 chars | Typing bursts | Maximum characters in one burst. |
| Burst ramp | `burst_ramp_chars` | 3 chars | 0–20 chars | Typing bursts | Characters used to ease into and out of burst speed. |
| Recovery pause min | `burst_pause_min_ms` | 60 ms | 0–5000 ms | Typing bursts | Shortest pause between bursts. |
| Recovery pause max | `burst_pause_max_ms` | 280 ms | 0–10000 ms | Typing bursts | Longest pause between bursts. |
| End bursts at word boundaries | `burst_word_boundaries` | On | On / Off | Typing bursts | Delay the end of a burst (up to 8 characters) until a word or token boundary. |

</details>

<details>
<summary><strong>Thinking pauses</strong> (6 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Thinking pauses | `thinking_enabled` | On | On / Off | — | Occasional longer pauses at natural boundaries: in code mostly before new blocks and lines, in prose between sentences and paragraphs. Generic text has less structure, so pauses also fall at clause and word boundaries. |
| Thinking pause frequency (main control) | `thinking_frequency` | 0.15 | 0–1 | Thinking pauses | Chance of a pause at the strongest boundaries (new block or paragraph). Weaker boundaries get a smaller share. |
| Shortest thinking pause | `thinking_min_ms` | 500 ms | 100–30000 ms | Thinking pauses | — |
| Longest thinking pause | `thinking_max_ms` | 2200 ms | 100–60000 ms | Thinking pauses | — |
| Context sensitivity | `thinking_context` | 0.8 | 0–1 | Thinking pauses | 1 = pauses strongly prefer meaningful boundaries; 0 = any word boundary is equally likely. |
| Minimum spacing | `thinking_min_gap_chars` | 30 chars | 0–2000 chars | Thinking pauses | Characters that must be typed between two thinking pauses. |

</details>

<details>
<summary><strong>Code-specific behaviour</strong> (14 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Code-aware timing | `code_context_enabled` | On | On / Off | — | Adjust timing for keywords, identifiers, operators, brackets and line structure. |
| Keyword fluency | `keyword_speed` | 1.2× | 0.5–3× | Code-aware timing | Speed factor for language keywords (for, return, SELECT...). >1 = faster. |
| New identifier slowdown | `identifier_new_slowdown` | 1.15× | 0.5–3× | Code-aware timing | Slow-down for the first use of a name. >1 = slower. |
| Repeated identifier fluency | `identifier_repeat_speed` | 1.2× | 0.5–3× | Code-aware timing | Speed factor for names already typed earlier. >1 = faster. |
| Number slowdown | `number_slowdown` | 1.15× | 0.5–3× | Code-aware timing | — |
| Operator slowdown | `operator_slowdown` | 1.2× | 0.5–3× | Code-aware timing | Applies to the first character of an operator; the rest of ==, <<, ++ is fluent. |
| Bracket and quote slowdown | `bracket_slowdown` | 1.15× | 0.5–3× | Code-aware timing | — |
| Nesting slowdown | `nesting_slowdown` | 0.06 per level | 0–0.5 per level | Code-aware timing | Extra slow-down per bracket nesting level beyond the first. |
| Comment and string fluency | `comment_speed` | 1.1× | 0.5–3× | Code-aware timing | Speed factor for text inside comments and strings. >1 = faster. |
| Indentation speed | `indent_speed` | 1.8× | 0.5–5× | Code-aware timing | Speed factor for leading spaces. >1 = faster. |
| New statement pause | `statement_pause_ms` | 90 ms | 0–3000 ms | Code-aware timing | Pause before an ordinary new line of code. |
| Block pause | `block_pause_ms` | 260 ms | 0–5000 ms | Code-aware timing | Pause before a function/class declaration or after a closed block. |
| After empty line pause | `empty_line_pause_ms` | 180 ms | 0–5000 ms | Code-aware timing | — |
| Complex line pause | `complex_line_pause_ms` | 160 ms | 0–5000 ms | Code-aware timing | Pause before lines with many operators and brackets. |

</details>

<details>
<summary><strong>Prose-specific behaviour</strong> (10 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Prose-aware timing | `prose_context_enabled` | On | On / Off | — | Pauses at words, commas, sentences and paragraphs (also used for Generic text). |
| Word pause | `word_pause_ms` | 35 ms | 0–2000 ms | Prose-aware timing | — |
| Comma pause | `comma_pause_ms` | 140 ms | 0–3000 ms | Prose-aware timing | Pause after , ; and : |
| Sentence pause | `sentence_pause_ms` | 320 ms | 0–5000 ms | Prose-aware timing | Pause after . ? and ! |
| Paragraph pause | `paragraph_pause_ms` | 650 ms | 0–10000 ms | Prose-aware timing | — |
| Capital letter slowdown | `capital_slowdown` | 1.2× | 0.5–3× | Prose-aware timing | — |
| Long word length | `long_word_chars` | 8 chars | 3–30 chars | Prose-aware timing | Words at least this long count as long. |
| Long word slowdown | `long_word_slowdown` | 1.1× | 0.5–3× | Prose-aware timing | — |
| Repeated word fluency | `repeated_word_speed` | 1.1× | 0.5–3× | Prose-aware timing | >1 = words used before are typed faster. |
| Numbers and symbols slowdown | `symbol_slowdown` | 1.25× | 0.5–3× | Prose-aware timing | — |

</details>

<details>
<summary><strong>Keyboard-aware timing</strong> (2 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Keyboard-aware timing | `keyboard_enabled` | On | On / Off | — | Approximate QWERTY effort: same finger, hand alternation, distance, Shift, common letter pairs. Timing only; keyboard layout handling is unchanged. |
| Keyboard effect strength | `keyboard_strength` | 0.5 | 0–1 | Keyboard-aware timing | — |

</details>

<details>
<summary><strong>Mistakes and corrections</strong> (11 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Mistake simulation (main control) | `mistakes_enabled` | Off | On / Off | — | Raw mode only. Types an occasional wrong letter, then deletes and retypes it. Autocomplete or auto-correct in the target can break corrections. |
| Mistake probability | `mistake_rate` | 0.02 | 0–0.2 | Mistake simulation | Chance per eligible letter or digit inside a word. |
| Adjacent-key substitution | `typo_substitution` | On | On / Off | Mistake simulation | — |
| Accidental repetition | `typo_repetition` | On | On / Off | Mistake simulation | — |
| Swapped letters | `typo_transposition` | On | On / Off | Mistake simulation | — |
| Immediate correction share | `immediate_correction` | 0.6 | 0–1 | Mistake simulation | Share of mistakes noticed straight away; the rest after a few more letters. |
| Max letters before noticing | `max_recognition_chars` | 3 chars | 1–6 chars | Mistake simulation | Delayed corrections notice the mistake after 1..this many letters (same word only). |
| Recognition delay min | `recognition_min_ms` | 180 ms | 0–5000 ms | Mistake simulation | — |
| Recognition delay max | `recognition_max_ms` | 600 ms | 0–10000 ms | Mistake simulation | — |
| Backspace speed | `backspace_speed` | 1.5× | 0.5–4× | Mistake simulation | Speed of Backspace presses relative to normal typing. |
| Retype speed | `retype_speed` | 0.9× | 0.3–3× | Mistake simulation | Speed when retyping the corrected letters. |

</details>

<details>
<summary><strong>Speed drift and fatigue</strong> (13 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Speed drift | `drift_enabled` | On | On / Off | — | Slow, non-periodic changes of speed: warm-up, drift, slow spells, fatigue. |
| Warm-up length | `warmup_chars` | 80 chars | 0–5000 chars | Speed drift | Characters taken to reach full speed (0 = no warm-up). |
| Warm-up start speed | `warmup_start_speed` | 0.8× | 0.3–1× | Speed drift | — |
| Drift amount | `drift_amount` | 0.08 | 0–0.5 | Speed drift | Typical size of slow speed wander (log scale). |
| Drift timescale | `drift_timescale_chars` | 250 chars | 10–10000 chars | Speed drift | Roughly how many characters a speed change lasts. |
| Slow spells | `slow_period_rate` | 0.5 per 1000 chars | 0–20 per 1000 chars | Speed drift | Average number of slow spells per 1000 characters. |
| Slow spell speed | `slow_period_speed` | 0.75× | 0.3–1× | Speed drift | Speed at the deepest point of a slow spell. |
| Slow spell length | `slow_period_chars` | 60 chars | 5–2000 chars | Speed drift | — |
| Fatigue | `fatigue_per_1000` | 0.01 per 1000 chars | 0–0.3 per 1000 chars | Speed drift | Speed lost per 1000 characters typed without a long pause. |
| Maximum fatigue | `fatigue_max` | 0.12 | 0–0.6 | Speed drift | — |
| Recovery after long pauses | `pause_recovery` | 0.4 | 0–1 | Speed drift | Share of fatigue removed by a pause of 1.5 s or more. |
| Minimum speed multiplier | `speed_min` | 0.6× | 0.2–1× | Speed drift | — |
| Maximum speed multiplier | `speed_max` | 1.35× | 1–3× | Speed drift | — |

</details>

<details>
<summary><strong>Key dwell</strong> (6 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Dwell variation | `dwell_enabled` | On | On / Off | — | Vary how long each key is held down. |
| Average hold time | `dwell_mean_ms` | 0 ms | 0–200 ms | — | 0 = automatic (20 ms at normal speeds, shorter above 250 WPM), kept within the minimum and maximum hold time below. |
| Hold time variation | `dwell_variation` | 0.25 | 0–0.8 | Dwell variation | Log-normal sigma of the hold time. |
| Minimum hold time | `dwell_min_ms` | 2 ms | 2–150 ms | — | No key is held for less than this. Above the automatic hold time it makes typing slower than the WPM setting. |
| Maximum hold time | `dwell_max_ms` | 60 ms | 2–300 ms | — | No key is held for longer than this. |
| Shifted key hold factor | `modifier_dwell_factor` | 1.15× | 0.5–2.5× | — | Hold multiplier for characters typed with Shift. Shift itself keeps the backend's fixed settle delay. |

</details>

<details>
<summary><strong>Safety and compatibility</strong> (2 settings)</summary>

| Setting | Key | Default | Range | Depends on | What it does |
|---|---|---|---|---|---|
| Longest single pause | `max_pause_ms` | 8000 ms | 500–60000 ms | — | Hard cap on any one pause (thinking, recovery, context or correction). |
| Newline settle variation | `newline_variation` | 0.2 | 0–1 | — | Adds 0..this share to the Newline Delay. Never shortens it. |

</details>

**Rules that apply across settings:**
- Each minimum must not exceed its maximum: gap, burst length, recovery pause, thinking pause, recognition delay, hold time, and speed multiplier.
- `thinking_max_ms`, `burst_pause_max_ms` and `recognition_max_ms` must not exceed `max_pause_ms`.
- A non-zero `dwell_mean_ms` must lie between `dwell_min_ms` and `dwell_max_ms`.
- `speed_min` must be at most 1 and `speed_max` at least 1.
- If mistake simulation is on, at least one mistake type must be on.
- With natural timing off, only `wpm_mode`, `min_delay_ms`, `max_delay_ms`, `dwell_mean_ms`, `dwell_min_ms`, `dwell_max_ms` and `modifier_dwell_factor` still apply.

The page keeps pairs consistent as you edit, and the server rejects invalid combinations with an explanation.

<details>
<summary><strong>Values each built-in profile changes</strong> (everything else is the default)</summary>

| Profile | Settings changed from the defaults |
|---|---|
| Classic / Original (`classic`) | Not a settings profile: the original timing (±25 % variation, no pauses). |
| Constant Speed (`constant`) | `burst_enabled` Off, `thinking_enabled` Off, `code_context_enabled` Off, `prose_context_enabled` Off, `keyboard_enabled` Off, `drift_enabled` Off, `mistakes_enabled` Off, `timing_variation` 0.05, `timing_correlation` 0, `dwell_variation` 0.05, `newline_variation` 0 |
| Natural Balanced (`natural_balanced`) | None (uses every default). |
| Fast Programmer (`fast_programmer`) | `burst_speed` 1.6, `burst_min_chars` 8, `burst_max_chars` 30, `burst_pause_min_ms` 50, `burst_pause_max_ms` 250, `thinking_frequency` 0.12, `thinking_min_ms` 400, `thinking_max_ms` 1800, `keyword_speed` 1.35, `identifier_repeat_speed` 1.35, `timing_variation` 0.22, `statement_pause_ms` 60, `block_pause_ms` 200, `complex_line_pause_ms` 120, `warmup_chars` 40, `drift_amount` 0.06, `speed_max` 1.5 |
| Careful Programmer (`careful_programmer`) | `burst_speed` 1.1, `burst_min_chars` 4, `burst_max_chars` 12, `timing_variation` 0.2, `timing_correlation` 0.5, `operator_slowdown` 1.4, `bracket_slowdown` 1.3, `number_slowdown` 1.3, `nesting_slowdown` 0.1, `statement_pause_ms` 220, `block_pause_ms` 500, `complex_line_pause_ms` 400, `thinking_frequency` 0.2, `thinking_min_ms` 700, `thinking_max_ms` 3000, `speed_max` 1.2 |
| Thinking While Coding (`thinking_coding`) | `thinking_frequency` 0.45, `thinking_min_ms` 900, `thinking_max_ms` 4500, `thinking_context` 0.95, `thinking_min_gap_chars` 20, `block_pause_ms` 600, `statement_pause_ms` 200, `complex_line_pause_ms` 500, `pause_recovery` 0.6 |
| Casual Writer (`casual_writer`) | `word_pause_ms` 50, `comma_pause_ms` 180, `sentence_pause_ms` 450, `paragraph_pause_ms` 1100, `timing_variation` 0.3, `burst_speed` 1.35, `burst_min_chars` 5, `burst_max_chars` 25, `thinking_frequency` 0.2, `capital_slowdown` 1.25 |
| Remote Desktop Safe (`remote_safe`) | `min_delay_ms` 30, `max_delay_ms` 1000, `timing_variation` 0.15, `burst_speed` 1.1, `dwell_min_ms` 15, `dwell_max_ms` 50, `dwell_variation` 0.15, `keyboard_strength` 0.3, `speed_max` 1.15, `newline_variation` 0.3, `mistakes_enabled` Off |
| Custom (`custom`) | None (uses every default). |

</details>

## Troubleshooting

| Problem | Fix |
|---|---|
| Nothing is typed on Linux | The target is a Wayland window. See [Linux and Wayland compatibility](#linux-and-wayland-compatibility). |
| Nothing is typed on Windows | The target may be running as administrator. Open it normally. |
| Nothing is typed on macOS | Grant Accessibility permission and restart the terminal. |
| Nothing reaches the remote PC | Check that typing by hand works, then use X11 mode and Map mode. |
| Text goes into the wrong window | Use a longer countdown and click the target sooner. |
| Doubled indentation or brackets | Use Smart mode, or apply the VS Code settings with Raw. |
| A line is missing | Turn off autocomplete in the editor, or lower the speed. |
| Letters are missing | Lower the speed to 60 and raise Newline Delay, or try the Remote Desktop Safe profile. |
| Wrong symbols | Match the keyboard layouts. Use US English if unsure. |
| Capitals are swapped | Turn Caps Lock off. |
| Existing code was deleted | Smart mode was used in a file with content. Undo, and use an empty file. |
| A wrong letter is left behind | Mistake simulation was on and the target interfered with a correction, or the job was stopped mid-correction. Turn mistakes off. |
| Page doesn't open | Go to `http://127.0.0.1:8765`, or the address shown in the terminal (the app picks another port if 8765 is busy). |
| Saved profiles are missing | The app is running on a different port, so the browser treats it as a different site. Use port 8765, or Export and Import the profiles. |
| "Stopped before typing started" | Stop was pressed while the job was being planned. Nothing was typed. |
| "A typing job is already running" | Only one job runs at a time. Stop the current one first. |
| The estimate says "outdated: update failed" | The page could not reach the app after several tries. Check that the app is still running, then click **Retry estimate**. |
| "Estimate unavailable" for a long text | Estimates are limited to 300,000 characters. The job can still run; its plan is shown when it starts. |
| "Target overall speed … is not reachable" | Pauses, safety delays or the minimum/maximum gap make that average impossible. Change the target, reduce pauses, or set WPM meaning to Base. |
| Typing is slower than the WPM | Expected: pauses and safety delays add time (see effective WPM). A high minimum gap or minimum hold time also slows typing; the page shows a note. |
| `Python 3 was not found` | Install Python, then open a new terminal. |
| `app.py was not found` | Extract the zip first. |
| `No module named pynput` | Run the `pip install` step and start with `.venv/bin/python`. |

## Command-line interface

Use `.venv/bin/python` on Linux and macOS, and `py -3` on Windows. In the examples below, `sample.py` and `input_code.txt` are in the repository. `Makefile`, `notes.txt` and `my-profile.autotyper-profile.json` stand for your own files.

```bash
# Start the page on another port, without opening a browser
.venv/bin/python app.py --port 9000 --no-browser

# Preview a file without typing
.venv/bin/python run.py sample.py --dry-run

# Type a file in Raw mode after a 10-second countdown
.venv/bin/python run.py sample.py --mode raw --wpm 100 --countdown 10

# Smart mode (VS Code and similar editors; empty file only)
.venv/bin/python run.py sample.py --mode vscode --wpm 100

# Keep real tabs
.venv/bin/python autotyper.py Makefile --mode raw --keep-tabs --wpm 100 --countdown 10

# Read from standard input
cat sample.py | .venv/bin/python autotyper.py - --mode raw --wpm 100

# Type the macOS clipboard (macOS only: uses pbpaste)
.venv/bin/python autotyper.py --clipboard --mode raw --wpm 100
```

`run.py` types `input_code.txt` if you don't name a file. It shows a preview and asks you to press Enter before the countdown; add `--yes` to skip the question. `run.py` strips auto-closed brackets in Smart mode by default (`--no-strip-autoclose` turns that off); with `autotyper.py`, add `--eof-strip-autoclose`. Add `--help` to either for every option.

Typing behaviour options work with both `run.py` and `autotyper.py`. Without `--profile` you get the Classic timing.

```bash
# List profiles
.venv/bin/python autotyper.py --list-profiles

# Preview a natural plan and its predicted statistics, without typing
.venv/bin/python autotyper.py sample.py --mode raw --profile natural_balanced --seed 42 --dry-run --stats

# Change single settings
.venv/bin/python run.py sample.py --profile thinking_coding --set thinking_frequency=0.3 --set burst_speed=1.5

# Make the whole job average 70 WPM, pauses included
.venv/bin/python run.py sample.py --profile casual_writer --wpm 70 --wpm-mode overall

# Use a profile exported from the page
.venv/bin/python run.py sample.py --pacing-config my-profile.autotyper-profile.json

# Raw mode with mistake simulation
.venv/bin/python run.py notes.txt --mode raw --profile casual_writer --mistakes

# Force a content type
.venv/bin/python run.py notes.txt --mode raw --profile natural_balanced --content-type prose --dry-run
```

The same `--seed` with the same settings and text always gives the same plan. Without `--seed`, each run gets a new random plan.

`--stats` prints the profile, seed, content type, predicted effective and active WPM, the full duration breakdown, the countdown and the total completion time. After a real run, both tools print the measured time next to the estimate. Warnings, for example an unreachable overall target, go to standard error. Invalid values exit with status 2 and list every problem.

<details>
<summary><strong><code>app.py</code> options</strong></summary>

| Option | Default | Meaning |
|---|---|---|
| `--port PORT` | 8765 | Preferred port; if it is busy, a free port is used and printed |
| `--no-browser` | off | Don't open the page automatically |

</details>

<details>
<summary><strong><code>run.py</code> options</strong></summary>

| Option | Default | Meaning |
|---|---|---|
| `file` | `input_code.txt` | File to type |
| `--countdown N` | 10 | Seconds before typing |
| `--wpm N` | 95 | Speed, 1–2000 |
| `--mode {vscode,raw}` | `vscode` | Smart (`vscode`) or Raw |
| `--remote-os {win,mac}` | `win` | The computer receiving the typing |
| `--backend {auto,quartz,pynput}` | `auto` | Keystroke backend (auto picks Win32 SendInput on Windows) |
| `--no-strip-autoclose` | off | Don't press Delete after auto-closed brackets in Smart mode |
| `--no-clear-indent` | off | Don't clear auto-indentation in Smart mode |
| `--yes`, `-y` | off | Skip the confirmation prompt |
| `--dry-run` | off | Show the preview and estimate without typing |
| `--ui` | off | Start the web page server instead (no browser is opened) |
| `--port N` | 8765 | Port for `--ui` |

Plus the typing behaviour options below.

</details>

<details>
<summary><strong><code>autotyper.py</code> options</strong></summary>

| Option | Default | Meaning |
|---|---|---|
| `file` | — | File to type, or `-` for standard input |
| `--clipboard` | off | Type the clipboard (macOS `pbpaste` only) |
| `--serve` | off | Run the local HTTP API (and page) instead of typing |
| `--port N` | 8765 | Port for `--serve` |
| `--backend {auto,quartz,win32,pynput,dryrun}` | `auto` | Keystroke backend |
| `--mode {vscode,raw}` | `vscode` | Smart (`vscode`) or Raw |
| `--remote-os {win,mac}` | `win` | The computer receiving the typing |
| `--wpm N` | — | Speed in WPM, 1–2000 (overrides `--cps`) |
| `--cps N` | 16 | Speed in characters per second (16 = 192 WPM) |
| `--fixed-pacing` | off | Turn off timing variation (Classic) or natural timing (other profiles) |
| `--newline-delay S` | 0.14 | Seconds after each Enter (0–5) |
| `--tab-size N` | 4 | Spaces per tab when tabs are expanded (1–16) |
| `--keep-tabs` | off | Send real Tab keys |
| `--no-clear-indent` | off | Don't clear auto-indentation in Smart mode |
| `--no-dismiss-autocomplete` | off | Don't press Esc before Enter in Smart mode |
| `--eof-strip-autoclose` | off | Press Delete after auto-closed brackets and quotes (empty files only) |
| `--no-normalize-ascii` | off | Keep smart quotes and non-breaking spaces |
| `--countdown N` | 5 | Seconds before typing |
| `--dry-run` | off | Show the preview and estimate without typing |

Plus the typing behaviour options below.

</details>

<details>
<summary><strong>Typing behaviour options (both tools)</strong></summary>

| Option | Meaning |
|---|---|
| `--profile NAME` | `classic`, `constant`, `natural_balanced`, `fast_programmer`, `careful_programmer`, `thinking_coding`, `casual_writer`, `remote_safe` or `custom` (default: Classic timing) |
| `--pacing-config FILE` | A profile exported from the page, a plain settings object, or `{"typing_profile": …, "pacing": {…}}` |
| `--set KEY=VALUE` | Override one setting (repeatable). Values are read as JSON, e.g. `--set mistakes_enabled=true` |
| `--seed N` | Random seed for a reproducible plan |
| `--wpm-mode {base,overall}` | What WPM means; see [How WPM is calculated](#how-wpm-is-calculated) |
| `--content-type {auto,code,prose,generic}` | How the text is analysed |
| `--mistakes` | Turn on mistake simulation (Raw mode only) |
| `--list-profiles` | List profiles and exit |
| `--stats` | Print predicted statistics and the duration breakdown |

Giving settings without `--profile` starts from Custom (Natural Balanced values).

</details>

## HTTP API reference

The API accepts requests from your own computer only:
- the server listens on `127.0.0.1`;
- the `Host` header must be `127.0.0.1:<port>` or `localhost:<port>`;
- a browser `Origin`, if present, must be the app's own page, or the request is refused with HTTP 403. This blocks other websites and DNS rebinding.

The API is served by `app.py`, `autotyper.py --serve` and `run.py --ui`. All bodies are JSON.

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | The control page |
| GET | `/health` | Health check, plus `estimates_in_flight` |
| GET | `/info` | Host OS, Python version, available backends, macOS Accessibility status |
| GET | `/status` | State, progress and live timing of the current or last job |
| GET | `/pacing/schema` | Every typing behaviour setting with its default, range and unit, the profiles, the cross-setting rules and the size limits |
| POST | `/type` | Plan and start typing |
| POST | `/preview` | Plan a job without typing; returns the predicted timeline, statistics and duration breakdown |
| POST | `/estimate/compare` | Predicted duration of the text for every built-in profile |
| POST | `/estimate/budget` | "Finish within": the slowest WPM that meets `budget_seconds`, countdown included |
| POST | `/pacing/validate` | Check settings or an exported profile file |
| POST | `/pause`, `/resume`, `/stop` | Control the current job |
| POST | `/shutdown` | Stop any job and close the app |

### Starting a job

```bash
curl -X POST http://127.0.0.1:8765/type \
  -H "Content-Type: application/json" \
  -d '{"code": "print(1)\n", "mode": "raw", "wpm": 100, "countdown": 5}'
```

Set `"backend": "dryrun"` to test a request without typing anything.

To use the typing behaviour features, add `typing_profile`, optional `pacing` overrides and an optional `seed`:

```bash
curl -X POST http://127.0.0.1:8765/type \
  -H "Content-Type: application/json" \
  -d '{"code": "print(1)\n", "mode": "raw", "wpm": 85, "countdown": 5,
       "typing_profile": "natural_balanced", "seed": 1234,
       "pacing": {"thinking_frequency": 0.3, "mistakes_enabled": false}}'
```

Requests without `typing_profile` and `pacing` behave as before (Classic timing). A successful start returns HTTP 202 (shortened):

```json
{
  "ok": true,
  "backend": "pynput",
  "status": { "state": "idle", "...": "..." },
  "plan": {
    "profile": "natural_balanced",
    "seed": 1234,
    "warnings": [],
    "stats": { "...": "same fields as /preview" }
  },
  "plan_matches_estimate": null
}
```

<details>
<summary><strong>Request fields</strong> (shared by <code>/type</code>, <code>/preview</code>, <code>/estimate/compare</code> and <code>/estimate/budget</code>)</summary>

| Field | Type and range | Default | Meaning |
|---|---|---|---|
| `code` | string, required, non-empty | — | The text to type |
| `mode` | `"vscode"` or `"raw"` | `"vscode"` | Smart or Raw mode |
| `remote_os` | `"win"` or `"mac"` | `"win"` | The computer receiving the typing |
| `backend` | `auto`, `quartz`, `win32`, `pynput`, `dryrun` | `auto` | Keystroke backend (estimates always use `dryrun`) |
| `wpm` | number, 1–2000 | — | Speed; takes precedence over `cps` |
| `cps` | number, at least 1/12 | 16 | Characters per second, used when `wpm` is absent |
| `countdown` | whole number, up to 3600 | 10 | Seconds before typing |
| `newline_delay` | number, 0–5 | 0.16 | Seconds after each Enter |
| `tab_size` | whole number, 1–16 | 4 | Spaces per tab |
| `keep_tabs` | boolean | false | Send real Tab keys |
| `clear_auto_indent` | boolean | true | Smart mode: clear auto-indentation |
| `dismiss_autocomplete` | boolean | true | Smart mode: Esc before Enter |
| `eof_strip_autoclose` | boolean | false | Smart mode: Delete after auto-closed brackets |
| `normalize_ascii` | boolean | true | Convert smart quotes and similar characters |
| `natural_pacing` | boolean | true | Classic: ±25 % variation. Other profiles: natural timing, unless `pacing.enabled` is given |
| `typing_profile` | profile id | Classic, or `custom` if `pacing` is given | Built-in profile |
| `pacing` | object | — | Setting overrides by key (see the [settings reference](#typing-behaviour-settings)) |
| `seed` | whole number, 0 to 2^53 | random | Random seed; returned in the response |
| `expect_plan_id` | string | — | `/type` only: the `plan_id` of an estimate; the response's `plan_matches_estimate` says whether this job types that exact plan |
| `stats_only` | boolean | false | `/preview` only: skip the event timeline |
| `channel` | string, up to 64 characters | — | `/preview`, `/estimate/*`: a newer request on the same channel cancels an older one |
| `budget_seconds` | number, 1 to 604800 | — | `/estimate/budget` only |

Booleans also accept `1`/`0` and the strings `"true"`, `"false"`, `"yes"`, `"no"`, `"on"` and `"off"`. Numbers may be sent as numeric strings.

</details>

### Estimating without typing

`/preview` takes the same body and never touches the keyboard. Add `"stats_only": true` to skip the timeline:

```bash
curl -s -X POST http://127.0.0.1:8765/preview -H "Content-Type: application/json" \
  -d '{"code": "<contents of sample.py>", "mode": "raw", "wpm": 95, "seed": 42,
       "countdown": 10, "typing_profile": "natural_balanced", "stats_only": true}'
```

Response when `code` is the repository's `sample.py` (planner output, shortened):

```json
{
  "ok": true,
  "profile": "natural_balanced",
  "seed": 42,
  "countdown": 10,
  "warnings": [],
  "mode": "raw",
  "stats": {
    "characters": 178,
    "lines": 9,
    "keystrokes": 178,
    "estimated_seconds": 31.616,
    "effective_wpm": 67.5608,
    "active_wpm": 73.146,
    "target_wpm": 95.0,
    "wpm_mode": "base",
    "thinking_pauses": 0,
    "corrections": 0,
    "content_type": "code",
    "language": "python",
    "target_reachable": null,
    "plan_id": "794bde354dceb1d17bde",
    "breakdown": {
      "typing": 24.5052,
      "modifier": 3.119,
      "thinking": 0.0,
      "recovery": 1.7385,
      "context": 0.6756,
      "corrections": 0.0,
      "newline_helpers": 1.5777
    }
  },
  "events": [],
  "truncated": false
}
```

What the response contains:
- **`stats.breakdown`** splits `stats.estimated_seconds` into exclusive categories that add up to it.
- **`target_reachable`, `achievable_wpm_min`, `achievable_wpm_max`** are set in overall-WPM mode and are `null` otherwise.
- **`events`**, without `stats_only`, is the timeline `[delay_ms, op, value, flag]`:
  - `op`: `c` character, `n` Enter, `t` Tab, `b` Backspace, `k` editor helper key, `w` the final settle wait;
  - flags: `T` thinking pause before, `R` burst recovery, `C` correction pause, `E` typo character, `F` correction keystroke.

  The delays add up to the estimate.

**Seeds and replaying a plan.**
- Every plan has a random seed, Classic included. If a request has no `"seed"`, the app picks one and returns it (`"seed"` in `/preview`, `/type`, `/estimate/compare` and `/estimate/budget` responses).
- Send that seed back with the same settings to get exactly the same plan; `stats.plan_id` will be the same too.
- Without the seed, every request gets a new random plan, a different `plan_id`, and `plan_matches_estimate` is `false`.
- One comparison or budget calculation uses one seed for all the plans it evaluates.

### Comparing profiles

```bash
curl -s -X POST http://127.0.0.1:8765/estimate/compare -H "Content-Type: application/json" \
  -d '{"code": "…", "mode": "raw", "wpm": 95, "seed": 42, "countdown": 10, "typing_profile": "natural_balanced"}'
```

Response (one row per built-in profile, then the request's own settings; shortened):

```json
{
  "ok": true,
  "rows": [
    {"profile": "classic", "label": "Classic / Original", "estimated_seconds": 25.456,
     "total_seconds": 35.456, "effective_wpm": 83.9, "plan_id": "36c9c9ec926a94f2fa9c"},
    {"profile": "natural_balanced", "label": "Natural Balanced", "estimated_seconds": 31.616,
     "total_seconds": 41.616, "effective_wpm": 67.6, "plan_id": "794bde354dceb1d17bde"},
    {"profile": "current", "label": "Your current settings", "estimated_seconds": 31.616,
     "total_seconds": 41.616, "effective_wpm": 67.6, "plan_id": "794bde354dceb1d17bde"}
  ],
  "wpm": 95.0,
  "countdown": 10,
  "seed": 42
}
```

### Finish within (time budget)

```bash
curl -s -X POST http://127.0.0.1:8765/estimate/budget -H "Content-Type: application/json" \
  -d '{"code": "…", "mode": "raw", "seed": 42, "countdown": 10,
       "typing_profile": "natural_balanced", "budget_seconds": 40}'
```

Response (achievable):

```json
{
  "ok": true,
  "seed": 42,
  "budget_seconds": 40.0,
  "countdown": 10,
  "min_seconds": 5.549,
  "min_total_seconds": 15.549,
  "min_wpm": 2000,
  "min_breakdown": {"typing": 1.2353, "modifier": 0.4731, "thinking": 0.0, "recovery": 1.7385,
                    "context": 0.6756, "corrections": 0.0, "newline_helpers": 1.4261},
  "achievable": true,
  "required_wpm": 102,
  "predicted_seconds": 29.908,
  "predicted_total_seconds": 39.908,
  "effective_wpm": 71.4,
  "plan_id": "7565820f930ec9eeb4e1",
  "plans_evaluated": 8
}
```

When the budget is too short, `achievable` is `false` and `reason` explains why; `min_total_seconds` and `min_wpm` give the fastest possible plan.

### Job status and control

`GET /status` while typing (example captured from a job at 300 WPM; values vary):

```json
{
  "state": "typing",
  "current_action": 121,
  "total_actions": 356,
  "percent": 34.0,
  "lines_total": 9,
  "chars_total": 178,
  "countdown_remaining": 0,
  "estimated_seconds": 14.2,
  "elapsed_seconds": 4.0,
  "backend": "pynput",
  "typing_profile": "natural_balanced",
  "error": null,
  "countdown_seconds_left": 0.0,
  "remaining_seconds": 9.73,
  "planned_progress_seconds": 4.4,
  "chars_done": 61,
  "chars_remaining": 117,
  "current_wpm": 183.0,
  "paused_seconds": 0.0,
  "estimate_error_percent": null,
  "plan_id": "672e89961d0e7b0750c0"
}
```

What the status fields mean:
- **`state`** is one of `idle`, `planning`, `countdown`, `typing`, `paused`, `completed`, `stopped`, `error`.
- **`elapsed_seconds`** excludes the countdown and paused time.
- **`remaining_seconds`** comes from the plan; it freezes while paused and is `null` after a stop.
- **`estimate_error_percent`** is set after a completed real run.

`POST /pause`, `/resume` and `/stop` return the same status object. Their effects:
- `/pause` and `/resume` act during the countdown and typing;
- `/stop` also cancels a job that is still being planned;
- a stop during the final settle delay after the last key still counts as `completed`.

```bash
curl -X POST http://127.0.0.1:8765/pause
curl -X POST http://127.0.0.1:8765/resume
curl -X POST http://127.0.0.1:8765/stop
curl -s http://127.0.0.1:8765/status
```

### Validation and errors

| Status | When |
|---|---|
| 400 | Invalid JSON, a non-object body, missing or empty `code`, text that is empty after normalisation, or invalid settings. The body has `error` and a `details` list naming every problem, e.g. `"'wpm' must be between 1 and 2000."` or `"pacing: 'thinking_min_ms' (5000) must not exceed 'thinking_max_ms' (1000)."` |
| 403 | The request did not come from the app's own page or from `localhost` |
| 409 | `/type` while another job is planning or running (`"A typing job is already running. Click Stop first."`); a `/type` cancelled by `/stop` during planning (`"cancelled": true`, nothing was typed); an estimate replaced by a newer request on the same channel (`"superseded": true`) |
| 413 | Body over 2 MiB, or text over the endpoint's limit: preview 200,000, estimate (`stats_only`) 300,000, compare and budget 100,000 characters |
| 500 | The plan failed its replay check (nothing was typed) or an internal error; the body still has `error` |
| 503 | `/type` after `/shutdown` was requested |

How the job slot and channels work:
- **One job at a time:** a start request reserves the single job slot before planning. A second `/type` gets 409 immediately, and `/status` reports `"planning"` until typing begins.
- **Channels:** `/estimate/compare`, `/estimate/budget` and `/preview` accept an optional `"channel"` name. A newer request on the same channel cancels an older one, which then returns 409 with `"superseded": true`.
- **Per-tab isolation:** the page uses a random id per browser tab in its channel names (`"<page id>:estimate"`), so two open tabs never cancel each other. Use your own unique prefix if you call the API from several clients.
- **No keyboard:** nothing in these endpoints creates a keyboard backend.

`POST /pacing/validate` checks settings (`{"typing_profile": "custom", "pacing": {…}}`, add `"lenient": true` to ignore unknown keys) or a profile file (`{"document": {…}}`), and returns the full validated settings.

## Architecture and project structure

```mermaid
flowchart LR
    UI["ui.html<br/>control page"] -->|JSON over HTTP| S["server.py<br/>JobManager, estimates"]
    CLI["run.py / autotyper.py<br/>command line"] --> A
    S --> A["autotyper.py<br/>settings, planning, sessions"]
    A --> H["human_pacing.py<br/>timing model, profiles, mistakes"]
    A --> B["backends.py<br/>Quartz, Win32, pynput, dry run"]
    B --> OS["Operating system<br/>keyboard events"]
```

How a request becomes keystrokes:
1. **Validate:** `resolve_job_config` checks every setting the same way for the page, the API and both CLIs.
2. **Plan:** `build_plan` turns the text into a list of key actions with timings, using `human_pacing.py` for natural timing and mistakes. It replays the plan to verify the output.
3. **Type:** `TypingSession` sends the actions through a backend, with pause, resume and stop.
4. **Coordinate:** `JobManager` in `server.py` keeps one job at a time and lets Stop cancel planning. `EstimateCoordinator` keeps background estimates fresh and limited.

| File | Purpose |
|---|---|
| `app.py` | Starts the app and opens the page |
| `ui.html` | The control page |
| `server.py` | Local web server, job control, estimates, comparisons and time budgets |
| `autotyper.py` | Text clean-up, key planning, duration estimates, typing sessions, shared settings checks, CLI |
| `human_pacing.py` | Natural timing model, profiles, settings list, text analysis, mistake planner |
| `backends.py` | Key presses for each operating system, F8/F9 hotkeys |
| `keymaps.py` | macOS key codes |
| `run.py` | Quick command-line runner |
| `requirements.txt` | Python dependencies per operating system |
| `typing-test.html` | Self-checking test page |
| `sample.py`, `input_code.txt` | Sample input; `run.py` types `input_code.txt` by default |
| `test_autotyper.py`, `test_human_pacing.py` | Unit tests |
| `test_audit_regressions.py`, `test_estimation.py`, `test_final_audit.py` | Regression tests (job lifecycle, timing bounds, estimates, time budgets, seeds); duration estimation tests |
| `tools/` | Browser test, benchmarks, virtual-display delivery test |
| `Launch-Windows.bat`, `Launch-Mac.command`, `launch-linux.sh` | Launchers |

## Development and testing

Run the whole Python test suite (about two minutes; 168 tests, including 1,200 and 5,000 randomised plans and a brute-force check of the time-budget search):

```bash
python3 -m unittest discover -p "test_*.py" -v
```

The tests never send real keystrokes: they use the dry-run backend, fakes and simulated clocks.

Optional checks:

```bash
# Browser test of the page (Node 22+ and Chromium). Its private server replaces every
# keyboard backend with an in-memory fake and disables hotkeys: no key presses are sent.
node tools/ui_test.mjs --chrome /usr/bin/chromium

# Same, saving screenshots to a folder of your choice
node tools/ui_test.mjs --chrome /usr/bin/chromium --screenshots /tmp/autotyper-shots

# Planning speed and predicted timing statistics for every profile
python3 tools/bench_pacing.py

# Linux only: real key presses into a private virtual X display (needs Xvfb, xdotool, pynput)
.venv/bin/python tools/xvfb_delivery_test.py --profile natural_balanced --wpm 120 --mistakes
```

| Tool | What it checks | Options |
|---|---|---|
| `tools/ui_test.mjs` | The page in headless Chromium over the DevTools protocol, with 114 checks: settings, profiles, estimates, live progress, Finish within, comparisons, two tabs at once, recovery from failed requests, layout at three widths, accessibility basics and console errors | `--chrome PATH`, `--screenshots DIR`, `--python PATH` |
| `tools/bench_pacing.py` | Planning time and memory from 100 to 100,000 characters, scaling of difficult inputs, and per-profile timing statistics | `--json FILE`, `--seeds N`, `--max-size N`, `--no-scaling` |
| `tools/xvfb_delivery_test.py` | Real key delivery through `pynput`/XTEST into Chromium on a private Xvfb display. It checks the output exactly and measures predicted vs actual duration, key-gap timing and live remaining-time accuracy. Keystrokes never reach your desktop | `--profile`, `--wpm`, `--mistakes`, `--seed`, `--mode {raw,vscode}`, `--text {code,prose}`, `--wpm-mode {base,overall}`, `--display`, `--chrome`, `--json FILE` |

## Performance and reliability

**Measured on one Linux machine:**

| Measurement | Result |
|---|---|
| Planning, Natural Balanced | About 1 s per 100,000 characters, linear in size |
| Planning, overall-WPM mode | About 2 s per 100,000 characters |
| Planning, Classic | About 0.15 s per 100,000 characters |
| Peak memory while planning 100,000 characters | About 33 MiB (Natural Balanced) |
| Finish within, 100,000 characters | About 4 s; memory stays at about one plan |
| Real key delivery (14 runs: 8 profiles, 60–1000 WPM, Raw and Smart, mistakes, overall WPM) | Every run's output was exact; duration within −1.21 % … +0.89 % of the estimate |
| Emergency stop | Noticed within about 20 ms by design (measured 1–2 ms in tests) |

**Reliability safeguards:**
- **Replay check:** every plan is replayed on a simulated text box before typing; a plan that would not reproduce your text is refused.
- **Mistakes:** simulated corrections only delete characters that the correction itself typed, never across a line break.
- **Modifiers:** keys are always released, and Shift, Enter and editor helpers keep fixed settle times.
- **Pauses:** a pause resumes with the time that was left; stopping is checked many times per second, even during a long pause.
- **One job at a time:** Start is disabled as soon as it is clicked, and a job stopped during planning never touches the keyboard.

## Known limitations

- The app can't see the target window, so it can't notice or correct a real mistake. Simulated mistakes are corrected blindly. Always check the output.
- It can't type into Windows administrator prompts, login screens, or Wayland-only windows.
- Characters outside plain English text may be dropped by remote desktops.
- Windows, macOS, remote desktop clients and real editors have not been tested after the typing-behaviour and estimation changes. All timing measurements come from one Linux machine.
- Estimates are predictions; real systems add their own delays. The overhead correction while typing is limited to −20 % / +25 %.
- Natural timing and the presets are engineering choices, not measured human typing.
- F8 and F9 work only once typing has started, and on Wayland only while an X11 window is focused.
- Estimates are limited to 300,000 characters, comparisons and Finish within to 100,000, and previews to 200,000.
- Manual previews, comparisons and Finish within calculations started *during* a job share the CPU with the typing thread. Automatic estimates wait.
- Saved profiles belong to the page address, so they appear missing if the app runs on another port.
- `--clipboard` works on macOS only.

## Privacy and security

- **Local only:** the server listens on `127.0.0.1` only. Requests with another `Host`, or from another website's page, are refused.
- **Nothing sent out:** the app sends nothing over the internet. There is no telemetry, no analytics and no update check.
- **No keyboard recording:** the app does not record what you type. The only keys it listens for are F8 and F9, while a job is typing.
- **Pasted code is never stored.** Only profiles, your last profile, settings and WPM are kept in the browser's local storage.
- **Estimates never type:** they always use the dry-run backend and never create a keyboard backend.

## Responsible use

- Use it only on computers and accounts you're allowed to control.
- Don't use it in exams, interviews or assessments that restrict pasting or outside help.
- The natural typing features change timing only. They are not designed or tested to defeat any monitoring, and must not be used to misrepresent who or what produced text.
- Always check what was typed before you rely on it.
