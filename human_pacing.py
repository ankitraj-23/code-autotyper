"""
Natural typing timing model for Code Autotyper.

This module decides *when* keys are pressed. It never decides *which* keys are
pressed (that is autotyper.py's job) and it never talks to a keyboard backend.

Contents:
  - A versioned settings schema (FIELDS), built-in presets (PRESETS) and a
    validator (resolve_pacing) shared by the browser UI, HTTP API and CLI.
  - A lightweight, dependency-free text analyser (analyze_text) that labels each
    character of code or prose with a token kind and boundary strength.
  - TimingModel: a stateful per-keystroke timing generator combining
      * correlated log-normal variation (AR(1) in log space),
      * bursts with smooth ramps and recovery pauses,
      * context-weighted thinking pauses,
      * code / prose context multipliers and pauses,
      * an approximate QWERTY effort model,
      * slow speed drift (Ornstein-Uhlenbeck), warm-up, slow periods, fatigue,
      * key dwell variation.
  - MistakePlanner: optional typo + correction sequences whose replay always
    reproduces the intended text exactly.

All parameters are engineering choices meant to *look* less mechanical. They are
not derived from, or validated against, measured human typing data.
"""

from __future__ import annotations

import math
import random
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

SCHEMA_VERSION = 1
PROFILE_FORMAT = "code-autotyper-profile"
CLASSIC_PROFILE = "classic"
CUSTOM_PROFILE = "custom"
MAX_PROFILE_NAME = 60


class PlanningCancelled(Exception):
    """Raised inside the planner when its cancel callback returns True."""


class PacingValidationError(ValueError):
    """Raised when pacing settings are invalid. `errors` lists every problem."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


# ---------------------------------------------------------------------------
# Settings schema
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldSpec:
    name: str
    kind: str  # "bool", "int", "float", "enum"
    default: Any
    label: str
    help: str
    group: str
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    step: Optional[float] = None
    unit: str = ""
    choices: Tuple[str, ...] = ()
    depends_on: Optional[str] = None
    main: bool = False

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "default": self.default,
            "label": self.label,
            "help": self.help,
            "group": self.group,
            "unit": self.unit,
            "main": self.main,
        }
        if self.minimum is not None:
            out["min"] = self.minimum
        if self.maximum is not None:
            out["max"] = self.maximum
        if self.step is not None:
            out["step"] = self.step
        if self.choices:
            out["choices"] = list(self.choices)
        if self.depends_on:
            out["depends_on"] = self.depends_on
        return out


GROUPS: Tuple[Tuple[str, str], ...] = (
    ("general", "Typing behaviour"),
    ("timing", "Basic timing"),
    ("bursts", "Burst behaviour"),
    ("thinking", "Thinking pauses"),
    ("code", "Code-specific behaviour"),
    ("prose", "Prose-specific behaviour"),
    ("keyboard", "Keyboard-aware timing"),
    ("mistakes", "Mistakes and corrections"),
    ("drift", "Speed drift and fatigue"),
    ("dwell", "Key dwell"),
    ("safety", "Safety and compatibility"),
)


def _b(name, default, label, help, group, depends_on=None, main=False) -> FieldSpec:
    return FieldSpec(name, "bool", default, label, help, group, depends_on=depends_on, main=main)


def _f(name, default, lo, hi, step, unit, label, help, group, depends_on=None, main=False) -> FieldSpec:
    return FieldSpec(name, "float", default, label, help, group, lo, hi, step, unit,
                     depends_on=depends_on, main=main)


def _i(name, default, lo, hi, unit, label, help, group, depends_on=None) -> FieldSpec:
    return FieldSpec(name, "int", default, label, help, group, lo, hi, 1, unit, depends_on=depends_on)


def _e(name, default, choices, label, help, group, main=False) -> FieldSpec:
    return FieldSpec(name, "enum", default, label, help, group, choices=tuple(choices), main=main)


FIELDS: Tuple[FieldSpec, ...] = (
    # General ----------------------------------------------------------------
    _b("enabled", True, "Natural timing",
       "Master switch. Off: constant gaps and hold times, no pauses. WPM meaning, the "
       "minimum/maximum gap and the hold-time settings still apply, as do safety delays.",
       "general", main=True),
    _e("content_type", "auto", ("auto", "code", "prose", "generic"), "Content type",
       "How the text is analysed. Auto-detect falls back to Generic when unsure.",
       "general", main=True),
    _e("wpm_mode", "base", ("base", "overall"), "WPM meaning",
       "Base: WPM sets the typing speed and pauses add extra time. "
       "Overall: typing speeds up to make the whole job average the target WPM, if possible.",
       "general", main=True),
    _f("strength", 1.0, 0.0, 2.0, 0.05, "x", "Natural timing strength",
       "Scales random variation, context effects and keyboard effects. 0 = none, 1 = normal.",
       "general", main=True),

    # Basic timing -----------------------------------------------------------
    _b("variation_enabled", True, "Random variation",
       "Vary each gap with a skewed (log-normal) random factor.", "timing"),
    _f("timing_variation", 0.25, 0.0, 1.0, 0.01, "", "Variation spread",
       "Log-normal sigma. 0.25 keeps most gaps within roughly -40%..+60% of the base.",
       "timing", "variation_enabled"),
    _f("timing_correlation", 0.35, 0.0, 0.95, 0.01, "", "Rhythm correlation",
       "How much each gap resembles the previous one (0 = independent).",
       "timing", "variation_enabled"),
    _f("min_delay_ms", 0.0, 0.0, 500.0, 1.0, "ms", "Minimum gap",
       "Shortest allowed gap between ordinary keys (0 = only the built-in safety floor).",
       "timing"),
    _f("max_delay_ms", 1200.0, 20.0, 5000.0, 10.0, "ms", "Maximum gap",
       "Longest ordinary gap before pauses are added.", "timing"),

    # Bursts -----------------------------------------------------------------
    _b("burst_enabled", True, "Typing bursts",
       "Type runs of characters faster, separated by short recovery pauses.", "bursts"),
    _f("burst_speed", 1.3, 1.0, 3.0, 0.05, "x", "Burst intensity",
       "Speed-up inside a burst. 1.0 = no speed-up.", "bursts", "burst_enabled", main=True),
    _i("burst_min_chars", 6, 2, 200, "chars", "Shortest burst",
       "Minimum characters in one burst.", "bursts", "burst_enabled"),
    _i("burst_max_chars", 22, 2, 400, "chars", "Longest burst",
       "Maximum characters in one burst.", "bursts", "burst_enabled"),
    _i("burst_ramp_chars", 3, 0, 20, "chars", "Burst ramp",
       "Characters used to ease into and out of burst speed.", "bursts", "burst_enabled"),
    _f("burst_pause_min_ms", 60.0, 0.0, 5000.0, 10.0, "ms", "Recovery pause min",
       "Shortest pause between bursts.", "bursts", "burst_enabled"),
    _f("burst_pause_max_ms", 280.0, 0.0, 10000.0, 10.0, "ms", "Recovery pause max",
       "Longest pause between bursts.", "bursts", "burst_enabled"),
    _b("burst_word_boundaries", True, "End bursts at word boundaries",
       "Delay the end of a burst (up to 8 characters) until a word or token boundary.",
       "bursts", "burst_enabled"),

    # Thinking ---------------------------------------------------------------
    _b("thinking_enabled", True, "Thinking pauses",
       "Occasional longer pauses at natural boundaries: in code mostly before new blocks "
       "and lines, in prose between sentences and paragraphs. Generic text has less "
       "structure, so pauses also fall at clause and word boundaries.",
       "thinking"),
    _f("thinking_frequency", 0.15, 0.0, 1.0, 0.01, "", "Thinking pause frequency",
       "Chance of a pause at the strongest boundaries (new block or paragraph). "
       "Weaker boundaries get a smaller share.", "thinking", "thinking_enabled", main=True),
    _f("thinking_min_ms", 500.0, 100.0, 30000.0, 50.0, "ms", "Shortest thinking pause", "",
       "thinking", "thinking_enabled"),
    _f("thinking_max_ms", 2200.0, 100.0, 60000.0, 50.0, "ms", "Longest thinking pause", "",
       "thinking", "thinking_enabled"),
    _f("thinking_context", 0.8, 0.0, 1.0, 0.05, "", "Context sensitivity",
       "1 = pauses strongly prefer meaningful boundaries; 0 = any word boundary is equally likely.",
       "thinking", "thinking_enabled"),
    _i("thinking_min_gap_chars", 30, 0, 2000, "chars", "Minimum spacing",
       "Characters that must be typed between two thinking pauses.", "thinking",
       "thinking_enabled"),

    # Code -------------------------------------------------------------------
    _b("code_context_enabled", True, "Code-aware timing",
       "Adjust timing for keywords, identifiers, operators, brackets and line structure.",
       "code"),
    _f("keyword_speed", 1.2, 0.5, 3.0, 0.05, "x", "Keyword fluency",
       "Speed factor for language keywords (for, return, SELECT...). >1 = faster.",
       "code", "code_context_enabled"),
    _f("identifier_new_slowdown", 1.15, 0.5, 3.0, 0.05, "x", "New identifier slowdown",
       "Slow-down for the first use of a name. >1 = slower.", "code", "code_context_enabled"),
    _f("identifier_repeat_speed", 1.2, 0.5, 3.0, 0.05, "x", "Repeated identifier fluency",
       "Speed factor for names already typed earlier. >1 = faster.", "code",
       "code_context_enabled"),
    _f("number_slowdown", 1.15, 0.5, 3.0, 0.05, "x", "Number slowdown", "",
       "code", "code_context_enabled"),
    _f("operator_slowdown", 1.2, 0.5, 3.0, 0.05, "x", "Operator slowdown",
       "Applies to the first character of an operator; the rest of ==, <<, ++ is fluent.",
       "code", "code_context_enabled"),
    _f("bracket_slowdown", 1.15, 0.5, 3.0, 0.05, "x", "Bracket and quote slowdown", "",
       "code", "code_context_enabled"),
    _f("nesting_slowdown", 0.06, 0.0, 0.5, 0.01, "per level", "Nesting slowdown",
       "Extra slow-down per bracket nesting level beyond the first.", "code",
       "code_context_enabled"),
    _f("comment_speed", 1.1, 0.5, 3.0, 0.05, "x", "Comment and string fluency",
       "Speed factor for text inside comments and strings. >1 = faster.", "code",
       "code_context_enabled"),
    _f("indent_speed", 1.8, 0.5, 5.0, 0.05, "x", "Indentation speed",
       "Speed factor for leading spaces. >1 = faster.", "code", "code_context_enabled"),
    _f("statement_pause_ms", 90.0, 0.0, 3000.0, 10.0, "ms", "New statement pause",
       "Pause before an ordinary new line of code.", "code", "code_context_enabled"),
    _f("block_pause_ms", 260.0, 0.0, 5000.0, 10.0, "ms", "Block pause",
       "Pause before a function/class declaration or after a closed block.", "code",
       "code_context_enabled"),
    _f("empty_line_pause_ms", 180.0, 0.0, 5000.0, 10.0, "ms", "After empty line pause", "",
       "code", "code_context_enabled"),
    _f("complex_line_pause_ms", 160.0, 0.0, 5000.0, 10.0, "ms", "Complex line pause",
       "Pause before lines with many operators and brackets.", "code",
       "code_context_enabled"),

    # Prose ------------------------------------------------------------------
    _b("prose_context_enabled", True, "Prose-aware timing",
       "Pauses at words, commas, sentences and paragraphs (also used for Generic text).",
       "prose"),
    _f("word_pause_ms", 35.0, 0.0, 2000.0, 5.0, "ms", "Word pause", "",
       "prose", "prose_context_enabled"),
    _f("comma_pause_ms", 140.0, 0.0, 3000.0, 10.0, "ms", "Comma pause",
       "Pause after , ; and :", "prose", "prose_context_enabled"),
    _f("sentence_pause_ms", 320.0, 0.0, 5000.0, 10.0, "ms", "Sentence pause",
       "Pause after . ? and !", "prose", "prose_context_enabled"),
    _f("paragraph_pause_ms", 650.0, 0.0, 10000.0, 10.0, "ms", "Paragraph pause", "",
       "prose", "prose_context_enabled"),
    _f("capital_slowdown", 1.2, 0.5, 3.0, 0.05, "x", "Capital letter slowdown", "",
       "prose", "prose_context_enabled"),
    _i("long_word_chars", 8, 3, 30, "chars", "Long word length",
       "Words at least this long count as long.", "prose", "prose_context_enabled"),
    _f("long_word_slowdown", 1.1, 0.5, 3.0, 0.05, "x", "Long word slowdown", "",
       "prose", "prose_context_enabled"),
    _f("repeated_word_speed", 1.1, 0.5, 3.0, 0.05, "x", "Repeated word fluency",
       ">1 = words used before are typed faster.", "prose", "prose_context_enabled"),
    _f("symbol_slowdown", 1.25, 0.5, 3.0, 0.05, "x", "Numbers and symbols slowdown", "",
       "prose", "prose_context_enabled"),

    # Keyboard ---------------------------------------------------------------
    _b("keyboard_enabled", True, "Keyboard-aware timing",
       "Approximate QWERTY effort: same finger, hand alternation, distance, Shift, "
       "common letter pairs. Timing only; keyboard layout handling is unchanged.",
       "keyboard"),
    _f("keyboard_strength", 0.5, 0.0, 1.0, 0.05, "", "Keyboard effect strength", "",
       "keyboard", "keyboard_enabled"),

    # Mistakes ---------------------------------------------------------------
    _b("mistakes_enabled", False, "Mistake simulation",
       "Raw mode only. Types an occasional wrong letter, then deletes and retypes it. "
       "Autocomplete or auto-correct in the target can break corrections.",
       "mistakes", main=True),
    _f("mistake_rate", 0.02, 0.0, 0.2, 0.005, "", "Mistake probability",
       "Chance per eligible letter or digit inside a word.", "mistakes", "mistakes_enabled"),
    _b("typo_substitution", True, "Adjacent-key substitution", "", "mistakes",
       "mistakes_enabled"),
    _b("typo_repetition", True, "Accidental repetition", "", "mistakes", "mistakes_enabled"),
    _b("typo_transposition", True, "Swapped letters", "", "mistakes", "mistakes_enabled"),
    _f("immediate_correction", 0.6, 0.0, 1.0, 0.05, "", "Immediate correction share",
       "Share of mistakes noticed straight away; the rest after a few more letters.",
       "mistakes", "mistakes_enabled"),
    _i("max_recognition_chars", 3, 1, 6, "chars", "Max letters before noticing",
       "Delayed corrections notice the mistake after 1..this many letters (same word only).",
       "mistakes", "mistakes_enabled"),
    _f("recognition_min_ms", 180.0, 0.0, 5000.0, 10.0, "ms", "Recognition delay min", "",
       "mistakes", "mistakes_enabled"),
    _f("recognition_max_ms", 600.0, 0.0, 10000.0, 10.0, "ms", "Recognition delay max", "",
       "mistakes", "mistakes_enabled"),
    _f("backspace_speed", 1.5, 0.5, 4.0, 0.05, "x", "Backspace speed",
       "Speed of Backspace presses relative to normal typing.", "mistakes",
       "mistakes_enabled"),
    _f("retype_speed", 0.9, 0.3, 3.0, 0.05, "x", "Retype speed",
       "Speed when retyping the corrected letters.", "mistakes", "mistakes_enabled"),

    # Drift ------------------------------------------------------------------
    _b("drift_enabled", True, "Speed drift",
       "Slow, non-periodic changes of speed: warm-up, drift, slow spells, fatigue.", "drift"),
    _i("warmup_chars", 80, 0, 5000, "chars", "Warm-up length",
       "Characters taken to reach full speed (0 = no warm-up).", "drift", "drift_enabled"),
    _f("warmup_start_speed", 0.8, 0.3, 1.0, 0.01, "x", "Warm-up start speed", "",
       "drift", "drift_enabled"),
    _f("drift_amount", 0.08, 0.0, 0.5, 0.01, "", "Drift amount",
       "Typical size of slow speed wander (log scale).", "drift", "drift_enabled"),
    _i("drift_timescale_chars", 250, 10, 10000, "chars", "Drift timescale",
       "Roughly how many characters a speed change lasts.", "drift", "drift_enabled"),
    _f("slow_period_rate", 0.5, 0.0, 20.0, 0.1, "per 1000 chars", "Slow spells",
       "Average number of slow spells per 1000 characters.", "drift", "drift_enabled"),
    _f("slow_period_speed", 0.75, 0.3, 1.0, 0.01, "x", "Slow spell speed",
       "Speed at the deepest point of a slow spell.", "drift", "drift_enabled"),
    _i("slow_period_chars", 60, 5, 2000, "chars", "Slow spell length", "",
       "drift", "drift_enabled"),
    _f("fatigue_per_1000", 0.01, 0.0, 0.3, 0.005, "per 1000 chars", "Fatigue",
       "Speed lost per 1000 characters typed without a long pause.", "drift", "drift_enabled"),
    _f("fatigue_max", 0.12, 0.0, 0.6, 0.01, "", "Maximum fatigue", "",
       "drift", "drift_enabled"),
    _f("pause_recovery", 0.4, 0.0, 1.0, 0.05, "", "Recovery after long pauses",
       "Share of fatigue removed by a pause of 1.5 s or more.", "drift", "drift_enabled"),
    _f("speed_min", 0.6, 0.2, 1.0, 0.01, "x", "Minimum speed multiplier", "",
       "drift", "drift_enabled"),
    _f("speed_max", 1.35, 1.0, 3.0, 0.01, "x", "Maximum speed multiplier", "",
       "drift", "drift_enabled"),

    # Dwell ------------------------------------------------------------------
    _b("dwell_enabled", True, "Dwell variation",
       "Vary how long each key is held down.", "dwell"),
    _f("dwell_mean_ms", 0.0, 0.0, 200.0, 1.0, "ms", "Average hold time",
       "0 = automatic (20 ms at normal speeds, shorter above 250 WPM), kept within the "
       "minimum and maximum hold time below.", "dwell"),
    _f("dwell_variation", 0.25, 0.0, 0.8, 0.01, "", "Hold time variation",
       "Log-normal sigma of the hold time.", "dwell", "dwell_enabled"),
    _f("dwell_min_ms", 2.0, 2.0, 150.0, 1.0, "ms", "Minimum hold time",
       "No key is held for less than this. Above the automatic hold time it makes typing "
       "slower than the WPM setting.", "dwell"),
    _f("dwell_max_ms", 60.0, 2.0, 300.0, 1.0, "ms", "Maximum hold time",
       "No key is held for longer than this.", "dwell"),
    _f("modifier_dwell_factor", 1.15, 0.5, 2.5, 0.05, "x", "Shifted key hold factor",
       "Hold multiplier for characters typed with Shift. Shift itself keeps the "
       "backend's fixed settle delay.", "dwell"),

    # Safety -----------------------------------------------------------------
    _f("max_pause_ms", 8000.0, 500.0, 60000.0, 100.0, "ms", "Longest single pause",
       "Hard cap on any one pause (thinking, recovery, context or correction).", "safety"),
    _f("newline_variation", 0.2, 0.0, 1.0, 0.05, "", "Newline settle variation",
       "Adds 0..this share to the Newline Delay. Never shortens it.", "safety"),
)

FIELD_MAP: Dict[str, FieldSpec] = {f.name: f for f in FIELDS}
DEFAULTS: Dict[str, Any] = {f.name: f.default for f in FIELDS}

# (min_field, max_field, unit) pairs that must be ordered.
_ORDERED_PAIRS = (
    ("min_delay_ms", "max_delay_ms"),
    ("burst_min_chars", "burst_max_chars"),
    ("burst_pause_min_ms", "burst_pause_max_ms"),
    ("thinking_min_ms", "thinking_max_ms"),
    ("recognition_min_ms", "recognition_max_ms"),
    ("dwell_min_ms", "dwell_max_ms"),
    ("speed_min", "speed_max"),
)
_CAPPED_BY_MAX_PAUSE = ("thinking_max_ms", "burst_pause_max_ms", "recognition_max_ms")
# Settings that still change the plan when natural timing ("enabled") is off.
APPLY_WHEN_DISABLED = (
    "wpm_mode", "min_delay_ms", "max_delay_ms",
    "dwell_mean_ms", "dwell_min_ms", "dwell_max_ms", "modifier_dwell_factor",
)
# (mean, min, max): a non-zero mean must stay within [min, max].
_MEAN_WITHIN = (("dwell_mean_ms", "dwell_min_ms", "dwell_max_ms"),)


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------

_OFF_EXTRAS = {
    "burst_enabled": False,
    "thinking_enabled": False,
    "code_context_enabled": False,
    "prose_context_enabled": False,
    "keyboard_enabled": False,
    "drift_enabled": False,
    "mistakes_enabled": False,
}

PRESETS: Dict[str, Dict[str, Any]] = {
    CLASSIC_PROFILE: {
        "label": "Classic / Original",
        "description": "The original behaviour: every gap varies independently by up to "
                       "25%, no pauses. Identical to previous versions.",
        "values": None,
    },
    "constant": {
        "label": "Constant Speed",
        "description": "Nearly even rhythm with a very small amount of variation.",
        "values": dict(_OFF_EXTRAS, timing_variation=0.05, timing_correlation=0.0,
                       dwell_variation=0.05, newline_variation=0.0),
    },
    "natural_balanced": {
        "label": "Natural Balanced",
        "description": "General-purpose natural typing for code and text.",
        "values": {},
    },
    "fast_programmer": {
        "label": "Fast Programmer",
        "description": "A practised programmer's rhythm at your WPM: longer, sharper bursts, "
                       "fluent keywords and names, fewer and shorter pauses than Natural "
                       "Balanced. The WPM setting still sets the typing speed.",
        "values": dict(
            burst_speed=1.6, burst_min_chars=8, burst_max_chars=30,
            burst_pause_min_ms=50.0, burst_pause_max_ms=250.0,
            thinking_frequency=0.12, thinking_min_ms=400.0, thinking_max_ms=1800.0,
            keyword_speed=1.35, identifier_repeat_speed=1.35, timing_variation=0.22,
            statement_pause_ms=60.0, block_pause_ms=200.0, complex_line_pause_ms=120.0,
            warmup_chars=40, drift_amount=0.06, speed_max=1.5,
        ),
    },
    "careful_programmer": {
        "label": "Careful Programmer",
        "description": "Slower and more deliberate around operators, brackets and numbers.",
        "values": dict(
            burst_speed=1.1, burst_min_chars=4, burst_max_chars=12,
            timing_variation=0.2, timing_correlation=0.5,
            operator_slowdown=1.4, bracket_slowdown=1.3, number_slowdown=1.3,
            nesting_slowdown=0.1, statement_pause_ms=220.0, block_pause_ms=500.0,
            complex_line_pause_ms=400.0, thinking_frequency=0.2,
            thinking_min_ms=700.0, thinking_max_ms=3000.0, speed_max=1.2,
        ),
    },
    "thinking_coding": {
        "label": "Thinking While Coding",
        "description": "Pronounced pauses between logical statements and blocks.",
        "values": dict(
            thinking_frequency=0.45, thinking_min_ms=900.0, thinking_max_ms=4500.0,
            thinking_context=0.95, thinking_min_gap_chars=20,
            block_pause_ms=600.0, statement_pause_ms=200.0, complex_line_pause_ms=500.0,
            pause_recovery=0.6,
        ),
    },
    "casual_writer": {
        "label": "Casual Writer",
        "description": "Prose-oriented rhythm with pauses at commas, sentences and paragraphs.",
        "values": dict(
            word_pause_ms=50.0, comma_pause_ms=180.0,
            sentence_pause_ms=450.0, paragraph_pause_ms=1100.0, timing_variation=0.3,
            burst_speed=1.35, burst_min_chars=5, burst_max_chars=25,
            thinking_frequency=0.2, capital_slowdown=1.25,
        ),
    },
    "remote_safe": {
        "label": "Remote Desktop Safe",
        "description": "Conservative: 30 ms minimum gap, steady holds, small speed swings.",
        "values": dict(
            min_delay_ms=30.0, max_delay_ms=1000.0, timing_variation=0.15,
            burst_speed=1.1, dwell_min_ms=15.0, dwell_max_ms=50.0, dwell_variation=0.15,
            keyboard_strength=0.3, speed_max=1.15, newline_variation=0.3,
            mistakes_enabled=False,
        ),
    },
    CUSTOM_PROFILE: {
        "label": "Custom",
        "description": "Start from Natural Balanced and change anything.",
        "values": {},
    },
}

PRESET_ORDER: Tuple[str, ...] = tuple(PRESETS.keys())


def preset_values(profile: str) -> Optional[Dict[str, Any]]:
    """Full settings for a built-in preset, or None for classic."""
    preset = PRESETS.get(profile)
    if preset is None:
        raise KeyError(profile)
    if preset["values"] is None:
        return None
    values = dict(DEFAULTS)
    values.update(preset["values"])
    return values


def schema_document() -> Dict[str, Any]:
    """Everything a client needs to render and validate settings."""
    return {
        "schema_version": SCHEMA_VERSION,
        "profile_format": PROFILE_FORMAT,
        "groups": [{"id": gid, "label": label} for gid, label in GROUPS],
        "fields": [f.to_dict() for f in FIELDS],
        "defaults": dict(DEFAULTS),
        "presets": [
            {
                "id": pid,
                "label": PRESETS[pid]["label"],
                "description": PRESETS[pid]["description"],
                "values": preset_values(pid),
            }
            for pid in PRESET_ORDER
        ],
        "max_profile_name": MAX_PROFILE_NAME,
        "constraints": {
            "ordered_pairs": [list(p) for p in _ORDERED_PAIRS],
            "max_pause_capped": list(_CAPPED_BY_MAX_PAUSE),
            "apply_when_disabled": list(APPLY_WHEN_DISABLED),
            "mean_within": [list(t) for t in _MEAN_WITHIN],
        },
    }


# ---------------------------------------------------------------------------
# Settings container + validation
# ---------------------------------------------------------------------------


class PacingSettings(Mapping):
    """Immutable, validated pacing settings with attribute access."""

    __slots__ = ("_values", "profile")

    def __init__(self, values: Mapping[str, Any], profile: str = CUSTOM_PROFILE) -> None:
        object.__setattr__(self, "_values", dict(values))
        object.__setattr__(self, "profile", profile)

    def __getattr__(self, name: str) -> Any:
        try:
            return object.__getattribute__(self, "_values")[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("PacingSettings is immutable")

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __hash__(self) -> int:
        return hash((self.profile, tuple(sorted(self._values.items()))))

    def __eq__(self, other: object) -> bool:
        if isinstance(other, PacingSettings):
            return self.profile == other.profile and self._values == other._values
        return NotImplemented

    def __repr__(self) -> str:
        return f"PacingSettings(profile={self.profile!r})"

    def to_dict(self) -> Dict[str, Any]:
        return dict(self._values)

    def replace(self, **changes: Any) -> "PacingSettings":
        values = dict(self._values)
        values.update(changes)
        return PacingSettings(validate_values(values), self.profile)


_TRUE_STRINGS = {"true", "1", "yes", "on"}
_FALSE_STRINGS = {"false", "0", "no", "off"}


def coerce_bool(name: str, value: Any, errors: List[str]) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in _TRUE_STRINGS | _FALSE_STRINGS:
        return value.strip().lower() in _TRUE_STRINGS
    errors.append(f"'{name}' must be true or false (got {value!r}).")
    return None


def coerce_number(
    name: str,
    value: Any,
    lo: Optional[float],
    hi: Optional[float],
    errors: List[str],
    *,
    integer: bool = False,
    unit: str = "",
) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if isinstance(value, str):
            try:
                value = float(value.strip())
            except ValueError:
                errors.append(f"'{name}' must be a number (got {value!r}).")
                return None
        else:
            errors.append(f"'{name}' must be a number (got {type(value).__name__}).")
            return None
    try:
        num = float(value)
    except (OverflowError, ValueError):
        errors.append(f"'{name}' is out of range.")
        return None
    if not math.isfinite(num):
        errors.append(f"'{name}' must be a finite number (got {value!r}).")
        return None
    if integer:
        if num != int(num):
            errors.append(f"'{name}' must be a whole number (got {value!r}).")
            return None
    suffix = f" {unit}" if unit and unit not in ("x", "") else ""
    if (lo is not None and num < lo) or (hi is not None and num > hi):
        lo_s = _fmt_num(lo) if lo is not None else "-inf"
        hi_s = _fmt_num(hi) if hi is not None else "inf"
        errors.append(f"'{name}' must be between {lo_s} and {hi_s}{suffix} (got {_fmt_num(num)}).")
        return None
    return int(num) if integer else num


def _fmt_num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else repr(float(x))


def validate_values(
    raw: Mapping[str, Any],
    *,
    lenient: bool = False,
    warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Validate a complete or partial settings mapping on top of DEFAULTS.

    Unknown keys are errors unless lenient=True, in which case they are dropped
    and reported in `warnings`.
    """
    if not isinstance(raw, Mapping):
        raise PacingValidationError(["'pacing' must be a JSON object."])
    errors: List[str] = []
    warns = warnings if warnings is not None else []
    out = dict(DEFAULTS)
    for key, value in raw.items():
        spec = FIELD_MAP.get(key) if isinstance(key, str) else None
        if spec is None:
            msg = f"Unknown pacing setting '{key}'."
            if lenient:
                warns.append(msg + " Ignored.")
            else:
                errors.append(msg)
            continue
        if spec.kind == "bool":
            val = coerce_bool(key, value, errors)
        elif spec.kind == "enum":
            if isinstance(value, str) and value in spec.choices:
                val = value
            else:
                errors.append(
                    f"'{key}' must be one of {', '.join(spec.choices)} (got {value!r})."
                )
                val = None
        else:
            val = coerce_number(key, value, spec.minimum, spec.maximum, errors,
                                integer=spec.kind == "int", unit=spec.unit)
        if val is not None:
            out[key] = val

    if not errors:
        for lo_key, hi_key in _ORDERED_PAIRS:
            if out[lo_key] > out[hi_key]:
                errors.append(
                    f"'{lo_key}' ({_fmt_num(out[lo_key])}) must not exceed "
                    f"'{hi_key}' ({_fmt_num(out[hi_key])})."
                )
        for key in _CAPPED_BY_MAX_PAUSE:
            if out[key] > out["max_pause_ms"]:
                errors.append(
                    f"'{key}' ({_fmt_num(out[key])} ms) must not exceed 'max_pause_ms' "
                    f"({_fmt_num(out['max_pause_ms'])} ms)."
                )
        if out["dwell_mean_ms"] and not (
            out["dwell_min_ms"] <= out["dwell_mean_ms"] <= out["dwell_max_ms"]
        ):
            errors.append("'dwell_mean_ms' must be 0 (auto) or between dwell_min_ms and dwell_max_ms.")
        if not (out["speed_min"] <= 1.0 <= out["speed_max"]):
            errors.append("'speed_min' must be <= 1 and 'speed_max' must be >= 1.")
        if out["mistakes_enabled"] and not (
            out["typo_substitution"] or out["typo_repetition"] or out["typo_transposition"]
        ):
            errors.append("Mistake simulation is on but every mistake type is off.")
    if errors:
        raise PacingValidationError(errors)
    return out


def validate_profile_name(name: Any) -> str:
    if not isinstance(name, str):
        raise PacingValidationError(["Profile name must be text."])
    cleaned = name.strip()
    if not cleaned:
        raise PacingValidationError(["Profile name must not be empty."])
    if len(cleaned) > MAX_PROFILE_NAME:
        raise PacingValidationError([f"Profile name must be at most {MAX_PROFILE_NAME} characters."])
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise PacingValidationError(["Profile name must not contain control characters."])
    return cleaned


def resolve_pacing(
    profile: Optional[str],
    overrides: Optional[Mapping[str, Any]] = None,
    *,
    lenient: bool = False,
) -> Tuple[Optional[PacingSettings], List[str]]:
    """
    Resolve a profile id plus optional overrides into validated settings.

    Returns (None, warnings) for the classic profile, whose behaviour is the
    original jitter in autotyper.build_actions.
    """
    warnings: List[str] = []
    if profile is None:
        profile = CUSTOM_PROFILE if overrides else CLASSIC_PROFILE
    if not isinstance(profile, str) or profile not in PRESETS:
        raise PacingValidationError(
            [f"'typing_profile' must be one of {', '.join(PRESET_ORDER)} (got {profile!r})."]
        )
    if overrides is not None and not isinstance(overrides, Mapping):
        raise PacingValidationError(["'pacing' must be a JSON object."])
    if profile == CLASSIC_PROFILE:
        if overrides:
            warnings.append("The Classic profile ignores 'pacing' settings.")
        return None, warnings
    base = preset_values(profile) or {}
    merged = dict(base)
    merged.update(overrides or {})
    values = validate_values(merged, lenient=lenient, warnings=warnings)
    return PacingSettings(values, profile), warnings


def parse_profile_document(doc: Any) -> Dict[str, Any]:
    """
    Validate an exported profile JSON document (or a bare settings object).

    Returns {"name", "base_preset", "settings", "warnings"}. Raises
    PacingValidationError on malformed or incompatible files.
    """
    if not isinstance(doc, Mapping):
        raise PacingValidationError(["Profile file must contain a JSON object."])
    warnings: List[str] = []
    if "format" in doc or "settings" in doc:
        if doc.get("format") not in (None, PROFILE_FORMAT):
            raise PacingValidationError([f"Not a Code Autotyper profile (format {doc.get('format')!r})."])
        version = doc.get("schema_version", SCHEMA_VERSION)
        if isinstance(version, bool) or not isinstance(version, int):
            raise PacingValidationError(["'schema_version' must be a whole number."])
        if version > SCHEMA_VERSION:
            raise PacingValidationError(
                [f"Profile uses schema version {version}; this app supports up to {SCHEMA_VERSION}."]
            )
        settings = doc.get("settings", {})
        if not isinstance(settings, Mapping):
            raise PacingValidationError(["'settings' must be a JSON object."])
        name = validate_profile_name(doc.get("name", "Imported profile"))
        base_preset = doc.get("base_preset", CUSTOM_PROFILE)
        if not isinstance(base_preset, str) or base_preset not in PRESETS \
                or base_preset == CLASSIC_PROFILE:
            warnings.append(f"Unknown base preset {base_preset!r}; using Custom.")
            base_preset = CUSTOM_PROFILE
    else:
        settings = doc
        name = "Imported profile"
        base_preset = CUSTOM_PROFILE
    # Settings missing from the file come from its base preset (an exported
    # file always lists every setting; hand-written ones may not).
    merged = dict(preset_values(base_preset) or {})
    merged.update(settings)
    values = validate_values(merged, lenient=True, warnings=warnings)
    return {"name": name, "base_preset": base_preset, "settings": values, "warnings": warnings}


def export_profile_document(name: str, settings: Mapping[str, Any], base_preset: str = CUSTOM_PROFILE) -> Dict[str, Any]:
    return {
        "format": PROFILE_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "name": validate_profile_name(name),
        "base_preset": base_preset,
        "settings": validate_values(settings),
    }


# ---------------------------------------------------------------------------
# Text analysis
# ---------------------------------------------------------------------------

# Token kinds
(K_OTHER, K_WS, K_INDENT, K_NL, K_KEYWORD, K_IDENT, K_FUNC, K_NUMBER, K_OP, K_OPEN,
 K_CLOSE, K_QUOTE, K_TEXT, K_PUNCT, K_WORD, K_SYMBOL, K_SEMI, K_MARK) = range(18)

KIND_NAMES = (
    "other", "space", "indent", "newline", "keyword", "identifier", "function", "number",
    "operator", "open", "close", "quote", "text", "punct", "word", "symbol", "semicolon",
    "comment-mark",
)

# Context pause codes
(P_NONE, P_WORD, P_COMMA, P_SENTENCE, P_PARAGRAPH, P_STATEMENT, P_BLOCK, P_AFTER_BLOCK,
 P_EMPTY, P_COMPLEX, P_INLINE, P_TEXTWORD, P_LINE) = range(13)

# Boundary strength (thinking-pause eligibility), 0 = never.
B_NONE, B_WORD, B_CLAUSE, B_LINE, B_COMPLEX, B_BLOCK = range(6)

_C_KEYWORDS = frozenset("""
auto break case catch char class const constexpr continue default delete do double else enum
explicit export extends extern false final finally float for friend function goto if implements
import include inline instanceof int interface let long namespace new null nullptr operator override
package private protected public register return short signed sizeof static struct super switch
template this throw throws true try typedef typename typeof union unsigned using var virtual void
volatile while async await yield of in from as type readonly abstract boolean byte bool string
number any unknown never std cout cin endl vector map set printf scanf main String System
""".split())

_PY_KEYWORDS = frozenset("""
False None True and as assert async await break class continue def del elif else except finally
for from global if import in is lambda nonlocal not or pass raise return try while with yield
self print len range int str float list dict set tuple
""".split())

_SQL_KEYWORDS = frozenset("""
select from where and or not insert into values update set delete create table drop alter index
join inner left right outer on group by order having limit offset as distinct null is in like
between union all exists case when then else end primary key foreign references default count sum
avg min max asc desc varchar int integer text
""".split())

_CODE_LINE_START = re.compile(
    r"^\s*(?:def|class|import|from|return|if|elif|else|for|while|switch|case|try|catch|except|"
    r"finally|public|private|protected|static|void|int|const|let|var|function|#include|#define|"
    r"using|namespace|package|struct|enum|template|SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|"
    r"WITH|select|insert|update|delete|create|FROM|WHERE|GROUP|ORDER|JOIN|LEFT|INNER|HAVING|"
    r"LIMIT|VALUES|SET|UNION)\b"
)
_DECL_LINE = re.compile(
    r"^\s*(?:@\w+|(?:async\s+)?def|class|function|fn|func|struct|interface|enum|impl|"
    r"namespace|template|CREATE|create)\b"
)
_C_SIGNATURE = re.compile(
    r"^\s*(?:[\w:<>,\*&\[\]]+\s+)+[\*&]?[\w:~]+\s*\([^;]*\)\s*(?:const\s*)?(?:\{\s*)?$"
)
_CONTROL_START = re.compile(
    r"^\s*(?:if|for|while|switch|return|else|elif|catch|except|new|delete|throw|do|case|try|"
    r"with)\b"
)


def _code_regex(lang: str) -> "re.Pattern[str]":
    if lang == "python":
        comment = r"\#[^\n]*"
        floor_div = r"//=|//|"
    elif lang == "sql":
        comment = r"(?<![\w)\]])--[^\n]*|/\*[\s\S]*?(?:\*/|\Z)"
        floor_div = ""
    else:
        comment = r"//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)"
        floor_div = ""
    directive = r"|(?P<directive>\#[A-Za-z_]\w*)" if lang != "python" else ""
    return re.compile(
        r"(?P<nl>\n)"
        r"|(?P<ws>[ \t]+)"
        rf"|(?P<comment>{comment})"
        rf"{directive}"
        r'|(?P<tstring>"""[\s\S]*?(?:"""|\Z)|\'\'\'[\s\S]*?(?:\'\'\'|\Z))'
        r'|(?P<string>"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?|`(?:\\[\s\S]|[^`\\])*`?)'
        r"|(?P<number>0[xXbB][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?[fFlLuU]*|\.\d+)"
        r"|(?P<ident>[A-Za-z_$][\w$]*)"
        rf"|(?P<op>{floor_div}::|<<=|>>=|\*\*=|->|=>|===|!==|==|!=|<=|>=|&&|\|\||\+\+|--|\+=|-=|\*=|/=|%=|&=|\|=|\^=|<<|>>|\*\*|\.\.\.|:=|[-+*/%=<>!&|^~?])"
        r"|(?P<open>[(\[{])"
        r"|(?P<close>[)\]}])"
        r"|(?P<semi>;)"
        r"|(?P<punct>[,.:@\\#])"
        r"|(?P<other>[\s\S])"
    )


_CODE_REGEXES = {lang: _code_regex(lang) for lang in ("python", "sql", "c_like")}
_PROSE_RE = re.compile(
    r"(?P<nl>\n)|(?P<ws>[ \t]+)|(?P<word>[A-Za-z]+(?:['\u2019\-][A-Za-z]+)*)"
    r"|(?P<number>\d+(?:[.,:]\d+)*)|(?P<punct>[.,;:!?])|(?P<other>[\s\S])"
)
_CODE_SYMBOLS = set("{}()[];=<>+-*/&|!#:")


def detect_language(text: str) -> str:
    sample = text[:20000]
    if re.search(r"\b(?:SELECT|INSERT|UPDATE|DELETE|CREATE)\b[\s\S]*?\b(?:FROM|INTO|SET|TABLE)\b",
                 sample, re.IGNORECASE) and not re.search(r"[{}]", sample) \
            and not re.search(r"^\s*(?:def|import|class)\s", sample, re.MULTILINE):
        return "sql"
    py = len(re.findall(r"^\s*(?:def|class|import|from|elif|except|with)\b[^\n]*", sample, re.M))
    colon_lines = len(re.findall(r":[ \t]*(?:#[^\n]*)?$", sample, re.M))
    braces = sample.count("{") + sample.count("}") + sample.count(";")
    if (py >= 1 or colon_lines >= 2) and braces <= max(2, (py + colon_lines) // 2):
        return "python"
    return "c_like"


def detect_content_type(text: str) -> str:
    """Conservative auto-detection: 'code', 'prose' or 'generic'."""
    sample = text[:20000]
    lines = [ln for ln in sample.split("\n") if ln.strip()]
    if not lines:
        return "generic"
    nonspace = [ch for ch in sample if not ch.isspace()]
    if not nonspace:
        return "generic"
    symbol_density = sum(1 for ch in nonspace if ch in _CODE_SYMBOLS) / len(nonspace)
    code_ends = sum(1 for ln in lines if ln.rstrip()[-1:] in (";", "{", "}", ":", ")", ","))
    code_starts = sum(1 for ln in lines if _CODE_LINE_START.match(ln))
    indented = sum(1 for ln in lines if ln.startswith(("    ", "\t")))
    n = len(lines)
    code_line_ratio = (code_ends + code_starts) / (2.0 * n)
    words = re.findall(r"[A-Za-z]+", sample)
    sentences = len(re.findall(r"[a-z][.!?](?:\s|$)", sample))
    alpha_ratio = sum(1 for ch in nonspace if ch.isalpha()) / len(nonspace)

    if symbol_density >= 0.08 and (code_line_ratio >= 0.3 or indented / n >= 0.3):
        return "code"
    if code_starts / n >= 0.25 and symbol_density >= 0.03:
        return "code"
    if symbol_density < 0.03 and alpha_ratio > 0.75 and len(words) >= 4 and sentences >= 1:
        return "prose"
    return "generic"


@dataclass
class TextContext:
    text: str
    content_type: str
    language: str
    kind: List[int]
    tpos: List[int]
    tlen: List[int]
    rep: List[int]
    depth: List[int]
    boundary: List[int]
    cpause: List[int]


def analyze_text(text: str, content_type: str = "auto") -> TextContext:
    """Label each character with a token kind and boundary strength. Never edits text."""
    if content_type == "auto":
        resolved = detect_content_type(text)
    else:
        resolved = content_type
    if resolved == "code":
        lang = detect_language(text)
        return _analyze_code(text, lang)
    return _analyze_prose(text, resolved)


def _blank_context(text: str, content_type: str, lang: str) -> TextContext:
    n = len(text)
    return TextContext(text, content_type, lang, [K_OTHER] * n, [0] * n, [1] * n, [0] * n,
                       [0] * n, [B_NONE] * n, [P_NONE] * n)


def _fill(ctx: TextContext, start: int, end: int, kind: int, rep: int = 0) -> None:
    length = end - start
    ctx.kind[start:end] = [kind] * length
    ctx.tpos[start:end] = range(length)
    ctx.tlen[start:end] = [length] * length
    if rep:
        ctx.rep[start:end] = [rep] * length


def _analyze_code(text: str, lang: str) -> TextContext:
    ctx = _blank_context(text, "code", lang)
    keywords = _PY_KEYWORDS if lang == "python" else _C_KEYWORDS
    sql = lang == "sql"
    tokens = [(m.lastgroup, m.start(), m.end()) for m in _CODE_REGEXES[lang].finditer(text)]
    seen: Dict[str, int] = {}
    depth = 0
    text_word = re.compile(r"[A-Za-z0-9_]+")

    for idx, (group, start, end) in enumerate(tokens):
        tok = text[start:end]
        if group == "nl":
            _fill(ctx, start, end, K_NL)
        elif group == "ws":
            line_start = start == 0 or text[start - 1] == "\n"
            _fill(ctx, start, end, K_INDENT if line_start else K_WS)
        elif group in ("comment", "string", "tstring"):
            if group == "comment":
                mark = 2 if tok[:2] in ("//", "--", "/*") else 1
                close = 2 if tok.endswith("*/") and len(tok) >= 4 and tok[:2] == "/*" else 0
                open_kind = close_kind = K_MARK
            else:
                mark = 3 if group == "tstring" else 1
                quote = tok[:mark]
                close = mark if len(tok) >= 2 * mark and tok.endswith(quote) else 0
                open_kind = close_kind = K_QUOTE
            _fill(ctx, start, start + mark, open_kind)
            body_end = end - close
            if body_end > start + mark:
                _fill(ctx, start + mark, body_end, K_TEXT)
                for wm in text_word.finditer(text, start + mark, body_end):
                    ws, we = wm.start(), wm.end()
                    ctx.tpos[ws:we] = range(we - ws)
                    ctx.tlen[ws:we] = [we - ws] * (we - ws)
                    if ws > 0 and text[ws - 1] in " \t":
                        ctx.boundary[ws] = B_WORD
                        ctx.cpause[ws] = P_TEXTWORD
            if close:
                _fill(ctx, end - close, end, close_kind)
        elif group == "directive":
            _fill(ctx, start, end, K_KEYWORD)
        elif group == "number":
            _fill(ctx, start, end, K_NUMBER)
        elif group == "ident":
            is_kw = tok in keywords or (sql and tok.lower() in _SQL_KEYWORDS)
            if is_kw:
                _fill(ctx, start, end, K_KEYWORD)
            else:
                nxt = idx + 1
                while nxt < len(tokens) and tokens[nxt][0] == "ws":
                    nxt += 1
                is_func = nxt < len(tokens) and text[tokens[nxt][1]] == "("
                count = seen.get(tok, 0)
                seen[tok] = count + 1
                _fill(ctx, start, end, K_FUNC if is_func else K_IDENT, rep=min(count, 9))
        elif group == "op":
            _fill(ctx, start, end, K_OP)
        elif group == "open":
            depth += 1
            _fill(ctx, start, end, K_OPEN)
        elif group == "close":
            _fill(ctx, start, end, K_CLOSE)
        elif group == "semi":
            _fill(ctx, start, end, K_SEMI)
        elif group == "punct":
            _fill(ctx, start, end, K_PUNCT)
        else:
            _fill(ctx, start, end, K_OTHER)
        ctx.depth[start:end] = [depth] * (end - start)
        if group == "close":
            depth = max(0, depth - 1)

        # Mid-line token starts after whitespace are weak boundaries.
        if group not in ("nl", "ws") and start > 0 and text[start - 1] in " \t":
            ctx.boundary[start] = max(ctx.boundary[start], B_WORD)
            if depth == 0 and _prev_nonspace(text, start) == ";":
                ctx.boundary[start] = B_CLAUSE
                ctx.cpause[start] = P_INLINE

    _annotate_code_lines(ctx, lang)
    return ctx


def _prev_nonspace(text: str, pos: int) -> str:
    i = pos - 1
    while i >= 0 and text[i] in " \t":
        i -= 1
    return text[i] if i >= 0 else ""


def _iter_lines(text: str) -> Iterator[Tuple[int, str]]:
    offset = 0
    for line in text.split("\n"):
        yield offset, line
        offset += len(line) + 1


def _annotate_code_lines(ctx: TextContext, lang: str) -> None:
    text = ctx.text
    prev_blank = False
    prev_block_end = False
    prev_indent: Optional[int] = None
    for offset, line in _iter_lines(text):
        stripped = line.strip()
        if not stripped:
            prev_blank = True
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        complexity = 0
        max_depth = 0
        for p in range(offset, offset + len(line)):
            k = ctx.kind[p]
            if (k == K_OP or k == K_OPEN) and ctx.tpos[p] == 0:
                complexity += 1
            if ctx.depth[p] > max_depth:
                max_depth = ctx.depth[p]
        complexity += max(0, max_depth - 1) * 2
        is_decl = bool(_DECL_LINE.match(line)) or (
            not _CONTROL_START.match(line) and bool(_C_SIGNATURE.match(line))
        )
        dedent = lang == "python" and prev_indent is not None and indent < prev_indent
        if prev_blank:
            level, pause = B_BLOCK, P_EMPTY
        elif is_decl:
            level, pause = B_BLOCK, P_BLOCK
        elif prev_block_end or dedent:
            level, pause = B_BLOCK, P_AFTER_BLOCK
        elif complexity >= 7:
            level, pause = B_COMPLEX, P_COMPLEX
        else:
            level, pause = B_LINE, P_STATEMENT
        if offset < len(text):
            ctx.boundary[offset] = level
            ctx.cpause[offset] = pause
        prev_block_end = stripped[0] in "}])" or stripped.lower() in ("end", "end;")
        prev_blank = False
        prev_indent = indent


def _analyze_prose(text: str, content_type: str) -> TextContext:
    ctx = _blank_context(text, content_type, "text")
    seen: Dict[str, int] = {}
    for m in _PROSE_RE.finditer(text):
        group, start, end = m.lastgroup, m.start(), m.end()
        tok = m.group()
        if group == "nl":
            _fill(ctx, start, end, K_NL)
            continue
        if group == "ws":
            line_start = start == 0 or text[start - 1] == "\n"
            _fill(ctx, start, end, K_INDENT if line_start else K_WS)
            continue
        if group == "word":
            key = tok.lower()
            count = seen.get(key, 0)
            seen[key] = count + 1
            _fill(ctx, start, end, K_WORD, rep=min(count, 9))
        elif group == "number":
            _fill(ctx, start, end, K_NUMBER)
        elif group == "punct":
            _fill(ctx, start, end, K_PUNCT)
        else:
            _fill(ctx, start, end, K_SYMBOL)
        if start > 0 and text[start - 1] in " \t" and text[start - 1] != "\n":
            prev = _prev_nonspace(text, start)
            if prev in ".!?":
                ctx.boundary[start], ctx.cpause[start] = B_COMPLEX, P_SENTENCE
            elif prev in ",;:":
                ctx.boundary[start], ctx.cpause[start] = B_CLAUSE, P_COMMA
            elif prev and prev != "\n":
                ctx.boundary[start], ctx.cpause[start] = B_WORD, P_WORD

    prev_blank = False
    prev_end = ""
    for offset, line in _iter_lines(text):
        stripped = line.strip()
        if not stripped:
            prev_blank = offset > 0
            continue
        if offset < len(text):
            if prev_blank:
                ctx.boundary[offset], ctx.cpause[offset] = B_BLOCK, P_PARAGRAPH
            elif offset == 0:
                pass
            elif prev_end in ".!?":
                ctx.boundary[offset], ctx.cpause[offset] = B_COMPLEX, P_SENTENCE
            else:
                ctx.boundary[offset], ctx.cpause[offset] = B_LINE, P_LINE
        prev_end = stripped[-1:]
        prev_blank = False
    return ctx


# ---------------------------------------------------------------------------
# Keyboard model (approximate US QWERTY)
# ---------------------------------------------------------------------------

_ROWS = ("`1234567890-=", "qwertyuiop[]\\", "asdfghjkl;'", "zxcvbnm,./")
_ROW_OFFSET = (0.0, 0.5, 0.75, 1.25)
_ROW_FINGERS = (
    (0, 0, 1, 2, 3, 3, 4, 4, 5, 6, 7, 7, 7),
    (0, 1, 2, 3, 3, 4, 4, 5, 6, 7, 7, 7, 7),
    (0, 1, 2, 3, 3, 4, 4, 5, 6, 7, 7),
    (0, 1, 2, 3, 3, 4, 4, 5, 6, 7),
)
SHIFTED_TO_BASE = {
    "~": "`", "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
    "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";", '"': "'",
    "<": ",", ">": ".", "?": "/",
}
# (x, y, finger 0-7, hand 0=left 1=right)
KEY_POS: Dict[str, Tuple[float, float, int, int]] = {}
for _r, _row in enumerate(_ROWS):
    for _c, _ch in enumerate(_row):
        _finger = _ROW_FINGERS[_r][_c]
        KEY_POS[_ch] = (_c + _ROW_OFFSET[_r], float(_r), _finger, 0 if _finger < 4 else 1)

COMMON_BIGRAMS = frozenset(
    "th he in er an re on at en nd ti es or te of ed is it al ar st to nt ng se ha as ou io le "
    "ve co me de hi ri ro ic ne ea ra ce li ch ll be ma si om ur".split()
)


def base_key(ch: str) -> str:
    if "A" <= ch <= "Z":
        return ch.lower()
    return SHIFTED_TO_BASE.get(ch, ch)


def needs_shift(ch: str) -> bool:
    return ("A" <= ch <= "Z") or ch in SHIFTED_TO_BASE


@lru_cache(maxsize=16384)
def key_transition_factor(prev: str, cur: str) -> float:
    """Relative effort of typing `cur` right after `prev` (1.0 = neutral)."""
    f = 1.0
    if needs_shift(cur):
        f *= 1.12
        if prev and prev.isalpha() and cur.isalpha() and not needs_shift(prev):
            f *= 1.05  # capitalisation change
    pk = KEY_POS.get(base_key(prev)) if prev else None
    ck = KEY_POS.get(base_key(cur))
    if pk is None or ck is None:
        return f
    dist = math.hypot(pk[0] - ck[0], pk[1] - ck[1])
    if base_key(prev) == base_key(cur):
        f *= 1.08
    elif pk[2] == ck[2]:
        f *= 1.22 + 0.06 * dist
    elif pk[3] == ck[3]:
        f *= 1.0 + 0.03 * dist
    else:
        f *= 0.88
    if (prev + cur).lower() in COMMON_BIGRAMS:
        f *= 0.85
    return f


def _build_neighbours() -> Dict[str, Tuple[str, ...]]:
    out: Dict[str, Tuple[str, ...]] = {}
    alnum = [k for k in KEY_POS if k.isalnum()]
    for k in alnum:
        x, y, _, _ = KEY_POS[k]
        near = []
        for other in alnum:
            if other == k:
                continue
            ox, oy, _, _ = KEY_POS[other]
            if abs(oy - y) <= 1 and math.hypot(ox - x, oy - y) <= 1.3:
                near.append(other)
        out[k] = tuple(sorted(near))
    return out


ADJACENT_KEYS = _build_neighbours()


# ---------------------------------------------------------------------------
# Timing model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BaseTiming:
    char_delay: float       # base gap between keys (seconds), from WPM
    key_dwell: float        # automatic hold time (seconds), from WPM
    newline_delay: float    # settle after Enter (seconds)
    safety_floor: float     # absolute minimum ordinary gap (seconds)


@dataclass
class Gap:
    interval: float = 0.0   # ordinary inter-key gap (scalable by WPM compensation)
    pause: float = 0.0      # additive pause actually applied
    think: float = 0.0
    recovery: float = 0.0
    context: float = 0.0
    # `pause` split into mutually exclusive parts (they sum to `pause`), as
    # used by the duration breakdown and the thinking/recovery statistics.
    think_part: float = 0.0
    recovery_part: float = 0.0
    context_part: float = 0.0

    @property
    def total(self) -> float:
        return self.interval + self.pause


def _smoothstep(x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return x * x * (3.0 - 2.0 * x)


def _stream(seed: Optional[int], name: str) -> random.Random:
    return random.Random(f"{seed}:{name}") if seed is not None else random.Random()


def _log_uniform(rng: random.Random, lo: float, hi: float) -> float:
    if hi <= lo or lo <= 0:
        return rng.uniform(lo, hi) if hi > lo else lo
    return math.exp(rng.uniform(math.log(lo), math.log(hi)))


_THINK_WEIGHTS = {B_WORD: 0.05, B_CLAUSE: 0.3, B_LINE: 0.35, B_COMPLEX: 0.6, B_BLOCK: 1.0}
_UNIFORM_THINK_WEIGHT = 0.3
_Z_CLIP = 2.5


class TimingModel:
    """
    Stateful generator of per-keystroke gaps and hold times.

    Call gap_before(pos) exactly once per intended character position, in
    order. Independent random streams (seeded from `seed`) are used for each
    feature, so turning one feature off does not reshuffle the others.
    """

    def __init__(
        self,
        settings: PacingSettings,
        base: BaseTiming,
        ctx: TextContext,
        seed: Optional[int],
        rate_scale: float = 1.0,
        cancel: Optional[Callable[[], bool]] = None,
    ) -> None:
        # Plain attribute snapshot: this is read several times per keystroke.
        s = SimpleNamespace(**settings.to_dict())
        self.s = s
        self._cancel = cancel
        self.base = base
        self.ctx = ctx
        self.rate_scale = rate_scale
        on = bool(s.enabled)
        self.on = on
        st = float(s.strength) if on else 0.0
        self.strength = st

        self.rng_var = _stream(seed, "variation")
        self.rng_burst = _stream(seed, "burst")
        self.rng_think = _stream(seed, "think")
        self.rng_drift = _stream(seed, "drift")
        self.rng_ctx = _stream(seed, "context")
        self.rng_dwell = _stream(seed, "dwell")
        self.rng_fix = _stream(seed, "correction")
        self.rng_nl = _stream(seed, "newline")

        self.var_on = on and s.variation_enabled and s.timing_variation > 0 and st > 0
        self.sigma = float(s.timing_variation) * st
        self.rho = float(s.timing_correlation)
        self.z = 0.0

        self.lo = max(base.safety_floor, s.min_delay_ms / 1000.0)
        self.hi = max(self.lo, s.max_delay_ms / 1000.0)
        self.max_pause = s.max_pause_ms / 1000.0

        self.burst_on = on and s.burst_enabled
        self.burst_len = 0
        self.burst_k = 0
        self.burst_norm = 1.0
        self.burst_lengths: List[int] = []
        if self.burst_on:
            self._new_burst()

        self.think_on = on and s.thinking_enabled and s.thinking_frequency > 0
        self.since_think = 10 ** 9

        self.drift_on = on and s.drift_enabled
        self.ou = 0.0
        self.slow_left = 0
        self.slow_len = 0
        self.fatigue_chars = 0.0
        self.speed_min_seen = float("inf")
        self.speed_max_seen = 0.0

        self.code_on = on and s.code_context_enabled and ctx.content_type == "code"
        self.prose_on = on and s.prose_context_enabled and ctx.content_type in ("prose", "generic")
        self.code_comment_on = on and s.prose_context_enabled and ctx.content_type == "code"
        self.kb_on = on and s.keyboard_enabled and s.keyboard_strength > 0 and st > 0
        self.kb_exp = float(s.keyboard_strength) * st

        # The configured hold-time limits are hard limits (validated lo <= hi,
        # lo >= 2 ms for the backends). The automatic mean is clamped into
        # them rather than widening them; a custom mean is validated to lie
        # inside them already.
        auto_dwell = base.key_dwell
        self.dwell_lo = s.dwell_min_ms / 1000.0
        self.dwell_hi = max(self.dwell_lo, s.dwell_max_ms / 1000.0)
        mean = (s.dwell_mean_ms / 1000.0) if s.dwell_mean_ms else auto_dwell
        self.dwell_mean = min(self.dwell_hi, max(self.dwell_lo, mean))
        self.dwell_sigma = float(s.dwell_variation) if (on and s.dwell_enabled) else 0.0

        self.n_keys = 0
        self.raw_intervals: List[float] = []
        self.intervals_clamped = 0
        self.stats = {
            "thinking_pauses": 0, "thinking_seconds": 0.0,
            "recovery_pauses": 0, "recovery_seconds": 0.0,
            "context_pause_seconds": 0.0, "correction_pause_seconds": 0.0,
            "pauses_capped": 0,
        }
        self._prepare_tables()
        self.norm = self._factor_norm()

    # -- setup ---------------------------------------------------------------

    def _factor_norm(self) -> float:
        """
        Mean of the deterministic context x keyboard factor over the text, so
        that these effects redistribute time between characters without
        changing the average active speed (base WPM stays meaningful).
        """
        if not self.on:
            return 1.0
        text = self.ctx.text
        n = len(text)
        if n == 0:
            return 1.0
        total = 0.0
        cancel = self._cancel
        for pos in range(n):
            if cancel is not None and not pos & 4095 and cancel():
                raise PlanningCancelled()
            f = self._context_factor(pos)
            if self.kb_on and pos > 0:
                f *= key_transition_factor(text[pos - 1], text[pos]) ** self.kb_exp
            total += f
        mean = total / n
        return mean if mean > 0 and math.isfinite(mean) else 1.0

    def _prepare_tables(self) -> None:
        s = self.s
        code = [1.0] * len(KIND_NAMES)
        code[K_KEYWORD] = 1.0 / s.keyword_speed
        code[K_NUMBER] = s.number_slowdown
        code[K_OPEN] = s.bracket_slowdown
        code[K_CLOSE] = s.bracket_slowdown
        code[K_QUOTE] = s.bracket_slowdown
        code[K_TEXT] = 1.0 / s.comment_speed
        code[K_SEMI] = 0.9
        code[K_INDENT] = 1.0 / s.indent_speed
        code[K_WS] = 0.9
        self.code_table = code
        prose = [1.0] * len(KIND_NAMES)
        prose[K_NUMBER] = s.symbol_slowdown
        prose[K_SYMBOL] = s.symbol_slowdown
        prose[K_PUNCT] = 1.1
        prose[K_WS] = 0.95
        prose[K_INDENT] = 1.0 / s.indent_speed
        self.prose_table = prose
        ms = 1.0 / 1000.0
        if self.ctx.content_type == "code":
            pauses = {
                P_STATEMENT: s.statement_pause_ms, P_BLOCK: s.block_pause_ms,
                P_AFTER_BLOCK: 0.7 * s.block_pause_ms, P_EMPTY: s.empty_line_pause_ms,
                P_COMPLEX: s.complex_line_pause_ms, P_INLINE: 0.5 * s.statement_pause_ms,
            }
            self.pause_table = {k: v * ms for k, v in pauses.items()} if self.code_on else {}
            if self.code_comment_on:
                self.pause_table[P_TEXTWORD] = 0.5 * s.word_pause_ms * ms
        else:
            scale = 1.0 if self.ctx.content_type == "prose" else 0.5
            pauses = {
                P_WORD: s.word_pause_ms * scale, P_COMMA: s.comma_pause_ms * scale,
                P_SENTENCE: s.sentence_pause_ms * scale,
                P_PARAGRAPH: s.paragraph_pause_ms * scale,
                P_LINE: (2.0 * s.word_pause_ms) if scale == 1.0 else s.statement_pause_ms,
            }
            self.pause_table = {k: v * ms for k, v in pauses.items()} if self.prose_on else {}

    def _burst_mult(self, k: int, length: int) -> float:
        s = self.s
        r = int(s.burst_ramp_chars)
        if r <= 0:
            ramp = 1.0 if k < length else 0.0
        else:
            ramp = _smoothstep(min((k + 1) / float(r), (length - k) / float(r), 1.0))
        return 1.0 + (s.burst_speed - 1.0) * ramp

    def _new_burst(self) -> None:
        s = self.s
        self.burst_len = self.rng_burst.randint(int(s.burst_min_chars), int(s.burst_max_chars))
        self.burst_k = 0
        # Normalise so a burst redistributes time (fast core, slower edges)
        # without changing the average speed; recovery pauses add time.
        n = self.burst_len
        self.burst_norm = sum(1.0 / self._burst_mult(k, n) for k in range(n)) / n

    # -- components ----------------------------------------------------------

    def _variation(self) -> float:
        if not self.var_on:
            return 1.0
        eps = self.rng_var.gauss(0.0, 1.0)
        rho = self.rho
        z = rho * self.z + math.sqrt(1.0 - rho * rho) * eps
        z = max(-_Z_CLIP, min(_Z_CLIP, z))
        self.z = z
        sig = self.sigma
        return math.exp(sig * z - 0.5 * sig * sig)

    def _drift_speed(self) -> float:
        if not self.drift_on:
            return 1.0
        s = self.s
        n = self.n_keys
        rng = self.rng_drift
        tau = float(s.drift_timescale_chars)
        sd = float(s.drift_amount)
        eps = rng.gauss(0.0, 1.0)
        if sd > 0:
            self.ou += -self.ou / tau + sd * math.sqrt(2.0 / tau) * eps
        warm = 1.0
        if s.warmup_chars > 0:
            start = float(s.warmup_start_speed)
            warm = start + (1.0 - start) * (1.0 - math.exp(-n / float(s.warmup_chars)))
        slow = 1.0
        u = rng.random()
        if self.slow_left > 0:
            progress = 1.0 - (self.slow_left / float(self.slow_len))
            slow = 1.0 - (1.0 - s.slow_period_speed) * math.sin(math.pi * progress)
            self.slow_left -= 1
        elif s.slow_period_rate > 0 and u < s.slow_period_rate / 1000.0:
            length = int(round(s.slow_period_chars * (0.5 + rng.random())))
            self.slow_len = self.slow_left = max(2, length)
        self.fatigue_chars += 1.0
        fatigue = min(float(s.fatigue_max), s.fatigue_per_1000 * self.fatigue_chars / 1000.0)
        speed = warm * math.exp(self.ou) * slow * (1.0 - fatigue)
        speed = max(float(s.speed_min), min(float(s.speed_max), speed))
        self.speed_min_seen = min(self.speed_min_seen, speed)
        self.speed_max_seen = max(self.speed_max_seen, speed)
        return speed

    def _burst(self, at_boundary: bool) -> Tuple[float, float]:
        """Return (interval factor, recovery pause seconds) for this keystroke."""
        if not self.burst_on:
            return 1.0, 0.0
        s = self.s
        recovery = 0.0
        if self.burst_k >= self.burst_len and (
            not s.burst_word_boundaries or at_boundary or self.burst_k >= self.burst_len + 8
        ):
            self.burst_lengths.append(self.burst_k)
            lo, hi = s.burst_pause_min_ms / 1000.0, s.burst_pause_max_ms / 1000.0
            recovery = _log_uniform(self.rng_burst, lo, hi) if hi > 0 else 0.0
            self._new_burst()
        mult = self._burst_mult(self.burst_k, self.burst_len)
        self.burst_k += 1
        return 1.0 / (mult * self.burst_norm), recovery

    def _context_factor(self, pos: int) -> float:
        ctx = self.ctx
        k = ctx.kind[pos]
        s = self.s
        if self.code_on:
            f = self.code_table[k]
            if k == K_IDENT or k == K_FUNC:
                f = s.identifier_new_slowdown if ctx.rep[pos] == 0 else 1.0 / s.identifier_repeat_speed
                if k == K_FUNC and ctx.tpos[pos] == 0:
                    f *= 1.1
            elif k == K_OP:
                f = s.operator_slowdown if ctx.tpos[pos] == 0 else 0.8
            d = ctx.depth[pos]
            if d > 1 and s.nesting_slowdown > 0:
                f *= 1.0 + s.nesting_slowdown * (d - 1)
        elif self.prose_on:
            f = self.prose_table[k]
            if k == K_WORD:
                if ctx.content_type == "prose":
                    if ctx.rep[pos] > 0:
                        f /= s.repeated_word_speed
                    if ctx.tlen[pos] >= s.long_word_chars:
                        f *= s.long_word_slowdown
                ch = ctx.text[pos]
                if "A" <= ch <= "Z":
                    f *= s.capital_slowdown
        else:
            return 1.0
        if self.strength != 1.0:
            f = f ** self.strength
        return f

    def _thinking(self, pos: int) -> float:
        if not self.think_on:
            return 0.0
        level = self.ctx.boundary[pos]
        self.since_think += 1
        if level == B_NONE or self.since_think < self.s.thinking_min_gap_chars:
            return 0.0
        sens = float(self.s.thinking_context)
        weight = (1.0 - sens) * _UNIFORM_THINK_WEIGHT + sens * _THINK_WEIGHTS[level]
        rng = self.rng_think
        if rng.random() >= self.s.thinking_frequency * weight:
            return 0.0
        lo, hi = self.s.thinking_min_ms / 1000.0, self.s.thinking_max_ms / 1000.0
        dur = _log_uniform(rng, lo, hi)
        if level >= B_COMPLEX:
            dur = max(dur, _log_uniform(rng, lo, hi))
        self.since_think = 0
        return dur

    def _context_pause(self, pos: int) -> float:
        code = self.ctx.cpause[pos]
        if code == P_NONE:
            return 0.0
        amount = self.pause_table.get(code, 0.0)
        if amount <= 0.0:
            return 0.0
        amount *= self.strength
        jitter = math.exp(0.3 * max(-_Z_CLIP, min(_Z_CLIP, self.rng_ctx.gauss(0.0, 1.0))) - 0.045)
        return amount * jitter

    def _clamp_interval(self, raw: float) -> float:
        self.raw_intervals.append(raw)
        value = raw / self.rate_scale
        if value < self.lo:
            self.intervals_clamped += 1
            return self.lo
        if value > self.hi:
            self.intervals_clamped += 1
            return self.hi
        return value

    # -- public API ----------------------------------------------------------

    def gap_before(self, pos: int, prev_char: Optional[str] = None, cur_char: Optional[str] = None) -> Gap:
        """Gap preceding the keystroke for intended text position `pos`."""
        ctx = self.ctx
        text = ctx.text
        first = self.n_keys == 0
        self.n_keys += 1
        cur = cur_char if cur_char is not None else text[pos]
        prev = prev_char if prev_char is not None else (text[pos - 1] if pos > 0 else "")
        at_boundary = ctx.boundary[pos] >= B_WORD or ctx.tpos[pos] == 0

        speed = self._drift_speed()
        burst_factor, recovery = self._burst(at_boundary)
        v = self._variation()
        think = self._thinking(pos)
        context_pause = self._context_pause(pos) if self.on else 0.0
        if not self.on:
            return Gap(interval=self._clamp_interval(self.base.char_delay)) if not first else Gap()

        cf = self._context_factor(pos)
        kf = key_transition_factor(prev, cur) ** self.kb_exp if self.kb_on and prev else 1.0
        raw = self.base.char_delay * v * (cf * kf / self.norm) * burst_factor / speed
        if first:
            return Gap()
        interval = self._clamp_interval(raw)

        if think > 0.0:
            if self.burst_on:
                self._new_burst()
            pause = max(think, context_pause + recovery)
        else:
            pause = context_pause + recovery
        if pause > self.max_pause:
            pause = self.max_pause
            self.stats["pauses_capped"] += 1
        think_part = recovery_part = context_part = 0.0
        if think > 0.0:
            think_part = pause
            self.stats["thinking_pauses"] += 1
            self.stats["thinking_seconds"] += pause
            if pause >= 1.5 and self.drift_on:
                self.fatigue_chars *= 1.0 - self.s.pause_recovery
        else:
            recovery_part = min(recovery, pause)
            context_part = pause - recovery_part
            if recovery > 0.0:
                self.stats["recovery_pauses"] += 1
                self.stats["recovery_seconds"] += recovery_part
            self.stats["context_pause_seconds"] += context_part
        return Gap(interval=interval, pause=pause, think=think if think else 0.0,
                   recovery=recovery, context=context_pause, think_part=think_part,
                   recovery_part=recovery_part, context_part=context_part)

    def extra_gap(self, prev: str, cur: str) -> float:
        """Gap for an extra (unintended) keystroke inside a mistake, e.g. a doubled key."""
        f = key_transition_factor(prev, cur) ** self.kb_exp if self.kb_on else 1.0
        return self._clamp_interval(self.base.char_delay * 0.7 * f * self._fix_variation())

    def backspace_gap(self) -> float:
        return self._clamp_interval(
            self.base.char_delay / self.s.backspace_speed * self._fix_variation()
        )

    def retype_gap(self, prev: str, cur: str) -> float:
        f = key_transition_factor(prev, cur) ** self.kb_exp if self.kb_on and prev else 1.0
        return self._clamp_interval(
            self.base.char_delay / self.s.retype_speed * f * self._fix_variation()
        )

    def recognition_pause(self) -> float:
        lo, hi = self.s.recognition_min_ms / 1000.0, self.s.recognition_max_ms / 1000.0
        dur = min(self.max_pause, _log_uniform(self.rng_fix, lo, hi) if hi > 0 else 0.0)
        self.stats["correction_pause_seconds"] += dur
        return dur

    def _fix_variation(self) -> float:
        if not self.var_on:
            return 1.0
        z = max(-_Z_CLIP, min(_Z_CLIP, self.rng_fix.gauss(0.0, 1.0)))
        return math.exp(self.sigma * z - 0.5 * self.sigma * self.sigma)

    def dwell(self, ch: Optional[str] = None) -> float:
        """Hold time for one key. `ch` is the character typed (None for editor keys)."""
        mean = self.dwell_mean
        if ch is not None and needs_shift(ch):
            mean *= self.s.modifier_dwell_factor
        if self.dwell_sigma > 0:
            z = max(-_Z_CLIP, min(_Z_CLIP, self.rng_dwell.gauss(0.0, 1.0)))
            mean *= math.exp(self.dwell_sigma * z - 0.5 * self.dwell_sigma ** 2)
        return max(self.dwell_lo, min(self.dwell_hi, mean))

    def newline_settle(self) -> float:
        base = self.base.newline_delay
        var = float(self.s.newline_variation) if self.on else 0.0
        if var <= 0:
            return base
        return base * (1.0 + var * self.rng_nl.random())

    def summary(self) -> Dict[str, Any]:
        out = dict(self.stats)
        out["bursts"] = len(self.burst_lengths)
        out["mean_burst_length"] = (
            sum(self.burst_lengths) / len(self.burst_lengths) if self.burst_lengths else 0.0
        )
        out["speed_multiplier_min"] = (
            self.speed_min_seen if self.speed_min_seen != float("inf") else 1.0
        )
        out["speed_multiplier_max"] = self.speed_max_seen or 1.0
        out["intervals_clamped"] = self.intervals_clamped
        return out


# ---------------------------------------------------------------------------
# Mistakes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MistakePlan:
    kind: str                       # "substitution", "repetition", "transposition"
    typed: str                      # characters actually typed before noticing
    # For each typed char: intended text position it stands in for, or -1 for an extra key.
    positions: Tuple[int, ...]
    backspaces: int
    retype: str
    consumed: int                   # intended characters covered by this sequence


def _is_word_char(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


class MistakePlanner:
    """
    Plans typo + correction sequences that only touch plain letters/digits
    inside a single word on a single line. Replaying typed + backspaces +
    retype always yields the intended characters.
    """

    REFRACTORY_CHARS = 6

    def __init__(self, settings: PacingSettings, ctx: TextContext, seed: Optional[int]) -> None:
        self.s = SimpleNamespace(**settings.to_dict())
        self.text = ctx.text
        self.ctx = ctx
        self.rng = _stream(seed, "mistakes")
        self.next_allowed = 0
        kinds = []
        if settings.typo_substitution:
            kinds.append(("substitution", 0.6))
        if settings.typo_repetition:
            kinds.append(("repetition", 0.2))
        if settings.typo_transposition:
            kinds.append(("transposition", 0.2))
        self.kinds = kinds
        self.counts = {"substitution": 0, "repetition": 0, "transposition": 0}
        self.backspaces = 0

    def _run_length(self, start: int, limit: int) -> int:
        """
        Consecutive word characters from `start` (same word, hence same
        line), counting at most `limit`. Bounded so that planning stays
        linear even inside one very long word.
        """
        if limit <= 0:
            return 0
        text = self.text
        end = min(len(text), start + limit)
        i = start
        while i < end and _is_word_char(text[i]):
            i += 1
        return i - start

    def eligible(self, pos: int) -> bool:
        text = self.text
        if pos < self.next_allowed or pos <= 0 or pos >= len(text):
            return False
        ch = text[pos]
        if not _is_word_char(ch) or not _is_word_char(text[pos - 1]):
            return False
        return self.ctx.kind[pos] not in (K_INDENT, K_WS, K_NL)

    def maybe_plan(self, pos: int) -> Optional[MistakePlan]:
        if not self.kinds or not self.eligible(pos):
            return None
        rng = self.rng
        if rng.random() >= self.s.mistake_rate:
            return None
        total = sum(w for _, w in self.kinds)
        pick = rng.random() * total
        kind = self.kinds[-1][0]
        for name, w in self.kinds:
            if pick < w:
                kind = name
                break
            pick -= w
        immediate = rng.random() < self.s.immediate_correction
        delay_draw = rng.randint(1, int(self.s.max_recognition_chars))
        sub_draw = rng.random()
        plan = self._build(pos, kind, 0 if immediate else delay_draw, sub_draw)
        if plan is not None:
            self.counts[kind] += 1
            self.backspaces += plan.backspaces
            self.next_allowed = pos + plan.consumed + self.REFRACTORY_CHARS
        return plan

    def _build(self, pos: int, kind: str, delay: int, sub_draw: float) -> Optional[MistakePlan]:
        text = self.text
        ch = text[pos]
        if kind == "substitution":
            neigh = ADJACENT_KEYS.get(ch.lower())
            if not neigh:
                return None
            wrong = neigh[int(sub_draw * len(neigh)) % len(neigh)]
            if ch.isupper():
                wrong = wrong.upper()
            if wrong == ch:
                return None
            follow = self._run_length(pos + 1, delay)
            typed = wrong + text[pos + 1: pos + 1 + follow]
            positions = tuple(range(pos, pos + 1 + follow))
            consumed = 1 + follow
        elif kind == "repetition":
            nxt = text[pos + 1] if pos + 1 < len(text) else ""
            if nxt == ch:
                return None
            follow = self._run_length(pos + 1, delay)
            typed = ch + ch + text[pos + 1: pos + 1 + follow]
            positions = (pos, -1) + tuple(range(pos + 1, pos + 1 + follow))
            consumed = 1 + follow
        else:  # transposition
            if pos + 1 >= len(text) or not _is_word_char(text[pos + 1]) or text[pos + 1] == ch:
                return None
            follow = self._run_length(pos + 2, delay)
            typed = text[pos + 1] + ch + text[pos + 2: pos + 2 + follow]
            positions = tuple(range(pos, pos + 2 + follow))
            consumed = 2 + follow
        intended = text[pos: pos + consumed]
        common = 0
        while common < min(len(typed), len(intended)) and typed[common] == intended[common]:
            common += 1
        backspaces = len(typed) - common
        retype = intended[common:]
        if backspaces <= 0 or backspaces > len(typed):
            return None
        return MistakePlan(kind, typed, positions, backspaces, retype, consumed)

    def summary(self) -> Dict[str, Any]:
        return {
            "corrections": sum(self.counts.values()),
            "mistakes_by_kind": dict(self.counts),
            "backspaces": self.backspaces,
        }
