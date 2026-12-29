#!/usr/bin/env python3
"""
Benchmarks and planned-timing statistics for the typing planners.

  python3 tools/bench_pacing.py            # markdown tables to stdout
  python3 tools/bench_pacing.py --json out.json

All numbers are *planned* (predicted) timings computed from the action plan;
nothing is typed. Real delivery timing is measured separately by
tools/xvfb_delivery_test.py.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from autotyper import (  # noqa: E402
    Sleep,
    action_cost,
    build_plan,
    plan_events,
    resolve_job_config,
)
from human_pacing import PRESET_ORDER  # noqa: E402

CODE = (ROOT / "test_human_pacing.py").read_text(encoding="utf-8")
PROSE = (
    "Typing is rarely perfectly even. Most people type a few words quickly, slow down at "
    "commas, and pause briefly before a new sentence. Longer pauses tend to happen between "
    "paragraphs, while someone decides what to say next.\n\nFamiliar words come out faster "
    "than unusual ones, and capital letters or numbers such as 42 take a little longer.\n\n"
)
MIXED_SAMPLE = CODE[:2400] + "\n" + PROSE * 3


def payload(text: str, profile: str, seed: int, wpm: float = 90, **pacing) -> dict:
    p = {"code": text, "mode": "raw", "wpm": wpm, "typing_profile": profile, "seed": seed,
         "backend": "dryrun", "countdown": 0}
    if pacing:
        p["pacing"] = pacing
    return p


def corpus(n: int) -> str:
    base = CODE + PROSE
    reps = n // len(base) + 1
    return (base * reps)[:n]


def bench(sizes, profiles):
    rows = []
    for profile in profiles:
        for n in sizes:
            text = corpus(n)
            job = resolve_job_config(payload(text, profile, seed=1))
            t0 = time.perf_counter()
            plan = build_plan(text, job.config)
            dt = time.perf_counter() - t0
            # Memory is measured in a separate run: tracemalloc slows planning down.
            del plan
            tracemalloc.start()
            plan = build_plan(text, job.config)
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            preview_bytes = None
            if n <= 200_000:
                events, _ = plan_events(plan.actions, job.config)
                preview_bytes = len(json.dumps(events, separators=(",", ":")))
            rows.append({
                "profile": profile, "chars": n, "plan_seconds": dt,
                "us_per_char": 1e6 * dt / n, "peak_mib": peak / 2 ** 20,
                "actions": len(plan.actions),
                "estimated_seconds": plan.stats["estimated_seconds"],
                "preview_events_bytes": preview_bytes,
            })
    return rows


SCALING_SIZES = (2_000, 4_000, 8_000, 16_000, 32_000, 64_000, 100_000)
SCALING_CASES = {
    # The audit's quadratic case: one huge "word", mistakes on, immediate corrections only.
    "single word, immediate corrections": (
        lambda n: "a" * n,
        dict(mistakes_enabled=True, mistake_rate=0.2, typo_repetition=False,
             typo_transposition=False, immediate_correction=1)),
    "single word, delayed corrections": (
        lambda n: "a" * n,
        dict(mistakes_enabled=True, mistake_rate=0.2, immediate_correction=0,
             max_recognition_chars=6)),
    "mixed code+prose, mistakes": (
        lambda n: corpus(n), dict(mistakes_enabled=True, mistake_rate=0.05)),
    "mixed code+prose, overall WPM": (lambda n: corpus(n), dict(wpm_mode="overall")),
    "one long line of code (no newlines)": (
        lambda n: ("total = compute(alpha, beta) + offset * 2; " * (n // 44 + 1))[:n], {}),
    "only newlines": (lambda n: "\n" * n, {}),
}


def scaling(max_size: int):
    """Planning time vs size: linear code keeps us/char flat as the size grows."""
    rows = []
    for name, (make, pacing) in SCALING_CASES.items():
        for n in (s for s in SCALING_SIZES if s <= max_size):
            text = make(n)
            job = resolve_job_config(payload(text, "natural_balanced", 42, **pacing))
            best = float("inf")
            for _ in range(2 if n <= 16_000 else 1):
                t0 = time.perf_counter()
                build_plan(text, job.config)
                best = min(best, time.perf_counter() - t0)
            rows.append({"case": name, "chars": n, "plan_seconds": best,
                         "us_per_char": 1e6 * best / n})
    return rows


def key_start_times(actions, config):
    t, out = 0.0, []
    for a in actions:
        if not isinstance(a, Sleep):
            out.append(t)
        t += action_cost(a, config)
    return out


def lag1(xs):
    m = statistics.fmean(xs)
    den = sum((x - m) ** 2 for x in xs)
    return sum((a - m) * (b - m) for a, b in zip(xs, xs[1:])) / den if den else 0.0


def pct(xs, q):
    s = sorted(xs)
    k = (len(s) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return s[f] + (s[c] - s[f]) * (k - f)


def preset_stats(profiles, seeds, text, extra=None):
    out = []
    for profile, pacing in profiles:
        ikis, lag1s, bursts, thinks, corr, eff, dur = [], [], [], [], [], [], []
        for seed in seeds:
            job = resolve_job_config(payload(text, profile, seed, **(pacing or {})))
            plan = build_plan(text, job.config)
            ts = key_start_times(plan.actions, job.config)
            iki = [b - a for a, b in zip(ts, ts[1:])]
            ikis.extend(iki)
            lag1s.append(lag1([math.log(x) for x in iki if x > 0]))
            st = plan.stats
            if st["bursts"]:
                bursts.append(st["mean_burst_length"])
            thinks.append(1000 * st["thinking_pauses"] / st["characters"])
            corr.append(1000 * st["corrections"] / st["characters"])
            eff.append(st["effective_wpm"])
            dur.append(st["estimated_seconds"])
        label = profile + (" + mistakes" if pacing and pacing.get("mistakes_enabled") else "")
        out.append({
            "preset": label,
            "iki_mean_ms": 1000 * statistics.fmean(ikis),
            "iki_median_ms": 1000 * statistics.median(ikis),
            "iki_sd_ms": 1000 * statistics.pstdev(ikis),
            "iki_p5_ms": 1000 * pct(ikis, 0.05),
            "iki_p95_ms": 1000 * pct(ikis, 0.95),
            "iki_min_ms": 1000 * min(ikis),
            "iki_max_ms": 1000 * max(ikis),
            "lag1_log_iki": statistics.fmean(lag1s),
            "mean_burst_len": statistics.fmean(bursts) if bursts else 0.0,
            "thinking_per_1000": statistics.fmean(thinks),
            "corrections_per_1000": statistics.fmean(corr),
            "effective_wpm": statistics.fmean(eff),
            "duration_s": statistics.fmean(dur),
        })
    return out


def md_table(rows, cols, fmt):
    head = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    body = ""
    for r in rows:
        body += "| " + " | ".join(fmt.get(c, "{}").format(r[c]) if r[c] is not None else "n/a"
                                  for c in cols) + " |\n"
    return head + body


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--max-size", type=int, default=100_000)
    ap.add_argument("--no-scaling", action="store_true", help="skip the 2k-100k scaling runs")
    args = ap.parse_args()

    sizes = [s for s in (100, 1_000, 10_000, 100_000) if s <= args.max_size]
    perf = bench(sizes, ["classic", "natural_balanced", "thinking_coding"])
    overall = []
    for n in sizes:
        text = corpus(n)
        job = resolve_job_config(payload(text, "natural_balanced", 1, wpm_mode="overall"))
        t0 = time.perf_counter()
        plan = build_plan(text, job.config)
        dt = time.perf_counter() - t0
        overall.append({"profile": "natural_balanced (overall WPM)", "chars": n,
                        "plan_seconds": dt, "us_per_char": 1e6 * dt / n, "peak_mib": None,
                        "actions": len(plan.actions),
                        "estimated_seconds": plan.stats["estimated_seconds"],
                        "preview_events_bytes": None})
    perf += overall
    fmt = {"plan_seconds": "{:.4f}", "us_per_char": "{:.1f}", "peak_mib": "{:.2f}",
           "estimated_seconds": "{:.1f}", "preview_events_bytes": "{:,}", "chars": "{:,}",
           "actions": "{:,}"}
    print("## Planner performance\n")
    print(md_table(perf, ["profile", "chars", "plan_seconds", "us_per_char", "peak_mib",
                          "actions", "estimated_seconds", "preview_events_bytes"], fmt))

    scale = [] if args.no_scaling else scaling(args.max_size)
    if scale:
        print("## Planning time scaling (Natural Balanced, 90 WPM, Raw, seed 42)\n")
        print(md_table(scale, ["case", "chars", "plan_seconds", "us_per_char"],
                       {"plan_seconds": "{:.3f}", "us_per_char": "{:.1f}", "chars": "{:,}"}))

    profiles = [(p, None) for p in PRESET_ORDER] + [("natural_balanced", {"mistakes_enabled": True})]
    seeds = list(range(1, args.seeds + 1))
    stats = preset_stats(profiles, seeds, MIXED_SAMPLE)
    sfmt = {k: "{:.1f}" for k in ("iki_mean_ms", "iki_median_ms", "iki_sd_ms", "iki_p5_ms",
                                  "iki_p95_ms", "iki_min_ms", "iki_max_ms", "mean_burst_len",
                                  "effective_wpm", "duration_s")}
    sfmt.update({"lag1_log_iki": "{:.3f}", "thinking_per_1000": "{:.2f}",
                 "corrections_per_1000": "{:.2f}"})
    print(f"## Planned timing statistics ({len(MIXED_SAMPLE)} chars, mixed code+prose, "
          f"90 WPM base, Raw mode, seeds 1-{len(seeds)})\n")
    print(md_table(stats, ["preset", "iki_mean_ms", "iki_median_ms", "iki_sd_ms", "iki_p5_ms",
                           "iki_p95_ms", "iki_min_ms", "iki_max_ms", "lag1_log_iki",
                           "mean_burst_len", "thinking_per_1000", "corrections_per_1000",
                           "effective_wpm", "duration_s"], sfmt))
    if args.json:
        Path(args.json).write_text(json.dumps({"performance": perf, "scaling": scale,
                                               "presets": stats}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
