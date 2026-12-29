"""
Regression tests for the defects reported by the independent audit.

Each test checks externally observable behaviour (HTTP/JobManager results,
the planned key sequence and its timings, preview events), so the same tests
can be run against the pre-fix code to show that they fail there.

Nothing here sends real keystrokes: keyboard backends are replaced by
recording fakes and global hotkeys are disabled.

Run with:  python3 -m unittest test_audit_regressions -v
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import autotyper
import human_pacing
import server
from autotyper import (
    KeyCombo,
    PressKey,
    Sleep,
    TypeChar,
    build_plan,
    plan_events,
    replay_actions,
    resolve_job_config,
)
from human_pacing import PRESET_ORDER

CPP = (
    "#include <vector>\n\nint sum(const std::vector<int>& v) {\n    int total = 0;\n"
    "    for (int i = 0; i < (int)v.size(); i++) {\n        total += v[i];\n    }\n"
    "    return total;\n}\n"
)
PROSE = ("Typing is rarely even. People type quickly, slow down at commas, and pause "
         "before a new sentence.\n\nLonger pauses happen between paragraphs.\n")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class RecordingBackend:
    """Records every key it is asked to send. Optionally blocks inside a key."""

    name = "recording"

    def __init__(self, block: Optional[threading.Event] = None) -> None:
        self.keys: List[Any] = []
        self.block = block
        self.inside = threading.Event()

    def _send(self, item: Any) -> None:
        if self.block is not None:
            self.inside.set()
            self.block.wait(10)
        self.keys.append(item)

    def type_char(self, char, dwell_s, shift_settle_s) -> None:
        self._send(char)

    def press_key(self, key_name, dwell_s) -> None:
        self._send(key_name)

    def press_combo(self, key_names, dwell_s, mod_settle_s) -> None:
        self._send(tuple(key_names))


class BackendFactory:
    def __init__(self, block_create: Optional[threading.Event] = None,
                 block_keys: Optional[threading.Event] = None) -> None:
        self.created: List[RecordingBackend] = []
        self.block_create = block_create
        self.block_keys = block_keys
        self.creating = threading.Event()

    def __call__(self, name: str) -> RecordingBackend:
        self.creating.set()
        if self.block_create is not None:
            self.block_create.wait(10)
        b = RecordingBackend(self.block_keys)
        self.created.append(b)
        return b

    @property
    def keys(self) -> List[Any]:
        return [k for b in self.created for k in b.keys]


class GatedPlanner:
    """Wraps server.build_plan; blocks chosen calls until released."""

    def __init__(self, real, gate_codes: Optional[set] = None) -> None:
        self.real = real
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.calls: List[str] = []
        self.gate_codes = gate_codes

    def __call__(self, code, config, *args, **kwargs):
        self.calls.append(code)
        if self.gate_codes is None or code in self.gate_codes:
            self.entered.set()
            self.gate.wait(10)
        return self.real(code, config, *args, **kwargs)


def _payload(**kw: Any) -> Dict[str, Any]:
    p = {"code": "abc", "mode": "raw", "backend": "dryrun", "countdown": 0, "wpm": 2000}
    p.update(kw)
    return p


def _run_in_thread(fn, *args) -> Tuple[threading.Thread, Dict[str, Any]]:
    box: Dict[str, Any] = {}

    def target() -> None:
        box["result"] = fn(*args)

    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t, box


def _wait_for(pred, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.002)
    return pred()


# ---------------------------------------------------------------------------
# BUG 1: job planning cancellation and concurrency
# ---------------------------------------------------------------------------

class TestJobLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self.factory = BackendFactory()
        p1 = mock.patch.object(server, "create_backend", self.factory)
        p2 = mock.patch.object(autotyper, "start_hotkey_listener", lambda *a: None)
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)
        self.mgr = server.JobManager()
        self.addCleanup(self.mgr.stop)

    def _gate(self, codes: Optional[set] = None) -> GatedPlanner:
        gp = GatedPlanner(server.build_plan, codes)
        p = mock.patch.object(server, "build_plan", gp)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(gp.gate.set)
        return gp

    def test_stop_during_planning_never_creates_backend_or_types(self) -> None:
        gp = self._gate()
        t, box = _run_in_thread(self.mgr.start_job, _payload())
        self.assertTrue(gp.entered.wait(5))
        st = self.mgr.stop()
        self.assertEqual(st["state"], "stopped")
        gp.gate.set()
        t.join(5)
        code, body = box["result"]
        self.assertNotEqual(code, 202, body)
        self.assertEqual(code, 409)
        self.assertTrue(body.get("cancelled"))
        time.sleep(0.05)
        self.assertEqual(self.factory.created, [], "a cancelled job initialised a backend")
        self.assertEqual(self.factory.keys, [])
        self.assertEqual(self.mgr.get_status()["state"], "stopped")

    def test_status_reports_planning_and_stop_is_enabled(self) -> None:
        gp = self._gate()
        t, _ = _run_in_thread(self.mgr.start_job, _payload())
        self.assertTrue(gp.entered.wait(5))
        st = self.mgr.get_status()
        self.assertEqual(st["state"], "planning")
        gp.gate.set()
        t.join(5)

    def test_overlapping_start_rejected_immediately(self) -> None:
        gp = self._gate({"first"})
        t1, box1 = _run_in_thread(self.mgr.start_job, _payload(code="first"))
        self.assertTrue(gp.entered.wait(5))
        started = time.monotonic()
        code, body = self.mgr.start_job(_payload(code="second"))
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(code, 409, body)
        self.assertEqual(gp.calls, ["first"], "the rejected request must not be planned")
        gp.gate.set()
        t1.join(5)
        self.assertEqual(box1["result"][0], 202)
        self.assertTrue(_wait_for(lambda: self.mgr.get_status()["state"] == "completed"))
        self.assertEqual("".join(k for k in self.factory.keys if isinstance(k, str) and len(k) == 1),
                         "first")

    def test_stop_while_backend_is_being_created(self) -> None:
        release = threading.Event()
        self.factory.block_create = release
        self.addCleanup(release.set)
        t, box = _run_in_thread(self.mgr.start_job, _payload(code="abcdef"))
        self.assertTrue(self.factory.creating.wait(5))
        st_t, st_box = _run_in_thread(self.mgr.stop)
        time.sleep(0.05)
        release.set()
        t.join(5); st_t.join(5)
        self.assertEqual(self.factory.keys, [])
        self.assertEqual(self.mgr.get_status()["state"], "stopped")
        self.assertNotEqual(box["result"][0], 202)

    def test_stop_immediately_after_start_returns(self) -> None:
        for _ in range(20):
            code, _ = self.mgr.start_job(_payload(code="x" * 50, countdown=1))
            self.assertEqual(code, 202)
            st = self.mgr.stop()
            self.assertEqual(st["state"], "stopped")
        self.assertEqual(self.factory.keys, [])

    def test_cooperative_cancellation_of_long_planning(self) -> None:
        text = (CPP * 2000)[:150_000]
        payload = _payload(code=text, typing_profile="natural_balanced", wpm=90,
                           pacing={"wpm_mode": "overall"}, seed=3)
        t, box = _run_in_thread(self.mgr.start_job, payload)
        self.assertTrue(_wait_for(lambda: self.mgr.get_status()["state"] == "planning", 5))
        time.sleep(0.05)
        stopped_at = time.monotonic()
        self.mgr.stop()
        t.join(10)
        latency = time.monotonic() - stopped_at
        self.assertFalse(t.is_alive())
        self.assertEqual(box["result"][0], 409)
        self.assertLess(latency, 0.5, f"planning took {latency:.2f}s to notice the stop")
        self.assertEqual(self.factory.created, [])

    def test_reservation_released_after_errors(self) -> None:
        # Validation error: nothing reserved.
        code, _ = self.mgr.start_job(_payload(wpm="fast"))
        self.assertEqual(code, 400)
        # Planner failure.
        with mock.patch.object(server, "build_plan",
                               side_effect=autotyper.PlanVerificationError("boom")):
            code, _ = self.mgr.start_job(_payload())
        self.assertEqual(code, 500)
        # Unexpected planner exception.
        with mock.patch.object(server, "build_plan", side_effect=RuntimeError("bad")):
            with self.assertRaises(RuntimeError):
                self.mgr.start_job(_payload())
        # Backend failure.
        with mock.patch.object(server, "create_backend", side_effect=RuntimeError("no backend")):
            code, _ = self.mgr.start_job(_payload())
        self.assertEqual(code, 400)
        # The slot is free again.
        code, body = self.mgr.start_job(_payload(code="ok"))
        self.assertEqual(code, 202, body)
        self.assertTrue(_wait_for(lambda: self.mgr.get_status()["state"] == "completed"))

    def test_new_job_after_stop_during_planning_is_not_affected_by_stale_planner(self) -> None:
        gp = self._gate({"stale"})
        t1, box1 = _run_in_thread(self.mgr.start_job, _payload(code="stale"))
        self.assertTrue(gp.entered.wait(5))
        self.mgr.stop()
        code, body = self.mgr.start_job(_payload(code="fresh", countdown=1))
        self.assertEqual(code, 202, body)
        gp.gate.set()          # the stale planner finishes now
        t1.join(5)
        self.assertEqual(box1["result"][0], 409)
        self.assertTrue(_wait_for(lambda: self.mgr.get_status()["state"] == "completed", 5))
        typed = "".join(k for k in self.factory.keys if isinstance(k, str) and len(k) == 1)
        self.assertEqual(typed, "fresh")

    def test_stuck_worker_blocks_new_jobs_until_it_exits(self) -> None:
        block = threading.Event()
        self.addCleanup(block.set)
        self.factory.block_keys = block
        code, _ = self.mgr.start_job(_payload(code="abc"))
        self.assertEqual(code, 202)
        self.assertTrue(_wait_for(lambda: bool(self.factory.created)
                                  and self.factory.created[0].inside.is_set()))
        self.mgr.stop()
        code, _ = self.mgr.start_job(_payload(code="def"))
        self.assertEqual(code, 409)
        block.set()
        self.assertTrue(_wait_for(lambda: not self.mgr.is_running()))
        self.assertEqual(self.mgr.get_status()["state"], "stopped")
        self.factory.block_keys = None
        code, _ = self.mgr.start_job(_payload(code="def"))
        self.assertEqual(code, 202)

    def test_shutdown_during_planning(self) -> None:
        gp = self._gate()
        t, box = _run_in_thread(self.mgr.start_job, _payload())
        self.assertTrue(gp.entered.wait(5))
        self.mgr.shutdown()
        gp.gate.set()
        t.join(5)
        self.assertEqual(box["result"][0], 409)
        self.assertEqual(self.factory.created, [])
        code, _ = self.mgr.start_job(_payload())
        self.assertEqual(code, 503)

    def test_hotkeys_still_pause_resume_and_stop_a_job(self) -> None:
        # F8/F9 are delivered through start_hotkey_listener(toggle, stop).
        callbacks: Dict[str, Any] = {}

        class Handle:
            stopped = False

            def stop(self) -> None:
                Handle.stopped = True

        def fake_listener(on_toggle, on_stop):
            callbacks.update(toggle=on_toggle, stop=on_stop)
            return Handle()

        with mock.patch.object(autotyper, "start_hotkey_listener", fake_listener):
            code, _ = self.mgr.start_job(_payload(code="x" * 400, wpm=200, countdown=0,
                                                  typing_profile="constant"))
            self.assertEqual(code, 202)
            self.assertTrue(_wait_for(lambda: "toggle" in callbacks
                                      and self.mgr.get_status()["state"] == "typing"))
            callbacks["toggle"]()                                   # F8
            self.assertEqual(self.mgr.get_status()["state"], "paused")
            done = len(self.factory.keys)
            time.sleep(0.2)
            self.assertLessEqual(len(self.factory.keys) - done, 1)
            callbacks["toggle"]()                                   # F8 again
            self.assertTrue(_wait_for(lambda: self.mgr.get_status()["state"] == "typing"))
            callbacks["stop"]()                                     # F9
            self.assertTrue(_wait_for(lambda: not self.mgr.is_running()))
        self.assertEqual(self.mgr.get_status()["state"], "stopped")
        self.assertLess(len(self.factory.keys), 400)
        self.assertTrue(Handle.stopped, "the hotkey listener must be released")

    def test_stop_after_completion_keeps_completed(self) -> None:
        code, _ = self.mgr.start_job(_payload(code="done"))
        self.assertEqual(code, 202)
        self.assertTrue(_wait_for(lambda: self.mgr.get_status()["state"] == "completed"))
        self.assertEqual(self.mgr.stop()["state"], "completed")
        self.assertEqual(self.mgr.pause()["state"], "completed")

    def test_pause_during_planning_is_harmless(self) -> None:
        gp = self._gate()
        t, box = _run_in_thread(self.mgr.start_job, _payload(code="abcd"))
        self.assertTrue(gp.entered.wait(5))
        self.assertEqual(self.mgr.pause()["state"], "planning")
        self.assertEqual(self.mgr.resume()["state"], "planning")
        gp.gate.set()
        t.join(5)
        self.assertEqual(box["result"][0], 202)
        self.assertTrue(_wait_for(lambda: self.mgr.get_status()["state"] == "completed"))


class TestJobLifecycleHttp(unittest.TestCase):
    """The same lifecycle through the real local HTTP server."""

    def setUp(self) -> None:
        self.factory = BackendFactory()
        p1 = mock.patch.object(server, "create_backend", self.factory)
        p2 = mock.patch.object(autotyper, "start_hotkey_listener", lambda *a: None)
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)
        self.srv = server.create_http_server(port=0)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def request(self, method: str, path: str, body: Any = None) -> Tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        conn.request(method, path, json.dumps(body).encode() if body is not None else None)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_status_and_stop_stay_responsive_while_planning(self) -> None:
        text = (CPP * 2000)[:150_000]
        payload = _payload(code=text, typing_profile="natural_balanced", wpm=90,
                           pacing={"wpm_mode": "overall"}, seed=3)
        t, box = _run_in_thread(self.request, "POST", "/type", payload)
        self.assertTrue(_wait_for(lambda: self.request("GET", "/status")[1]["state"] == "planning"))
        worst = 0.0
        for _ in range(5):
            t0 = time.monotonic()
            status, body = self.request("GET", "/status")
            worst = max(worst, time.monotonic() - t0)
            self.assertEqual(body["state"], "planning")
        self.assertLess(worst, 0.25, f"/status took {worst:.3f}s during planning")
        status, body = self.request("POST", "/type", payload)
        self.assertEqual(status, 409)
        status, body = self.request("POST", "/stop")
        self.assertEqual(body["state"], "stopped")
        t.join(10)
        self.assertEqual(box["result"][0], 409)
        self.assertTrue(box["result"][1].get("cancelled"))
        self.assertEqual(self.factory.created, [])


# ---------------------------------------------------------------------------
# BUG 2: dwell bounds
# ---------------------------------------------------------------------------

def _plan(text: str, profile: str = "natural_balanced", wpm: float = 95, mode: str = "raw",
          seed: int = 42, payload_extra: Optional[Dict[str, Any]] = None, **pacing: Any):
    payload = {"code": text, "mode": mode, "wpm": wpm, "seed": seed, "backend": "dryrun",
               "typing_profile": profile}
    payload.update(payload_extra or {})
    if pacing:
        payload["pacing"] = pacing
    job = resolve_job_config(payload)
    return build_plan(text, job.config), job


def _dwells(plan) -> List[float]:
    return [a.dwell * 1000.0 for a in plan.actions if not isinstance(a, Sleep)]


class TestDwellBounds(unittest.TestCase):
    def test_reported_cases(self) -> None:
        plan, _ = _plan("x" * 200, dwell_min_ms=40, dwell_max_ms=60)
        self.assertGreaterEqual(min(_dwells(plan)), 40 - 1e-9)
        plan, _ = _plan("x" * 200, dwell_max_ms=10)
        self.assertLessEqual(max(_dwells(plan)), 10 + 1e-9)
        plan, _ = _plan("x" * 200, profile="remote_safe", wpm=1000)
        d = _dwells(plan)
        self.assertGreaterEqual(min(d), 15 - 1e-9)
        self.assertLessEqual(max(d), 50 + 1e-9)

    def test_every_key_kind_respects_bounds(self) -> None:
        text = 'Hello World "QUOTE" (x) {y}\n\tdef f(a, b):\n    return a+b\n' * 3
        cases = [(2, 300), (2, 5), (10, 12), (40, 60), (100, 150), (25, 25), (150, 300)]
        for profile in [p for p in PRESET_ORDER if p != "classic"]:
            for wpm in (1, 25, 95, 250, 251, 600, 1000, 2000):
                for mode in ("raw", "vscode"):
                    for lo, hi in cases:
                        extra = {"dwell_min_ms": lo, "dwell_max_ms": hi}
                        if mode == "raw":
                            extra.update(mistakes_enabled=True, mistake_rate=0.2)
                        with self.subTest(profile=profile, wpm=wpm, mode=mode, lo=lo, hi=hi):
                            plan, _ = _plan(text, profile, wpm, mode,
                                            payload_extra={"eof_strip_autoclose": True},
                                            **extra)
                            d = _dwells(plan)
                            self.assertGreaterEqual(min(d), lo - 1e-9)
                            self.assertLessEqual(max(d), hi + 1e-9)
                            self.assertGreaterEqual(min(d), 2.0 - 1e-9)  # backend floor

    def test_custom_mean_respected_and_auto_mean_clamped(self) -> None:
        plan, _ = _plan("abcdefgh" * 30, dwell_mean_ms=45, dwell_min_ms=40, dwell_max_ms=50,
                        dwell_enabled=False)
        self.assertEqual(set(round(x, 9) for x in _dwells(plan)), {45.0})
        # Auto mean (20 ms at 95 WPM) clamped up into [30, 40] without variation.
        plan, _ = _plan("abcdefgh" * 30, dwell_min_ms=30, dwell_max_ms=40, dwell_enabled=False)
        self.assertEqual(set(round(x, 9) for x in _dwells(plan)), {30.0})

    def test_slower_than_requested_is_reported(self) -> None:
        plan, _ = _plan("x" * 200, profile="remote_safe", wpm=1000)
        self.assertTrue(any("hold" in w.lower() for w in plan.warnings), plan.warnings)

    def test_bounds_apply_with_natural_timing_off(self) -> None:
        plan, _ = _plan("x" * 100, enabled=False, dwell_min_ms=30, dwell_max_ms=35)
        d = _dwells(plan)
        self.assertGreaterEqual(min(d), 30 - 1e-9)
        self.assertLessEqual(max(d), 35 + 1e-9)


# ---------------------------------------------------------------------------
# BUG 3: overall WPM reachability
# ---------------------------------------------------------------------------

def _overall(text: str, profile: str, wpm: float, **pacing: Any):
    pacing["wpm_mode"] = "overall"
    plan, _ = _plan(text, profile, wpm, **pacing)
    return plan


class TestOverallReachability(unittest.TestCase):
    def test_reported_too_fast_cases(self) -> None:
        for profile in ("natural_balanced", "constant"):
            plan = _overall("hello world " * 20, profile, 90, max_delay_ms=20)
            st = plan.stats
            self.assertGreater(st["effective_wpm"], 150)
            self.assertFalse(st["target_reachable"], profile)
            self.assertTrue(any("slow" in w.lower() for w in plan.warnings), plan.warnings)

    def test_reported_wpm_1_case(self) -> None:
        plan = _overall("abcde" * 60, "natural_balanced", 1)
        self.assertFalse(plan.stats["target_reachable"])
        self.assertGreater(plan.stats["effective_wpm"], 2)

    def test_achievable_range_reported_and_consistent(self) -> None:
        plan = _overall(CPP, "natural_balanced", 90, max_delay_ms=20)
        st = plan.stats
        self.assertIn("achievable_wpm_min", st)
        self.assertIn("achievable_wpm_max", st)
        self.assertLessEqual(st["achievable_wpm_min"], st["effective_wpm"] + 0.5)
        self.assertGreaterEqual(st["achievable_wpm_max"], st["effective_wpm"] - 0.5)

    def test_reachable_flag_matches_final_plan_for_every_preset(self) -> None:
        for profile in [p for p in PRESET_ORDER if p != "classic"]:
            for text in (CPP, PROSE):
                for target in (1, 20, 60, 120, 400, 2000):
                    with self.subTest(profile=profile, target=target, text=text[:8]):
                        plan = _overall(text, profile, target)
                        eff = plan.stats["effective_wpm"]
                        close = abs(eff - target) <= 0.01 * target
                        self.assertEqual(plan.stats["target_reachable"], close,
                                         f"effective {eff:.2f} vs target {target}")
                        if not close:
                            self.assertTrue(plan.warnings)

    def test_feasible_targets_are_hit(self) -> None:
        for profile in [p for p in PRESET_ORDER if p != "classic"]:
            plan = _overall(CPP * 4, profile, 60)
            self.assertTrue(plan.stats["target_reachable"], profile)
            self.assertAlmostEqual(plan.stats["effective_wpm"], 60, delta=0.6)

    def test_short_inputs(self) -> None:
        for text in ("a", "ab", " ", "\n", "\n\n"):
            with self.subTest(text=text):
                plan = _overall(text, "natural_balanced", 90)
                self.assertEqual(replay_actions(plan.actions, "raw"), text)
                self.assertIn(plan.stats["target_reachable"], (True, False))

    def test_capped_interval_warning_is_accurate(self) -> None:
        plan, _ = _plan("abcde" * 40, wpm=5)
        joined = " ".join(plan.warnings)
        self.assertNotIn("base gap is used instead", joined)
        self.assertIn("faster", joined.lower())

    def test_wpm_below_one_rejected(self) -> None:
        for bad in (0.5, 0.999, 0):
            with self.assertRaises(autotyper.ConfigError):
                resolve_job_config({"code": "x", "wpm": bad})
        with self.assertRaises(autotyper.ConfigError):
            resolve_job_config({"code": "x", "cps": 0.05})  # = 0.6 WPM
        resolve_job_config({"code": "x", "wpm": 1})


# ---------------------------------------------------------------------------
# BUG 5: quadratic mistake planning
# ---------------------------------------------------------------------------

def _mistake_config():
    job = resolve_job_config({
        "code": "a", "mode": "raw", "wpm": 90, "seed": 42, "backend": "dryrun",
        "typing_profile": "natural_balanced",
        "pacing": {"mistakes_enabled": True, "mistake_rate": 0.2, "typo_repetition": False,
                   "typo_transposition": False, "immediate_correction": 1},
    })
    return job.config


class TestMistakePlanningComplexity(unittest.TestCase):
    def _time(self, n: int, cfg) -> float:
        best = float("inf")
        for _ in range(2):
            t = time.perf_counter()
            build_plan("a" * n, cfg)
            best = min(best, time.perf_counter() - t)
        return best

    def test_linear_scaling_single_long_word(self) -> None:
        cfg = _mistake_config()
        small, big = self._time(8000, cfg), self._time(32000, cfg)
        # 4x the input: linear ~4x, quadratic ~16x.
        self.assertLess(big / small, 7.0, f"8k={small:.3f}s 32k={big:.3f}s")

    def test_delayed_corrections_scale_linearly(self) -> None:
        job = resolve_job_config({
            "code": "a", "mode": "raw", "wpm": 90, "seed": 4, "backend": "dryrun",
            "typing_profile": "natural_balanced",
            "pacing": {"mistakes_enabled": True, "mistake_rate": 0.2, "immediate_correction": 0,
                       "max_recognition_chars": 6}})
        small, big = self._time(8000, job.config), self._time(32000, job.config)
        self.assertLess(big / small, 7.0, f"8k={small:.3f}s 32k={big:.3f}s")


# ---------------------------------------------------------------------------
# BUG 6: preview duration
# ---------------------------------------------------------------------------

def _preview(text: str, profile: str, mode: str = "raw", **pacing: Any):
    plan, job = _plan(text, profile, 90, mode, **pacing)
    events, truncated = plan_events(plan.actions, job.config)
    return plan, events, truncated


def _replay_events(events: List[list]) -> str:
    out: List[str] = []
    typo: List[str] = []
    for ev in events:
        op, val = ev[1], ev[2]
        flag = ev[3] if len(ev) > 3 else ""
        if op == "b":
            if typo:
                typo.pop()
            continue
        if op in ("k", "w"):
            continue
        ch = val if op == "c" else "\n" if op == "n" else "\t" if op == "t" else ""
        if "E" in flag:
            typo.append(ch)
            continue
        out.extend(typo); typo.clear()
        out.append(ch)
    return "".join(out + typo)


class TestPreviewDuration(unittest.TestCase):
    def test_reported_cases(self) -> None:
        plan, events, _ = _preview("abc", "classic")
        self.assertAlmostEqual(sum(e[0] for e in events),
                               plan.stats["estimated_seconds"] * 1000, delta=0.1)
        plan, events, _ = _preview("abc\n", "natural_balanced")
        self.assertAlmostEqual(sum(e[0] for e in events),
                               plan.stats["estimated_seconds"] * 1000, delta=0.1)

    def test_all_profiles_modes_and_edge_inputs(self) -> None:
        texts = ["a", "abc", "abc\n", "   ", "\n", "\n\n", " \t \n", CPP, PROSE]
        for profile in PRESET_ORDER:
            for mode in ("raw", "vscode"):
                for text in texts:
                    extra = {}
                    if mode == "raw" and profile != "classic":
                        extra = {"mistakes_enabled": True, "mistake_rate": 0.1}
                    with self.subTest(profile=profile, mode=mode, text=text[:10]):
                        plan, events, truncated = _preview(text, profile, mode, **extra)
                        self.assertFalse(truncated)
                        total = sum(e[0] for e in events)
                        self.assertAlmostEqual(total, plan.stats["estimated_seconds"] * 1000,
                                               delta=0.1)
                        # No fake visible characters.
                        self.assertEqual(_replay_events(events), "\n".join(plan.lines))

    def test_truncated_preview(self) -> None:
        plan, job = _plan(CPP * 3, "natural_balanced", 90)
        events, truncated = plan_events(plan.actions, job.config, 50)
        self.assertTrue(truncated)
        self.assertLessEqual(len(events), 50)
        self.assertLess(sum(e[0] for e in events), plan.stats["estimated_seconds"] * 1000)

    def test_final_pause_is_still_interruptible(self) -> None:
        cfg = autotyper.TyperConfig(mode="raw", backend="dryrun", countdown=0)
        actions = [TypeChar("a"), Sleep(30.0)]
        session = autotyper.TypingSession(cfg, backend=RecordingBackend())
        t, box = _run_in_thread(session.run_actions, actions, False)
        self.assertTrue(_wait_for(lambda: session.status.current_action >= 1))
        t0 = time.monotonic()
        session.stop()
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertLess(time.monotonic() - t0, 0.5)


# ---------------------------------------------------------------------------
# Review item 11: the timing unit tests drive TimingModel directly; these
# check the same properties end to end, from the planned keystrokes only.
# ---------------------------------------------------------------------------

def _planned_gaps(plan) -> List[float]:
    """Time between consecutive character keystrokes, as planned."""
    gaps: List[float] = []
    acc = None
    for a in plan.actions:
        if isinstance(a, Sleep):
            if acc is not None:
                acc += a.seconds
        else:
            if acc is not None:
                gaps.append(acc)
            acc = 0.0
    return gaps


def _lag1(xs: List[float]) -> float:
    n = len(xs)
    m = sum(xs) / n
    num = sum((xs[i] - m) * (xs[i + 1] - m) for i in range(n - 1))
    den = sum((x - m) ** 2 for x in xs)
    return num / den if den else 0.0


_ONLY_VARIATION = {"burst_enabled": False, "thinking_enabled": False,
                   "code_context_enabled": False, "prose_context_enabled": False,
                   "keyboard_enabled": False, "drift_enabled": False, "dwell_enabled": False}


class TestObservableTiming(unittest.TestCase):
    def test_variation_spread_and_mean_seen_in_plan(self) -> None:
        plan0, _ = _plan("a" * 3000, "custom", 100, **dict(_ONLY_VARIATION, timing_variation=0.0))
        plan1, _ = _plan("a" * 3000, "custom", 100, **dict(_ONLY_VARIATION, timing_variation=0.4))
        g0, g1 = _planned_gaps(plan0), _planned_gaps(plan1)
        self.assertLess(max(g0) - min(g0), 1e-9)
        self.assertGreater(max(g1) / min(g1), 2.0)
        self.assertAlmostEqual(sum(g1) / len(g1), sum(g0) / len(g0), delta=0.04 * g0[0])

    def test_correlation_seen_in_plan(self) -> None:
        lo, _ = _plan("a" * 4000, "custom", 100, **dict(_ONLY_VARIATION, timing_correlation=0.0))
        hi, _ = _plan("a" * 4000, "custom", 100, **dict(_ONLY_VARIATION, timing_correlation=0.9))
        self.assertLess(abs(_lag1(_planned_gaps(lo))), 0.1)
        self.assertGreater(_lag1(_planned_gaps(hi)), 0.6)

    def test_thinking_pauses_prefer_line_starts_in_code_plans(self) -> None:
        # Documented: in code, thinking pauses fall mostly before new lines and
        # blocks. Measured from the plan: a pause counts as "at a line start"
        # when the next key is Enter or only indentation precedes it on its line.
        for seed in (1, 2, 3):
            plan, _ = _plan(CPP * 30, "thinking_coding", 95, seed=seed)
            self.assertEqual(plan.stats["content_type"], "code")
            at_line_start = mid_line = 0
            line_so_far = ""
            pending_think = False
            for a in plan.actions:
                if isinstance(a, Sleep):
                    pending_think = pending_think or a.note == "think"
                    continue
                is_enter = isinstance(a, PressKey) and a.key == "enter"
                if pending_think:
                    if is_enter or line_so_far.strip() == "":
                        at_line_start += 1
                    else:
                        mid_line += 1
                pending_think = False
                if is_enter:
                    line_so_far = ""
                elif isinstance(a, TypeChar):
                    line_so_far += a.char
            share = at_line_start / max(1, at_line_start + mid_line)
            print(f"\n[thinking] seed {seed}: {at_line_start} at line starts, {mid_line} mid-line "
                  f"({100 * share:.0f}% at line starts)")
            self.assertGreater(at_line_start, 5, seed)
            self.assertGreaterEqual(share, 0.6, (seed, at_line_start, mid_line))

    def test_drift_changes_local_speed_in_plan(self) -> None:
        base = dict(_ONLY_VARIATION, timing_variation=0.0)
        flat, _ = _plan("a" * 6000, "custom", 100, **base)
        drift, _ = _plan("a" * 6000, "custom", 100, **dict(base, drift_enabled=True,
                                                            drift_amount=0.3, warmup_chars=0,
                                                            slow_period_rate=0, fatigue_per_1000=0))
        def window_means(g):
            return [sum(g[i:i + 300]) / 300 for i in range(0, len(g) - 300, 300)]
        wf, wd = window_means(_planned_gaps(flat)), window_means(_planned_gaps(drift))
        self.assertLess(max(wf) / min(wf), 1.001)
        self.assertGreater(max(wd) / min(wd), 1.3)

    def test_planned_dwell_is_what_the_session_sends(self) -> None:
        plan, job = _plan("Hello, World!", "natural_balanced", 95)
        sent: List[float] = []

        class DwellRecorder(RecordingBackend):
            def type_char(self, char, dwell_s, shift_settle_s):
                sent.append(dwell_s)

        cfg = autotyper.TyperConfig(**{**job.config.__dict__, "countdown": 0})
        now = [0.0]                       # simulated clock: waits advance it instantly

        def wait(t: float) -> None:
            now[0] += t

        session = autotyper.TypingSession(cfg, backend=DwellRecorder(), clock=lambda: now[0],
                                          wait=wait)
        session.run_plan(plan, enable_hotkeys=False)
        self.assertEqual(sent, [a.dwell for a in plan.actions if isinstance(a, TypeChar)])


if __name__ == "__main__":
    unittest.main()
