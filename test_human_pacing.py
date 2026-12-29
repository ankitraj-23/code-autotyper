"""
Tests for the natural typing engine (human_pacing.py) and its integration.

Everything here is simulated: no test sends real operating-system keystrokes.
Run with:  python3 -m unittest test_human_pacing.py -v
"""

from __future__ import annotations

import http.client
import json
import math
import random
import statistics
import threading
import time
import unittest
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from unittest import mock

import autotyper
import server
from autotyper import (
    SHIFTED_SYMBOLS,
    VS_CODE_AUTOCLOSE_OPENERS,
    ConfigError,
    KeyCombo,
    PlanVerificationError,
    PressKey,
    Sleep,
    TypeChar,
    TyperConfig,
    TypingSession,
    action_cost,
    build_actions,
    build_plan,
    estimate_plan_seconds,
    plan_events,
    prepare_text,
    replay_actions,
    resolve_job_config,
    timing_for_wpm,
)
from backends import DryRunBackend
from human_pacing import (
    ADJACENT_KEYS,
    B_WORD,
    DEFAULTS,
    FIELDS,
    PRESET_ORDER,
    PRESETS,
    SCHEMA_VERSION,
    BaseTiming,
    MistakePlanner,
    PacingSettings,
    PacingValidationError,
    TimingModel,
    analyze_text,
    detect_content_type,
    detect_language,
    export_profile_document,
    key_transition_factor,
    parse_profile_document,
    resolve_pacing,
    schema_document,
    validate_profile_name,
    validate_values,
)


# ---------------------------------------------------------------------------
# Frozen copy of the original (pre-change) planner, from git commit 071d55d.
# Used to prove the Classic profile is unchanged.
# ---------------------------------------------------------------------------

def original_build_actions(lines: Sequence[str], config: TyperConfig) -> list:
    actions: list = []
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


# ---------------------------------------------------------------------------
# Sample inputs
# ---------------------------------------------------------------------------

SAMPLES: Dict[str, str] = {
    "cpp": (
        "#include <bits/stdc++.h>\nusing namespace std;\n\n"
        "/* symbols: ~!@#$%^&*()_+{}|:\"<>?-=[]\\;',./ */\n"
        "int main() {\n    int a = 5, b = 7;\n    std::vector<int> v = {1, 2, 3};\n"
        "    for (int i = 0; i < n; i++) {\n        for (int j = 0; j < i; ++j) {\n"
        "            v[i] %= (a + (b * (j - 1)));\n        }\n    }\n"
        "    cout << result << endl;\n    return 0;\n}\n"
    ),
    "python": (
        "def calculate_total(items, tax=0.08):\n"
        '    """Return the total.\n\n    Includes tax.\n    """\n'
        "    total = 0\n    for item in items:\n        if item.price > 0:\n"
        "            total += item.price * (1 + tax)  # running sum\n"
        "    return round(total, 2)\n\n\nclass Cart:\n    pass\n"
    ),
    "java": (
        "public class Main {\n    public static void main(String[] args) {\n"
        "        int[] xs = new int[]{3, 1, 2};\n        // sort\n"
        "        java.util.Arrays.sort(xs);\n"
        '        System.out.println("sorted: " + xs[0]);\n    }\n}\n'
    ),
    "javascript": (
        "const add = (a, b) => a + b;\n"
        "async function load(url) {\n  const res = await fetch(`${url}?q=1`);\n"
        "  if (res.status !== 200 && !res.ok) { throw new Error('bad'); }\n"
        "  return res.json();\n}\nexport default { add, load };\n"
    ),
    "typescript": (
        "interface User { id: number; name?: string }\n"
        "function greet(u: User): string {\n  return `Hi ${u.name ?? 'anon'}`;\n}\n"
    ),
    "sql": (
        "-- daily totals\nSELECT customer_id, SUM(amount) AS total\nFROM orders\n"
        "WHERE created_at >= '2024-01-01'\nGROUP BY customer_id\nORDER BY total DESC;\n"
    ),
    "english": (
        "The quick brown fox jumps over the lazy dog. Did it really? Yes, it did!\n\n"
        "Typing natural text, with commas, numbers like 42 and 3.14, and the "
        "occasional Capitalised Word, is different from typing code.\n"
    ),
    "blank_lines": "a\n\n\nb\n\n",
    "trailing_newlines": "x = 1\n\n\n",
    "tabs": "all:\n\techo hi\n\t\techo nested\n",
    "spaces": "   leading\n        deep\n\n  trailing   \n",
    "quotes": "s = 'single' + \"double\" + `back`\nq = \"esc \\\" quote\"\n",
    "triple_quotes": 'doc = """\nmulti\n"""\nraw = \'\'\'x\'\'\'\n',
    "comments": "// line\n/* block\n   comment */\n# hash\n-- sql\nx = 1 // tail\n",
    "special": "~!@#$%^&*()_+{}|:\"<>?-=[]\\;',./`\n",
    "repeated": "aaaa bbbb    cccc\n((((()))))\n====\n",
    "short": "x",
    "two": "ab",
    "unicode": "caf\u00e9 = '\u2018smart\u2019 \u201cquotes\u201d'\u00a0done\n\u4e2d\u6587\n",
    "nested_brackets": "f(g(h([{(1)}])), {'k': [x[i] for i in range(3)]})\n",
}

PACED_PROFILES = [p for p in PRESET_ORDER if p != "classic"]


def make_config(mode: str = "raw", wpm: float = 100.0, **kw: Any) -> TyperConfig:
    char_delay, key_dwell, shift_settle, symbol_delay, key_step_delay = timing_for_wpm(wpm)
    params = dict(
        mode=mode, char_delay=char_delay, key_dwell=key_dwell, shift_settle=shift_settle,
        symbol_delay=symbol_delay, key_step_delay=key_step_delay, countdown=0,
        backend="dryrun", wpm=wpm,
    )
    params.update(kw)
    return TyperConfig(**params)


def paced_config(profile: str = "natural_balanced", overrides: Optional[dict] = None,
                 mode: str = "raw", seed: int = 1, **kw: Any) -> TyperConfig:
    settings, _ = resolve_pacing(profile, overrides or {})
    return make_config(mode=mode, seed=seed, pacing=settings, **kw)


def key_actions(actions: Sequence[Any]) -> List[Any]:
    return [a for a in actions if not isinstance(a, Sleep)]


def all_numbers(actions: Sequence[Any]) -> List[float]:
    out = []
    for a in actions:
        if isinstance(a, Sleep):
            out.append(a.seconds)
        elif getattr(a, "dwell", None) is not None:
            out.append(a.dwell)
    return out


def expected_text(source: str, cfg: TyperConfig) -> str:
    lines, _ = prepare_text(source, normalize_ascii=cfg.normalize_ascii,
                            keep_tabs=cfg.keep_tabs, tab_size=cfg.tab_size)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# A small editor simulator with VS Code-like auto-indent and auto-close,
# used to check Smart mode helper sequences end to end.
# ---------------------------------------------------------------------------

class EditorSim:
    CLOSERS = {"(": ")", "[": "]", "{": "}", '"': '"', "'": "'", "`": "`"}

    def __init__(self, auto_indent: bool = True, auto_close: bool = True) -> None:
        self.lines: List[str] = [""]
        self.row = 0
        self.col = 0
        self.sel: Optional[Tuple[int, int]] = None  # (start_col, end_col) on current row
        self.auto_indent = auto_indent
        self.auto_close = auto_close

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def _line(self) -> str:
        return self.lines[self.row]

    def _insert(self, s: str) -> None:
        line = self._line()
        self.lines[self.row] = line[: self.col] + s + line[self.col:]
        self.col += len(s)

    def type_char(self, ch: str) -> None:
        self.sel = None
        self._insert(ch)
        if self.auto_close and ch in self.CLOSERS:
            line = self._line()
            self.lines[self.row] = line[: self.col] + self.CLOSERS[ch] + line[self.col:]

    def key(self, name: str) -> None:
        line = self._line()
        if name == "esc":
            self.sel = None
        elif name in ("enter", "return"):
            before, after = line[: self.col], line[self.col:]
            indent = ""
            if self.auto_indent:
                indent = before[: len(before) - len(before.lstrip(" "))]
                if before.rstrip().endswith((":", "{")):
                    indent += "    "
            self.lines[self.row] = before
            self.lines.insert(self.row + 1, indent + after)
            self.row += 1
            self.col = len(indent)
            self.sel = None
        elif name == "tab":
            self._insert("\t")
        elif name == "home":
            first = len(line) - len(line.lstrip(" \t"))
            self.col = 0 if self.col == first else first
            self.sel = None
        elif name == "delete":
            if self.sel is not None:
                a, b = self.sel
                self.lines[self.row] = line[:a] + line[b:]
                self.col = a
                self.sel = None
            elif self.col < len(line):
                self.lines[self.row] = line[: self.col] + line[self.col + 1:]
            elif self.row + 1 < len(self.lines):
                self.lines[self.row] = line + self.lines.pop(self.row + 1)
        elif name == "backspace":
            if self.col > 0:
                self.lines[self.row] = line[: self.col - 1] + line[self.col:]
                self.col -= 1
        else:
            raise AssertionError(f"unexpected key {name}")

    def combo(self, keys: Tuple[str, ...]) -> None:
        line = self._line()
        if keys in (("shift", "end"), ("cmd", "shift", "right")):
            self.sel = (self.col, len(line))
        elif keys == ("cmd", "left"):
            first = len(line) - len(line.lstrip(" \t"))
            self.col = 0 if self.col == first else first
            self.sel = None
        else:
            raise AssertionError(f"unexpected combo {keys}")

    def run(self, actions: Sequence[Any]) -> str:
        for a in actions:
            if isinstance(a, TypeChar):
                self.type_char(a.char)
            elif isinstance(a, PressKey):
                self.key(a.key)
            elif isinstance(a, KeyCombo):
                self.combo(a.keys)
        return self.text


# ---------------------------------------------------------------------------
# A. Regression: Classic profile is byte-for-byte the original planner
# ---------------------------------------------------------------------------

class TestClassicUnchanged(unittest.TestCase):
    def test_classic_plans_identical_to_original_including_timing(self) -> None:
        cases = 0
        for name, src in SAMPLES.items():
            for mode in ("raw", "vscode"):
                for remote in ("win", "mac"):
                    for seed in (None, 0, 7, 12345):
                        for natural in (True, False):
                            cfg = make_config(mode=mode, remote_os=remote, seed=seed,
                                              natural_pacing=natural,
                                              eof_strip_autoclose=(seed or 0) % 2 == 1,
                                              keep_tabs=name == "tabs")
                            lines, _ = prepare_text(src, keep_tabs=cfg.keep_tabs)
                            if seed is None:
                                cfg = make_config(mode=mode, remote_os=remote, seed=99,
                                                  natural_pacing=natural)
                            new = build_actions(lines, cfg)
                            old = original_build_actions(lines, cfg)
                            self.assertEqual(new, old, name)
                            self.assertEqual([getattr(a, "seconds", None) for a in new],
                                             [getattr(a, "seconds", None) for a in old], name)
                            cases += 1
        self.assertGreater(cases, 600)

    def test_legacy_payload_resolves_to_classic(self) -> None:
        job = resolve_job_config({"code": "x", "mode": "raw", "wpm": 90})
        self.assertIsNone(job.config.pacing)
        self.assertEqual(job.profile, "classic")
        # Final audit: every plan now gets a seed (Classic jitter was random
        # anyway; now it is reproducible), and replaying the seed gives the
        # same Classic plan.
        self.assertIsInstance(job.config.seed, int)
        again = resolve_job_config({"code": "x", "mode": "raw", "wpm": 90,
                                    "seed": job.config.seed})
        self.assertEqual(build_actions(["hello world"], job.config),
                         build_actions(["hello world"], again.config))
        self.assertEqual(all_numbers(build_actions(["hello world"], job.config)),
                         all_numbers(build_actions(["hello world"], again.config)))
        char_delay, key_dwell, *_ = timing_for_wpm(90)
        self.assertEqual(job.config.char_delay, char_delay)
        self.assertEqual(job.config.countdown, 10)
        self.assertEqual(job.config.newline_delay, 0.16)

    def test_classic_session_dwell_sampling_unchanged(self) -> None:
        # The session RNG draws one dwell per action, exactly as before.
        cfg = make_config(mode="raw", seed=5)
        session = TypingSession(cfg, backend=DryRunBackend())
        rng = random.Random(5)
        for _ in range(20):
            expected = max(0.002, cfg.key_dwell * rng.uniform(0.75, 1.35))
            self.assertEqual(session._sample_dwell(), expected)


# ---------------------------------------------------------------------------
# B. Output correctness
# ---------------------------------------------------------------------------

class TestOutputCorrectness(unittest.TestCase):
    def test_pacing_preserves_non_timing_action_sequence(self) -> None:
        for name, src in SAMPLES.items():
            for profile in PACED_PROFILES:
                for mode in ("raw", "vscode"):
                    for remote in ("win", "mac"):
                        cfg = paced_config(profile, {"mistakes_enabled": False}, mode=mode,
                                           remote_os=remote, eof_strip_autoclose=True,
                                           keep_tabs=name == "tabs", seed=len(name))
                        lines, _ = prepare_text(src, keep_tabs=cfg.keep_tabs)
                        paced = build_plan(lines, cfg).actions
                        classic = original_build_actions(lines, cfg)
                        self.assertEqual(key_actions(paced), key_actions(classic),
                                         f"{name}/{profile}/{mode}/{remote}")

    def test_raw_replay_matches_for_every_sample_and_profile(self) -> None:
        for name, src in SAMPLES.items():
            for profile in PACED_PROFILES:
                for mistakes in (False, True):
                    cfg = paced_config(profile, {"mistakes_enabled": mistakes,
                                                 "mistake_rate": 0.2},
                                       keep_tabs=name == "tabs", seed=3)
                    plan = build_plan(src, cfg)
                    self.assertEqual(replay_actions(plan.actions, "raw"),
                                     expected_text(src, cfg), f"{name}/{profile}/{mistakes}")

    def test_smart_mode_in_simulated_vscode_editor(self) -> None:
        for name, src in SAMPLES.items():
            if name == "tabs":
                continue
            for profile in ("classic",) + tuple(PACED_PROFILES):
                for remote in ("win", "mac"):
                    if profile == "classic":
                        cfg = make_config(mode="vscode", remote_os=remote, seed=1,
                                          eof_strip_autoclose=True)
                    else:
                        cfg = paced_config(profile, mode="vscode", remote_os=remote,
                                           eof_strip_autoclose=True)
                    plan = build_plan(src, cfg)
                    got = EditorSim(auto_indent=True, auto_close=True).run(plan.actions)
                    self.assertEqual(got, expected_text(src, cfg), f"{name}/{profile}/{remote}")

    def test_empty_and_large_inputs(self) -> None:
        cfg = paced_config()
        plan = build_plan("", cfg)
        self.assertEqual(plan.actions, [])
        self.assertEqual(plan.stats["estimated_seconds"], 0.0)
        big = (SAMPLES["cpp"] + SAMPLES["english"]) * 120
        cfg = paced_config(overrides={"mistakes_enabled": True, "mistake_rate": 0.05})
        plan = build_plan(big, cfg)
        self.assertGreater(len(big), 50_000)
        self.assertEqual(replay_actions(plan.actions), expected_text(big, cfg))

    def test_unicode_and_normalisation_kept(self) -> None:
        src = SAMPLES["unicode"]
        for normalize in (True, False):
            cfg = paced_config(normalize_ascii=normalize,
                               overrides={"mistakes_enabled": True, "mistake_rate": 0.2})
            plan = build_plan(src, cfg)
            self.assertEqual(replay_actions(plan.actions), expected_text(src, cfg))
            self.assertEqual(len(plan.warnings), 1)  # non-ASCII warning still raised

    def test_source_text_is_never_modified(self) -> None:
        src = SAMPLES["python"]
        before = str(src)
        ctx = analyze_text(src)
        self.assertEqual(ctx.text, src)
        self.assertEqual(src, before)
        for lst in (ctx.kind, ctx.tpos, ctx.tlen, ctx.rep, ctx.depth, ctx.boundary, ctx.cpause):
            self.assertEqual(len(lst), len(src))

    def test_verification_rejects_a_corrupted_plan(self) -> None:
        bad = [TypeChar("a"), PressKey("backspace", note="fix")]
        with self.assertRaises(PlanVerificationError):
            replay_actions(bad)
        with self.assertRaises(PlanVerificationError):
            replay_actions([TypeChar("a"), PressKey("enter"), PressKey("backspace")])
        with self.assertRaises(PlanVerificationError):
            replay_actions([PressKey("home")], "raw")


def _random_text(rng: random.Random) -> str:
    fragments = list(SAMPLES.values()) + [
        "for (int i = 0; i < n; i++) {\n    sum += a[i];\n}\n",
        "if (condition) {\n    run();\n} else {\n    stop();\n}\n",
        "while (x --> 0) { y <<= 1; }\n",
        "def f(x):\n    return x ** 2 // 3\n",
        "SELECT * FROM table_name;\n",
        "Hello, world. How are you?\n",
        "\t\tmixed \t tabs\n",
        "    \n", "\n", " ", "''", '""""""', "{}", "a", "Zz", "1234567890",
        "naive caf\u00e9 \u2014 r\u00e9sum\u00e9\n",
    ]
    parts = [rng.choice(fragments) for _ in range(rng.randint(1, 6))]
    if rng.random() < 0.3:
        alphabet = "abcdefghijklmnopqrstuvwxyzABC0123456789 \n\t(){}[];:'\"<>=+-*/_.,!?#"
        parts.append("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 120))))
    text = "".join(parts)
    if rng.random() < 0.2:
        text = text.replace("\n", "\r\n")
    return text


def _random_overrides(rng: random.Random, profile: str = "custom") -> Dict[str, Any]:
    base = resolve_pacing(profile)[0].to_dict()
    out: Dict[str, Any] = {}
    for spec in FIELDS:
        if rng.random() > 0.35:
            continue
        if spec.kind == "bool":
            out[spec.name] = rng.random() < 0.5
        elif spec.kind == "enum":
            out[spec.name] = rng.choice(spec.choices)
        elif spec.kind == "int":
            out[spec.name] = rng.randint(int(spec.minimum), int(min(spec.maximum, spec.minimum + 50)))
        else:
            out[spec.name] = rng.uniform(spec.minimum, spec.maximum)
    # Repair ordering constraints so the case is valid.
    for lo, hi in (("min_delay_ms", "max_delay_ms"), ("burst_min_chars", "burst_max_chars"),
                   ("burst_pause_min_ms", "burst_pause_max_ms"),
                   ("thinking_min_ms", "thinking_max_ms"),
                   ("recognition_min_ms", "recognition_max_ms"),
                   ("dwell_min_ms", "dwell_max_ms")):
        a = out.get(lo, base[lo])
        b = out.get(hi, base[hi])
        if a > b:
            out[lo], out[hi] = b, a
    out["max_pause_ms"] = 60000.0
    out["speed_min"] = min(out.get("speed_min", base["speed_min"]), 1.0)
    out["speed_max"] = max(out.get("speed_max", base["speed_max"]), 1.0)
    dm = out.get("dwell_mean_ms", 0.0)
    if dm and not (out.get("dwell_min_ms", base["dwell_min_ms"]) <= dm
                   <= out.get("dwell_max_ms", base["dwell_max_ms"])):
        out["dwell_mean_ms"] = 0.0
    if out.get("mistakes_enabled"):
        out["typo_substitution"] = True
    return out


RANDOM_CASES = 1200


class TestRandomisedCorrectness(unittest.TestCase):
    """>= 1000 deterministic random cases across seeds, inputs and settings."""

    def test_randomised_plans_reproduce_input_exactly(self) -> None:
        rng = random.Random(20261229)
        failures: List[str] = []
        stats = {"cases": 0, "raw": 0, "vscode": 0, "with_mistakes": 0, "corrections": 0}
        for case in range(RANDOM_CASES):
            text = _random_text(rng)
            profile = rng.choice(PACED_PROFILES)
            overrides = _random_overrides(rng, profile)
            mode = "raw" if rng.random() < 0.6 else "vscode"
            if mode == "raw" and rng.random() < 0.5:
                overrides["mistakes_enabled"] = True
                overrides["typo_substitution"] = True
                overrides["mistake_rate"] = rng.uniform(0.0, 0.2)
            payload = {
                "code": text, "mode": mode, "wpm": rng.choice([20, 60, 95, 140, 250, 600, 2000]),
                "typing_profile": profile, "pacing": overrides, "seed": rng.randrange(10 ** 9),
                "remote_os": rng.choice(["win", "mac"]), "keep_tabs": rng.random() < 0.3,
                "eof_strip_autoclose": rng.random() < 0.5, "backend": "dryrun",
                "normalize_ascii": rng.random() < 0.8,
            }
            try:
                job = resolve_job_config(payload)
                plan = build_plan(text, job.config)
                cfg = job.config
                want = expected_text(text, cfg)
                if mode == "raw":
                    got = replay_actions(plan.actions, "raw")
                else:
                    sim = EditorSim(auto_indent=cfg.clear_auto_indent,
                                    auto_close=cfg.eof_strip_autoclose)
                    got = sim.run(plan.actions)
                if got != want:
                    failures.append(f"case {case}: output mismatch")
                nums = all_numbers(plan.actions)
                if any((not math.isfinite(x)) or x < 0 for x in nums):
                    failures.append(f"case {case}: invalid timing value")
                if not cfg.pacing.mistakes_enabled:
                    lines, _ = prepare_text(text, normalize_ascii=cfg.normalize_ascii,
                                            keep_tabs=cfg.keep_tabs, tab_size=cfg.tab_size)
                    if key_actions(plan.actions) != key_actions(original_build_actions(lines, cfg)):
                        failures.append(f"case {case}: key sequence differs from classic")
                stats["cases"] += 1
                stats[mode] += 1
                if cfg.pacing.mistakes_enabled:
                    stats["with_mistakes"] += 1
                stats["corrections"] += plan.stats["corrections"]
            except Exception as exc:  # pragma: no cover - reported below
                failures.append(f"case {case}: {type(exc).__name__}: {exc}")
        print(f"\n[randomised] {stats} failures={len(failures)}")
        for line in failures[:20]:
            print("   ", line)
        self.assertEqual(failures, [])
        self.assertGreaterEqual(stats["cases"], 1000)
        self.assertGreater(stats["corrections"], 100)


# ---------------------------------------------------------------------------
# Mistakes
# ---------------------------------------------------------------------------

class TestMistakes(unittest.TestCase):
    def _plan(self, text: str, **over: Any):
        seed = over.pop("seed", 11)
        o = {"mistakes_enabled": True, "mistake_rate": 0.2}
        o.update(over)
        return build_plan(text, paced_config(overrides=o, seed=seed))

    def test_mistakes_off_by_default_everywhere(self) -> None:
        self.assertFalse(DEFAULTS["mistakes_enabled"])
        for pid in PACED_PROFILES:
            settings, _ = resolve_pacing(pid)
            self.assertFalse(settings.mistakes_enabled, pid)

    def test_each_kind_corrects_exactly(self) -> None:
        text = "vector algorithm international programming " * 40
        for kind in ("typo_substitution", "typo_repetition", "typo_transposition"):
            over = {"typo_substitution": False, "typo_repetition": False,
                    "typo_transposition": False, kind: True}
            for immediate in (0.0, 1.0):
                plan = self._plan(text, immediate_correction=immediate, **over)
                self.assertGreater(plan.stats["corrections"], 5, kind)
                self.assertEqual(replay_actions(plan.actions), text)

    def test_vector_example(self) -> None:
        # Find a seed where 'vector' gets a delayed substitution and check its shape.
        for seed in range(400):
            plan = self._plan("vector", seed=seed, mistake_rate=0.2, immediate_correction=0.0,
                              typo_repetition=False, typo_transposition=False)
            keys = key_actions(plan.actions)
            typed = "".join(a.char for a in keys if isinstance(a, TypeChar))
            n_bs = sum(1 for a in keys if isinstance(a, PressKey) and a.key == "backspace")
            if n_bs >= 2:
                break
        self.assertGreaterEqual(n_bs, 2)
        self.assertNotEqual(typed[: len("vector")], "vector")
        self.assertEqual(replay_actions(plan.actions), "vector")

    def test_backspaces_never_exceed_sequence_or_cross_lines(self) -> None:
        text = SAMPLES["cpp"] + SAMPLES["english"] + SAMPLES["python"]
        for seed in range(60):
            cfg = paced_config(overrides={"mistakes_enabled": True, "mistake_rate": 0.2},
                               seed=seed)
            plan = build_plan(text, cfg)
            # replay_actions raises if a backspace removes a non-typo char or a newline
            self.assertEqual(replay_actions(plan.actions), expected_text(text, cfg))
            pending = 0
            for a in key_actions(plan.actions):
                if isinstance(a, TypeChar) and a.note == "typo":
                    pending += 1
                elif isinstance(a, PressKey) and a.key == "backspace":
                    self.assertGreater(pending, 0)
                    pending -= 1
                elif isinstance(a, PressKey) and a.key == "enter":
                    self.assertEqual(pending, 0)
                elif isinstance(a, TypeChar) and a.note == "":
                    self.assertEqual(pending, 0)

    def test_unsafe_positions_never_get_mistakes(self) -> None:
        text = SAMPLES["special"] + SAMPLES["quotes"] + "    indent\n\t\ttab\n"
        planner_settings, _ = resolve_pacing("custom", {"mistakes_enabled": True,
                                                        "mistake_rate": 0.2})
        ctx = analyze_text(text)
        mp = MistakePlanner(planner_settings, ctx, seed=1)
        for pos, ch in enumerate(text):
            if not (ch.isascii() and ch.isalnum()):
                self.assertFalse(mp.eligible(pos), repr(ch))
            if pos > 0 and not text[pos - 1].isalnum():
                self.assertFalse(mp.eligible(pos))

    def test_mistakes_disabled_in_smart_mode(self) -> None:
        job = resolve_job_config({"code": "x", "mode": "vscode", "typing_profile": "custom",
                                  "pacing": {"mistakes_enabled": True}})
        self.assertFalse(job.config.pacing.mistakes_enabled)
        self.assertTrue(any("Raw mode" in w for w in job.warnings))
        cfg = paced_config(overrides={"mistakes_enabled": True, "mistake_rate": 0.2},
                           mode="vscode")  # bypassing the resolver
        plan = build_plan("vector vector vector", cfg)
        self.assertEqual(plan.stats["corrections"], 0)

    def test_adjacent_keys_are_plain_alnum(self) -> None:
        for k, near in ADJACENT_KEYS.items():
            self.assertTrue(near)
            for n in near:
                self.assertTrue(n.isalnum(), (k, n))


# ---------------------------------------------------------------------------
# C. Timing
# ---------------------------------------------------------------------------

def _model(text: str, overrides: Optional[dict] = None, seed: int = 1, wpm: float = 100,
           content: Optional[str] = None) -> TimingModel:
    over = dict(overrides or {})
    if content:
        over["content_type"] = content
    settings, _ = resolve_pacing("custom", over)
    cd, dwell, *_ = timing_for_wpm(wpm)
    base = BaseTiming(cd, dwell, 0.16, 0.005)
    return TimingModel(settings, base, analyze_text(text, settings.content_type), seed)


def _gaps(model: TimingModel) -> list:
    return [model.gap_before(i) for i in range(len(model.ctx.text))][1:]


ONLY_VARIATION = {"burst_enabled": False, "thinking_enabled": False, "drift_enabled": False,
                  "code_context_enabled": False, "prose_context_enabled": False,
                  "keyboard_enabled": False}


def lag1(xs: Sequence[float]) -> float:
    m = statistics.fmean(xs)
    num = sum((a - m) * (b - m) for a, b in zip(xs, xs[1:]))
    den = sum((a - m) ** 2 for a in xs)
    return num / den if den else 0.0


class TestTiming(unittest.TestCase):
    TEXT = (SAMPLES["cpp"] + SAMPLES["english"]) * 6

    def test_values_finite_positive_and_bounded(self) -> None:
        for pid in PACED_PROFILES:
            for seed in range(5):
                over = {"min_delay_ms": 12.0, "max_delay_ms": 400.0}
                m = _model(self.TEXT, dict(resolve_pacing(pid)[0].to_dict(), **over), seed)
                for g in _gaps(m):
                    self.assertTrue(math.isfinite(g.total) and g.total >= 0)
                    self.assertGreaterEqual(g.interval, 0.012 - 1e-12)
                    self.assertLessEqual(g.interval, 0.400 + 1e-12)
                    self.assertLessEqual(g.pause, m.max_pause + 1e-12)
                for ch in "aA(;\n":
                    d = m.dwell(ch)
                    self.assertTrue(m.dwell_lo - 1e-12 <= d <= m.dwell_hi + 1e-12)

    def test_seed_reproducibility_and_variation(self) -> None:
        cfg1 = paced_config(seed=42)
        a = build_plan(self.TEXT, cfg1).actions
        b = build_plan(self.TEXT, cfg1).actions
        self.assertEqual(all_numbers(a), all_numbers(b))
        c = build_plan(self.TEXT, paced_config(seed=43)).actions
        diffs = sum(1 for x, y in zip(all_numbers(a), all_numbers(c)) if abs(x - y) > 1e-9)
        self.assertGreater(diffs, len(all_numbers(a)) * 0.5)

    def test_disabled_feature_equals_zero_strength_feature(self) -> None:
        pairs = [
            ({"thinking_enabled": False}, {"thinking_frequency": 0.0}),
            ({"burst_enabled": False}, {"burst_speed": 1.0, "burst_pause_min_ms": 0.0,
                                        "burst_pause_max_ms": 0.0}),
            ({"keyboard_enabled": False}, {"keyboard_strength": 0.0}),
            ({"variation_enabled": False}, {"timing_variation": 0.0}),
            ({"mistakes_enabled": False}, {"mistakes_enabled": True, "mistake_rate": 0.0}),
        ]
        for off, zero in pairs:
            x = build_plan(self.TEXT, paced_config(overrides=off, seed=9)).actions
            y = build_plan(self.TEXT, paced_config(overrides=zero, seed=9)).actions
            self.assertEqual(all_numbers(x), all_numbers(y), off)

    def test_feature_streams_are_independent(self) -> None:
        # Turning thinking off must not change the random variation stream.
        a = _model(self.TEXT, dict(ONLY_VARIATION, thinking_enabled=True), seed=3)
        b = _model(self.TEXT, dict(ONLY_VARIATION), seed=3)
        ga, gb = _gaps(a), _gaps(b)
        self.assertEqual([g.interval for g in ga], [g.interval for g in gb])
        self.assertGreater(sum(1 for g in ga if g.think), 0)

    def test_master_switch_gives_constant_intervals(self) -> None:
        m = _model(self.TEXT, {"enabled": False})
        gaps = _gaps(m)
        self.assertEqual({round(g.interval, 12) for g in gaps}, {round(m.base.char_delay, 12)})
        self.assertTrue(all(g.pause == 0 for g in gaps))

    def test_bursts_change_local_speed_but_not_average(self) -> None:
        text = "abcdefghij klmnopqrst " * 200
        base = dict(ONLY_VARIATION, timing_variation=0.0)
        off = [g.interval for g in _gaps(_model(text, base))]
        m = _model(text, dict(base, burst_enabled=True, burst_speed=2.0, burst_ramp_chars=3,
                              burst_word_boundaries=False))
        gaps = _gaps(m)
        on = [g.interval for g in gaps]
        self.assertEqual(len(set(round(x, 9) for x in off)), 1)  # constant without bursts
        # Inside a burst the core is much faster than the edges ...
        self.assertGreater(max(on) / min(on), 1.8)
        # ... the average active speed is preserved (burst ends extended at most 8 chars) ...
        self.assertAlmostEqual(statistics.fmean(on) / statistics.fmean(off), 1.0, delta=0.06)
        # ... and recovery pauses add time between bursts.
        self.assertGreater(sum(1 for g in gaps if g.recovery > 0), 50)

    def test_burst_lengths_vary_and_respect_bounds(self) -> None:
        m = _model("word " * 2000, dict(ONLY_VARIATION, burst_enabled=True,
                                         burst_min_chars=5, burst_max_chars=15,
                                         burst_word_boundaries=False))
        _gaps(m)
        lengths = m.burst_lengths
        self.assertGreater(len(set(lengths)), 5)
        self.assertTrue(all(5 <= n <= 15 for n in lengths))

    def test_thinking_pauses_only_at_boundaries(self) -> None:
        text = self.TEXT * 3
        m = _model(text, {"thinking_frequency": 1.0, "thinking_min_gap_chars": 0,
                          "thinking_context": 0.0})
        gaps = _gaps(m)
        n_think = 0
        for pos, g in enumerate(gaps, start=1):
            if g.think:
                n_think += 1
                self.assertGreaterEqual(m.ctx.boundary[pos], B_WORD)
                self.assertFalse(text[pos - 1].isalnum() and text[pos].isalnum(),
                                 f"mid-word pause at {pos}")
        self.assertGreater(n_think, 50)

    def test_thinking_prefers_strong_boundaries(self) -> None:
        text = (SAMPLES["python"] + SAMPLES["cpp"]) * 20
        m = _model(text, {"thinking_frequency": 0.5, "thinking_min_gap_chars": 0,
                          "thinking_context": 1.0}, seed=5)
        gaps = _gaps(m)
        strong = sum(1 for p, g in enumerate(gaps, 1) if g.think and m.ctx.boundary[p] >= 3)
        weak = sum(1 for p, g in enumerate(gaps, 1) if g.think and m.ctx.boundary[p] == 1)
        n_strong = sum(1 for b in m.ctx.boundary if b >= 3)
        n_weak = sum(1 for b in m.ctx.boundary if b == 1)
        self.assertGreater(strong / n_strong, 4 * weak / max(1, n_weak))

    def test_correlation_parameter_controls_lag1(self) -> None:
        text = "a" * 6000
        lo = _gaps(_model(text, dict(ONLY_VARIATION, timing_correlation=0.0)))
        hi = _gaps(_model(text, dict(ONLY_VARIATION, timing_correlation=0.9)))
        r_lo = lag1([math.log(g.interval) for g in lo])
        r_hi = lag1([math.log(g.interval) for g in hi])
        self.assertLess(abs(r_lo), 0.08)
        self.assertGreater(r_hi, 0.8)

    def test_distribution_is_positively_skewed(self) -> None:
        m = _model("a" * 8000, dict(ONLY_VARIATION, timing_variation=0.4,
                                     timing_correlation=0.0))
        xs = [g.interval for g in _gaps(m)]
        mean, med = statistics.fmean(xs), statistics.median(xs)
        self.assertGreater(mean, med)  # right-skewed
        self.assertAlmostEqual(mean / m.base.char_delay, 1.0, delta=0.05)  # mean-preserving
        self.assertLess(max(xs) / m.base.char_delay, math.exp(0.4 * 2.5))  # clipped tail

    def test_drift_bounded_and_not_periodic(self) -> None:
        m = _model("abc " * 5000, {"drift_amount": 0.5, "slow_period_rate": 20.0,
                                   "fatigue_per_1000": 0.3, "fatigue_max": 0.6,
                                   "speed_min": 0.7, "speed_max": 1.2})
        speeds = []
        for i in range(len(m.ctx.text)):
            speeds.append(m._drift_speed())
            m.n_keys += 1
        self.assertGreaterEqual(min(speeds), 0.7 - 1e-12)
        self.assertLessEqual(max(speeds), 1.2 + 1e-12)
        s2 = _model("abc " * 5000, {"drift_amount": 0.5}, seed=2)
        self.assertNotEqual(speeds[:500], [s2._drift_speed() for _ in range(500)])

    def test_warmup_starts_slow(self) -> None:
        m = _model("a" * 2000, dict(ONLY_VARIATION, timing_variation=0.0, drift_enabled=True,
                                    drift_amount=0.0, slow_period_rate=0.0,
                                    fatigue_per_1000=0.0, warmup_chars=100,
                                    warmup_start_speed=0.5, speed_min=0.4))
        gaps = _gaps(m)
        self.assertGreater(gaps[0].interval, gaps[-1].interval * 1.8)

    def test_code_context_effects(self) -> None:
        text = "return value; value = value + 42;"
        m = _model(text, dict(ONLY_VARIATION, timing_variation=0.0, code_context_enabled=True,
                              keyword_speed=2.0, number_slowdown=2.0), content="code")
        gaps = _gaps(m)
        interval = {pos: g.interval for pos, g in enumerate(gaps, 1)}
        kw = statistics.fmean(interval[p] for p in range(1, 6))       # 'eturn'
        num = statistics.fmean(interval[p] for p in (30, 31))          # '42'
        self.assertLess(kw * 3, num)

    def test_multichar_operator_continuation_is_fluent(self) -> None:
        text = "a == b;"
        m = _model(text, dict(ONLY_VARIATION, timing_variation=0.0, code_context_enabled=True),
                   content="code")
        gaps = _gaps(m)
        self.assertLess(gaps[2].interval, gaps[1].interval)  # second '=' faster than first

    def test_prose_pauses_at_punctuation(self) -> None:
        text = "Hello there, friend. How are you today?\n\nNew paragraph here."
        m = _model(text, dict(ONLY_VARIATION, prose_context_enabled=True), content="prose")
        gaps = _gaps(m)
        by_pos = {p: g.pause for p, g in enumerate(gaps, 1)}
        self.assertGreater(by_pos[text.index("friend")], by_pos[text.index("there")])
        self.assertGreater(by_pos[text.index("How")], by_pos[text.index("friend")])
        self.assertGreater(by_pos[text.index("New")], by_pos[text.index("How")])

    def test_keyboard_model_directions(self) -> None:
        self.assertGreater(key_transition_factor("f", "r"), key_transition_factor("f", "j"))
        self.assertLess(key_transition_factor("t", "h"), key_transition_factor("t", "g"))
        self.assertGreater(key_transition_factor("a", "A"), key_transition_factor("a", "s"))

    def test_wpm_estimates_consistent(self) -> None:
        for pid in PACED_PROFILES:
            cfg = paced_config(pid, seed=4)
            plan = build_plan(self.TEXT, cfg)
            st = plan.stats
            self.assertAlmostEqual(st["estimated_seconds"],
                                   sum(action_cost(a, cfg) for a in plan.actions))
            chars = len(expected_text(self.TEXT, cfg))
            self.assertAlmostEqual(st["effective_wpm"],
                                   chars / 5 / (st["estimated_seconds"] / 60), places=6)
            self.assertLessEqual(st["effective_wpm"], st["active_wpm"] + 1e-9)
            events, truncated = plan_events(plan.actions, cfg)
            self.assertFalse(truncated)
            self.assertAlmostEqual(sum(e[0] for e in events) / 1000.0, st["estimated_seconds"],
                                   delta=0.001 * len(events) + 0.01)

    def test_overall_wpm_mode_hits_target(self) -> None:
        for target in (40, 80, 120):
            cfg = paced_config(overrides={"wpm_mode": "overall"}, wpm=target, seed=2)
            plan = build_plan(self.TEXT, cfg)
            self.assertTrue(plan.stats["target_reachable"])
            self.assertAlmostEqual(plan.stats["effective_wpm"], target, delta=target * 0.01)
            self.assertGreater(plan.stats["rate_scale"], 1.0)  # pauses are compensated
            self.assertEqual(replay_actions(plan.actions), expected_text(self.TEXT, cfg))

    def test_overall_wpm_mode_reports_impossible_target(self) -> None:
        cfg = paced_config("thinking_coding", {"wpm_mode": "overall"}, wpm=1500)
        plan = build_plan(self.TEXT, cfg)
        self.assertFalse(plan.stats["target_reachable"])
        self.assertTrue(any("not reachable" in w for w in plan.warnings))
        self.assertLess(plan.stats["effective_wpm"], 1500)
        # Safety floor respected even when the target is impossible.
        for a in plan.actions:
            if isinstance(a, Sleep):
                self.assertGreaterEqual(a.seconds, 0.001)

    def test_newline_settle_never_below_configured_delay(self) -> None:
        m = _model("a\nb", {"newline_variation": 1.0})
        for _ in range(200):
            self.assertGreaterEqual(m.newline_settle(), 0.16)

    def test_planned_dwell_used_by_session(self) -> None:
        cfg = paced_config(seed=1)
        plan = build_plan("Hello", cfg)

        class Rec(DryRunBackend):
            def type_char(self, char, dwell_s, shift_settle_s):
                self.events.append((char, dwell_s))

        backend = Rec()
        TypingSession(cfg, backend=backend).run_plan(plan, enable_hotkeys=False)
        planned = [(a.char, a.dwell) for a in plan.actions if isinstance(a, TypeChar)]
        self.assertEqual(backend.events, planned)


class TestEverySettingMatters(unittest.TestCase):
    """Guards against settings that are exposed in the UI but ignored by the engine."""

    PAIRS = (("min_delay_ms", "max_delay_ms"), ("burst_min_chars", "burst_max_chars"),
             ("burst_pause_min_ms", "burst_pause_max_ms"), ("thinking_min_ms", "thinking_max_ms"),
             ("recognition_min_ms", "recognition_max_ms"), ("dwell_min_ms", "dwell_max_ms"))
    SPECIAL = {
        "speed_min": {"speed_min": 1.0},
        "max_pause_ms": {"max_pause_ms": 500.0, "thinking_max_ms": 500.0,
                         "thinking_min_ms": 100.0, "recognition_max_ms": 500.0},
        "dwell_mean_ms": {"dwell_mean_ms": 30.0},
        "mistakes_enabled": {"mistakes_enabled": False},
    }

    def _signature(self, text: str, over: dict, content: str) -> tuple:
        o = {"mistakes_enabled": True, "mistake_rate": 0.1, "max_pause_ms": 60000.0,
             "content_type": content}
        o.update(over)
        plan = build_plan(text, paced_config(overrides=o, seed=5, wpm=90))
        return tuple(round(x, 9) for x in all_numbers(plan.actions)), len(plan.actions)

    def test_each_setting_changes_the_plan(self) -> None:
        texts = (((SAMPLES["cpp"] + SAMPLES["python"]) * 6, "code"),
                 (SAMPLES["english"] * 20, "prose"), (SAMPLES["english"] * 20, "generic"))
        baselines = {c: self._signature(t, {}, c) for t, c in texts}
        ignored = []
        for f in FIELDS:
            if f.name in self.SPECIAL:
                over = dict(self.SPECIAL[f.name])
            else:
                if f.kind == "bool":
                    alt = not DEFAULTS[f.name]
                elif f.kind == "enum":
                    alt = [c for c in f.choices if c != DEFAULTS[f.name]][-1]
                else:
                    alt = f.minimum if DEFAULTS[f.name] != f.minimum else f.maximum
                    alt = int(alt) if f.kind == "int" else alt
                over = {f.name: alt}
                for lo, hi in self.PAIRS:
                    if f.name == lo:
                        over[hi] = max(alt, DEFAULTS[hi])
                    if f.name == hi:
                        over[lo] = min(alt, DEFAULTS[lo])
            if not any(self._signature(t, over, c) != baselines[c] for t, c in texts):
                ignored.append(f.name)
        self.assertEqual(ignored, [])


# ---------------------------------------------------------------------------
# Content detection and analysis
# ---------------------------------------------------------------------------

class TestAnalysis(unittest.TestCase):
    def test_detect_content_type(self) -> None:
        for name in ("cpp", "python", "java", "javascript", "sql", "typescript"):
            self.assertEqual(detect_content_type(SAMPLES[name]), "code", name)
        self.assertEqual(detect_content_type(SAMPLES["english"]), "prose")
        self.assertEqual(detect_content_type(""), "generic")
        self.assertEqual(detect_content_type("1 2 3\n4 5 6"), "generic")

    def test_detect_language(self) -> None:
        self.assertEqual(detect_language(SAMPLES["python"]), "python")
        self.assertEqual(detect_language(SAMPLES["sql"]), "sql")
        self.assertEqual(detect_language(SAMPLES["cpp"]), "c_like")

    def test_token_kinds(self) -> None:
        from human_pacing import K_FUNC, K_IDENT, K_KEYWORD, K_NUMBER, K_OP, K_TEXT
        text = "for (int i = 0; i < n; i++) foo(x); // note"
        ctx = analyze_text(text, "code")
        self.assertEqual(ctx.kind[0], K_KEYWORD)
        self.assertEqual(ctx.kind[text.index("0")], K_NUMBER)
        self.assertEqual(ctx.kind[text.index("++")], K_OP)
        self.assertEqual(ctx.kind[text.index("foo")], K_FUNC)
        self.assertEqual(ctx.kind[text.index("note")], K_TEXT)
        i2 = text.index("i <")
        self.assertEqual(ctx.kind[i2], K_IDENT)
        self.assertGreater(ctx.rep[i2], 0)  # repeated identifier

    def test_line_boundaries(self) -> None:
        text = "int x = 1;\n\nint main() {\n    return 0;\n}\nfoo();\n"
        ctx = analyze_text(text, "code")
        self.assertEqual(ctx.boundary[text.index("int main")], 5)
        self.assertEqual(ctx.boundary[text.index("foo")], 5)  # after a closed block
        self.assertEqual(ctx.boundary[text.index("    return")], 3)


# ---------------------------------------------------------------------------
# Validation, profiles, schema
# ---------------------------------------------------------------------------

class TestValidation(unittest.TestCase):
    def assertInvalid(self, payload: dict, fragment: str) -> None:
        with self.assertRaises(ConfigError) as cm:
            resolve_job_config(payload)
        self.assertTrue(any(fragment in e for e in cm.exception.errors),
                        f"{fragment!r} not in {cm.exception.errors}")

    def test_invalid_values(self) -> None:
        base = {"code": "x", "typing_profile": "natural_balanced"}
        cases = [
            ({"wpm": float("nan")}, "finite"),
            ({"wpm": float("inf")}, "finite"),
            ({"wpm": "fast"}, "number"),
            ({"wpm": 0}, "between 1 and 2000"),
            ({"wpm": 5000}, "between 1 and 2000"),
            ({"newline_delay": -1}, "newline_delay"),
            ({"tab_size": 2.5}, "whole number"),
            ({"mode": "word"}, "'mode'"),
            ({"remote_os": 3}, "'remote_os'"),
            ({"keep_tabs": "maybe"}, "true or false"),
            ({"seed": -1}, "seed"),
            ({"typing_profile": "nope"}, "typing_profile"),
            ({"typing_profile": 5}, "typing_profile"),
            ({"pacing": []}, "JSON object"),
            ({"pacing": {"mistake_rate": 2}}, "mistake_rate"),
            ({"pacing": {"timing_variation": -0.1}}, "timing_variation"),
            ({"pacing": {"thinking_min_ms": 5000, "thinking_max_ms": 1000}}, "must not exceed"),
            ({"pacing": {"burst_min_chars": 30, "burst_max_chars": 10}}, "must not exceed"),
            ({"pacing": {"thinking_max_ms": 60000}}, "max_pause_ms"),
            ({"pacing": {"content_type": "poetry"}}, "content_type"),
            ({"pacing": {"enabled": "sure"}}, "true or false"),
            ({"pacing": {"strength": True}}, "number"),
            ({"pacing": {"bogus": 1}}, "Unknown"),
            ({"pacing": {"max_delay_ms": 1e309}}, "finite"),
            ({"pacing": {"mistakes_enabled": True, "typo_substitution": False,
                         "typo_repetition": False, "typo_transposition": False}}, "every"),
        ]
        for extra, fragment in cases:
            payload = dict(base)
            payload.update(extra)
            self.assertInvalid(payload, fragment)

    def test_lenient_bool_and_number_strings(self) -> None:
        job = resolve_job_config({"code": "x", "keep_tabs": "false", "wpm": "80",
                                  "countdown": -3})
        self.assertFalse(job.config.keep_tabs)
        self.assertEqual(job.config.wpm, 80.0)
        self.assertEqual(job.config.countdown, 0)

    def test_every_preset_is_valid_and_distinct(self) -> None:
        seen = set()
        for pid in PACED_PROFILES:
            settings, warnings = resolve_pacing(pid)
            self.assertEqual(warnings, [])
            key = tuple(sorted(settings.to_dict().items()))
            if pid != "custom":
                self.assertNotIn(key, seen, pid)
            seen.add(key)
        self.assertEqual(resolve_pacing("classic"), (None, []))
        self.assertEqual(len(PRESETS), 9)

    def test_schema_document(self) -> None:
        doc = schema_document()
        self.assertEqual(doc["schema_version"], SCHEMA_VERSION)
        names = {f["name"] for f in doc["fields"]}
        self.assertEqual(names, set(DEFAULTS))
        for f in doc["fields"]:
            self.assertTrue(f["label"])
            if f["kind"] in ("int", "float"):
                self.assertLess(f["min"], f["max"])
                self.assertTrue(f["min"] <= f["default"] <= f["max"], f["name"])
            if "depends_on" in f:
                self.assertIn(f["depends_on"], names)
        json.dumps(doc)

    def test_profile_documents(self) -> None:
        settings, _ = resolve_pacing("fast_programmer")
        doc = export_profile_document("My fast one", settings, "fast_programmer")
        parsed = parse_profile_document(json.loads(json.dumps(doc)))
        self.assertEqual(parsed["settings"], settings.to_dict())
        self.assertEqual(parsed["name"], "My fast one")
        self.assertEqual(set(doc), {"format", "schema_version", "name", "base_preset",
                                    "settings"})  # never the user's text
        self.assertEqual(set(doc["settings"]), set(DEFAULTS))
        with self.assertRaises(PacingValidationError):
            parse_profile_document({"format": "other-app", "settings": {}})
        with self.assertRaises(PacingValidationError):
            parse_profile_document({"format": "code-autotyper-profile", "schema_version": 99,
                                    "settings": {}})
        with self.assertRaises(PacingValidationError):
            parse_profile_document([1, 2])
        with self.assertRaises(PacingValidationError):
            parse_profile_document({"format": "code-autotyper-profile", "name": "x",
                                    "settings": {"mistake_rate": "lots"}})
        lenient = parse_profile_document({"format": "code-autotyper-profile", "name": "x",
                                          "settings": {"future_setting": 1}})
        self.assertTrue(lenient["warnings"])

    def test_profile_names(self) -> None:
        self.assertEqual(validate_profile_name("  Mine  "), "Mine")
        for bad in ("", "   ", "x" * 61, "bad\nname", 5, None):
            with self.assertRaises(PacingValidationError):
                validate_profile_name(bad)

    def test_settings_immutable_and_hashable(self) -> None:
        settings, _ = resolve_pacing("natural_balanced")
        with self.assertRaises(AttributeError):
            settings.strength = 2
        hash(paced_config())
        self.assertEqual(settings.replace(strength=0.5).strength, 0.5)
        with self.assertRaises(PacingValidationError):
            settings.replace(strength=99)


# ---------------------------------------------------------------------------
# D. Session control with a fake clock
# ---------------------------------------------------------------------------

class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self._events: List[Tuple[float, Callable[[], None]]] = []
        self.session: Optional[TypingSession] = None

    def at(self, t: float, fn: Callable[[], None]) -> None:
        self._events.append((t, fn))
        self._events.sort(key=lambda e: e[0])

    def time(self) -> float:
        return self.now

    def wait(self, timeout: float) -> None:
        target = self.now + timeout
        while self._events and self._events[0][0] <= target:
            t, fn = self._events.pop(0)
            self.now = max(self.now, t)
            fn()
            if self.session is not None and self.session.stopped:
                return  # Event.wait returns early on stop
        self.now = target


class TimedBackend:
    name = "timed"

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.events: List[Tuple[float, str]] = []

    def type_char(self, char, dwell_s, shift_settle_s) -> None:
        self.events.append((self.clock.now, char))

    def press_key(self, key_name, dwell_s) -> None:
        self.events.append((self.clock.now, key_name))

    def press_combo(self, key_names, dwell_s, mod_settle_s) -> None:
        self.events.append((self.clock.now, "+".join(key_names)))


def fake_session(countdown: int = 0, config: Optional[TyperConfig] = None):
    clock = FakeClock()
    cfg = config or make_config(countdown=countdown)
    if config is not None and countdown:
        cfg = TyperConfig(**{**cfg.__dict__, "countdown": countdown})
    backend = TimedBackend(clock)
    session = TypingSession(cfg, backend=backend, clock=clock.time, wait=clock.wait)
    clock.session = session
    return session, clock, backend


class TestSessionControl(unittest.TestCase):
    def test_pause_during_thinking_delay_keeps_remaining_time(self) -> None:
        session, clock, backend = fake_session()
        actions = [TypeChar("a"), Sleep(5.0, note="think"), TypeChar("b")]
        clock.at(1.0, session.pause)
        clock.at(10.0, session.resume)
        self.assertTrue(session.run_actions(actions, enable_hotkeys=False))
        t_b = backend.events[-1][0]
        self.assertAlmostEqual(t_b, 14.0, delta=0.08)  # 5 s of sleep + 9 s paused
        self.assertAlmostEqual(session.status.elapsed_seconds, 5.0, delta=0.08)

    def test_original_sleep_lost_remaining_time(self) -> None:
        # Documents the defect fixed in this change: the original loop reset the
        # deadline to <= 50 ms after resuming, so the rest of the pause vanished.
        clock = FakeClock()
        paused = threading.Event()
        clock.at(1.0, paused.set)
        clock.at(10.0, paused.clear)

        def original(seconds: float) -> None:
            deadline = clock.time() + seconds
            while clock.time() < deadline:
                while paused.is_set():
                    clock.wait(0.05)
                    deadline = clock.time() + min(seconds, 0.05)
                remaining = deadline - clock.time()
                if remaining > 0:
                    clock.wait(min(remaining, 0.02))

        original(5.0)
        self.assertLess(clock.now, 10.2)  # should have been ~14 s

    def test_stop_during_thinking_delay_is_immediate(self) -> None:
        session, clock, backend = fake_session()
        actions = [TypeChar("a"), Sleep(30.0, note="think"), TypeChar("b")]
        clock.at(2.0, session.stop)
        self.assertFalse(session.run_actions(actions, enable_hotkeys=False))
        self.assertEqual([e[1] for e in backend.events], ["a"])
        self.assertEqual(session.status.state, "stopped")
        self.assertLess(clock.now, 2.05)

    def test_stop_while_paused(self) -> None:
        session, clock, backend = fake_session()
        actions = [TypeChar("a"), Sleep(1.0), TypeChar("b")]
        clock.at(0.5, session.pause)
        clock.at(100.0, session.stop)
        self.assertFalse(session.run_actions(actions, enable_hotkeys=False))
        self.assertEqual([e[1] for e in backend.events], ["a"])

    def test_stop_during_correction(self) -> None:
        cfg = paced_config(overrides={"mistakes_enabled": True, "mistake_rate": 0.2,
                                      "immediate_correction": 0.0}, seed=5)
        plan = build_plan("vector international programming " * 5, cfg)
        idx = next(i for i, a in enumerate(plan.actions)
                   if isinstance(a, PressKey) and a.key == "backspace")
        session, clock, backend = fake_session(config=cfg)
        stop_after = sum(1 for a in plan.actions[: idx + 1] if not isinstance(a, Sleep))

        orig = backend.press_key

        def press(key_name, dwell_s):
            orig(key_name, dwell_s)
            if len(backend.events) == stop_after:
                session.stop()

        backend.press_key = press
        self.assertFalse(session.run_plan(plan, enable_hotkeys=False))
        self.assertEqual(len(backend.events), stop_after)
        self.assertEqual(backend.events[-1][1], "backspace")

    def test_stop_during_countdown(self) -> None:
        session, clock, backend = fake_session(countdown=5)
        clock.at(2.5, session.stop)
        self.assertFalse(session.run_actions([TypeChar("a")], enable_hotkeys=False))
        self.assertEqual(backend.events, [])
        self.assertLess(clock.now, 2.6)

    def test_pause_during_countdown_returns_to_countdown(self) -> None:
        session, clock, backend = fake_session(countdown=3)
        states = []
        clock.at(1.5, session.pause)
        clock.at(1.6, lambda: states.append(session.status.state))
        clock.at(4.0, session.resume)
        clock.at(4.1, lambda: states.append(session.status.state))
        self.assertTrue(session.run_actions([TypeChar("a")], enable_hotkeys=False))
        self.assertEqual(states, ["paused", "countdown"])
        self.assertAlmostEqual(backend.events[0][0], 5.5, delta=0.1)  # 3 s + 2.5 s paused

    def test_repeated_pause_resume_and_pause_during_burst(self) -> None:
        cfg = paced_config("fast_programmer", seed=3)
        plan = build_plan(SAMPLES["cpp"], cfg)
        expected_total = sum(a.seconds for a in plan.actions if isinstance(a, Sleep))
        session, clock, backend = fake_session(config=cfg)
        paused_total = 0.0
        t = 0.3
        for _ in range(25):
            clock.at(t, session.pause)
            clock.at(t + 0.4, session.resume)
            paused_total += 0.4
            t += 0.9
        self.assertTrue(session.run_plan(plan, enable_hotkeys=False))
        typed = "".join(e[1] if len(e[1]) == 1 else ("\n" if e[1] == "enter" else "")
                        for e in backend.events)
        self.assertEqual(typed, expected_text(SAMPLES["cpp"], cfg))
        self.assertAlmostEqual(clock.now, expected_total + paused_total, delta=0.05 * 25 + 0.1)

    def test_session_state_isolated_between_jobs(self) -> None:
        cfg = paced_config(seed=8)
        a1 = build_plan(SAMPLES["python"], cfg).actions
        _ = build_plan(SAMPLES["cpp"], cfg).actions
        a2 = build_plan(SAMPLES["python"], cfg).actions
        self.assertEqual(all_numbers(a1), all_numbers(a2))


class SlowBackend:
    name = "slow"

    def __init__(self) -> None:
        self.events: List[Any] = []

    def type_char(self, char, dwell_s, shift_settle_s) -> None:
        time.sleep(0.005)
        self.events.append(char)

    def press_key(self, key_name, dwell_s) -> None:
        self.events.append(key_name)

    def press_combo(self, key_names, dwell_s, mod_settle_s) -> None:
        self.events.append(key_names)


class TestJobManager(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(server, "create_backend", lambda name: SlowBackend())
        patcher.start()
        self.addCleanup(patcher.stop)
        hk = mock.patch.object(autotyper, "start_hotkey_listener", lambda *a: None)
        hk.start()
        self.addCleanup(hk.stop)

    def _payload(self, **kw: Any) -> dict:
        p = {"code": "x" * 400, "mode": "raw", "backend": "auto", "countdown": 0,
             "wpm": 600, "typing_profile": "natural_balanced"}
        p.update(kw)
        return p

    def test_concurrent_job_rejected_then_new_job_after_stop(self) -> None:
        mgr = server.JobManager()
        code, _ = mgr.start_job(self._payload())
        self.assertEqual(code, 202)
        code, body = mgr.start_job(self._payload())
        self.assertEqual(code, 409)
        mgr.stop()
        self.assertFalse(mgr.is_running())
        code, _ = mgr.start_job(self._payload(code="y" * 5))
        self.assertEqual(code, 202)

    def test_rapid_start_stop(self) -> None:
        mgr = server.JobManager()
        for _ in range(15):
            code, _ = mgr.start_job(self._payload())
            self.assertEqual(code, 202)
            st = mgr.stop()
            self.assertIn(st["state"], ("stopped", "completed"))
            self.assertFalse(mgr.is_running())

    def test_pause_and_resume_through_manager(self) -> None:
        mgr = server.JobManager()
        mgr.start_job(self._payload(code="z" * 200, typing_profile="constant", wpm=1200))
        time.sleep(0.05)
        st = mgr.pause()
        self.assertEqual(st["state"], "paused")
        before = st["current_action"]
        time.sleep(0.2)
        self.assertLessEqual(mgr.get_status()["current_action"] - before, 1)
        mgr.resume()
        for _ in range(1000):
            if mgr.get_status()["state"] == "completed":
                break
            time.sleep(0.01)
        self.assertEqual(mgr.get_status()["state"], "completed")


class TestCli(unittest.TestCase):
    def run_cli(self, module, argv):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = module.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_profiles_seed_and_stats(self) -> None:
        import run
        code, out, _ = self.run_cli(autotyper, ["--list-profiles"])
        self.assertEqual(code, 0)
        for pid in PRESET_ORDER:
            self.assertIn(pid, out)
        args = ["sample.py", "--dry-run", "--mode", "raw", "--profile", "careful_programmer",
                "--seed", "9", "--stats", "--set", "thinking_frequency=0.4"]
        c1, o1, _ = self.run_cli(autotyper, args)
        c2, o2, _ = self.run_cli(autotyper, args)
        self.assertEqual((c1, c2), (0, 0))
        self.assertEqual(o1, o2)  # same seed, same plan
        self.assertIn("Profile: careful_programmer", o1)
        self.assertIn("Predicted effective WPM", o1)
        code, out, _ = self.run_cli(run, ["sample.py", "--dry-run", "--profile", "fast_programmer",
                                          "--wpm-mode", "overall", "--stats"])
        self.assertEqual(code, 0)
        self.assertIn("(overall)", out)

    def test_legacy_cli_unchanged_and_errors(self) -> None:
        code, out, _ = self.run_cli(autotyper, ["sample.py", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("Profile: classic", out)
        code, _, err = self.run_cli(autotyper, ["sample.py", "--dry-run", "--set", "strength=9"])
        self.assertEqual(code, 2)
        self.assertIn("strength", err)
        code, _, err = self.run_cli(autotyper, ["sample.py", "--dry-run", "--wpm", "nan"])
        self.assertEqual(code, 2)

    def test_pacing_config_file(self) -> None:
        import tempfile
        settings, _ = resolve_pacing("thinking_coding")
        doc = export_profile_document("CLI profile", settings, "thinking_coding")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(doc, fh)
        self.addCleanup(lambda: __import__("os").unlink(fh.name))
        code, out, _ = self.run_cli(autotyper, ["sample.py", "--dry-run", "--pacing-config",
                                                fh.name, "--seed", "1"])
        self.assertEqual(code, 0)
        self.assertIn("Profile: thinking_coding", out)
        with open(fh.name, "w") as bad:
            bad.write("{broken")
        code, _, err = self.run_cli(autotyper, ["sample.py", "--dry-run", "--pacing-config", fh.name])
        self.assertEqual(code, 2)
        self.assertIn("Cannot read", err)


# ---------------------------------------------------------------------------
# E. HTTP API
# ---------------------------------------------------------------------------

class TestHttpApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.srv = server.create_http_server(port=0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.srv.shutdown()
        cls.srv.server_close()

    def request(self, method: str, path: str, body: Any = None, raw: Optional[bytes] = None,
                **headers: str) -> Tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, data, headers)
        resp = conn.getresponse()
        payload = resp.read()
        try:
            return resp.status, json.loads(payload)
        except ValueError:
            return resp.status, payload

    def test_schema(self) -> None:
        status, body = self.request("GET", "/pacing/schema")
        self.assertEqual(status, 200)
        self.assertEqual(body["schema_version"], SCHEMA_VERSION)
        self.assertEqual([p["id"] for p in body["presets"]], list(PRESET_ORDER))
        self.assertIn("preview_max_chars", body["limits"])

    def test_preview_never_touches_keyboard(self) -> None:
        def boom(*a, **k):
            raise AssertionError("keyboard backend must not be created by preview")

        with mock.patch.object(server, "create_backend", boom), \
                mock.patch.object(autotyper, "create_backend", boom), \
                mock.patch.object(autotyper, "start_hotkey_listener", boom):
            status, body = self.request("POST", "/preview", {
                "code": SAMPLES["english"], "mode": "raw", "wpm": 70,
                "typing_profile": "casual_writer", "backend": "pynput", "seed": 4,
                "pacing": {"mistakes_enabled": True, "mistake_rate": 0.1}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["seed"], 4)
        self.assertGreater(len(body["events"]), len(SAMPLES["english"]))
        ops = {e[1] for e in body["events"]}
        self.assertTrue({"c", "n"} <= ops)
        self.assertIn("b", ops)
        flags = "".join(e[3] for e in body["events"] if len(e) > 3)
        self.assertIn("E", flags)
        for key in ("estimated_seconds", "effective_wpm", "thinking_pauses", "corrections",
                    "pause_seconds", "characters", "target_wpm"):
            self.assertIn(key, body["stats"])

    def test_preview_matches_type_plan(self) -> None:
        payload = {"code": SAMPLES["cpp"], "mode": "raw", "wpm": 90, "seed": 77,
                   "typing_profile": "careful_programmer", "backend": "dryrun", "countdown": 0}
        status, preview = self.request("POST", "/preview", payload)
        self.assertEqual(status, 200)
        status, started = self.request("POST", "/type", payload)
        self.assertEqual(status, 202, started)
        self.assertEqual(started["plan"]["stats"]["estimated_seconds"],
                         preview["stats"]["estimated_seconds"])
        self.assertEqual(started["plan"]["seed"], 77)

    def test_preview_stats_only_and_limits(self) -> None:
        status, body = self.request("POST", "/preview", {"code": "abc", "stats_only": True,
                                                         "typing_profile": "constant"})
        self.assertEqual(status, 200)
        self.assertEqual(body["events"], [])
        status, body = self.request("POST", "/preview",
                                    {"code": "a" * (autotyper.PREVIEW_MAX_CHARS + 1)})
        self.assertEqual(status, 413)
        status, body = self.request("POST", "/preview", {"code": ""})
        self.assertEqual(status, 400)

    def test_preview_truncates_events(self) -> None:
        with mock.patch.object(server, "PREVIEW_MAX_EVENTS", 50):
            status, body = self.request("POST", "/preview", {"code": "abc " * 100,
                                                             "typing_profile": "constant"})
        self.assertEqual(status, 200)
        self.assertTrue(body["truncated"])
        self.assertEqual(len(body["events"]), 50)
        self.assertEqual(body["stats"]["characters"], 400)

    def test_invalid_payloads_get_400_with_details(self) -> None:
        bad = [
            {"code": "x", "typing_profile": "nope"},
            {"code": "x", "typing_profile": "custom", "pacing": {"mistake_rate": 5}},
            {"code": "x", "typing_profile": "custom", "pacing": {"thinking_min_ms": 9000,
                                                                 "thinking_max_ms": 100}},
            {"code": "x", "wpm": None, "cps": -1},
            {"code": "x", "newline_delay": "slow"},
            {"code": "x", "seed": 1.5},
            {"code": 5},
        ]
        for path in ("/type", "/preview"):
            for p in bad:
                status, body = self.request("POST", path, p)
                self.assertEqual(status, 400, (path, p, body))
                self.assertIn("error", body)
        status, body = self.request("POST", "/type", raw=b'{"code":"x","wpm":NaN}',
                                    **{"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/type", raw=b'{"code":"x","wpm":Infinity}',
                                    **{"Content-Type": "application/json"})
        self.assertEqual(status, 400)

    def test_malformed_requests(self) -> None:
        status, body = self.request("POST", "/preview", raw=b"{not json")
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/preview", raw=b"[1,2]")
        self.assertEqual(status, 400)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/preview")
        conn.putheader("Content-Length", "-5")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 400)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.putrequest("POST", "/preview")
        conn.putheader("Content-Length", "abc")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 400)

    def test_origin_protection_on_new_endpoints(self) -> None:
        for method, path in (("GET", "/pacing/schema"), ("POST", "/preview"),
                             ("POST", "/pacing/validate")):
            body = {"code": "x"} if method == "POST" else None
            status, _ = self.request(method, path, body, Origin="https://evil.example")
            self.assertEqual(status, 403, path)
            status, _ = self.request(method, path, body, Host="evil.example")
            self.assertEqual(status, 403, path)

    def test_validate_endpoint(self) -> None:
        status, body = self.request("POST", "/pacing/validate",
                                    {"typing_profile": "custom", "pacing": {"strength": 1.5}})
        self.assertEqual(status, 200)
        self.assertEqual(body["settings"]["strength"], 1.5)
        status, body = self.request("POST", "/pacing/validate", {"pacing": {"strength": 9}})
        self.assertEqual(status, 400)
        self.assertTrue(body["details"])
        doc = export_profile_document("Shared", DEFAULTS)
        status, body = self.request("POST", "/pacing/validate", {"document": doc})
        self.assertEqual(status, 200)
        self.assertEqual(body["name"], "Shared")
        status, body = self.request("POST", "/pacing/validate", {"document": {"format": "x"}})
        self.assertEqual(status, 400)
        status, body = self.request("POST", "/pacing/validate",
                                    {"document": dict(doc, name="\u0007bell")})
        self.assertEqual(status, 400)

    def test_legacy_type_request_unchanged(self) -> None:
        status, body = self.request("POST", "/type", {"code": "print(1)\n", "mode": "raw",
                                                      "wpm": 100, "countdown": 0,
                                                      "backend": "dryrun"})
        self.assertEqual(status, 202)
        self.assertEqual(body["plan"]["profile"], "classic")
        self.assertIsInstance(body["plan"]["seed"], int)   # returned so the plan can be replayed
        for _ in range(100):
            st = self.request("GET", "/status")[1]
            if st["state"] == "completed":
                break
            time.sleep(0.01)
        self.assertEqual(st["state"], "completed")
        self.assertIn("elapsed_seconds", st)


if __name__ == "__main__":
    unittest.main()
