#!/usr/bin/env python3
"""
Real keystroke delivery test inside an isolated virtual X display (Linux only).

Starts its own Xvfb server, opens Chromium on it with a textarea, and types a
plan through the real PynputBackend (XTEST events). Keystrokes go only to the
private Xvfb display, never to your desktop. The page reports back what it
received plus keydown timestamps, so this measures:

  * exact output correctness through a real X11 input path, including
    Backspace corrections, Shift, Enter and Tab handling;
  * planned vs measured key timing and total duration;
  * accuracy of the live remaining-time estimate (sampled every 0.5 s while
    typing, compared afterwards with the true remaining time).

Requirements: Xvfb, xdotool, chromium (or --chrome PATH), and pynput +
python-xlib in the Python running this script.

  python3 tools/xvfb_delivery_test.py --profile natural_balanced --wpm 120 --mistakes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SAMPLE = r'''#include <bits/stdc++.h>
using namespace std;

/* symbols: ~!@#$%^&*()_+{}|:"<>?-=[]\;',./ */
int main() {
    int a = 5, b = 7;
    if (a > 3 || b < 2) {
        cout << "ok: \"" << (a | b) << "\"\n";
    }
    vector<int> values = {1, 2, 3};
    for (int i = 0; i < 3; i++) {
        values[i] %= 2;
    }
    return 0;
}'''

PROSE = ("Typing is rarely perfectly even. Most people type a few words quickly, slow down "
         "at commas, and pause briefly before a new sentence.\n\nLonger pauses tend to happen "
         "between paragraphs, while someone decides what to say next. Familiar words come out "
         "faster than unusual ones, and capital letters take a moment longer.\n")

PAGE = """<!doctype html><meta charset=utf-8><title>xvfb typing target</title>
<textarea id=t autofocus spellcheck=false autocomplete=off
 style="position:fixed;inset:0;width:100%;height:100%;font:14px monospace;tab-size:4"></textarea>
<script>
const t = document.getElementById('t'); const keys = [];
t.addEventListener('keydown', e => keys.push([performance.now(), e.key]));
setInterval(() => fetch('/report', {method: 'POST', body: JSON.stringify({value: t.value, keys})}), 250);
t.focus();
</script>"""


class Collector:
    def __init__(self) -> None:
        self.value = ""
        self.keys: list = []
        self.updated = 0.0


def serve(collector: Collector) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D401
            return

        def do_GET(self):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if data["value"] != collector.value or len(data["keys"]) != len(collector.keys):
                collector.updated = time.monotonic()
            collector.value, collector.keys = data["value"], data["keys"]
            self.send_response(204)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="natural_balanced")
    ap.add_argument("--wpm", type=float, default=120)
    ap.add_argument("--mistakes", action="store_true")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--display", default=":99")
    ap.add_argument("--chrome", default=shutil.which("chromium") or "google-chrome-stable")
    ap.add_argument("--json", help="write measurements to this file")
    ap.add_argument("--mode", choices=("raw", "vscode"), default="raw",
                    help="vscode sends the Smart-mode helper keys too (harmless in a textarea)")
    ap.add_argument("--text", choices=("code", "prose"), default="code")
    ap.add_argument("--wpm-mode", choices=("base", "overall"), default="base")
    args = ap.parse_args()

    for tool in ("Xvfb", "xdotool"):
        if not shutil.which(tool):
            print(f"{tool} not found; this test needs it.", file=sys.stderr)
            return 2

    xvfb = subprocess.Popen(["Xvfb", args.display, "-screen", "0", "1280x800x24", "-nolisten", "tcp"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    if xvfb.poll() is not None:
        print("Xvfb failed to start (display in use?).", file=sys.stderr)
        return 2
    # From here on, everything X11 in this process targets the private display.
    os.environ["DISPLAY"] = args.display
    os.environ.pop("WAYLAND_DISPLAY", None)
    env = dict(os.environ)

    collector = Collector()
    srv = serve(collector)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    profile_dir = tempfile.mkdtemp(prefix="xvfb-chrome-")
    chrome = subprocess.Popen(
        [args.chrome, "--ozone-platform=x11", f"--user-data-dir={profile_dir}", "--no-first-run",
         "--no-default-browser-check", "--disable-gpu", "--window-position=0,0",
         "--window-size=1280,800", f"--app={url}"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and collector.updated == 0:
            time.sleep(0.2)
        time.sleep(3.0)
        subprocess.run(["xdotool", "mousemove", "400", "300", "click", "1"], env=env, check=False)
        time.sleep(0.5)

        from autotyper import TypingSession, build_plan, resolve_job_config, action_cost
        from autotyper import Sleep, TypeChar, PressKey
        from backends import PynputBackend

        text = SAMPLE if args.text == "code" else PROSE
        pacing = {"mistakes_enabled": True, "mistake_rate": 0.06} if args.mistakes else {}
        if args.wpm_mode == "overall":
            pacing["wpm_mode"] = "overall"
        payload = {
            "code": text, "mode": args.mode, "wpm": args.wpm, "countdown": 0, "backend": "pynput",
            "typing_profile": args.profile, "seed": args.seed,
        }
        if args.profile != "classic":
            payload["pacing"] = pacing
        job = resolve_job_config(payload)
        plan = build_plan(text, job.config)
        backend = PynputBackend()
        if not getattr(backend, "_x_direct", None):
            print("WARNING: XTEST direct keycodes unavailable; pynput fallback path in use.")

        # Planned timeline of key presses (start of each key action).
        planned, t = [], 0.0
        for a in plan.actions:
            if not isinstance(a, Sleep):
                planned.append(t)
            t += action_cost(a, job.config)

        session = TypingSession(job.config, backend=backend)
        samples = []          # (time since start, predicted remaining)
        box = {}

        def run() -> None:
            box["ok"] = session.run_plan(plan, enable_hotkeys=False)

        start = time.monotonic()
        worker = threading.Thread(target=run)
        worker.start()
        while worker.is_alive():
            worker.join(0.5)
            st = session.live_status()
            if st["state"] == "typing" and st["remaining_seconds"] is not None:
                samples.append((time.monotonic() - start, st["remaining_seconds"]))
        measured_total = time.monotonic() - start
        ok = box.get("ok", False)
        # Error of the live remaining-time estimate at each sample.
        rem_err = [pred - (measured_total - t) for t, pred in samples]
        stable_deadline = time.monotonic() + 10
        while time.monotonic() < stable_deadline and time.monotonic() - collector.updated < 1.5:
            time.sleep(0.2)

        expected = "\n".join(plan.lines)
        got = collector.value
        key_times = [k[0] / 1000.0 for k in collector.keys if k[1] != "Shift"]
        measured_iki = [b - a for a, b in zip(key_times, key_times[1:])]
        planned_iki = [b - a for a, b in zip(planned, planned[1:])]
        n = min(len(measured_iki), len(planned_iki))
        diffs = [measured_iki[i] - planned_iki[i] for i in range(n)]
        result = {
            "profile": args.profile, "wpm": args.wpm, "mistakes": args.mistakes, "seed": args.seed,
            "mode": args.mode, "text": args.text, "wpm_mode": args.wpm_mode,
            # What exactly was typed, and by which code (for reports).
            "text_chars": len(text),
            "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            "source_sha256": {
                name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()[:16]
                for name in ("autotyper.py", "human_pacing.py", "backends.py")
            },
            "completed": ok, "output_matches": got == expected,
            "chars_expected": len(expected), "chars_received": len(got),
            "corrections_planned": plan.stats["corrections"],
            "keys_planned": len(planned), "keydowns_received": len(key_times),
            "predicted_seconds": round(plan.stats["estimated_seconds"], 3),
            "measured_seconds": round(measured_total, 3),
            "duration_error_pct": round(100 * (measured_total / plan.stats["estimated_seconds"] - 1), 2),
            "iki_pairs": n,
            "planned_iki_mean_ms": round(1000 * statistics.fmean(planned_iki[:n]), 2) if n else None,
            "measured_iki_mean_ms": round(1000 * statistics.fmean(measured_iki[:n]), 2) if n else None,
            "iki_error_mean_ms": round(1000 * statistics.fmean(diffs), 2) if n else None,
            "iki_error_median_abs_ms": round(1000 * statistics.median(abs(d) for d in diffs), 2) if n else None,
            "iki_error_p95_abs_ms": round(1000 * sorted(abs(d) for d in diffs)[int(0.95 * (n - 1))], 2) if n else None,
            "iki_correlation": round(statistics.correlation(planned_iki[:n], measured_iki[:n]), 4)
            if n > 2 and hasattr(statistics, "correlation") else None,
            "remaining_samples": len(rem_err),
            "remaining_error_mean_s": round(statistics.fmean(rem_err), 3) if rem_err else None,
            "remaining_error_max_abs_s": round(max(abs(e) for e in rem_err), 3) if rem_err else None,
            "remaining_error_halfway_s": round(rem_err[len(rem_err) // 2], 3) if rem_err else None,
        }
        if got != expected:
            i = next((k for k, (x, y) in enumerate(zip(got, expected)) if x != y), min(len(got), len(expected)))
            result["first_difference_at"] = i
            result["expected_context"] = expected[max(0, i - 20): i + 20]
            result["received_context"] = got[max(0, i - 20): i + 20]
        print(json.dumps(result, indent=2))
        if args.json:
            Path(args.json).write_text(json.dumps(result, indent=2))
        return 0 if (ok and got == expected) else 1
    finally:
        chrome.terminate()
        srv.shutdown()
        xvfb.terminate()
        try:
            chrome.wait(5)
            xvfb.wait(5)
        except Exception:
            pass
        shutil.rmtree(profile_dir, ignore_errors=True)


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # Skip interpreter teardown: python-xlib's atexit flush would try to talk
    # to the Xvfb server that has just been shut down.
    os._exit(code)
