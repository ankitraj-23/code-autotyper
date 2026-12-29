"""
Tests for duration estimation: the exclusive duration breakdown, plan
identity between estimate and job, live remaining time, the "Finish within"
time budget, profile comparison, request superseding, and a 5,000-case
randomised correctness run that also checks the new invariants.

Everything is simulated: keyboard backends are fakes or the dry-run backend,
and global hotkeys are disabled. Run with:
    python3 -m unittest test_estimation -v
"""

from __future__ import annotations

import http.client
import json
import math
import random
import threading
import time
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import autotyper
import server
from autotyper import (
    BREAKDOWN_KEYS,
    KeyCombo,
    PressKey,
    Sleep,
    TypeChar,
    TyperConfig,
    TypingSession,
    action_cost,
    build_plan,
    estimate_plan_seconds,
    plan_events,
    prepare_text,
    replay_actions,
    resolve_job_config,
)
from human_pacing import PRESET_ORDER
from test_human_pacing import (
    PACED_PROFILES,
    SAMPLES,
    EditorSim,
    FakeClock,
    TimedBackend,
    _random_overrides,
    _random_text,
    all_numbers,
    expected_text,
    key_actions,
    original_build_actions,
)
from test_audit_regressions import BackendFactory, GatedPlanner, _replay_events, _run_in_thread, _wait_for

CODE = SAMPLES["cpp"] + SAMPLES["python"]
PROSE = SAMPLES["english"]


def _job(text: str, profile: str = "natural_balanced", mode: str = "raw", wpm: float = 95,
         seed: int = 7, pacing: Optional[Dict[str, Any]] = None, **extra: Any):
    payload = {"code": text, "mode": mode, "wpm": wpm, "seed": seed, "backend": "dryrun",
               "typing_profile": profile}
    if pacing:
        payload["pacing"] = pacing
    payload.update(extra)
    return resolve_job_config(payload)


def _plan(text: str, *args: Any, **kw: Any):
    job = _job(text, *args, **kw)
    return build_plan(text, job.config), job.config


# ---------------------------------------------------------------------------
# Duration breakdown
# ---------------------------------------------------------------------------

class TestDurationBreakdown(unittest.TestCase):
    def assertBreakdownExact(self, plan, msg: str = "") -> None:
        bd = plan.stats["breakdown"]
        self.assertEqual(set(bd), set(BREAKDOWN_KEYS), msg)
        for k, v in bd.items():
            self.assertGreaterEqual(v, -1e-12, f"{msg} {k}={v}")
        total = plan.stats["estimated_seconds"]
        self.assertAlmostEqual(sum(bd.values()), total, delta=1e-6 * max(1.0, total), msg=msg)

    def test_categories_sum_to_total_everywhere(self) -> None:
        texts = [CODE, PROSE, "a", "\n", "\t\tx\n", 'print("""hi""")\n', "A!{}()\n" * 3]
        n = 0
        for profile in PRESET_ORDER:
            for mode in ("raw", "vscode"):
                for text in texts:
                    for extra in ({}, {"remote_os": "mac", "eof_strip_autoclose": True},
                                  {"keep_tabs": True}):
                        pacing = None
                        if profile != "classic" and mode == "raw":
                            pacing = {"mistakes_enabled": True, "mistake_rate": 0.1}
                        for wpm_mode in ("base", "overall"):
                            if wpm_mode == "overall":
                                if profile == "classic":
                                    continue
                                pacing = dict(pacing or {}, wpm_mode="overall")
                            plan, _ = _plan(text, profile, mode, 140, pacing=pacing, **extra)
                            self.assertBreakdownExact(plan, f"{profile} {mode} {extra} {text[:6]!r}")
                            n += 1
        self.assertGreater(n, 400)

    def test_category_semantics(self) -> None:
        plan, _ = _plan(CODE, "classic", "raw")
        bd = plan.stats["breakdown"]
        for k in ("thinking", "recovery", "context", "corrections"):
            self.assertEqual(bd[k], 0.0, k)
        plan, _ = _plan(CODE, "constant", "raw")
        for k in ("thinking", "recovery", "context", "corrections"):
            self.assertEqual(plan.stats["breakdown"][k], 0.0, k)
        plan, _ = _plan("abcdef ghijk", "natural_balanced", "raw")
        self.assertEqual(plan.stats["breakdown"]["newline_helpers"], 0.0)
        self.assertEqual(plan.stats["breakdown"]["corrections"], 0.0)
        # Mistakes add correction time and nothing else is mislabelled.
        plan, _ = _plan(PROSE * 3, "natural_balanced", "raw",
                        pacing={"mistakes_enabled": True, "mistake_rate": 0.2})
        self.assertGreater(plan.stats["corrections"], 0)
        self.assertGreater(plan.stats["breakdown"]["corrections"], 0.0)
        # Smart mode: every newline carries Esc/Enter/Home/Shift+End/Delete and settle.
        plan, cfg = _plan(CODE, "constant", "vscode")
        newlines = CODE.count("\n")
        self.assertGreaterEqual(plan.stats["breakdown"]["newline_helpers"],
                                newlines * (cfg.newline_delay + 4 * cfg.key_step_delay))
        # Shift settle is attributed to the modifier category.
        plan, _ = _plan("AAAA", "constant", "raw")
        self.assertGreater(plan.stats["breakdown"]["modifier"], 0.0)
        plan, _ = _plan("aaaa", "constant", "raw")
        self.assertEqual(plan.stats["breakdown"]["modifier"], 0.0)

    def test_thinking_matches_thinking_pause_stat_and_pauses_bounded(self) -> None:
        plan, _ = _plan(CODE * 3, "thinking_coding", "raw")
        st = plan.stats
        self.assertGreater(st["thinking_pauses"], 0)
        self.assertAlmostEqual(st["thinking_seconds"], st["breakdown"]["thinking"], places=9)
        self.assertLessEqual(st["pause_seconds"], st["estimated_seconds"])


# ---------------------------------------------------------------------------
# Plan identity: the estimated plan is the executed plan
# ---------------------------------------------------------------------------

class TestPlanIdentity(unittest.TestCase):
    def test_same_input_same_plan(self) -> None:
        a, _ = _plan(CODE, "natural_balanced", "raw", pacing={"mistakes_enabled": True})
        b, _ = _plan(CODE, "natural_balanced", "raw", pacing={"mistakes_enabled": True})
        self.assertEqual(a.stats["plan_id"], b.stats["plan_id"])
        self.assertEqual(all_numbers(a.actions), all_numbers(b.actions))
        self.assertEqual(a.stats["estimated_seconds"], b.stats["estimated_seconds"])

    def test_id_changes_with_inputs_but_not_backend_or_countdown(self) -> None:
        base, _ = _plan(CODE)
        self.assertNotEqual(base.stats["plan_id"], _plan(CODE, seed=8)[0].stats["plan_id"])
        self.assertNotEqual(base.stats["plan_id"], _plan(CODE + "x")[0].stats["plan_id"])
        self.assertNotEqual(base.stats["plan_id"], _plan(CODE, wpm=96)[0].stats["plan_id"])
        self.assertNotEqual(base.stats["plan_id"],
                            _plan(CODE, pacing={"thinking_frequency": 0.3})[0].stats["plan_id"])
        same = _plan(CODE, countdown=30)[0]
        self.assertEqual(base.stats["plan_id"], same.stats["plan_id"])
        job = resolve_job_config({"code": CODE, "mode": "raw", "wpm": 95, "seed": 7,
                                  "backend": "auto", "typing_profile": "natural_balanced"})
        self.assertEqual(base.stats["plan_id"], build_plan(CODE, job.config).stats["plan_id"])

    def test_http_estimate_matches_started_job(self) -> None:
        factory = BackendFactory()
        with mock.patch.object(server, "create_backend", factory), \
                mock.patch.object(autotyper, "start_hotkey_listener", lambda *a: None):
            payload = {"code": CODE[:300], "mode": "raw", "wpm": 2000, "seed": 5, "countdown": 0,
                       "typing_profile": "constant", "backend": "auto",
                       "pacing": {"timing_variation": 0.2}}
            code, est = server.build_preview(dict(payload, stats_only=True))
            self.assertEqual(code, 200)
            mgr = server.JobManager()
            code, body = mgr.start_job(dict(payload, expect_plan_id=est["stats"]["plan_id"]))
            self.assertEqual(code, 202)
            self.assertTrue(body["plan_matches_estimate"])
            self.assertEqual(body["plan"]["stats"]["estimated_seconds"],
                             est["stats"]["estimated_seconds"])
            self.assertTrue(_wait_for(lambda: mgr.get_status()["state"] == "completed", 10))
            self.assertEqual(mgr.get_status()["plan_id"], est["stats"]["plan_id"])
            # A different seed is reported as a mismatch, never silently accepted.
            code, body = mgr.start_job(dict(payload, seed=6, expect_plan_id=est["stats"]["plan_id"]))
            self.assertEqual(code, 202)
            self.assertFalse(body["plan_matches_estimate"])
            mgr.stop()


# ---------------------------------------------------------------------------
# Live progress and remaining time
# ---------------------------------------------------------------------------

def _fake(config: TyperConfig, key_seconds: float = 0.0):
    clock = FakeClock()

    class Backend(TimedBackend):
        def _advance(self) -> None:
            clock.now += key_seconds

        def type_char(self, c, d, s):
            super().type_char(c, d, s); self._advance()

        def press_key(self, k, d):
            super().press_key(k, d); self._advance()

        def press_combo(self, k, d, s):
            super().press_combo(k, d, s); self._advance()

    backend = Backend(clock)
    session = TypingSession(config, backend=backend, clock=clock.time, wait=clock.wait)
    clock.session = session
    return session, clock, backend


class TestLiveStatus(unittest.TestCase):
    def _config(self, countdown: int = 0) -> TyperConfig:
        return TyperConfig(mode="raw", backend="dryrun", countdown=countdown, key_dwell=0.0,
                           natural_pacing=False, shift_settle=0.0)

    def test_remaining_follows_the_plan_through_countdown_pause_and_long_pauses(self) -> None:
        cfg = self._config(countdown=2)
        actions = [TypeChar("a"), Sleep(1.0), TypeChar("b"), Sleep(5.0, note="think"),
                   TypeChar("c"), Sleep(0.5)]
        session, clock, _ = _fake(cfg)
        session.status.estimated_seconds = estimate_plan_seconds(actions, cfg)
        session.status.chars_total = 3
        snaps: Dict[str, Dict[str, Any]] = {}

        def snap(name: str):
            return lambda: snaps.__setitem__(name, session.live_status())

        clock.at(0.5, snap("countdown"))
        clock.at(2.5, snap("in_first_gap"))        # 0.5 s into Sleep(1.0)
        clock.at(4.0, snap("in_think_1"))          # 1 s into the 5 s pause
        clock.at(6.0, snap("in_think_3"))          # 3 s into the 5 s pause
        clock.at(6.0, session.pause)
        clock.at(9.0, snap("paused_3s"))
        clock.at(9.0, session.resume)
        self.assertTrue(session.run_actions(actions, enable_hotkeys=False))
        snaps["done"] = session.live_status()
        total = 6.5
        c = snaps["countdown"]
        self.assertEqual(c["state"], "countdown")
        self.assertAlmostEqual(c["countdown_seconds_left"], 1.5, delta=0.03)
        self.assertAlmostEqual(c["remaining_seconds"], total, delta=1e-6)
        self.assertAlmostEqual(snaps["in_first_gap"]["remaining_seconds"], total - 0.5, delta=0.03)
        self.assertAlmostEqual(snaps["in_think_1"]["remaining_seconds"], total - 2.0, delta=0.03)
        self.assertAlmostEqual(snaps["in_think_3"]["remaining_seconds"], total - 4.0, delta=0.03)
        p = snaps["paused_3s"]
        self.assertEqual(p["state"], "paused")
        self.assertAlmostEqual(p["remaining_seconds"], total - 4.0, delta=0.03)   # frozen
        self.assertAlmostEqual(p["elapsed_seconds"], 4.0, delta=0.03)            # pause excluded
        self.assertAlmostEqual(p["paused_seconds"], 3.0, delta=0.03)
        d = snaps["done"]
        self.assertEqual(d["state"], "completed")
        self.assertEqual(d["remaining_seconds"], 0.0)
        self.assertEqual(d["chars_done"], 3)
        self.assertAlmostEqual(d["elapsed_seconds"], total, delta=0.05)
        self.assertAlmostEqual(d["estimate_error_percent"], 0.0, delta=1.0)

    def test_chars_and_wpm_progress(self) -> None:
        cfg = self._config()
        actions = []
        for ch in "hello world":
            actions += [TypeChar(ch), Sleep(0.2)]
        session, clock, _ = _fake(cfg)
        session.status.estimated_seconds = estimate_plan_seconds(actions, cfg)
        session.status.chars_total = 11
        got = []
        clock.at(1.05, lambda: got.append(session.live_status()))
        session.run_actions(actions, enable_hotkeys=False)
        s = got[0]
        self.assertEqual(s["chars_done"], 6)
        self.assertEqual(s["chars_remaining"], 5)
        self.assertAlmostEqual(s["current_wpm"], (6 / 5) / (1.05 / 60), delta=1.0)

    def test_overhead_correction_is_bounded_and_smooth(self) -> None:
        cfg = TyperConfig(mode="raw", backend="dryrun", countdown=0, key_dwell=0.01,
                          natural_pacing=False, shift_settle=0.0)
        actions = []
        for _ in range(400):
            actions += [TypeChar("x", dwell=0.01), Sleep(0.09)]
        predicted = estimate_plan_seconds(actions, cfg)      # 40 s
        session, clock, _ = _fake(cfg, key_seconds=0.02)    # every key 10 ms slower than planned
        session.status.estimated_seconds = predicted
        samples: List[Tuple[float, float]] = []
        for i in range(1, 50):
            clock.at(i * 0.9, lambda: samples.append((clock.now, session.live_status()["remaining_seconds"])))
        session.run_actions(actions, enable_hotkeys=False)
        actual = session.status.elapsed_seconds
        self.assertAlmostEqual(actual, predicted * 1.1, delta=0.5)
        for (t1, r1), (t2, r2) in zip(samples, samples[1:]):
            self.assertLessEqual(r2, r1 + 0.3, "remaining time must not jump up")
        # Late in the run the corrected estimate tracks the true remaining time.
        t, r = samples[-1]
        true_remaining = actual - t
        self.assertLess(abs(r - true_remaining), abs((predicted - t / 1.1) - true_remaining) + 0.05)
        self.assertLess(abs(r - true_remaining), 0.15 * true_remaining + 0.3)

    def test_stop_during_final_settle_counts_as_completed(self) -> None:
        cfg = self._config()
        actions = [TypeChar("a"), TypeChar("b"), Sleep(10.0)]
        session, clock, backend = _fake(cfg)
        clock.at(1.0, session.stop)
        self.assertTrue(session.run_actions(actions, enable_hotkeys=False))
        self.assertEqual(session.status.state, "completed")
        self.assertEqual(session.status.current_action, 3)
        self.assertLess(clock.now, 1.1)            # the wait was interrupted at once
        self.assertEqual([e[1] for e in backend.events], ["a", "b"])

    def test_stop_mid_run(self) -> None:
        cfg = self._config()
        actions = [TypeChar("a"), Sleep(5.0), TypeChar("b")]
        session, clock, _ = _fake(cfg)
        clock.at(1.0, session.stop)
        self.assertFalse(session.run_actions(actions, enable_hotkeys=False))
        s = session.live_status()
        self.assertEqual(s["state"], "stopped")
        self.assertIsNone(s["remaining_seconds"])

    def test_live_status_is_constant_time(self) -> None:
        cfg = self._config()
        actions = [TypeChar("x"), Sleep(0.001)] * 100_000
        session, clock, _ = _fake(cfg)
        session._prepare_progress(actions)
        session.status.total_actions = len(actions)
        session.status.current_action = 150_000
        session._typing_started = 0.0
        session.status.state = "typing"
        t0 = time.perf_counter()
        for _ in range(5000):
            session.live_status()
        self.assertLess(time.perf_counter() - t0, 1.0)

    def test_predicted_vs_simulated_execution_for_every_profile(self) -> None:
        # Fake clock and a backend that takes exactly as long as a real one
        # would by design (hold time plus Shift/modifier settle). This checks
        # that the prediction accounts for every component the session
        # executes; it says nothing about real-world accuracy (see the Xvfb
        # delivery test for that).
        for profile in PRESET_ORDER:
            for mode in ("raw", "vscode"):
                plan, cfg = _plan(CODE[:400], profile, mode, 120, remote_os="mac")
                clock = FakeClock()

                class CostBackend:
                    name = "cost"

                    def type_char(self, c, d, st):
                        clock.now += action_cost(TypeChar(c, dwell=d), cfg)

                    def press_key(self, k, d):
                        clock.now += d

                    def press_combo(self, k, d, st):
                        clock.now += action_cost(KeyCombo(tuple(k), dwell=d), cfg)

                session = TypingSession(cfg, backend=CostBackend(), clock=clock.time,
                                        wait=clock.wait)
                clock.session = session
                session.run_plan(plan, enable_hotkeys=False)
                est = plan.stats["estimated_seconds"]
                # Classic samples each hold time at run time; the estimate uses
                # its expected value, so allow 2 %.
                tol = 0.02 * est if profile == "classic" else 0.01
                self.assertAlmostEqual(session.status.elapsed_seconds, est, delta=tol,
                                       msg=f"{profile} {mode}")


# ---------------------------------------------------------------------------
# HTTP: estimate, compare, budget, superseding
# ---------------------------------------------------------------------------

def _boom(*a, **k):
    raise AssertionError("estimation must never create a keyboard backend")


class TestEstimateEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        for target in (mock.patch.object(server, "create_backend", _boom),
                       mock.patch.object(autotyper, "create_backend", _boom),
                       mock.patch.object(autotyper, "start_hotkey_listener", _boom)):
            target.start()
            self.addCleanup(target.stop)
        self.coord = server.EstimateCoordinator()

    def _payload(self, **kw: Any) -> Dict[str, Any]:
        p = {"code": CODE, "mode": "raw", "wpm": 95, "seed": 3, "countdown": 10,
             "typing_profile": "natural_balanced", "backend": "auto"}
        p.update(kw)
        return p

    def test_stats_only_estimate_has_breakdown_and_countdown(self) -> None:
        code, body = server.build_preview(self._payload(stats_only=True), self.coord)
        self.assertEqual(code, 200)
        st = body["stats"]
        self.assertEqual(body["countdown"], 10)
        self.assertAlmostEqual(sum(st["breakdown"].values()), st["estimated_seconds"], delta=0.002)
        self.assertEqual(body["events"], [])

    def test_estimate_has_no_event_limit_and_size_limits(self) -> None:
        big = "x = 1\n" * 40_000            # 240k chars: above the preview limit
        code, body = server.build_preview(self._payload(code=big, stats_only=True), self.coord)
        self.assertEqual(code, 200)
        self.assertEqual(body["stats"]["characters"], len(big))
        code, _ = server.build_preview(self._payload(code=big), self.coord)
        self.assertEqual(code, 413)
        code, _ = server.build_preview(
            self._payload(code="x" * (server.ESTIMATE_MAX_CHARS + 1), stats_only=True), self.coord)
        self.assertEqual(code, 413)
        code, _ = server.compare_profiles(
            self._payload(code="x" * (server.COMPARE_MAX_CHARS + 1)), self.coord)
        self.assertEqual(code, 413)

    def test_compare_matches_individual_estimates(self) -> None:
        code, body = server.compare_profiles(self._payload(), self.coord)
        self.assertEqual(code, 200)
        ids = [r["profile"] for r in body["rows"]]
        self.assertEqual(ids, [p for p in PRESET_ORDER if p != "custom"] + ["current"])
        for row in body["rows"]:
            if row["profile"] in ("current", "classic", "fast_programmer"):
                prof = "natural_balanced" if row["profile"] == "current" else row["profile"]
                _, est = server.build_preview(self._payload(typing_profile=prof, stats_only=True),
                                              self.coord)
                self.assertAlmostEqual(row["estimated_seconds"], est["stats"]["estimated_seconds"],
                                       delta=0.002)
                self.assertAlmostEqual(row["total_seconds"], row["estimated_seconds"] + 10, delta=0.002)

    def _typing_seconds(self, **kw: Any) -> float:
        _, est = server.build_preview(self._payload(stats_only=True, **kw), self.coord)
        return est["stats"]["estimated_seconds"]

    def test_budget_required_wpm_is_minimal_and_verified(self) -> None:
        cases = [("natural_balanced", {}, 60), ("careful_programmer", {}, 45),
                 ("classic", {}, 40), ("natural_balanced", {"wpm_mode": "overall"}, 50),
                 ("thinking_coding", {}, 120)]
        for profile, pacing, budget in cases:
            with self.subTest(profile=profile, pacing=pacing, budget=budget):
                p = self._payload(typing_profile=profile, budget_seconds=budget)
                if pacing:
                    p["pacing"] = pacing
                code, body = server.solve_time_budget(p, self.coord)
                self.assertEqual(code, 200, body)
                self.assertTrue(body["achievable"], body)
                w = body["required_wpm"]
                extra = {"pacing": pacing} if pacing else {}
                t_w = self._typing_seconds(typing_profile=profile, wpm=w, **extra)
                self.assertAlmostEqual(t_w, body["predicted_seconds"], delta=0.002)
                self.assertLessEqual(t_w + 10, budget + 1e-6)
                if w > 1:
                    t_less = self._typing_seconds(typing_profile=profile, wpm=w - 1, **extra)
                    self.assertGreater(t_less + 10, budget)
                self.assertLess(body["plans_evaluated"], 30)

    def test_budget_infeasible_and_generous(self) -> None:
        code, body = server.solve_time_budget(self._payload(budget_seconds=8), self.coord)
        self.assertFalse(body["achievable"])
        self.assertIn("countdown", body["reason"].lower())
        code, body = server.solve_time_budget(
            self._payload(budget_seconds=12, typing_profile="thinking_coding"), self.coord)
        self.assertFalse(body["achievable"])
        self.assertGreater(body["min_total_seconds"], 12)
        self.assertAlmostEqual(body["min_seconds"], self._typing_seconds(
            typing_profile="thinking_coding", wpm=2000), delta=0.002)
        code, body = server.solve_time_budget(self._payload(code="ab", budget_seconds=3600),
                                              self.coord)
        self.assertTrue(body["achievable"])
        self.assertEqual(body["required_wpm"], 1)
        for bad in (0, -5, "soon", None, float("nan")):
            code, _ = server.solve_time_budget(self._payload(budget_seconds=bad), self.coord)
            self.assertEqual(code, 400, bad)

    def test_newer_request_supersedes_older_on_same_channel(self) -> None:
        gp = GatedPlanner(server.build_plan, {"first"})
        with mock.patch.object(server, "build_plan", gp):
            t, box = _run_in_thread(server.build_preview,
                                    self._payload(code="first", stats_only=True, channel="est"),
                                    self.coord)
            self.assertTrue(gp.entered.wait(5))
            code, body = server.build_preview(
                self._payload(code="second", stats_only=True, channel="est"), self.coord)
            self.assertEqual(code, 200)
            gp.gate.set()
            t.join(5)
        self.assertEqual(box["result"][0], 409)
        self.assertTrue(box["result"][1]["superseded"])

    def test_concurrency_is_limited(self) -> None:
        gp = GatedPlanner(server.build_plan)
        with mock.patch.object(server, "build_plan", gp):
            threads = [_run_in_thread(server.build_preview,
                                      self._payload(code=f"c{i}", stats_only=True, channel=f"ch{i}"),
                                      self.coord) for i in range(3)]
            time.sleep(0.3)
            self.assertEqual(len(gp.calls), server.EstimateCoordinator.MAX_CONCURRENT)
            gp.gate.set()
            for t, _ in threads:
                t.join(5)
        self.assertEqual(sorted(gp.calls), ["c0", "c1", "c2"])
        self.assertTrue(all(box["result"][0] == 200 for _, box in threads))

    def test_shutdown_cancels_pending_estimates(self) -> None:
        gp = GatedPlanner(server.build_plan)
        with mock.patch.object(server, "build_plan", gp):
            t, box = _run_in_thread(server.build_preview,
                                    self._payload(stats_only=True, channel="x"), self.coord)
            self.assertTrue(gp.entered.wait(5))
            self.coord.closing = True
            gp.gate.set()
            t.join(5)
        self.assertEqual(box["result"][0], 409)


class TestEstimateHttp(unittest.TestCase):
    """The new endpoints through the real local server (no keyboard)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.patches = [mock.patch.object(server, "create_backend", _boom),
                       mock.patch.object(autotyper, "start_hotkey_listener", _boom)]
        for p in cls.patches:
            p.start()
        cls.srv = server.create_http_server(port=0)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.srv.shutdown()
        cls.srv.server_close()
        for p in cls.patches:
            p.stop()

    def post(self, path: str, body: Any) -> Tuple[int, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request("POST", path, json.dumps(body).encode())
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_endpoints(self) -> None:
        base = {"code": PROSE, "mode": "raw", "wpm": 80, "seed": 2, "countdown": 3,
                "typing_profile": "casual_writer"}
        status, body = self.post("/preview", dict(base, stats_only=True))
        self.assertEqual(status, 200)
        status, cmp_body = self.post("/estimate/compare", base)
        self.assertEqual(status, 200)
        cw = next(r for r in cmp_body["rows"] if r["profile"] == "casual_writer")
        self.assertAlmostEqual(cw["estimated_seconds"], body["stats"]["estimated_seconds"], delta=0.002)
        status, bud = self.post("/estimate/budget", dict(base, budget_seconds=40))
        self.assertEqual(status, 200)
        self.assertIn("achievable", bud)
        status, bad = self.post("/estimate/budget", dict(base, budget_seconds="x"))
        self.assertEqual(status, 400)
        status, schema = 0, None
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/pacing/schema")
        schema = json.loads(conn.getresponse().read())
        for key in ("estimate_max_chars", "compare_max_chars", "budget_max_chars", "min_wpm"):
            self.assertIn(key, schema["limits"])
        self.assertIn("apply_when_disabled", schema["constraints"])


# ---------------------------------------------------------------------------
# 5,000 deterministic randomised cases with the new invariants
# ---------------------------------------------------------------------------

RANDOM_CASES_V2 = 5000


class TestRandomisedCorrectnessV2(unittest.TestCase):
    def test_5000_randomised_plans(self) -> None:
        rng = random.Random(20261230)
        failures: List[str] = []
        stats = {"cases": 0, "raw": 0, "vscode": 0, "overall": 0, "with_mistakes": 0,
                 "corrections": 0, "classic": 0}
        profiles = list(PACED_PROFILES) + ["classic"]
        for case in range(RANDOM_CASES_V2):
            text = _random_text(rng)
            profile = rng.choice(profiles)
            overrides = _random_overrides(rng, profile if profile != "classic" else "custom")
            mode = "raw" if rng.random() < 0.6 else "vscode"
            if mode == "raw" and rng.random() < 0.5:
                overrides.update(mistakes_enabled=True, typo_substitution=True,
                                 mistake_rate=rng.uniform(0.0, 0.2))
            wpm = rng.choice([1, 5, 20, 60, 95, 140, 250, 251, 600, 1000, 2000])
            payload = {
                "code": text, "mode": mode, "wpm": wpm, "seed": rng.randrange(10 ** 9),
                "remote_os": rng.choice(["win", "mac"]), "keep_tabs": rng.random() < 0.3,
                "eof_strip_autoclose": rng.random() < 0.5, "backend": "dryrun",
                "normalize_ascii": rng.random() < 0.8, "typing_profile": profile,
            }
            if profile != "classic":
                payload["pacing"] = overrides
            try:
                job = resolve_job_config(payload)
                cfg = job.config
                plan = build_plan(text, cfg)
                want = expected_text(text, cfg)
                if mode == "raw":
                    got = replay_actions(plan.actions, "raw")
                else:
                    got = EditorSim(auto_indent=cfg.clear_auto_indent,
                                    auto_close=cfg.eof_strip_autoclose).run(plan.actions)
                if got != want:
                    failures.append(f"case {case}: output mismatch")
                nums = all_numbers(plan.actions)
                if any((not math.isfinite(x)) or x < 0 for x in nums):
                    failures.append(f"case {case}: invalid timing value")
                st = plan.stats
                total = st["estimated_seconds"]
                if abs(sum(st["breakdown"].values()) - total) > 1e-6 * max(1.0, total):
                    failures.append(f"case {case}: breakdown does not sum to the total")
                events, truncated = plan_events(plan.actions, cfg)
                if not truncated:
                    if abs(sum(e[0] for e in events) - total * 1000.0) > 0.1:
                        failures.append(f"case {case}: preview timeline != estimate")
                    if mode == "raw" and _replay_events(events) != want:
                        failures.append(f"case {case}: preview text != input")
                pacing = cfg.pacing
                if pacing is not None:
                    lo, hi = pacing.dwell_min_ms / 1000.0, pacing.dwell_max_ms / 1000.0
                    for a in plan.actions:
                        d = getattr(a, "dwell", None)
                        if d is not None and not (lo - 1e-12 <= d <= hi + 1e-12):
                            failures.append(f"case {case}: dwell {d} outside [{lo}, {hi}]")
                            break
                    if pacing.wpm_mode == "overall":
                        stats["overall"] += 1
                        close = abs(st["effective_wpm"] - wpm) <= 0.01 * wpm
                        if st["target_reachable"] is not close and st["characters"] > 0:
                            failures.append(f"case {case}: reachable flag {st['target_reachable']} "
                                            f"but effective {st['effective_wpm']:.2f} vs {wpm}")
                if pacing is None or not pacing.mistakes_enabled:
                    lines, _ = prepare_text(text, normalize_ascii=cfg.normalize_ascii,
                                            keep_tabs=cfg.keep_tabs, tab_size=cfg.tab_size)
                    if key_actions(plan.actions) != key_actions(original_build_actions(lines, cfg)):
                        failures.append(f"case {case}: key sequence differs from classic")
                stats["cases"] += 1
                stats[mode] += 1
                stats["classic"] += profile == "classic"
                if pacing is not None and pacing.mistakes_enabled:
                    stats["with_mistakes"] += 1
                stats["corrections"] += st["corrections"]
            except Exception as exc:  # pragma: no cover - reported below
                failures.append(f"case {case}: {type(exc).__name__}: {exc}")
        print(f"\n[randomised v2] {stats} failures={len(failures)}")
        for line in failures[:20]:
            print("   ", line)
        self.assertEqual(failures, [])
        self.assertEqual(stats["cases"], RANDOM_CASES_V2)
        self.assertGreater(stats["corrections"], 500)


if __name__ == "__main__":
    unittest.main()
