#!/usr/bin/env python3
"""
Code Autotyper for Remote Desktop + VS Code.

Types source code character-by-character using OS-level virtual keycode events
(macOS Quartz CGEvent by default, with pynput fallback), handling Remote Desktop
scancode timing and VS Code editor formatting quirks without using clipboard paste.

Can be used as:
  1. A CLI tool:             python3 autotyper.py path/to/file.py
  2. A local HTTP JSON API:  python3 autotyper.py --serve --port 8765
  3. An importable library:  from autotyper import TypingSession, TyperConfig

Controls while running in CLI mode:
  F8  - Pause / Resume typing
  F9  - Emergency Stop
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import random
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from backends import DryRunBackend, KeyBackend, create_backend, start_hotkey_listener
from human_pacing import (
    CLASSIC_PROFILE,
    PRESET_ORDER,
    PRESETS,
    BaseTiming,
    MistakePlanner,
    PacingSettings,
    PacingValidationError,
    PlanningCancelled,
    TimingModel,
    analyze_text,
    coerce_bool,
    coerce_number,
    parse_profile_document,
    resolve_pacing,
)
from keymaps import US_ANSI_CHAR_MAP


# Shifted symbols get a slightly longer post-key settle time for RDP stability.
SHIFTED_SYMBOLS = set('~!@#$%^&*()_+{}|:"<>?')

# Characters that VS Code auto-closes when typing into an editor.
VS_CODE_AUTOCLOSE_OPENERS = set('([{"\'`')

# Smart punctuation / invisible characters commonly dropped or mangled over RDP.
ASCII_REPLACEMENTS = {
    "\u2018": "'",   # left single quote
    "\u2019": "'",   # right single quote
    "\u201c": '"',   # left double quote
    "\u201d": '"',   # right double quote
    "\u00a0": " ",   # non-breaking space
    "\u200b": "",    # zero-width space
    "\ufeff": "",    # BOM
}


# `dwell` and `note` are planning metadata. They are excluded from equality so
# that two plans with the same keys compare equal regardless of timing.
#   dwell: planned key hold time in seconds (None = sample at execution time,
#          the original behaviour).
#   note:  "" normal, "typo" (will be deleted by a correction), "fix"
#          (part of a correction). On Sleep: "think", "recovery", "correction".


@dataclass(frozen=True)
class TypeChar:
    char: str
    dwell: Optional[float] = field(default=None, compare=False)
    note: str = field(default="", compare=False)


@dataclass(frozen=True)
class PressKey:
    key: str
    dwell: Optional[float] = field(default=None, compare=False)
    note: str = field(default="", compare=False)


@dataclass(frozen=True)
class KeyCombo:
    keys: Tuple[str, ...]
    dwell: Optional[float] = field(default=None, compare=False)
    note: str = field(default="", compare=False)


@dataclass(frozen=True)
class Sleep:
    seconds: float
    note: str = field(default="", compare=False)


Action = Union[TypeChar, PressKey, KeyCombo, Sleep]


@dataclass(frozen=True)
class TyperConfig:
    mode: str = "vscode"               # "vscode" or "raw"
    remote_os: str = "win"             # "win" (Windows/Linux) or "mac"
    backend: str = "auto"              # "auto", "quartz", "pynput", "dryrun"
    char_delay: float = 0.055          # base inter-key delay in seconds
    key_dwell: float = 0.020           # key hold duration (key_down -> key_up)
    shift_settle: float = 0.025        # settle time around Shift/modifier edges for RDP
    symbol_delay: float = 0.025        # extra pause after shifted punctuation
    newline_delay: float = 0.16        # settle delay after pressing Enter
    key_step_delay: float = 0.045      # delay between helper editor keys
    natural_pacing: bool = True        # apply smooth timing variance for natural cadence
    jitter_ratio: float = 0.25         # +/- timing variance when natural_pacing=True
    tab_size: int = 4                  # spaces per tab when expanding tabs
    keep_tabs: bool = False            # keep literal Tab keystrokes instead of spaces
    clear_auto_indent: bool = True     # clear VS Code auto-inserted indent on new lines
    dismiss_autocomplete: bool = True  # press Esc before Enter so IntelliSense doesn't intercept
    eof_strip_autoclose: bool = False  # press Forward Delete after openers (new/EOF files only)
    normalize_ascii: bool = True       # convert smart quotes / NBSP to plain ASCII
    countdown: int = 5                 # seconds before typing begins
    seed: Optional[int] = None         # optional RNG seed for deterministic testing
    pacing: Optional[PacingSettings] = None  # None = classic timing (original behaviour)
    wpm: Optional[float] = None        # requested WPM (used by the "overall" WPM mode)


@dataclass
class SessionStatus:
    # idle, planning, countdown, typing, paused, completed, stopped, error
    state: str = "idle"
    current_action: int = 0
    total_actions: int = 0
    lines_total: int = 0
    chars_total: int = 0
    countdown_remaining: int = 0
    estimated_seconds: float = 0.0
    elapsed_seconds: float = 0.0
    backend: str = ""
    typing_profile: str = ""
    error: Optional[str] = None
    # Live progress (filled by TypingSession.live_status from the plan's
    # cumulative predicted timings; None when not applicable).
    countdown_seconds_left: float = 0.0
    remaining_seconds: Optional[float] = None
    planned_progress_seconds: float = 0.0
    chars_done: int = 0
    current_wpm: Optional[float] = None
    paused_seconds: float = 0.0
    estimate_error_percent: Optional[float] = None
    plan_id: Optional[str] = None

    def to_dict(self) -> dict:
        pct = (
            round((self.current_action / self.total_actions) * 100.0, 1)
            if self.total_actions > 0
            else 0.0
        )
        return {
            "state": self.state,
            "current_action": self.current_action,
            "total_actions": self.total_actions,
            "percent": pct,
            "lines_total": self.lines_total,
            "chars_total": self.chars_total,
            "countdown_remaining": self.countdown_remaining,
            "estimated_seconds": round(self.estimated_seconds, 1),
            "elapsed_seconds": round(self.elapsed_seconds, 1),
            "backend": self.backend,
            "typing_profile": self.typing_profile,
            "error": self.error,
            "countdown_seconds_left": round(self.countdown_seconds_left, 2),
            "remaining_seconds": (None if self.remaining_seconds is None
                                  else round(self.remaining_seconds, 2)),
            "planned_progress_seconds": round(self.planned_progress_seconds, 2),
            "chars_done": self.chars_done,
            "chars_remaining": max(0, self.chars_total - self.chars_done),
            "current_wpm": None if self.current_wpm is None else round(self.current_wpm, 1),
            "paused_seconds": round(self.paused_seconds, 2),
            "estimate_error_percent": (None if self.estimate_error_percent is None
                                       else round(self.estimate_error_percent, 2)),
            "plan_id": self.plan_id,
        }


MAX_WPM = 2000.0
MIN_WPM = 1.0
HIGH_SPEED_WPM = 250.0   # timing_for_wpm switches to scaled hold/settle times above this

# Whole-number WPM ranges within which a plan's predicted duration never
# increases as WPM increases. Within each range every WPM-dependent quantity
# (gap, automatic hold time, Shift/symbol/helper settle, safety floor) is
# non-increasing in WPM, the random choices do not depend on WPM, and the
# planner only combines them with sums, clamps and non-negative factors.
# Across the switch at HIGH_SPEED_WPM the gap jumps up while the automatic
# hold time drops; their sum is continuous, but with a fixed or clamped hold
# time the duration can jump UP at 251 WPM. Searches over WPM must therefore
# treat each range separately (see server.solve_time_budget).
WPM_MONOTONIC_RANGES = ((int(MIN_WPM), int(HIGH_SPEED_WPM)),
                        (int(HIGH_SPEED_WPM) + 1, int(MAX_WPM)))


def wpm_to_char_delay(wpm: float, key_dwell: float = 0.020) -> float:
    """Convert target WPM (assuming 5 chars/word) into inter-key delay."""
    cps = (wpm * 5.0) / 60.0
    return max(0.001, (1.0 / cps) - key_dwell)


def timing_for_wpm(wpm: float) -> Tuple[float, float, float, float, float]:
    """
    Compute (char_delay, key_dwell, shift_settle, symbol_delay, key_step_delay)
    for a target WPM (up to 2000 WPM). Keeps RDP-safe defaults at normal speeds
    (<= 250 WPM) and scales dwell/settle times proportionally at high speeds.
    """
    clamped = min(max(wpm, 1.0), MAX_WPM)
    period = 60.0 / (clamped * 5.0)  # total seconds per character
    if clamped <= HIGH_SPEED_WPM:
        key_dwell = 0.020
        shift_settle = 0.025
        symbol_delay = 0.025
        key_step_delay = 0.045
        char_delay = max(0.005, period - key_dwell)
    else:
        key_dwell = max(0.002, min(0.020, period * 0.35))
        char_delay = max(0.001, period - key_dwell)
        scale = HIGH_SPEED_WPM / clamped
        shift_settle = max(0.004, 0.025 * scale)
        symbol_delay = max(0.003, 0.025 * scale)
        key_step_delay = max(0.012, 0.045 * scale)
    return char_delay, key_dwell, shift_settle, symbol_delay, key_step_delay


def prepare_text(
    text: str,
    *,
    normalize_ascii: bool = True,
    keep_tabs: bool = False,
    tab_size: int = 4,
) -> Tuple[List[str], List[str]]:
    """
    Normalize source code for reliable keystroke typing.

    Returns:
        (lines, warnings)
    """
    warnings: List[str] = []

    normalized = text.replace("\r\n", "\n").replace("\r", "\n")

    if normalize_ascii:
        for src, dst in ASCII_REPLACEMENTS.items():
            if src in normalized:
                normalized = normalized.replace(src, dst)

    if not keep_tabs and "\t" in normalized:
        normalized = normalized.replace("\t", " " * tab_size)

    non_ascii = sorted({ch for ch in normalized if ord(ch) > 127})
    if non_ascii:
        preview = ", ".join(repr(ch) for ch in non_ascii[:8])
        warnings.append(
            f"Found {len(non_ascii)} non-ASCII character(s) ({preview}). "
            "Some Remote Desktop clients drop non-ASCII keystrokes."
        )

    lines = normalized.split("\n")
    return lines, warnings


def build_actions(lines: Sequence[str], config: TyperConfig) -> List[Action]:
    """
    Build a sequence of keyboard/timing actions for the given lines.

    With config.pacing None this is the original (classic) planner, unchanged.
    Otherwise the natural pacing planner is used; it emits the same keys in the
    same order and only changes timing (plus optional Raw-mode corrections).
    """
    if config.pacing is not None:
        return build_plan(lines, config).actions
    return _build_classic_actions(lines, config)


def _build_classic_actions(lines: Sequence[str], config: TyperConfig) -> List[Action]:
    """The original planner (independent +/- jitter_ratio uniform jitter)."""
    actions: List[Action] = []
    use_vscode_helpers = config.mode == "vscode"
    rng = random.Random(config.seed)

    def jitter(base: float) -> float:
        if not config.natural_pacing or base <= 0:
            return base
        factor = rng.uniform(1.0 - config.jitter_ratio, 1.0 + config.jitter_ratio)
        return max(0.001, base * factor)

    for line_idx, line in enumerate(lines):
        if line_idx > 0:
            if use_vscode_helpers and config.dismiss_autocomplete:
                actions.append(PressKey("esc"))
                actions.append(Sleep(config.key_step_delay))

            actions.append(PressKey("enter"))
            actions.append(Sleep(jitter(config.newline_delay)))

            if use_vscode_helpers and config.clear_auto_indent:
                # Newline-safe auto-indent clearing:
                # Right after Enter, cursor sits at the end of any auto-inserted
                # whitespace (col N). A SINGLE Home (or Cmd+Left on macOS) always
                # moves to col 0 (even in Smart Home editors — pressing Home twice
                # would toggle back to col N!). Then Shift+End selects all N
                # spaces, and Forward Delete removes them without ever touching
                # the previous newline (safe no-op if N == 0 at EOF).
                if config.remote_os == "mac":
                    actions.append(KeyCombo(("cmd", "left")))
                    actions.append(Sleep(config.key_step_delay))
                    actions.append(KeyCombo(("cmd", "shift", "right")))
                    actions.append(Sleep(config.key_step_delay))
                else:
                    actions.append(PressKey("home"))
                    actions.append(Sleep(config.key_step_delay))
                    actions.append(KeyCombo(("shift", "end")))
                    actions.append(Sleep(config.key_step_delay))
                actions.append(PressKey("delete"))
                actions.append(Sleep(config.key_step_delay))

        for char_idx, ch in enumerate(line):
            if ch == "\t":
                actions.append(PressKey("tab"))
                actions.append(Sleep(jitter(config.char_delay)))
                continue

            actions.append(TypeChar(ch))

            if use_vscode_helpers and config.eof_strip_autoclose and ch in VS_CODE_AUTOCLOSE_OPENERS:
                # At EOF in a new file, Forward Delete removes any auto-inserted
                # closing bracket/quote and is a safe no-op if nothing was inserted.
                # For Python triple quotes ("""), VS Code may insert 3 closing quotes
                # on the 3rd quote, so issue 3 Forward Deletes on a triple-quote run.
                delete_count = 1
                if (
                    ch in ('"', "'")
                    and char_idx >= 2
                    and line[char_idx - 1] == ch
                    and line[char_idx - 2] == ch
                ):
                    delete_count = 3
                for _ in range(delete_count):
                    actions.append(Sleep(config.key_step_delay))
                    actions.append(PressKey("delete"))

            delay = config.char_delay
            if ch in SHIFTED_SYMBOLS:
                delay += config.symbol_delay
            elif ch == " ":
                delay *= 0.85
            actions.append(Sleep(jitter(delay)))

    return actions


def estimate_duration(actions: Sequence[Action], key_dwell: float = 0.020) -> float:
    sleep_time = sum(a.seconds for a in actions if isinstance(a, Sleep))
    key_time = sum(key_dwell for a in actions if not isinstance(a, Sleep))
    return sleep_time + key_time


# ---------------------------------------------------------------------------
# Natural pacing planner
# ---------------------------------------------------------------------------

PREVIEW_MAX_CHARS = 200_000
PREVIEW_MAX_EVENTS = 60_000
_NOTE_PRIORITY = {"": 0, "recovery": 1, "correction": 2, "think": 3}


class PlanVerificationError(RuntimeError):
    """Raised if a planned action sequence would not reproduce the intended text."""


@dataclass
class TypingPlan:
    actions: List[Action]
    lines: List[str]
    warnings: List[str]
    stats: Dict[str, Any]
    profile: str
    seed: Optional[int]


# Mutually exclusive duration categories. Every second of a plan's predicted
# duration is attributed to exactly one of them, so they sum to the total.
BREAKDOWN_KEYS = (
    "typing",           # ordinary gaps and key holds of the intended text (incl. Tab)
    "modifier",         # Shift / modifier settle delays and the RDP settle after symbols
    "thinking",         # thinking pauses
    "recovery",         # pauses between typing bursts
    "context",          # contextual pauses (statements, words, commas, sentences...)
    "corrections",      # extra time for mistakes: noticing, Backspace, retyping, extra keys
    "newline_helpers",  # Enter, newline settle, editor helper keys (Esc, Home, Delete...)
)


class _PlanWriter:
    """
    Appends actions, merging consecutive sleeps and dropping sleeps before the
    first key. Also attributes every recorded second to one BREAKDOWN_KEYS
    category (sleeps by `cat`/`parts`, keys by their predicted cost).
    """

    def __init__(self, config: TyperConfig) -> None:
        self.actions: List[Action] = []
        self.started = False
        self.config = config
        self.cats: Dict[str, float] = dict.fromkeys(BREAKDOWN_KEYS, 0.0)
        # Same arithmetic as action_cost, precomputed (this runs once per key).
        settle = config.shift_settle
        self._shift_extra = 2.0 * settle + min(0.012, 0.5 * settle)
        self._combo_extra = 2.0 * settle

    def sleep(self, seconds: float, note: str = "", cat: str = "typing",
              parts: Optional[Sequence[Tuple[str, float]]] = None) -> None:
        if not self.started or seconds <= 0.0:
            return
        last = self.actions[-1]
        if isinstance(last, Sleep):
            merged = last.note if _NOTE_PRIORITY[last.note] >= _NOTE_PRIORITY[note] else note
            self.actions[-1] = Sleep(last.seconds + seconds, note=merged)
        else:
            self.actions.append(Sleep(seconds, note=note))
        if parts is None:
            self.cats[cat] += seconds
        else:
            for name, value in parts:
                self.cats[name] += value

    def key(self, action: Action, cat: str = "typing") -> None:
        self.actions.append(action)
        self.started = True
        cats = self.cats
        cats[cat] += action.dwell          # paced actions always carry a planned dwell
        if isinstance(action, TypeChar):
            mapping = US_ANSI_CHAR_MAP.get(action.char)
            if mapping is not None and mapping[1]:
                cats["modifier"] += self._shift_extra
        elif isinstance(action, KeyCombo):
            cats["modifier"] += self._combo_extra * (len(action.keys) - 1)


def _safety_floor(config: TyperConfig) -> float:
    # timing_for_wpm never goes below 5 ms (<= 250 WPM) or 1 ms (faster).
    return max(0.001, min(0.005, config.char_delay))


def _check_cancel(cancel: Optional[Callable[[], bool]]) -> None:
    if cancel is not None and cancel():
        raise PlanningCancelled()


def _build_paced(
    lines: Sequence[str],
    config: TyperConfig,
    settings: PacingSettings,
    rate_scale: float = 1.0,
    cancel: Optional[Callable[[], bool]] = None,
) -> Tuple[List[Action], Dict[str, Any]]:
    text = "\n".join(lines)
    _check_cancel(cancel)
    ctx = analyze_text(text, settings.content_type)
    _check_cancel(cancel)
    base = BaseTiming(
        char_delay=config.char_delay,
        key_dwell=config.key_dwell,
        newline_delay=config.newline_delay,
        safety_floor=_safety_floor(config),
    )
    model = TimingModel(settings, base, ctx, config.seed, rate_scale, cancel=cancel)
    mistakes: Optional[MistakePlanner] = None
    if settings.enabled and settings.mistakes_enabled and config.mode == "raw":
        mistakes = MistakePlanner(settings, ctx, config.seed)

    w = _PlanWriter(config)
    smart = config.mode == "vscode"
    step = config.key_step_delay
    prev = ""
    NL = "newline_helpers"

    def gap(pos: int, cur: Optional[str] = None) -> None:
        g = model.gap_before(pos, prev_char=prev, cur_char=cur)
        if prev in SHIFTED_SYMBOLS:
            # Same RDP settle as the classic planner.
            w.sleep(config.symbol_delay, cat="modifier")
        w.sleep(g.total, "think" if g.think else ("recovery" if g.recovery else ""),
                parts=(("typing", g.interval), ("thinking", g.think_part),
                       ("recovery", g.recovery_part), ("context", g.context_part)))

    pos = 0
    tick = 0
    for line_idx, line in enumerate(lines):
        if line_idx > 0:
            gap(pos)
            if smart and config.dismiss_autocomplete:
                w.key(PressKey("esc", dwell=model.dwell()), NL)
                w.sleep(step, cat=NL)
            w.key(PressKey("enter", dwell=model.dwell()), NL)
            w.sleep(model.newline_settle(), cat=NL)
            if smart and config.clear_auto_indent:
                # Identical helper sequence to the classic planner.
                if config.remote_os == "mac":
                    w.key(KeyCombo(("cmd", "left"), dwell=model.dwell()), NL)
                    w.sleep(step, cat=NL)
                    w.key(KeyCombo(("cmd", "shift", "right"), dwell=model.dwell()), NL)
                    w.sleep(step, cat=NL)
                else:
                    w.key(PressKey("home", dwell=model.dwell()), NL)
                    w.sleep(step, cat=NL)
                    w.key(KeyCombo(("shift", "end"), dwell=model.dwell()), NL)
                    w.sleep(step, cat=NL)
                w.key(PressKey("delete", dwell=model.dwell()), NL)
                w.sleep(step, cat=NL)
            pos += 1
            prev = "\n"

        i = 0
        n = len(line)
        while i < n:
            tick += 1
            if cancel is not None and not tick & 1023 and cancel():
                raise PlanningCancelled()
            p = pos + i
            ch = line[i]
            plan = mistakes.maybe_plan(p) if mistakes is not None else None
            if plan is not None:
                # Characters typed in place of intended ones count as typing;
                # everything the mistake adds counts as correction overhead.
                kept = len(plan.typed) - plan.backspaces  # leading chars that stay
                for j, (typed_ch, typed_pos) in enumerate(zip(plan.typed, plan.positions)):
                    if typed_pos >= 0:
                        gap(typed_pos, typed_ch)
                        cat = "typing"
                    else:
                        w.sleep(model.extra_gap(prev, typed_ch), cat="corrections")
                        cat = "corrections"
                    note = "typo" if j >= kept else ""
                    w.key(TypeChar(typed_ch, dwell=model.dwell(typed_ch), note=note), cat)
                    prev = typed_ch
                w.sleep(model.recognition_pause(), "correction", cat="corrections")
                for b in range(plan.backspaces):
                    if b:
                        w.sleep(model.backspace_gap(), cat="corrections")
                    w.key(PressKey("backspace", dwell=model.dwell(), note="fix"), "corrections")
                prev = ""
                for fix_ch in plan.retype:
                    w.sleep(model.retype_gap(prev, fix_ch), cat="corrections")
                    w.key(TypeChar(fix_ch, dwell=model.dwell(fix_ch), note="fix"), "corrections")
                    prev = fix_ch
                i += plan.consumed
                continue

            gap(p)
            if ch == "\t":
                w.key(PressKey("tab", dwell=model.dwell()))
                prev = ch
                i += 1
                continue
            w.key(TypeChar(ch, dwell=model.dwell(ch)))
            if smart and config.eof_strip_autoclose and ch in VS_CODE_AUTOCLOSE_OPENERS:
                delete_count = 1
                if ch in ('"', "'") and i >= 2 and line[i - 1] == ch and line[i - 2] == ch:
                    delete_count = 3
                for _ in range(delete_count):
                    w.sleep(step, cat=NL)
                    w.key(PressKey("delete", dwell=model.dwell()), NL)
            prev = ch
            i += 1
        pos += n

    info: Dict[str, Any] = model.summary()
    info.update(mistakes.summary() if mistakes is not None else
                {"corrections": 0, "mistakes_by_kind": {}, "backspaces": 0})
    info["content_type"] = ctx.content_type
    info["language"] = ctx.language
    info["_raw_intervals"] = model.raw_intervals
    info["_lo"] = model.lo
    info["_hi"] = model.hi
    info["breakdown"] = dict(w.cats)
    return w.actions, info


def _classic_breakdown(actions: Sequence[Action], config: TyperConfig) -> Dict[str, float]:
    """
    Attribute a classic plan's predicted duration to BREAKDOWN_KEYS. The
    classic planner is kept verbatim, so its sleeps are classified from the
    action sequence it produces: gaps after characters (minus the symbol
    settle share), and helper/newline sleeps after Enter or editor keys.
    """
    cats = dict.fromkeys(BREAKDOWN_KEYS, 0.0)
    phase = "char"          # "char": after a character; "nl": inside a newline sequence
    last_char = ""
    n = len(actions)
    cd, sd = config.char_delay, config.symbol_delay
    # Classic keys carry no planned dwell: every one costs the expected dwell.
    dwell = _expected_dwell(PressKey("x"), config)
    shift_extra = action_cost(TypeChar("A"), config) - dwell
    combo_extra = 2.0 * config.shift_settle
    for idx, a in enumerate(actions):
        if isinstance(a, Sleep):
            if phase == "nl":
                cats["newline_helpers"] += a.seconds
                continue
            nxt = actions[idx + 1] if idx + 1 < n else None
            if isinstance(nxt, PressKey) and nxt.key == "delete":
                cats["newline_helpers"] += a.seconds   # step before an auto-close Delete
            elif last_char in SHIFTED_SYMBOLS and cd + sd > 0:
                share = sd / (cd + sd)           # jitter scales char_delay + symbol_delay
                cats["modifier"] += a.seconds * share
                cats["typing"] += a.seconds * (1.0 - share)
            else:
                cats["typing"] += a.seconds
            continue
        if isinstance(a, TypeChar):
            phase, last_char = "char", a.char
            cats["typing"] += dwell
            mapping = US_ANSI_CHAR_MAP.get(a.char)
            if mapping is not None and mapping[1]:
                cats["modifier"] += shift_extra
        elif isinstance(a, PressKey) and a.key == "tab":
            phase, last_char = "char", "\t"
            cats["typing"] += dwell
        elif isinstance(a, PressKey) and a.key == "delete" and phase == "char":
            cats["newline_helpers"] += dwell     # auto-close Delete after an opener
        else:
            phase = "nl"
            cats["newline_helpers"] += dwell
            if isinstance(a, KeyCombo):
                cats["modifier"] += combo_extra * (len(a.keys) - 1)
    return cats


def _expected_dwell(action: Action, config: TyperConfig) -> float:
    dwell = getattr(action, "dwell", None)
    if dwell is not None:
        return dwell
    # Classic plans sample dwell at run time: uniform(0.75, 1.35) has mean 1.05.
    base = config.key_dwell
    if config.natural_pacing and base > 0:
        return max(0.002, base * 1.05)
    return base


def action_cost(action: Action, config: TyperConfig) -> float:
    """
    Predicted wall time of one action, including the backend's fixed Shift /
    modifier settle delays (approximation of QuartzBackend / Win32Backend).
    """
    if isinstance(action, Sleep):
        return action.seconds
    dwell = _expected_dwell(action, config)
    if isinstance(action, TypeChar):
        mapping = US_ANSI_CHAR_MAP.get(action.char)
        if mapping is not None and mapping[1]:
            settle = config.shift_settle
            return dwell + 2.0 * settle + min(0.012, 0.5 * settle)
        return dwell
    if isinstance(action, KeyCombo):
        return dwell + 2.0 * (len(action.keys) - 1) * config.shift_settle
    return dwell


def estimate_plan_seconds(actions: Sequence[Action], config: TyperConfig) -> float:
    """Predicted duration of a plan (excludes countdown). Not a measurement."""
    return sum(action_cost(a, config) for a in actions)


def _wpm_of(config: TyperConfig) -> float:
    if config.wpm:
        return float(config.wpm)
    period = config.char_delay + config.key_dwell
    return 12.0 / period if period > 0 else MAX_WPM


RATE_SCALE_MIN = 0.25       # overall-WPM mode may slow ordinary gaps down to 4x...
RATE_SCALE_MAX = 4.0        # ...or speed them up to 4x the base speed
OVERALL_TOLERANCE = 0.01    # a target counts as reached within 1 %


def _solve_rate_scale(
    raws: Sequence[float],
    lo: float,
    hi: float,
    fixed: float,
    target: float,
    k_min: float,
    k_max: float,
    cancel: Optional[Callable[[], bool]] = None,
) -> Tuple[float, float, float]:
    """
    Find k in [k_min, k_max] with fixed + sum(clamp(r / k, lo, hi)) == target.

    The total is continuous and non-increasing in k. Returns
    (k, fastest_total, slowest_total): when the target lies outside
    [fastest_total, slowest_total] the nearest bound's k is returned and the
    caller reports the target as unreachable.
    """

    def total(k: float) -> float:
        _check_cancel(cancel)
        acc = fixed
        for r in raws:
            v = r / k
            acc += lo if v < lo else (hi if v > hi else v)
        return acc

    k_lo, k_hi = k_min, k_max
    t_fast = total(k_hi)
    t_slow = total(k_lo)
    if target <= t_fast:
        return k_hi, t_fast, t_slow
    if target >= t_slow:
        return k_lo, t_fast, t_slow
    # Illinois variant of regula falsi.
    f_lo, f_hi = t_slow - target, t_fast - target
    side = 0
    k = 1.0
    for _ in range(100):
        k = (k_lo * f_hi - k_hi * f_lo) / (f_hi - f_lo)
        f = total(k) - target
        # Tight tolerance: adjacent whole WPM targets differ by >= 0.05 % in
        # duration, so solver noise must stay far below that for the
        # duration to stay monotonic in the target (time-budget search).
        if abs(f) <= 1e-7 * target:
            break
        if f > 0:
            k_lo, f_lo = k, f
            if side == 1:
                f_hi /= 2.0
            side = 1
        else:
            k_hi, f_hi = k, f
            if side == -1:
                f_lo /= 2.0
            side = -1
    return k, t_fast, t_slow


def replay_actions(actions: Sequence[Action], mode: str = "raw") -> str:
    """
    Replay a plan into a simulated, initially empty editor buffer.

    Raw mode: characters, Enter, Tab and Backspace edit the buffer; any other
    key is an error. Smart (vscode) mode: editor helper keys (Esc, Home,
    Shift+End, Delete, Cmd combos) are treated as fixing what a real editor
    would auto-insert, i.e. no-ops on this plain buffer.

    Backspace may only delete characters typed as part of the current
    correction (note == "typo"); deleting anything else, or a newline, raises
    PlanVerificationError.
    """
    buf: List[str] = []
    notes: List[str] = []
    for a in actions:
        if isinstance(a, Sleep):
            continue
        if isinstance(a, TypeChar):
            buf.append(a.char)
            notes.append(a.note)
        elif isinstance(a, PressKey) and a.key in ("enter", "return"):
            buf.append("\n")
            notes.append("")
        elif isinstance(a, PressKey) and a.key == "tab":
            buf.append("\t")
            notes.append("")
        elif isinstance(a, PressKey) and a.key == "backspace":
            if not buf:
                raise PlanVerificationError("Backspace on an empty buffer.")
            if buf[-1] == "\n":
                raise PlanVerificationError("Backspace would delete a newline.")
            if notes[-1] != "typo":
                raise PlanVerificationError(
                    f"Backspace would delete {buf[-1]!r}, which is not part of a correction."
                )
            buf.pop()
            notes.pop()
        elif mode == "vscode":
            continue
        else:
            raise PlanVerificationError(f"Unexpected key in raw plan: {a!r}")
    return "".join(buf)


def summarize_plan(
    actions: Sequence[Action],
    lines: Sequence[str],
    config: TyperConfig,
    info: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    info = info or {}
    chars = len("\n".join(lines))
    total = estimate_plan_seconds(actions, config)
    breakdown = dict.fromkeys(BREAKDOWN_KEYS, 0.0)
    breakdown.update(info.get("breakdown") or {})
    pause = (
        breakdown["thinking"]
        + breakdown["recovery"]
        + breakdown["context"]
        + info.get("correction_pause_seconds", 0.0)
    )
    active = max(0.0, total - pause)
    keystrokes = sum(1 for a in actions if not isinstance(a, Sleep))
    base_wpm = _wpm_of(config)
    stats: Dict[str, Any] = {
        "characters": chars,
        "lines": len(lines),
        "keystrokes": keystrokes,
        "actions": len(actions),
        "estimated_seconds": total,
        "active_seconds": active,
        "pause_seconds": pause,
        "target_wpm": base_wpm,
        "effective_wpm": (chars / 5.0) / (total / 60.0) if total > 0 else 0.0,
        "active_wpm": (chars / 5.0) / (active / 60.0) if active > 0 else 0.0,
        "thinking_pauses": info.get("thinking_pauses", 0),
        "thinking_seconds": breakdown["thinking"],
        "recovery_pauses": info.get("recovery_pauses", 0),
        "recovery_seconds": breakdown["recovery"],
        "context_pause_seconds": breakdown["context"],
        "correction_pause_seconds": info.get("correction_pause_seconds", 0.0),
        "corrections": info.get("corrections", 0),
        "backspaces": info.get("backspaces", 0),
        "mistakes_by_kind": info.get("mistakes_by_kind", {}),
        "bursts": info.get("bursts", 0),
        "mean_burst_length": info.get("mean_burst_length", 0.0),
        "speed_multiplier_min": info.get("speed_multiplier_min", 1.0),
        "speed_multiplier_max": info.get("speed_multiplier_max", 1.0),
        "content_type": info.get("content_type", "n/a"),
        "language": info.get("language", "n/a"),
        "wpm_mode": info.get("wpm_mode", "base"),
        "rate_scale": info.get("rate_scale", 1.0),
        # Only meaningful for the "overall" WPM mode; None otherwise.
        "target_reachable": info.get("target_reachable"),
        "achievable_wpm_min": info.get("achievable_wpm_min"),
        "achievable_wpm_max": info.get("achievable_wpm_max"),
        "intervals_clamped": info.get("intervals_clamped", 0),
        # Mutually exclusive; sums to estimated_seconds (within float rounding).
        "breakdown": breakdown,
    }
    return stats


PLANNER_VERSION = 2


def plan_fingerprint(lines: Sequence[str], config: TyperConfig) -> str:
    """
    Identity of a plan: the planner is deterministic, so the same text,
    settings and seed always produce the same actions. Countdown and backend
    do not change the plan and are excluded, so a dry-run estimate and the
    real job of the same input share a fingerprint.

    A random plan built without a seed (direct library use) cannot be
    reproduced, so it gets a unique identity and never matches another plan.
    """
    pacing = config.pacing
    stochastic = pacing is not None or (config.natural_pacing and config.jitter_ratio > 0)
    if config.seed is None and stochastic:
        return "unseeded-" + random.SystemRandom().getrandbits(64).to_bytes(8, "big").hex()
    ident = {
        "v": PLANNER_VERSION,
        "text": hashlib.sha256("\n".join(lines).encode("utf-8", "surrogatepass")).hexdigest(),
        "config": {k: v for k, v in config.__dict__.items()
                   if k not in ("pacing", "backend", "countdown")},
        "profile": pacing.profile if pacing is not None else CLASSIC_PROFILE,
        "pacing": sorted(pacing.items()) if pacing is not None else None,
    }
    raw = json.dumps(ident, sort_keys=True, default=repr).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:20]


def _wpm_for(chars: int, seconds: float) -> float:
    return (chars / 5.0) / (seconds / 60.0) if seconds > 0 else 0.0


def build_plan(
    source: Union[str, Sequence[str]],
    config: TyperConfig,
    cancel: Optional[Callable[[], bool]] = None,
) -> TypingPlan:
    """
    Plan a whole job. `source` is raw text (normalised with prepare_text) or
    already-prepared lines. The returned plan is what gets executed; its
    stats are predictions computed from exactly these actions.

    `cancel` is polled regularly while planning; when it returns True,
    PlanningCancelled is raised and nothing is returned.
    """
    if isinstance(source, str):
        lines, warnings = prepare_text(
            source,
            normalize_ascii=config.normalize_ascii,
            keep_tabs=config.keep_tabs,
            tab_size=config.tab_size,
        )
    else:
        lines, warnings = list(source), []
    settings = config.pacing
    chars = len("\n".join(lines))
    if chars == 0:
        warnings.append("Nothing to type: the text is empty after normalisation.")

    if settings is None:
        actions = _build_classic_actions(lines, config)
        stats = summarize_plan(actions, lines, config, {"breakdown": _classic_breakdown(actions, config)})
        stats["plan_id"] = plan_fingerprint(lines, config)
        return TypingPlan(actions, list(lines), warnings, stats, CLASSIC_PROFILE, config.seed)

    actions, info = _build_paced(lines, config, settings, cancel=cancel)
    info["wpm_mode"] = settings.wpm_mode
    target_wpm = _wpm_of(config)
    if settings.wpm_mode == "overall":
        info.update(_fit_overall(lines, config, settings, actions, info, target_wpm,
                                 chars, warnings, cancel))
        actions = info.pop("_actions")
    else:
        _base_mode_warnings(config, settings, warnings)
    _dwell_warnings(config, settings, warnings)

    expected = "\n".join(lines)
    _check_cancel(cancel)
    replayed = replay_actions(actions, config.mode)
    if replayed != expected:
        raise PlanVerificationError(
            "Internal error: the typing plan does not reproduce the input. Nothing was typed."
        )

    for key in ("_raw_intervals", "_lo", "_hi"):
        info.pop(key, None)
    stats = summarize_plan(actions, lines, config, info)
    stats["plan_id"] = plan_fingerprint(lines, config)
    return TypingPlan(actions, list(lines), warnings, stats, settings.profile, config.seed)


def _fit_overall(
    lines: Sequence[str],
    config: TyperConfig,
    settings: PacingSettings,
    actions: List[Action],
    info: Dict[str, Any],
    target_wpm: float,
    chars: int,
    warnings: List[str],
    cancel: Optional[Callable[[], bool]],
) -> Dict[str, Any]:
    """Rescale ordinary gaps so the whole plan averages target_wpm, if possible."""
    raws = info["_raw_intervals"]
    lo, hi = info["_lo"], info["_hi"]
    out: Dict[str, Any] = {"_actions": actions, "rate_scale": 1.0}
    if chars == 0:
        out.update(target_reachable=False, achievable_wpm_min=0.0, achievable_wpm_max=0.0)
        return out
    target_seconds = chars * 60.0 / (5.0 * target_wpm)
    first_total = estimate_plan_seconds(actions, config)
    fixed = first_total - sum(min(hi, max(lo, r)) for r in raws)
    k_max = max(1.0, min(RATE_SCALE_MAX, MAX_WPM / target_wpm))
    k_min = RATE_SCALE_MIN
    k, t_fast, t_slow = _solve_rate_scale(raws, lo, hi, fixed, target_seconds,
                                          k_min, k_max, cancel)
    if k != 1.0:
        actions, new_info = _build_paced(lines, config, settings, rate_scale=k, cancel=cancel)
        info.clear()
        info.update(new_info)
        info["wpm_mode"] = "overall"
    # Judge reachability on the final plan itself, not on the solver's result.
    achieved = _wpm_for(chars, estimate_plan_seconds(actions, config))
    reachable = abs(achieved - target_wpm) <= OVERALL_TOLERANCE * target_wpm
    wpm_lo, wpm_hi = _wpm_for(chars, t_slow), _wpm_for(chars, t_fast)
    out.update(_actions=actions, rate_scale=k, target_reachable=reachable,
               achievable_wpm_min=wpm_lo, achievable_wpm_max=wpm_hi)
    if reachable:
        return out
    if not raws:
        warnings.append(
            f"Target overall speed of {target_wpm:.0f} WPM cannot be matched: the text is too "
            f"short to have adjustable gaps. The plan averages about {achieved:.0f} WPM."
        )
    elif achieved > target_wpm:
        warnings.append(
            f"Target overall speed of {target_wpm:.0f} WPM is slower than these settings allow: "
            f"the slowest possible plan averages about {wpm_lo:.0f} WPM, because ordinary gaps "
            f"are capped by Maximum gap ({settings.max_delay_ms:.0f} ms) and can be slowed to "
            f"at most {1 / k_min:.0f}x the base gap. Raise Maximum gap, add pauses, or switch "
            "WPM meaning to Base."
        )
    else:
        warnings.append(
            f"Target overall speed of {target_wpm:.0f} WPM is not reachable with these pauses "
            f"and safety delays: the fastest possible plan averages about {wpm_hi:.0f} WPM "
            f"(gaps sped up to at most {k_max:.2f}x the base speed, never below Minimum gap). "
            "Lower the target, reduce pauses, or switch WPM meaning to Base."
        )
    return out


def _base_mode_warnings(config: TyperConfig, settings: PacingSettings,
                        warnings: List[str]) -> None:
    base_ms = config.char_delay * 1000.0
    if settings.min_delay_ms > base_ms:
        warnings.append(
            f"Minimum gap ({settings.min_delay_ms:.0f} ms) is longer than the base gap at this WPM "
            f"({base_ms:.0f} ms), so typing will be slower than requested."
        )
    if settings.max_delay_ms < base_ms:
        warnings.append(
            f"Maximum gap ({settings.max_delay_ms:.0f} ms) is shorter than the base gap at this "
            f"WPM ({base_ms:.0f} ms), so ordinary gaps are capped at {settings.max_delay_ms:.0f} ms "
            "and typing will be faster than requested."
        )


def _dwell_warnings(config: TyperConfig, settings: PacingSettings, warnings: List[str]) -> None:
    auto_ms = config.key_dwell * 1000.0
    if not settings.dwell_mean_ms and settings.dwell_min_ms > auto_ms + 1e-9:
        warnings.append(
            f"Minimum hold time ({settings.dwell_min_ms:.0f} ms) is longer than the automatic "
            f"hold time at this WPM ({auto_ms:.1f} ms), so keys are held for at least "
            f"{settings.dwell_min_ms:.0f} ms and typing will be slower than requested."
        )
    elif not settings.dwell_mean_ms and settings.dwell_max_ms < auto_ms - 1e-9:
        warnings.append(
            f"Maximum hold time ({settings.dwell_max_ms:.0f} ms) is shorter than the automatic "
            f"hold time at this WPM ({auto_ms:.1f} ms), so keys are held for at most "
            f"{settings.dwell_max_ms:.0f} ms."
        )


def plan_events(
    actions: Sequence[Action],
    config: TyperConfig,
    max_events: int = PREVIEW_MAX_EVENTS,
) -> Tuple[List[list], bool]:
    """
    Compact timeline for the browser preview: [delay_ms, op, value, flag?].
    delay_ms is the predicted time since the previous event (same cost model
    as estimate_plan_seconds). ops: c=char, n=Enter, t=Tab, b=Backspace,
    k=editor helper key, w=final wait (no keystroke: the settle delay after
    the last key, so the timeline lasts as long as the plan). flag:
    T=thinking pause before, R=burst recovery, C=correction pause, E=typo
    char, F=correction keystroke.

    Delays are differences of the rounded cumulative time, so their sum
    equals the plan's predicted duration to within 0.05 ms however many
    events there are. When the plan has more than max_events keystrokes the
    timeline stops there and `truncated` is True.
    """
    events: List[list] = []
    pending_note = ""
    cum = 0.0           # exact predicted time up to the end of the last event
    emitted_ms = 0.0    # sum of the delays emitted so far (rounded cumulative)
    for a in actions:
        if isinstance(a, Sleep):
            cum += a.seconds
            if _NOTE_PRIORITY[a.note] > _NOTE_PRIORITY[pending_note]:
                pending_note = a.note
            continue
        if len(events) >= max_events:
            return events, True
        cum += action_cost(a, config)
        point = round(cum * 1000.0, 1)
        delay_ms = round(point - emitted_ms, 1)
        emitted_ms = point
        if isinstance(a, TypeChar):
            op, val = "c", a.char
        elif isinstance(a, PressKey) and a.key in ("enter", "return"):
            op, val = "n", ""
        elif isinstance(a, PressKey) and a.key == "tab":
            op, val = "t", ""
        elif isinstance(a, PressKey) and a.key == "backspace":
            op, val = "b", ""
        elif isinstance(a, KeyCombo):
            op, val = "k", "+".join(a.keys)
        else:
            op, val = "k", a.key
        flag = {"think": "T", "recovery": "R", "correction": "C"}.get(pending_note, "")
        note = getattr(a, "note", "")
        if note == "typo":
            flag += "E"
        elif note == "fix":
            flag += "F"
        events.append([delay_ms, op, val, flag] if flag else [delay_ms, op, val])
        pending_note = ""
    tail = round(round(cum * 1000.0, 1) - emitted_ms, 1)
    if tail > 0.0:
        events.append([tail, "w", ""])
    return events, False


# ---------------------------------------------------------------------------
# Shared job configuration (HTTP API, browser UI and CLI)
# ---------------------------------------------------------------------------


class ConfigError(ValueError):
    """Invalid job settings. `errors` lists every problem found."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


@dataclass
class ResolvedJob:
    config: TyperConfig
    profile: str
    warnings: List[str]


API_DEFAULTS: Dict[str, Any] = {
    "mode": "vscode",
    "remote_os": "win",
    "backend": "auto",
    "cps": 16.0,
    "newline_delay": 0.16,
    "natural_pacing": True,
    "tab_size": 4,
    "keep_tabs": False,
    "clear_auto_indent": True,
    "dismiss_autocomplete": True,
    "eof_strip_autoclose": False,
    "normalize_ascii": True,
    "countdown": 10,
}
_BACKENDS = ("auto", "quartz", "win32", "pynput", "dryrun")
_MAX_SEED = 2 ** 53


def _payload_value(payload: Mapping[str, Any], key: str) -> Any:
    value = payload.get(key)
    return API_DEFAULTS.get(key) if value is None else value


def resolve_job_config(payload: Mapping[str, Any]) -> ResolvedJob:
    """
    Turn an API-style payload into a validated TyperConfig.

    Used by POST /type, POST /preview and both CLIs, so all three share one
    set of defaults and one validator. Payloads without 'typing_profile' and
    'pacing' resolve to the classic (original) behaviour.
    """
    if not isinstance(payload, Mapping):
        raise ConfigError(["Request body must be a JSON object."])
    errors: List[str] = []

    def choice(key: str, options: Sequence[str]) -> str:
        value = _payload_value(payload, key)
        if not isinstance(value, str) or value not in options:
            errors.append(f"'{key}' must be one of {', '.join(options)} (got {value!r}).")
            return str(API_DEFAULTS[key])
        return value

    def flag(key: str) -> bool:
        value = coerce_bool(key, _payload_value(payload, key), errors)
        return bool(API_DEFAULTS[key]) if value is None else value

    mode = choice("mode", ("vscode", "raw"))
    remote_os = choice("remote_os", ("win", "mac"))
    backend = choice("backend", _BACKENDS)

    wpm: Optional[float] = None
    if payload.get("wpm") is not None:
        n_err = len(errors)
        wpm = coerce_number("wpm", payload["wpm"], None, None, errors)
        if len(errors) == n_err and (wpm is None or wpm < MIN_WPM or wpm > MAX_WPM):
            errors.append(f"'wpm' must be between {int(MIN_WPM)} and {int(MAX_WPM)}.")
            wpm = None
    else:
        n_err = len(errors)
        cps = coerce_number("cps", _payload_value(payload, "cps"), None, None, errors)
        if len(errors) == n_err:
            if cps is None or cps * 12.0 < MIN_WPM:
                errors.append(f"'cps' must be at least {MIN_WPM / 12.0:.4g} "
                              f"({int(MIN_WPM)} WPM).")
            else:
                wpm = min(cps * 12.0, MAX_WPM)

    newline_delay = coerce_number(
        "newline_delay", _payload_value(payload, "newline_delay"), 0.0, 5.0, errors, unit="s"
    )
    tab_size = coerce_number("tab_size", _payload_value(payload, "tab_size"), 1, 16, errors,
                             integer=True)
    countdown_raw = _payload_value(payload, "countdown")
    countdown = coerce_number("countdown", countdown_raw, None, 3600, errors, integer=True,
                              unit="s")
    natural = flag("natural_pacing")
    keep_tabs = flag("keep_tabs")
    clear_indent = flag("clear_auto_indent")
    dismiss = flag("dismiss_autocomplete")
    eof_strip = flag("eof_strip_autoclose")
    normalize = flag("normalize_ascii")

    seed: Optional[int] = None
    if payload.get("seed") is not None:
        seed_val = coerce_number("seed", payload["seed"], 0, _MAX_SEED, errors, integer=True)
        seed = int(seed_val) if seed_val is not None else None

    profile = payload.get("typing_profile")
    overrides = payload.get("pacing")
    if profile is not None and not isinstance(profile, str):
        errors.append("'typing_profile' must be a string.")
        profile = None
    if overrides is not None and not isinstance(overrides, Mapping):
        errors.append("'pacing' must be a JSON object.")
        overrides = None

    settings: Optional[PacingSettings] = None
    warnings: List[str] = []
    if not errors:
        try:
            settings, warnings = resolve_pacing(profile, overrides)
        except PacingValidationError as exc:
            errors.extend(f"pacing: {e}" if not e.startswith("'typing_profile'") else e
                          for e in exc.errors)
    if errors:
        raise ConfigError(errors)

    assert wpm is not None
    char_delay, key_dwell, shift_settle, symbol_delay, key_step_delay = timing_for_wpm(wpm)

    if settings is not None:
        if not natural and not (overrides and "enabled" in overrides):
            settings = settings.replace(enabled=False)
        if settings.mistakes_enabled and mode != "raw":
            settings = settings.replace(mistakes_enabled=False)
            warnings.append(
                "Mistake simulation only works in Raw mode; it was turned off for Smart mode."
            )

    # Every plan gets a seed, Classic included, so an estimate can always be
    # reproduced: the seed is returned with the plan and can be sent back.
    # (Without one, Classic jitter came from an unseeded generator, so two
    # requests produced different plans under the same plan_id.)
    if seed is None:
        seed = random.SystemRandom().randrange(1, 2 ** 31)

    config = TyperConfig(
        mode=mode,
        remote_os=remote_os,
        backend=backend,
        char_delay=char_delay,
        key_dwell=key_dwell,
        shift_settle=shift_settle,
        symbol_delay=symbol_delay,
        key_step_delay=key_step_delay,
        newline_delay=float(newline_delay),
        natural_pacing=natural,
        tab_size=int(tab_size),
        keep_tabs=keep_tabs,
        clear_auto_indent=clear_indent,
        dismiss_autocomplete=dismiss,
        eof_strip_autoclose=eof_strip,
        normalize_ascii=normalize,
        countdown=max(0, int(countdown)),
        seed=seed,
        pacing=settings,
        wpm=wpm,
    )
    profile_id = settings.profile if settings is not None else CLASSIC_PROFILE
    return ResolvedJob(config, profile_id, warnings)


class TypingSession:
    """
    Executes a typing job with pause/resume/stop control and live status tracking.
    Usable directly from CLI, Python library consumers, or the local HTTP API.

    `clock` and `wait` exist for tests (fake clocks). Sleeps are split into
    chunks of at most 20 ms (50 ms while paused) and the stop flag is checked
    between chunks, so an emergency stop interrupts any pause within ~20 ms.
    """

    def __init__(
        self,
        config: TyperConfig,
        backend: Optional[KeyBackend] = None,
        on_log: Optional[Callable[[str], None]] = None,
        *,
        clock: Optional[Callable[[], float]] = None,
        wait: Optional[Callable[[float], Any]] = None,
        realtime: bool = False,
    ) -> None:
        self.config = config
        self.backend = backend or create_backend(config.backend)
        self._on_log = on_log
        self._paused = threading.Event()
        self._stopped = threading.Event()
        self._state_lock = threading.Lock()
        self._rng = random.Random(config.seed)
        self._clock = clock or time.monotonic
        # time.sleep (as before) keeps sub-20 ms gaps precise on Windows; sleeps
        # are chunked to <= 20 ms (50 ms while paused), so a stop is noticed quickly.
        self._wait = wait or time.sleep
        # Dry runs skip real sleeps unless realtime=True.
        self._instant = isinstance(self.backend, DryRunBackend) and not realtime
        self._resume_state = "typing"
        # "Active clock" = wall clock minus time spent paused. Pauses are
        # accounted from the pause()/resume() calls, so live estimates freeze
        # the moment a pause is requested.
        self._paused_total = 0.0
        self._pause_began: Optional[float] = None
        self._typing_started: Optional[float] = None      # active-clock reading
        self._countdown_started: Optional[float] = None   # active-clock reading
        self._action_started = 0.0                        # active-clock reading
        self._cum_cost: Optional[Any] = None              # predicted end time per action
        self._cum_chars: Optional[Any] = None             # text length after each action
        self._last_key_index = -1
        self.status = SessionStatus(backend=self.backend.name)
        self.status.typing_profile = (
            config.pacing.profile if config.pacing is not None else CLASSIC_PROFILE
        )

    def _log(self, msg: str) -> None:
        if self._on_log:
            self._on_log(msg)

    def pause(self) -> None:
        with self._state_lock:
            if self._paused.is_set() or self._stopped.is_set():
                return
            if self.status.state not in ("countdown", "typing"):
                return
            self._resume_state = self.status.state
            self._pause_began = self._clock()
            self._paused.set()
            self.status.state = "paused"
        self._log("[PAUSED] Press F8 or call /resume to continue, F9 or /stop to abort.")

    def _end_pause_locked(self) -> None:
        if self._pause_began is not None:
            self._paused_total += max(0.0, self._clock() - self._pause_began)
            self._pause_began = None

    def resume(self) -> None:
        with self._state_lock:
            if not self._paused.is_set():
                return
            self._end_pause_locked()
            self._paused.clear()
            if self.status.state == "paused":
                self.status.state = self._resume_state
        self._log("[RESUMED] Continuing typing...")

    def toggle_pause(self) -> None:
        if self._paused.is_set():
            self.resume()
        else:
            self.pause()

    def stop(self) -> None:
        with self._state_lock:
            self._end_pause_locked()
            self._stopped.set()
            self._paused.clear()
            if self.status.state not in ("completed", "error"):
                self.status.state = "stopped"
        self._log("[STOPPED] Typing aborted.")

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    def _set_state(self, state: str) -> None:
        with self._state_lock:
            if self._stopped.is_set():
                return
            if self._paused.is_set():
                self._resume_state = state
            else:
                self.status.state = state

    def _sample_dwell(self) -> float:
        base = self.config.key_dwell
        if not self.config.natural_pacing or base <= 0:
            return base
        return max(0.002, base * self._rng.uniform(0.75, 1.35))

    def _wait_while_paused(self) -> bool:
        """Block while paused. Returns False if stopped."""
        while self._paused.is_set() and not self._stopped.is_set():
            self._wait(0.05)
        return not self._stopped.is_set()

    def _active_clock(self, now: Optional[float] = None) -> float:
        now = self._clock() if now is None else now
        paused = self._paused_total
        if self._pause_began is not None:
            paused += max(0.0, now - self._pause_began)
        return now - paused

    def _sleep_interruptible(self, seconds: float) -> bool:
        """
        Sleep for `seconds` of *unpaused* time. Time spent paused does not
        count, so a long pause interrupted by F8 resumes with its remaining
        duration. Returns False as soon as the session is stopped.
        """
        if self._stopped.is_set():
            return False
        if self._instant:
            return True
        remaining = float(seconds)
        last = self._clock()
        # Sub-millisecond leftovers are not worth another wait (and a clock
        # that cannot represent them would otherwise never finish).
        while remaining > 1e-4:
            if self._stopped.is_set():
                return False
            if self._paused.is_set():
                if not self._wait_while_paused():
                    return False
                last = self._clock()
                continue
            self._wait(min(remaining, 0.02))
            now = self._clock()
            remaining -= now - last
            last = now
        return not self._stopped.is_set()

    def _update_elapsed(self) -> None:
        if self._typing_started is not None:
            self.status.elapsed_seconds = max(0.0, self._active_clock() - self._typing_started)

    def _prepare_progress(self, actions: Sequence[Action]) -> None:
        """Cumulative predicted end time and text length after each action (O(n), once)."""
        from array import array

        cfg = self.config
        self._cum_cost = array("d", itertools.accumulate(action_cost(a, cfg) for a in actions))
        chars = array("l", bytes(0))
        n = 0
        last_key = -1
        for i, a in enumerate(actions):
            if isinstance(a, TypeChar):
                n += 1
            elif isinstance(a, PressKey):
                if a.key in ("enter", "return", "tab"):
                    n += 1
                elif a.key == "backspace" and n > 0:
                    n -= 1
            if not isinstance(a, Sleep):
                last_key = i
            chars.append(n)
        self._cum_chars = chars
        self._last_key_index = last_key
        if not self.status.estimated_seconds and len(self._cum_cost):
            self.status.estimated_seconds = self._cum_cost[-1]

    def live_status(self) -> Dict[str, Any]:
        """
        Status with live progress. Remaining time comes from the plan's
        cumulative predicted timings (O(1) per call): predicted time of the
        actions still to run, minus the part of the current action (e.g. a
        long pause) already spent. Paused time is excluded, so the remaining
        time freezes while paused. After a few seconds of typing it is
        scaled by the measured/predicted ratio of the actions done so far,
        clamped to 0.8-1.25 and phased in gradually to avoid jumps.
        """
        with self._state_lock:
            st = self.status
            now = self._clock()
            active_now = self._active_clock(now)
            total = st.estimated_seconds
            st.paused_seconds = self._paused_total + (
                max(0.0, now - self._pause_began) if self._pause_began is not None else 0.0)
            cum = self._cum_cost
            idx = st.current_action
            if self._countdown_started is not None and self._typing_started is None:
                st.countdown_seconds_left = max(
                    0.0, self.config.countdown - (active_now - self._countdown_started))
            else:
                st.countdown_seconds_left = 0.0
            if self._typing_started is None:
                st.planned_progress_seconds = 0.0
                st.chars_done = 0
                st.current_wpm = None
                st.remaining_seconds = (total if st.state in ("countdown", "paused", "idle")
                                        and cum is not None else None)
                if st.state in ("stopped", "error"):
                    st.remaining_seconds = None
                return st.to_dict()
            elapsed = max(0.0, active_now - self._typing_started)
            if st.state not in ("completed", "stopped", "error"):
                st.elapsed_seconds = elapsed
            done = cum[idx - 1] if (cum is not None and idx > 0) else 0.0
            progress = done
            if cum is not None and idx < len(cum) and st.state in ("typing", "paused"):
                current_cost = cum[idx] - done
                progress += min(max(0.0, active_now - self._action_started), current_cost)
            st.planned_progress_seconds = progress
            chars = self._cum_chars
            st.chars_done = min(st.chars_total, chars[idx - 1]) if (chars and idx > 0) else 0
            el = st.elapsed_seconds
            st.current_wpm = (st.chars_done / 5.0) / (el / 60.0) if el > 0.5 else None
            if st.state == "completed":
                st.remaining_seconds = 0.0
                # An instant dry run skips every wait: comparing it with the
                # estimate would be meaningless.
                if total > 0 and not self._instant:
                    st.estimate_error_percent = (el - total) / total * 100.0
            elif st.state in ("stopped", "error"):
                st.remaining_seconds = None
            else:
                remaining = max(0.0, total - progress)
                if progress >= 3.0 and el > 0:
                    ratio = min(1.25, max(0.8, el / progress))
                    weight = min(1.0, (progress - 3.0) / 30.0)
                    remaining *= 1.0 + weight * (ratio - 1.0)
                st.remaining_seconds = remaining
            return st.to_dict()

    def run_text(self, text: str, enable_hotkeys: bool = True) -> bool:
        plan = build_plan(text, self.config)
        for warning in plan.warnings:
            self._log(f"Warning: {warning}")
        return self.run_plan(plan, enable_hotkeys=enable_hotkeys)

    def run_plan(self, plan: TypingPlan, enable_hotkeys: bool = True) -> bool:
        self.status.lines_total = len(plan.lines)
        self.status.chars_total = len("\n".join(plan.lines))
        self.status.total_actions = len(plan.actions)
        self.status.estimated_seconds = plan.stats["estimated_seconds"]
        self.status.plan_id = plan.stats.get("plan_id")
        self.status.current_action = 0
        return self.run_actions(plan.actions, enable_hotkeys=enable_hotkeys)

    def run_actions(self, actions: Sequence[Action], enable_hotkeys: bool = True) -> bool:
        hotkey_handle = None
        if enable_hotkeys and not isinstance(self.backend, DryRunBackend):
            hotkey_handle = start_hotkey_listener(self.toggle_pause, self.stop)
            if hotkey_handle is None:
                self._log("Warning: Global hotkeys unavailable. Use UI Stop button or Ctrl+C.")
        if not self.status.total_actions:
            self.status.total_actions = len(actions)
        if self._cum_cost is None:
            self._prepare_progress(actions)

        try:
            if self.config.countdown > 0:
                self._countdown_started = self._active_clock()
                self._set_state("countdown")
                self._log(
                    "Focus your target editor window now. "
                    "Controls: [F8] Pause/Resume | [F9] Emergency Stop"
                )
                for remaining in range(self.config.countdown, 0, -1):
                    self.status.countdown_remaining = remaining
                    if self._stopped.is_set():
                        self.status.state = "stopped"
                        return False
                    self._log(f"Starting in {remaining}...")
                    if not self._sleep_interruptible(1.0):
                        self.status.state = "stopped"
                        return False
                self.status.countdown_remaining = 0

            if self._stopped.is_set():
                self.status.state = "stopped"
                return False
            with self._state_lock:
                self._typing_started = self._active_clock()
                self._action_started = self._typing_started
            self._set_state("typing")
            self._log(f"Typing started (backend: {self.backend.name})...")
            last_key = self._last_key_index

            for idx, action in enumerate(actions, start=1):
                if self._stopped.is_set() or (
                        self._paused.is_set() and not self._wait_while_paused()):
                    if idx - 1 > last_key:
                        break  # only the final settle delay was left: the text is complete
                    self.status.state = "stopped"
                    return False
                self._action_started = self._active_clock()

                planned = getattr(action, "dwell", None)
                dwell = self._sample_dwell() if planned is None else planned
                if isinstance(action, TypeChar):
                    self.backend.type_char(action.char, dwell, self.config.shift_settle)
                elif isinstance(action, PressKey):
                    self.backend.press_key(action.key, dwell)
                elif isinstance(action, KeyCombo):
                    self.backend.press_combo(action.keys, dwell, self.config.shift_settle)
                elif isinstance(action, Sleep):
                    if not self._sleep_interruptible(action.seconds):
                        if idx - 1 > last_key:
                            break  # stopped during the final settle delay
                        self.status.state = "stopped"
                        return False

                self.status.current_action = idx
                self._update_elapsed()

            with self._state_lock:
                # Every action was delivered, so this is a completion even if
                # a stop request arrived after the final key.
                self.status.state = "completed"
                self.status.current_action = len(actions)
            self._log("Typing complete.")
            return True
        except Exception as exc:
            self.status.state = "error"
            self.status.error = str(exc)
            raise
        finally:
            self._update_elapsed()
            self.status.countdown_remaining = 0
            if hotkey_handle is not None:
                hotkey_handle.stop()


def read_input_source(file_arg: Optional[str], use_clipboard: bool) -> str:
    if use_clipboard:
        try:
            result = subprocess.run(
                ["pbpaste"],
                check=True,
                capture_output=True,
                text=True,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                "--clipboard uses 'pbpaste' (macOS). Pass a file path instead on other OSes."
            ) from exc
        return result.stdout

    if file_arg == "-":
        return sys.stdin.read()

    if not file_arg:
        raise RuntimeError(
            "Provide an input file path, '-' for stdin, --clipboard, or --serve."
        )

    path = Path(file_arg)
    if not path.is_file():
        raise RuntimeError(f"File not found: {path}")
    return path.read_text(encoding="utf-8")


def add_pacing_arguments(parser: argparse.ArgumentParser) -> None:
    """Typing-behaviour options shared by autotyper.py and run.py."""
    group = parser.add_argument_group("typing behaviour")
    group.add_argument(
        "--profile",
        choices=PRESET_ORDER,
        default=None,
        help="Typing profile (default: classic, the original timing). See --list-profiles.",
    )
    group.add_argument(
        "--pacing-config",
        metavar="FILE",
        help="JSON file with pacing settings: an exported profile or a plain settings object.",
    )
    group.add_argument(
        "--set",
        dest="pacing_set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Override one pacing setting, e.g. --set thinking_frequency=0.3 (repeatable).",
    )
    group.add_argument("--seed", type=int, default=None,
                       help="Random seed for a reproducible plan.")
    group.add_argument("--wpm-mode", choices=("base", "overall"), default=None,
                       help="'base': WPM is the typing speed; 'overall': aim for this average "
                            "including pauses.")
    group.add_argument("--content-type", choices=("auto", "code", "prose", "generic"),
                       default=None, help="How to analyse the text (default: auto).")
    group.add_argument("--mistakes", action="store_true",
                       help="Enable typo + correction simulation (Raw mode only).")
    group.add_argument("--list-profiles", action="store_true",
                       help="List typing profiles and exit.")
    group.add_argument("--stats", action="store_true",
                       help="Print planned timing statistics (works with --dry-run).")


def _parse_set_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def pacing_payload_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    """Build the 'typing_profile' / 'pacing' part of a job payload from CLI args."""
    payload: Dict[str, Any] = {}
    overrides: Dict[str, Any] = {}
    profile = args.profile
    if args.pacing_config:
        path = Path(args.pacing_config)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ConfigError([f"Cannot read --pacing-config {path}: {exc}"]) from exc
        if isinstance(doc, dict) and ("typing_profile" in doc or "pacing" in doc):
            profile = profile or doc.get("typing_profile")
            overrides.update(doc.get("pacing") or {})
        else:
            try:
                parsed = parse_profile_document(doc)
            except PacingValidationError as exc:
                raise ConfigError([f"--pacing-config: {e}" for e in exc.errors]) from exc
            overrides.update(parsed["settings"])
            profile = profile or parsed["base_preset"]
    for item in args.pacing_set:
        if "=" not in item:
            raise ConfigError([f"--set expects KEY=VALUE (got {item!r})."])
        key, value = item.split("=", 1)
        overrides[key.strip()] = _parse_set_value(value.strip())
    if args.wpm_mode:
        overrides["wpm_mode"] = args.wpm_mode
    if args.content_type:
        overrides["content_type"] = args.content_type
    if args.mistakes:
        overrides["mistakes_enabled"] = True
    if overrides and not profile:
        profile = "custom"
    if profile:
        payload["typing_profile"] = profile
    if overrides:
        payload["pacing"] = overrides
    if args.seed is not None:
        payload["seed"] = args.seed
    return payload


def print_profiles() -> None:
    for pid in PRESET_ORDER:
        print(f"{pid:20s} {PRESETS[pid]['label']}: {PRESETS[pid]['description']}")


BREAKDOWN_LABELS = {
    "typing": "Active typing (gaps, holds)",
    "modifier": "Shift / modifier settle",
    "thinking": "Thinking pauses",
    "recovery": "Burst recovery pauses",
    "context": "Contextual pauses",
    "corrections": "Mistake corrections",
    "newline_helpers": "Newlines and editor helpers",
}


def format_duration(seconds: float) -> str:
    """1h 02m 03s / 6m 51s / 42s / 3.4s / 0.37s."""
    if seconds <= 0:
        return "0s"
    if seconds < 1:
        return f"{seconds:.2f}s"
    if seconds < 10:
        return f"{seconds:.1f}s"
    t = int(round(seconds))
    h, rem = divmod(t, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {sec:02d}s"
    if m:
        return f"{m}m {sec:02d}s"
    return f"{sec}s"


def format_plan_stats(plan: TypingPlan, countdown: int = 0) -> str:
    st = plan.stats
    rows = [
        ("Profile", plan.profile),
        ("Seed", plan.seed),
        ("Content type", f"{st['content_type']} ({st['language']})"),
        ("Characters", st["characters"]),
        ("Keystrokes", st["keystrokes"]),
        ("Target WPM", f"{st['target_wpm']:.0f} ({st['wpm_mode']})"),
        ("Predicted effective WPM", f"{st['effective_wpm']:.1f}"),
        ("Predicted active WPM", f"{st['active_wpm']:.1f}"),
        ("Predicted duration", f"{st['estimated_seconds']:.1f} s"),
        ("Pause time", f"{st['pause_seconds']:.1f} s"),
        ("Thinking pauses", st["thinking_pauses"]),
        ("Bursts (mean length)", f"{st['bursts']} ({st['mean_burst_length']:.1f})"),
        ("Corrections", st["corrections"]),
    ]
    if st.get("wpm_mode") == "overall" and st.get("target_reachable") is not None:
        rows.append(("Overall target reachable", "yes" if st["target_reachable"] else "NO"))
        rows.append(("Achievable overall WPM",
                     f"{st['achievable_wpm_min']:.1f} - {st['achievable_wpm_max']:.1f}"))
    rows.append(("Duration breakdown (estimate)", ""))
    for key, label in BREAKDOWN_LABELS.items():
        value = st["breakdown"].get(key, 0.0)
        share = 100.0 * value / st["estimated_seconds"] if st["estimated_seconds"] > 0 else 0.0
        rows.append((f"  {label}", f"{format_duration(value):>9s}  {share:5.1f}%"))
    rows.append(("Total typing time", format_duration(st["estimated_seconds"])))
    rows.append(("Countdown", f"{countdown}s"))
    rows.append(("Total completion time", format_duration(st["estimated_seconds"] + countdown)))
    return "\n".join(f"  {k:30s} {v}" for k, v in rows)


def print_completion(session: "TypingSession", plan: TypingPlan) -> None:
    """Predicted vs measured, after a run (CLI)."""
    st = session.live_status()
    if st["state"] == "completed":
        err = st.get("estimate_error_percent")
        print(f"Typed in {format_duration(st['elapsed_seconds'])} (estimate "
              f"{format_duration(plan.stats['estimated_seconds'])}"
              + (f", {err:+.1f}%" if err is not None else "") + ").", flush=True)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Type code reliably into VS Code over Remote Desktop using OS-level "
            "virtual keycode events."
        )
    )
    parser.add_argument(
        "file",
        nargs="?",
        help="Path to source code file to type (or '-' to read from stdin).",
    )
    parser.add_argument(
        "--clipboard",
        action="store_true",
        help="Read code from the local macOS clipboard (via pbpaste) and type it out.",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Run a local-only (127.0.0.1) HTTP JSON API for integrating with an external app.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Port for --serve local HTTP API (default: 8765).",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "quartz", "win32", "pynput", "dryrun"),
        default="auto",
        help=(
            "Keystroke injection backend. 'auto' selects Quartz on macOS, native "
            "Win32 SendInput on Windows, and pynput on Linux."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("vscode", "raw"),
        default="vscode",
        help=(
            "'vscode' (default): dismisses IntelliSense before Enter and clears "
            "auto-inserted indentation. 'raw': sends characters and Enter as-is."
        ),
    )
    parser.add_argument(
        "--remote-os",
        choices=("win", "mac"),
        default="win",
        help="OS running on the remote desktop ('win' for Windows/Linux, 'mac' for macOS).",
    )
    speed_group = parser.add_mutually_exclusive_group()
    speed_group.add_argument(
        "--wpm",
        type=float,
        default=None,
        help="Target typing speed in words per minute (e.g. 80-140). Overrides --cps.",
    )
    speed_group.add_argument(
        "--cps",
        type=float,
        default=16.0,
        help="Target typing speed in characters per second (default: 16).",
    )
    parser.add_argument(
        "--fixed-pacing",
        action="store_true",
        help="Disable smooth inter-key timing variance (use fixed intervals).",
    )
    parser.add_argument(
        "--newline-delay",
        type=float,
        default=0.14,
        help="Delay in seconds after pressing Enter (default: 0.14).",
    )
    parser.add_argument(
        "--tab-size",
        type=int,
        default=4,
        help="Spaces per tab when expanding tabs (default: 4).",
    )
    parser.add_argument(
        "--keep-tabs",
        action="store_true",
        help="Send literal Tab keys instead of expanding tabs to spaces (Makefiles/Go).",
    )
    parser.add_argument(
        "--no-clear-indent",
        action="store_true",
        help="Disable auto-indent clearing on new lines in vscode mode.",
    )
    parser.add_argument(
        "--no-dismiss-autocomplete",
        action="store_true",
        help="Do not press Esc before Enter in vscode mode.",
    )
    parser.add_argument(
        "--eof-strip-autoclose",
        action="store_true",
        help=(
            "Press Forward Delete right after (, [, {, \", ', ` to remove VS Code "
            "auto-inserted closing characters. Use ONLY when typing into a new/empty "
            "file or at EOF."
        ),
    )
    parser.add_argument(
        "--no-normalize-ascii",
        action="store_true",
        help="Do not convert smart quotes or non-breaking spaces to plain ASCII.",
    )
    parser.add_argument(
        "--countdown",
        type=int,
        default=5,
        help="Countdown seconds before typing begins (default: 5).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview normalized code, warnings, and estimated time without typing.",
    )
    add_pacing_arguments(parser)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)

    if args.list_profiles:
        print_profiles()
        return 0

    if args.serve:
        from server import run_server

        run_server(port=args.port)
        return 0

    try:
        raw_text = read_input_source(args.file, args.clipboard)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not raw_text:
        print("Error: Input is empty; nothing to type.", file=sys.stderr)
        return 2

    payload: Dict[str, Any] = {
        "mode": args.mode,
        "remote_os": args.remote_os,
        "backend": "dryrun" if args.dry_run else args.backend,
        "newline_delay": args.newline_delay,
        "natural_pacing": not args.fixed_pacing,
        "tab_size": args.tab_size,
        "keep_tabs": args.keep_tabs,
        "clear_auto_indent": not args.no_clear_indent,
        "dismiss_autocomplete": not args.no_dismiss_autocomplete,
        "eof_strip_autoclose": args.eof_strip_autoclose,
        "normalize_ascii": not args.no_normalize_ascii,
        "countdown": args.countdown,
    }
    if args.wpm is not None:
        payload["wpm"] = args.wpm
    else:
        payload["cps"] = args.cps
    try:
        payload.update(pacing_payload_from_args(args))
        job = resolve_job_config(payload)
    except ConfigError as exc:
        for err in exc.errors:
            print(f"Error: {err}", file=sys.stderr)
        return 2
    config = job.config

    plan = build_plan(raw_text, config)
    lines = plan.lines
    actions = plan.actions
    est_sec = plan.stats["estimated_seconds"]

    print(
        f"Prepared {len(lines)} line(s), {sum(len(l) for l in lines)} character(s) | "
        f"Mode: {config.mode} | Remote OS: {config.remote_os} | "
        f"Backend: {config.backend} | Profile: {job.profile} | "
        f"Est. typing time: ~{format_duration(est_sec)} "
        f"(+{config.countdown}s countdown = ~{format_duration(est_sec + config.countdown)})"
    )
    for w in job.warnings + plan.warnings:
        print(f"Warning: {w}", file=sys.stderr)
    if args.stats:
        print(format_plan_stats(plan, config.countdown))

    if config.mode == "vscode" and not config.eof_strip_autoclose:
        print(
            "Tip: If remote VS Code has auto-closing brackets/quotes enabled on a new file, "
            "pass --eof-strip-autoclose (or disable autoClosingBrackets/Quotes in VS Code)."
        )

    if args.dry_run:
        print("\n--- DRY RUN PREVIEW ---")
        for i, line in enumerate(lines, start=1):
            print(f"{i:4d} | {line}")
        print(f"--- Total actions: {len(actions)} ---")
        return 0

    try:
        session = TypingSession(config, on_log=lambda m: print(m, flush=True))
        completed = session.run_plan(plan, enable_hotkeys=True)
        print_completion(session, plan)
        return 0 if completed else 1
    except KeyboardInterrupt:
        print("\nInterrupted by Ctrl+C.", flush=True)
        return 1
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
