"""
Regression tests for the final audit round:

1. "Finish within" must return the lowest feasible whole-number WPM even
   though duration is not monotonic over the whole WPM range; checked
   against a brute-force reference that plans every WPM from 1 to 2000.
2. The time-budget solver keeps only compact summaries, never a pile of
   complete plans.
3. Estimation channels are scoped per browser tab; the coordinator's
   registry does not grow.
4. Every stochastic plan has a reproducible seed; different random plans
   never share a plan_id.

No test sends keystrokes. Run with:  python3 -m unittest test_final_audit -v
"""

from __future__ import annotations

import gc
import random
import threading
import time
import unittest
import weakref
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import autotyper
import server
from autotyper import build_plan, resolve_job_config

# Read lazily so this file can also be run against older code (to show which
# tests fail there) instead of failing at import time.
WPM_MONOTONIC_RANGES = getattr(autotyper, "WPM_MONOTONIC_RANGES", ((1, 2000),))
from human_pacing import PRESET_ORDER
from test_audit_regressions import BackendFactory, GatedPlanner, _run_in_thread, _wait_for


def _boom(*a, **k):
    raise AssertionError("estimation must never create a keyboard backend")


def _seconds(payload: Dict[str, Any], wpm: int) -> float:
    job = resolve_job_config(dict(payload, wpm=wpm, backend="dryrun"))
    return build_plan(payload["code"], job.config).stats["estimated_seconds"]


def _brute_force(payload: Dict[str, Any]) -> List[float]:
    """Predicted typing seconds for every whole WPM 1..2000 (index = wpm - 1)."""
    return [_seconds(payload, w) for w in range(1, 2001)]


def _reference_answer(table: List[float], countdown: int, budget: float) -> Tuple[Optional[int], float, int]:
    """(lowest feasible WPM or None, minimum duration, WPM of the minimum)."""
    lowest = next((w for w in range(1, 2001) if table[w - 1] + countdown <= budget), None)
    best = min(range(1, 2001), key=lambda w: (table[w - 1], w))
    return lowest, table[best - 1], best


REPRO = {"code": "x" * 500, "mode": "raw", "countdown": 10, "typing_profile": "constant",
         "seed": 42, "pacing": {"dwell_mean_ms": 20, "dwell_enabled": False,
                                "variation_enabled": False}}


# ---------------------------------------------------------------------------
# 1. Finish within: global correctness
# ---------------------------------------------------------------------------

class TestBudgetSolverCorrectness(unittest.TestCase):
    def setUp(self) -> None:
        p = mock.patch.object(server, "create_backend", _boom)
        p.start()
        self.addCleanup(p.stop)
        self.coord = server.EstimateCoordinator()

    def solve(self, payload: Dict[str, Any], budget: float) -> Dict[str, Any]:
        code, body = server.solve_time_budget(dict(payload, budget_seconds=budget), self.coord)
        self.assertEqual(code, 200, body)
        return body

    def test_reported_reproduction(self) -> None:
        t = {w: _seconds(REPRO, w) for w in (249, 250, 251, 278, 279)}
        self.assertGreater(t[249] + 10, 34)
        self.assertLessEqual(t[250] + 10, 34)
        self.assertGreater(t[251] + 10, 34)       # duration jumps UP at 251 WPM
        self.assertLessEqual(t[279] + 10, 34)
        body = self.solve(REPRO, 34)
        self.assertTrue(body["achievable"])
        self.assertEqual(body["required_wpm"], 250)
        self.assertAlmostEqual(body["predicted_seconds"], t[250], delta=0.001)

    def test_ranges_match_the_timing_model(self) -> None:
        self.assertEqual(WPM_MONOTONIC_RANGES, ((1, 250), (251, 2000)))
        # The only break in timing_for_wpm is between 250 and 251.
        a, b = autotyper.timing_for_wpm(250), autotyper.timing_for_wpm(251)
        self.assertNotAlmostEqual(a[1], b[1])     # automatic hold time switches regime
        self.assertAlmostEqual(a[0] + a[1], 60 / (250 * 5))
        self.assertAlmostEqual(b[0] + b[1], 60 / (251 * 5))

    def test_brute_force_reference_over_presets_and_settings(self) -> None:
        text = "if (a < b) { x = 1; }\nreturn x;\n"
        rng = random.Random(7)
        variants = [
            ("auto", None), ("fixed dwell", {"dwell_mean_ms": 20}),
            ("clamped dwell", {"dwell_min_ms": 15}),
            ("gap limits", {"min_delay_ms": 30, "max_delay_ms": 70}),
            ("overall", {"wpm_mode": "overall"}),
            ("overall fixed", {"wpm_mode": "overall", "dwell_mean_ms": 20}),
        ]
        checked = 0
        for profile in [p for p in PRESET_ORDER if p != "custom"]:
            for name, pacing in variants:
                if profile == "classic" and pacing:
                    continue
                if profile not in ("natural_balanced", "constant", "classic") and name not in (
                        "auto", "fixed dwell"):
                    continue           # keep the run time reasonable; other presets: two variants
                for seed in (3, 11):
                    payload = {"code": text, "mode": rng.choice(["raw", "vscode"]), "seed": seed,
                               "typing_profile": profile}
                    if pacing:
                        payload["pacing"] = pacing
                    table = _brute_force(payload)
                    for countdown in (0, 5, 10):
                        payload["countdown"] = countdown
                        budgets = {table[249] + countdown, table[250] + countdown,
                                   table[1999] + countdown, table[0] + countdown,
                                   min(table) + countdown - 0.01, countdown + 0.5,
                                   rng.uniform(min(table), max(table)) + countdown}
                        for budget in sorted(b for b in budgets if b >= 1):
                            want, min_s, min_w = _reference_answer(table, countdown, budget)
                            body = self.solve(payload, budget)
                            with self.subTest(profile=profile, variant=name, seed=seed,
                                              countdown=countdown, budget=round(budget, 4)):
                                self.assertAlmostEqual(body["min_seconds"], min_s, delta=0.001)
                                self.assertEqual(body["min_wpm"], min_w)
                                if want is None:
                                    self.assertFalse(body["achievable"])
                                else:
                                    self.assertTrue(body["achievable"])
                                    self.assertEqual(body["required_wpm"], want)
                                    self.assertLess(body["plans_evaluated"], 40)
                            checked += 1
        self.assertGreater(checked, 300)
        print(f"\n[budget reference] {checked} solver answers equal to the brute-force minimum")

    def test_single_character_and_large_input(self) -> None:
        one = {"code": "a", "mode": "raw", "seed": 1, "countdown": 0,
               "typing_profile": "natural_balanced", "pacing": {"dwell_mean_ms": 30}}
        table = _brute_force(one)
        for budget in (1, 2, 5):
            want, _, _ = _reference_answer(table, 0, budget)
            body = self.solve(one, budget)
            self.assertEqual(body.get("required_wpm"), want)
        big = dict(REPRO, code="x" * 20000)
        body = self.solve(big, 600)
        w = body["required_wpm"]
        # Verify minimality from the monotonic ranges: W-1 (same range) misses
        # the budget, and so does the top of every lower range.
        self.assertLessEqual(_seconds(big, w) + 10, 600 + 1e-9)
        lo_range = next(r for r in WPM_MONOTONIC_RANGES if r[0] <= w <= r[1])
        if w > lo_range[0]:
            self.assertGreater(_seconds(big, w - 1) + 10, 600)
        for r in WPM_MONOTONIC_RANGES:
            if r[1] < w:
                self.assertGreater(_seconds(big, r[1]) + 10, 600)

    def test_infeasible_deadlines(self) -> None:
        body = self.solve(REPRO, 9)          # countdown 10 s alone exceeds it
        self.assertFalse(body["achievable"])
        self.assertIn("countdown", body["reason"])
        table_min = min(_seconds(REPRO, w) for w in (250, 2000))
        body = self.solve(REPRO, 10 + table_min - 0.05)
        self.assertFalse(body["achievable"])
        self.assertAlmostEqual(body["min_seconds"], table_min, delta=0.001)


# ---------------------------------------------------------------------------
# 2. Memory: only compact summaries are kept
# ---------------------------------------------------------------------------

class TestBudgetSolverMemory(unittest.TestCase):
    def test_at_most_one_plan_alive(self) -> None:
        refs: List[weakref.ref] = []
        max_alive_before_new = [0]
        real = server.build_plan

        def tracking(code, cfg, **kw):
            alive = sum(1 for r in refs if r() is not None)
            max_alive_before_new[0] = max(max_alive_before_new[0], alive)
            plan = real(code, cfg, **kw)
            refs.append(weakref.ref(plan))
            return plan

        with mock.patch.object(server, "build_plan", tracking):
            code, body = server.solve_time_budget(
                dict(REPRO, code="x" * 10000, budget_seconds=490), server.EstimateCoordinator())
        self.assertEqual(code, 200)
        self.assertGreater(len(refs), 5)
        self.assertEqual(max_alive_before_new[0], 0,
                         "an earlier candidate plan was still alive when the next was built")
        gc.collect()
        self.assertEqual(sum(1 for r in refs if r() is not None), 0)


# ---------------------------------------------------------------------------
# 3. Per-tab channels and the coordinator registry
# ---------------------------------------------------------------------------

class TestChannelScoping(unittest.TestCase):
    def setUp(self) -> None:
        p = mock.patch.object(server, "create_backend", _boom)
        p.start()
        self.addCleanup(p.stop)
        self.coord = server.EstimateCoordinator()

    def _payload(self, code: str, channel: str) -> Dict[str, Any]:
        return {"code": code, "mode": "raw", "wpm": 95, "seed": 1, "stats_only": True,
                "typing_profile": "natural_balanced", "channel": channel}

    def test_two_tabs_do_not_cancel_each_other(self) -> None:
        gp = GatedPlanner(server.build_plan, {"tab A text"})
        with mock.patch.object(server, "build_plan", gp):
            t, box = _run_in_thread(server.build_preview,
                                    self._payload("tab A text", "a1b2c3d4e5f6:estimate"), self.coord)
            self.assertTrue(gp.entered.wait(5))
            code_b, _ = server.build_preview(self._payload("tab B text", "0f9e8d7c6b5a:estimate"),
                                             self.coord)
            gp.gate.set()
            t.join(5)
        self.assertEqual(code_b, 200)
        self.assertEqual(box["result"][0], 200, box["result"][1])

    def test_same_tab_still_supersedes(self) -> None:
        gp = GatedPlanner(server.build_plan, {"first"})
        with mock.patch.object(server, "build_plan", gp):
            t, box = _run_in_thread(server.build_preview,
                                    self._payload("first", "a1b2c3d4e5f6:estimate"), self.coord)
            self.assertTrue(gp.entered.wait(5))
            code, _ = server.build_preview(self._payload("second", "a1b2c3d4e5f6:estimate"),
                                           self.coord)
            gp.gate.set()
            t.join(5)
        self.assertEqual(code, 200)
        self.assertEqual(box["result"][0], 409)
        self.assertTrue(box["result"][1]["superseded"])

    def test_registry_does_not_grow_with_tabs(self) -> None:
        for i in range(300):           # 300 short-lived "tabs"
            for name in ("estimate", "preview", "budget", "compare"):
                with self.coord.request(f"{i:012x}:{name}") as cancel:
                    self.assertFalse(cancel())
        self.assertEqual(self.coord.channels_in_flight(), 0)
        code, _ = server.build_preview(self._payload("x", "abc:estimate"), self.coord)
        self.assertEqual(code, 200)
        self.assertEqual(self.coord.channels_in_flight(), 0)

    def test_registry_entry_survives_until_latest_request_finishes(self) -> None:
        with self.coord.request("t:estimate") as old_cancel:
            with self.coord.request("t:estimate") as new_cancel:
                self.assertTrue(old_cancel())
                self.assertFalse(new_cancel())
                self.assertEqual(self.coord.channels_in_flight(), 1)
            self.assertTrue(old_cancel())          # still superseded after the newer one ends
        self.assertEqual(self.coord.channels_in_flight(), 0)


# ---------------------------------------------------------------------------
# 4. Plan identity for stochastic plans
# ---------------------------------------------------------------------------

QUICK_FOX = "The quick brown fox jumps over the lazy dog. " * 20


class TestPlanIdentityUnseeded(unittest.TestCase):
    def setUp(self) -> None:
        for p in (mock.patch.object(server, "create_backend", BackendFactory()),
                  mock.patch.object(autotyper, "start_hotkey_listener", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)
        self.coord = server.EstimateCoordinator()

    def _estimate(self, **payload: Any) -> Dict[str, Any]:
        code, body = server.build_preview(dict(payload, stats_only=True), self.coord)
        self.assertEqual(code, 200, body)
        return body

    def test_unseeded_estimates_get_a_seed_and_distinct_ids(self) -> None:
        for profile in ("classic", "natural_balanced"):
            base = {"code": QUICK_FOX, "typing_profile": profile, "mode": "raw", "wpm": 90,
                    "backend": "dryrun"}
            ests = [self._estimate(**base) for _ in range(3)]
            for e in ests:
                self.assertIsInstance(e["seed"], int, profile)
            by_id: Dict[str, float] = {}
            for e in ests:
                pid, secs = e["stats"]["plan_id"], e["stats"]["estimated_seconds"]
                if pid in by_id:
                    self.assertEqual(by_id[pid], secs, f"{profile}: one plan_id, two plans")
                by_id[pid] = secs
            self.assertGreater(len(set(e["stats"]["estimated_seconds"] for e in ests)), 1)
            # Replaying with the returned seed reproduces the estimate exactly.
            again = self._estimate(**base, seed=ests[0]["seed"])
            self.assertEqual(again["stats"]["plan_id"], ests[0]["stats"]["plan_id"])
            self.assertEqual(again["stats"]["estimated_seconds"],
                             ests[0]["stats"]["estimated_seconds"])

    def test_job_matches_only_the_plan_it_was_estimated_with(self) -> None:
        base = {"code": QUICK_FOX[:120], "typing_profile": "classic", "mode": "raw", "wpm": 2000,
                "countdown": 0, "backend": "auto"}
        est = self._estimate(**base)
        mgr = server.JobManager()
        self.addCleanup(mgr.stop)
        code, body = mgr.start_job(dict(base, expect_plan_id=est["stats"]["plan_id"]))
        self.assertEqual(code, 202)
        self.assertFalse(body["plan_matches_estimate"], "an unseeded job got a new random plan")
        self.assertTrue(_wait_for(lambda: not mgr.is_running(), 10))
        code, body = mgr.start_job(dict(base, seed=est["seed"],
                                        expect_plan_id=est["stats"]["plan_id"]))
        self.assertEqual(code, 202)
        self.assertTrue(body["plan_matches_estimate"])
        self.assertEqual(body["plan"]["seed"], est["seed"])
        self.assertEqual(body["plan"]["stats"]["estimated_seconds"],
                         est["stats"]["estimated_seconds"])

    def test_plans_without_a_seed_never_share_an_identity(self) -> None:
        cfg = autotyper.TyperConfig(mode="raw", backend="dryrun", seed=None)
        ids = {build_plan(QUICK_FOX, cfg).stats["plan_id"] for _ in range(3)}
        self.assertEqual(len(ids), 3)
        fixed = autotyper.TyperConfig(mode="raw", backend="dryrun", seed=None, natural_pacing=False)
        ids = {build_plan(QUICK_FOX, fixed).stats["plan_id"] for _ in range(2)}
        self.assertEqual(len(ids), 1)      # no randomness: same plan, same id

    def test_budget_and_compare_use_one_seed_for_all_candidates(self) -> None:
        seeds: List[Optional[int]] = []
        real = server.build_plan

        def recording(code, cfg, **kw):
            seeds.append(cfg.seed)
            return real(code, cfg, **kw)

        base = {"code": QUICK_FOX, "typing_profile": "classic", "mode": "raw", "wpm": 90,
                "countdown": 5}
        with mock.patch.object(server, "build_plan", recording):
            code, bud = server.solve_time_budget(dict(base, budget_seconds=100), self.coord)
        self.assertEqual(code, 200)
        self.assertEqual(set(seeds), {bud["seed"]})
        self.assertGreater(len(seeds), 3)
        # The answer is reproducible with the returned seed.
        est = self._estimate(**dict(base, seed=bud["seed"], wpm=bud["required_wpm"]))
        self.assertAlmostEqual(est["stats"]["estimated_seconds"], bud["predicted_seconds"],
                               delta=0.001)
        seeds.clear()
        with mock.patch.object(server, "build_plan", recording):
            code, cmp_body = server.compare_profiles(base, self.coord)
        self.assertEqual(code, 200)
        self.assertEqual(set(seeds), {cmp_body["seed"]})


if __name__ == "__main__":
    unittest.main()
