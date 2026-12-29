# Code Autotyper

Code Autotyper types code or text into another window, one key at a time, as if from a keyboard. You control it from a page in your browser. It runs on Linux, Windows and macOS.

Use it where normal paste isn't available or mangles your code, such as some remote desktop sessions. If paste works, paste is faster and more reliable.

**Contents**

1. [How it works](#1-how-it-works)
2. [Install and start](#2-install-and-start): [Linux](#linux) · [Windows](#windows) · [macOS](#macos)
3. [First test](#3-first-test)
4. [Everyday use](#4-everyday-use)
5. [Raw or Smart mode](#5-raw-or-smart-mode)
6. [Linux on Wayland](#6-linux-on-wayland)
7. [Guides by target app](#7-guides-by-target-app)
8. [All settings](#8-all-settings)
9. [Troubleshooting](#9-troubleshooting)
10. [Command line](#10-command-line)
11. [HTTP API](#11-http-api)
12. [Development](#12-development)
13. [Limits and responsible use](#13-limits-and-responsible-use)

---

## 1. How it works

1. You start the app. It opens a control page at `http://127.0.0.1:8765`.
2. You paste your code into that page and click Start.
3. A countdown gives you time to click inside the target window.
4. The app types into **whichever window is focused** when the countdown ends.

The app is only reachable from your own computer, and it rejects requests from other websites.

## 2. Install and start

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

If your desktop uses Wayland, which is common on current KDE and GNOME, read [section 6](#6-linux-on-wayland) before testing. Check with:

```bash
echo $XDG_SESSION_TYPE
```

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

### macOS

macOS support has not been tested in this version.

1. Inside the project folder, run this once:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
2. Open **System Settings → Privacy & Security → Accessibility** and enable the app you launch from, such as Terminal. Then restart that app.
3. Start with `.venv/bin/python app.py`, or double-click `Launch-Mac.command`.
4. When typing into a Mac app, set **Target Machine OS** to **macOS**. The default is Windows / Linux.

## 3. First test

`typing-test.html` checks the output for you and shows PASS or FAIL.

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

To check any other app, type the same code there, copy the result, and paste it into the test page's right-hand box.

## 4. Everyday use

1. Paste your code into the big box, or use **Open File**.
2. Choose the mode ([section 5](#5-raw-or-smart-mode)) and speed.
3. Click **Confirm & Start**.
4. Click inside the target, which should be an **empty** file or box.
5. Leave the mouse and keyboard alone until it finishes.
6. Check the result.

| Control | What it does |
|---|---|
| **F8** | Pause or resume |
| **F9** | Stop |
| **Resume** button | Waits 5 seconds so you can click back into the target |
| **Quit App** or Ctrl+C in the terminal | Close the app |

On Wayland, F8 and F9 may only be noticed while an X11-mode window is focused. The page's buttons always work.

**Suggested speeds:** 100 WPM for normal use, 60 WPM through a remote desktop. Raise it only after a clean test.

## 5. Raw or Smart mode

Most wrong output comes from using the wrong mode.

| Target | Mode |
|---|---|
| Notepad, plain text boxes, comments | **Raw** |
| VS Code with the settings in [section 7](#vs-code) | **Raw** |
| VS Code with its normal settings | **Smart** (less reliable) |
| KWrite, Kate | **Smart** |
| Code editors on websites | **Smart** |
| Rich text boxes (email, blogs) | **Raw**, then check blank lines |

- **Raw** types exactly what you gave it. If the editor adds its own indentation or brackets, you get them twice.
- **Smart** presses `Esc` before each new line, clears the editor's automatic indentation, and removes automatic closing brackets.

> **Use Smart mode only in an empty file.** It presses Delete after every opening bracket or quote, so it can erase code that follows the cursor.

## 6. Linux on Wayland

On Linux the app can only type into X11 windows. Wayland apps receive nothing, but most apps can be opened in X11 mode.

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

## 7. Guides by target app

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
5. In the autotyper, set **Target Machine OS** to **Windows / Linux** and the speed to **60**.
6. Click Start, then click inside the target in the RustDesk window.

You can also run the autotyper directly on the Windows PC, which avoids the remote keyboard entirely.

### Other remote desktop tools

The same rules apply: use X11 mode on Wayland, send physical keys or scan codes if the tool offers it, match the keyboard layouts, and start slowly.

**Target Machine OS means the computer that receives the typing**, not the one running the app.

## 8. All settings

| Setting | Default | Meaning |
|---|---|---|
| Speed (WPM) | 95 | Target speed. Actual speed is a little lower. |
| Countdown | 10 s | Time to click inside the target |
| Target Editor Mode | Smart | See [section 5](#5-raw-or-smart-mode) |
| Target Machine OS | Windows / Linux | The computer receiving the typing |
| Keystroke Backend | Auto | Leave as is |
| Newline Delay | 160 ms | Wait after each Enter. Raise it for slow connections. |
| Clear editor auto-indent | On | Smart mode only |
| Strip auto-closed brackets/quotes | On | Smart mode only; empty files only |
| Dismiss autocomplete popup | On | Smart mode only |
| Smooth natural typing cadence | On | Varies the delay between keys by up to 25% |
| Send literal Tab keys | Off | Turn on for Go and Makefiles; otherwise tabs become 4 spaces |
| Normalize smart quotes | On | Turns curly quotes into plain ones |

## 9. Troubleshooting

| Problem | Fix |
|---|---|
| Nothing is typed on Linux | The target is a Wayland window. See [section 6](#6-linux-on-wayland). |
| Nothing is typed on Windows | The target may be running as administrator. Open it normally. |
| Nothing is typed on macOS | Grant Accessibility permission and restart the terminal. |
| Nothing reaches the remote PC | Check that typing by hand works, then use X11 mode and Map mode. |
| Text goes into the wrong window | Use a longer countdown and click the target sooner. |
| Doubled indentation or brackets | Use Smart mode, or apply the VS Code settings with Raw. |
| A line is missing | Turn off autocomplete in the editor, or lower the speed. |
| Letters are missing | Lower the speed to 60 and raise Newline Delay. |
| Wrong symbols | Match the keyboard layouts. Use US English if unsure. |
| Capitals are swapped | Turn Caps Lock off. |
| Existing code was deleted | Smart mode was used in a file with content. Undo, and use an empty file. |
| Page doesn't open | Go to `http://127.0.0.1:8765`, or the address shown in the terminal. |
| `Python 3 was not found` | Install Python, then open a new terminal. |
| `app.py was not found` | Extract the zip first. |
| `No module named pynput` | Run the `pip install` step and start with `.venv/bin/python`. |

## 10. Command line

Use `.venv/bin/python` on Linux and macOS, and `py -3` on Windows.

```bash
# Start the page on another port, without opening a browser
.venv/bin/python app.py --port 9000 --no-browser

# Preview a file without typing
.venv/bin/python run.py sample.py --dry-run

# Type a file in Raw mode after a 10-second countdown
.venv/bin/python run.py sample.py --mode raw --wpm 100 --countdown 10

# Keep real tabs
.venv/bin/python autotyper.py Makefile --mode raw --keep-tabs --wpm 100 --countdown 10

# Read from standard input
cat sample.py | .venv/bin/python autotyper.py - --mode raw --wpm 100
```

`run.py` types `input_code.txt` if you don't name a file. `run.py` strips auto-closed brackets in Smart mode by default; with `autotyper.py`, add `--eof-strip-autoclose`. Add `--help` to either for every option.

## 11. HTTP API

The API accepts requests from your own computer only.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health`, `/info`, `/status` | Health, system details, progress |
| POST | `/type` | Start typing |
| POST | `/pause`, `/resume`, `/stop` | Control the current job |
| POST | `/shutdown` | Close the app |

```bash
curl -X POST http://127.0.0.1:8765/type \
  -H "Content-Type: application/json" \
  -d '{"code": "print(1)\n", "mode": "raw", "wpm": 100, "countdown": 5}'
```

Set `"backend": "dryrun"` to test a request without typing anything.

## 12. Development

Run the unit tests:

```bash
python3 -m unittest test_autotyper.py -v
```

| File | Purpose |
|---|---|
| `app.py` | Starts the app and opens the page |
| `ui.html` | The control page |
| `server.py` | Local web server and job control |
| `autotyper.py` | Text clean-up, key planning, typing sessions |
| `backends.py` | Key presses for each operating system |
| `keymaps.py` | macOS key codes |
| `run.py` | Quick command-line runner |
| `typing-test.html` | Self-checking test page |
| `test_autotyper.py` | Unit tests |
| `Launch-Windows.bat`, `Launch-Mac.command`, `launch-linux.sh` | Launchers |

## 13. Limits and responsible use

- The app can't see the target window, so it can't notice or correct a mistake. Always check the output.
- It can't type into Windows administrator prompts, login screens, or Wayland-only windows.
- Characters outside plain English text may be dropped by remote desktops.
- Use it only on computers and accounts you're allowed to control. Don't use it in exams, interviews or assessments that restrict pasting or outside help.

