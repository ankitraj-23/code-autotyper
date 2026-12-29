"""
Local-only (127.0.0.1) HTTP JSON API + Web UI server for the cross-platform
Code Autotyper app (macOS, Windows, Linux).

Endpoints:
  GET  /         - Built-in dark-mode desktop UI (ui.html)
  GET  /health   - Service health check
  GET  /info     - Host OS, available backends, and macOS Accessibility status
  GET  /status   - Live status, countdown, and % progress of active/last job
  GET  /pacing/schema - Typing behaviour settings, presets and limits
  POST /pacing/validate - Validate pacing settings or an imported profile file
  POST /preview  - Plan a job without typing; returns predicted timeline + stats
  POST /estimate/compare - Predicted duration of the text for every built-in profile
  POST /estimate/budget  - "Finish within": slowest WPM that meets a time budget
  POST /type     - Start typing a code payload asynchronously
  POST /pause    - Pause active typing job
  POST /resume   - Resume paused typing job
  POST /stop     - Abort active typing job
  POST /shutdown - Cleanly shut down the local app server
"""

from __future__ import annotations

import json
import math
import platform
from contextlib import contextmanager
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from autotyper import (
    MAX_WPM,
    MIN_WPM,
    WPM_MONOTONIC_RANGES,
    PREVIEW_MAX_CHARS,
    PREVIEW_MAX_EVENTS,
    ConfigError,
    PlanningCancelled,
    PlanVerificationError,
    SessionStatus,
    TypingPlan,
    TypingSession,
    build_plan,
    plan_events,
    resolve_job_config,
)
from human_pacing import (
    PRESET_ORDER,
    PRESETS,
    PacingValidationError,
    coerce_number,
    parse_profile_document,
    resolve_pacing,
    schema_document,
)
from backends import (
    AccessibilityPermissionError,
    check_macos_accessibility,
    create_backend,
    get_available_backends,
)

_BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
UI_HTML_PATH = _BASE_DIR / "ui.html"

# Planning limits for requests that never type (estimates, comparisons, budgets).
ESTIMATE_MAX_CHARS = 300_000
COMPARE_MAX_CHARS = 100_000
BUDGET_MAX_CHARS = 100_000


class _Job:
    """One reservation of the single job slot: planning, then typing."""

    def __init__(self, job_id: int) -> None:
        self.id = job_id
        self.cancel = threading.Event()
        # Status shown while the job is still planning (no session yet).
        self.status = SessionStatus(state="planning")
        self.session: Optional[TypingSession] = None
        self.thread: Optional[threading.Thread] = None


def _cancelled_response(job: _Job) -> Tuple[int, Dict[str, Any]]:
    return HTTPStatus.CONFLICT, {
        "error": "Stopped before typing started. Nothing was typed.",
        "cancelled": True,
        "status": job.status.to_dict(),
    }


class JobManager:
    """
    Manages the single typing job across HTTP handler threads.

    Lifecycle: a start request reserves the slot atomically (state
    "planning") before any expensive work, so overlapping starts get 409
    immediately and Stop works during planning. Planning runs on the request
    thread, outside the lock, and polls the job's cancel flag. The backend is
    created and the worker started only if the reservation is still current
    and not cancelled. A worker only ever touches its own session.
    """

    def __init__(self) -> None:
        # RLock: pause()/resume()/stop() call get_status() while holding the lock.
        self._lock = threading.RLock()
        self._job: Optional[_Job] = None
        self._previous: Optional[_Job] = None
        self._next_id = 1
        self._closing = False

    # -- state helpers (call with the lock held) --------------------------

    def _busy_locked(self) -> bool:
        job = self._job
        if job is None:
            return False
        if job.session is None:
            return not job.cancel.is_set()          # reserved and planning
        return job.thread is not None and job.thread.is_alive()

    def _release_locked(self, job: _Job) -> None:
        """Give the slot back after a failure before typing started."""
        if self._job is job:
            self._job = self._previous

    def is_running(self) -> bool:
        with self._lock:
            return self._busy_locked()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            job = self._job
        if job is None:
            return SessionStatus().to_dict()
        if job.session is not None:
            return job.session.live_status()
        return job.status.to_dict()

    # -- start ---------------------------------------------------------------

    def start_job(self, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        code = payload.get("code")
        if not isinstance(code, str) or not code:
            return HTTPStatus.BAD_REQUEST, {"error": "'code' must be a non-empty string."}

        try:
            resolved = resolve_job_config(payload)
        except ConfigError as exc:
            return HTTPStatus.BAD_REQUEST, {"error": str(exc), "details": exc.errors}
        config = resolved.config

        # Reserve the slot before planning.
        with self._lock:
            if self._closing:
                return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "The app is shutting down."}
            if self._busy_locked():
                return HTTPStatus.CONFLICT, {
                    "error": "A typing job is already running. Click Stop first."
                }
            job = _Job(self._next_id)
            self._next_id += 1
            job.status.typing_profile = resolved.profile
            if self._job is not None and not self._busy_locked():
                self._previous = self._job
            self._job = job

        # Plan outside the lock: /status, /pause and /stop stay responsive.
        try:
            plan = build_plan(code, config, cancel=job.cancel.is_set)
        except PlanningCancelled:
            return _cancelled_response(job)
        except PlanVerificationError as exc:
            with self._lock:
                self._release_locked(job)
            return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)}
        except BaseException:
            with self._lock:
                self._release_locked(job)
            raise

        with self._lock:
            if job.cancel.is_set() or self._job is not job:
                return _cancelled_response(job)
            if plan.stats["characters"] == 0:
                self._release_locked(job)
                return HTTPStatus.BAD_REQUEST, {
                    "error": "Nothing to type: the text is empty after normalisation."
                }
            try:
                backend = create_backend(config.backend)
            except (AccessibilityPermissionError, RuntimeError, ValueError) as exc:
                self._release_locked(job)
                return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
            except BaseException:
                self._release_locked(job)
                raise
            if job.cancel.is_set():
                # Stop arrived while the backend was being created (stop()
                # sets the flag before waiting for the lock). Nothing was sent.
                return _cancelled_response(job)

            session = TypingSession(config, backend=backend)
            session.status.lines_total = len(plan.lines)
            session.status.chars_total = len("\n".join(plan.lines))
            session.status.total_actions = len(plan.actions)
            session.status.estimated_seconds = plan.stats["estimated_seconds"]
            session.status.plan_id = plan.stats.get("plan_id")
            job.session = session

            def _worker() -> None:
                try:
                    session.run_plan(plan, enable_hotkeys=True)
                except Exception as exc:
                    session.status.state = "error"
                    session.status.error = str(exc)

            thread = threading.Thread(target=_worker, daemon=True)
            job.thread = thread
            thread.start()

            expected = payload.get("expect_plan_id")
            return HTTPStatus.ACCEPTED, {
                "ok": True,
                "backend": backend.name,
                "status": session.status.to_dict(),
                "plan": _plan_summary(plan, resolved.warnings),
                # The planner is deterministic: an estimate made from the same
                # text, settings and seed has the same plan_id as this job.
                "plan_matches_estimate": (expected == plan.stats.get("plan_id")
                                          if isinstance(expected, str) else None),
            }

    # -- controls ------------------------------------------------------------

    def pause(self) -> Dict[str, Any]:
        with self._lock:
            job = self._job
            if job is not None and job.session is not None:
                job.session.pause()
        return self.get_status()

    def resume(self) -> Dict[str, Any]:
        with self._lock:
            job = self._job
            if job is not None and job.session is not None:
                job.session.resume()
        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        # Flag first, without the lock: a start request holding the lock
        # (e.g. while creating the backend) sees it before typing anything.
        job = self._job
        if job is not None:
            job.cancel.set()
        thread = None
        with self._lock:
            job = self._job
            if job is not None:
                job.cancel.set()
                if job.session is not None:
                    job.session.stop()
                    thread = job.thread
                elif job.status.state == "planning":
                    job.status.state = "stopped"
        # Let the worker finish its current key so a new job can start right away.
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        return self.get_status()

    def shutdown(self) -> Dict[str, Any]:
        """Refuse new jobs and stop the current one (planning or typing)."""
        with self._lock:
            self._closing = True
        return self.stop()


def _round_stats(stats: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in stats.items():
        if isinstance(value, float):
            out[key] = round(value, 4)
        elif isinstance(value, dict):
            out[key] = _round_stats(value)
        else:
            out[key] = value
    return out


def _plan_summary(plan: TypingPlan, warnings: list) -> Dict[str, Any]:
    return {
        "profile": plan.profile,
        "seed": plan.seed,
        "warnings": list(warnings) + list(plan.warnings),
        "stats": _round_stats(plan.stats),
    }


class EstimateCoordinator:
    """
    Keeps background planning (estimates, previews, comparisons, time
    budgets) cheap and fresh:

    * Each request may name a `channel`. A newer request on the same channel
      supersedes the older one, whose planner notices at its next cancel
      check and stops (the browser has already dropped its response). The
      browser scopes channels to one page instance ("<page id>:estimate"),
      so two tabs never cancel each other.
    * The registry only holds channels with a request in flight: an entry is
      removed when its latest request finishes, so it cannot grow as tabs
      are opened and closed.
    * At most MAX_CONCURRENT plans run at once; waiting requests give up as
      soon as they are superseded.

    None of this creates a keyboard backend.
    """

    MAX_CONCURRENT = 2

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest: Dict[str, int] = {}
        self._counter = 0
        self._slots = threading.BoundedSemaphore(self.MAX_CONCURRENT)
        self.closing = False

    @contextmanager
    def request(self, channel: Any) -> Iterator[Callable[[], bool]]:
        """Register a request for its duration; yields its cancel callback."""
        if not isinstance(channel, str) or not channel or len(channel) > 64:
            yield lambda: self.closing
            return
        with self._lock:
            self._counter += 1
            token = self._counter
            self._latest[channel] = token
        try:
            yield lambda: self.closing or self._latest.get(channel) != token
        finally:
            with self._lock:
                if self._latest.get(channel) == token:
                    del self._latest[channel]

    def channels_in_flight(self) -> int:
        with self._lock:
            return len(self._latest)

    def run(self, cancel: Callable[[], bool], fn: Callable[[], Any]) -> Any:
        while not self._slots.acquire(timeout=0.05):
            if cancel():
                raise PlanningCancelled()
        try:
            if cancel():
                raise PlanningCancelled()
            return fn()
        finally:
            self._slots.release()


ESTIMATES = EstimateCoordinator()
_SUPERSEDED = (HTTPStatus.CONFLICT, {"error": "Superseded by a newer request.", "superseded": True})


def _dryrun_job(payload: Dict[str, Any], **overrides: Any):
    safe_payload = dict(payload)
    safe_payload.update(overrides)
    safe_payload["backend"] = "dryrun"   # planning only: never a real keyboard
    return resolve_job_config(safe_payload)


def _check_code(payload: Dict[str, Any], limit: int, what: str) -> Optional[Tuple[int, Dict[str, Any]]]:
    code = payload.get("code")
    if not isinstance(code, str) or not code:
        return HTTPStatus.BAD_REQUEST, {"error": "'code' must be a non-empty string."}
    if len(code) > limit:
        return HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {
            "error": f"{what} is limited to {limit:,} characters."
        }
    return None


def build_preview(payload: Dict[str, Any],
                  coordinator: Optional[EstimateCoordinator] = None) -> Tuple[int, Dict[str, Any]]:
    """
    Plan a job exactly as /type would, but never create a keyboard backend,
    register hotkeys or send keystrokes. Returns the predicted timeline
    (or, with stats_only, just the statistics and duration breakdown).
    """
    stats_only = payload.get("stats_only", False) is True
    limit = ESTIMATE_MAX_CHARS if stats_only else PREVIEW_MAX_CHARS
    bad = _check_code(payload, limit, "Estimation" if stats_only else "Preview")
    if bad:
        return bad
    code = payload["code"]
    try:
        job = _dryrun_job(payload)
    except ConfigError as exc:
        return HTTPStatus.BAD_REQUEST, {"error": str(exc), "details": exc.errors}
    coord = coordinator or ESTIMATES
    try:
        with coord.request(payload.get("channel")) as cancel:
            plan = coord.run(cancel, lambda: build_plan(code, job.config, cancel=cancel))
    except PlanningCancelled:
        return _SUPERSEDED
    except PlanVerificationError as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)}
    body = _plan_summary(plan, job.warnings)
    body["ok"] = True
    body["mode"] = job.config.mode
    body["countdown"] = job.config.countdown
    if stats_only:
        body["events"] = []
        body["truncated"] = False
    else:
        events, truncated = plan_events(plan.actions, job.config, PREVIEW_MAX_EVENTS)
        body["events"] = events
        body["truncated"] = truncated
    return HTTPStatus.OK, body


def compare_profiles(payload: Dict[str, Any],
                     coordinator: Optional[EstimateCoordinator] = None) -> Tuple[int, Dict[str, Any]]:
    """Predicted duration of the current text for every built-in profile."""
    bad = _check_code(payload, COMPARE_MAX_CHARS, "Profile comparison")
    if bad:
        return bad
    code = payload["code"]
    try:
        current = _dryrun_job(payload)
    except ConfigError as exc:
        return HTTPStatus.BAD_REQUEST, {"error": str(exc), "details": exc.errors}
    # One seed for every row (the request's, or the one just generated), so
    # all profiles are compared on the same random choices.
    payload = dict(payload, seed=current.config.seed)
    coord = coordinator or ESTIMATES
    rows: List[Dict[str, Any]] = []

    def plan_all() -> None:
        for pid in PRESET_ORDER:
            if pid == "custom":
                continue
            job = _dryrun_job(payload, typing_profile=pid, pacing=None,
                              natural_pacing=True)
            plan = build_plan(code, job.config, cancel=cancel)
            rows.append(_compare_row(pid, PRESETS[pid]["label"], plan, job.config.countdown))
        plan = build_plan(code, current.config, cancel=cancel)
        rows.append(_compare_row("current", "Your current settings", plan,
                                 current.config.countdown))

    try:
        with coord.request(payload.get("channel")) as cancel:
            coord.run(cancel, plan_all)
    except PlanningCancelled:
        return _SUPERSEDED
    except PlanVerificationError as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)}
    return HTTPStatus.OK, {"ok": True, "rows": rows, "wpm": current.config.wpm,
                           "countdown": current.config.countdown,
                           "seed": current.config.seed}


def _compare_row(pid: str, label: str, plan: TypingPlan, countdown: int) -> Dict[str, Any]:
    st = plan.stats
    return {
        "profile": pid,
        "label": label,
        "estimated_seconds": round(st["estimated_seconds"], 3),
        "total_seconds": round(st["estimated_seconds"] + countdown, 3),
        "effective_wpm": round(st["effective_wpm"], 1),
        "plan_id": st.get("plan_id"),
    }


def solve_time_budget(payload: Dict[str, Any],
                      coordinator: Optional[EstimateCoordinator] = None) -> Tuple[int, Dict[str, Any]]:
    """
    "Finish within": the slowest whole-number WPM whose plan (with the
    current profile and every setting unchanged) finishes, countdown
    included, within budget_seconds.

    Duration is NOT monotonic over the whole WPM range: it can jump up at
    251 WPM (see autotyper.WPM_MONOTONIC_RANGES). Within each range it never
    increases with WPM, so each range is searched on its own (the fastest
    point of a range is its top end) and the lowest feasible WPM of all
    ranges is returned. Each candidate is a full plan from the real planner,
    with one seed for all candidates; only a compact summary of each is kept.
    """
    bad = _check_code(payload, BUDGET_MAX_CHARS, "Finish-within")
    if bad:
        return bad
    errors: List[str] = []
    budget = coerce_number("budget_seconds", payload.get("budget_seconds"), 1, 7 * 86400,
                           errors, unit="s")
    if errors:
        return HTTPStatus.BAD_REQUEST, {"error": errors[0], "details": errors}
    code = payload["code"]
    try:
        base = _dryrun_job(payload)
    except ConfigError as exc:
        return HTTPStatus.BAD_REQUEST, {"error": str(exc), "details": exc.errors}
    countdown = base.config.countdown
    seed = base.config.seed
    fixed_payload = dict(payload, seed=seed)   # the same random choices for every candidate
    coord = coordinator or ESTIMATES

    def run(cancel: Callable[[], bool]) -> Dict[str, Any]:
        summaries: Dict[int, Dict[str, Any]] = {}

        def seconds(wpm: int) -> float:
            if wpm not in summaries:
                job = _dryrun_job(fixed_payload, wpm=wpm)
                plan = build_plan(code, job.config, cancel=cancel)
                st = plan.stats
                summaries[wpm] = {
                    "seconds": st["estimated_seconds"],
                    "effective_wpm": st["effective_wpm"],
                    "breakdown": dict(st["breakdown"]),
                    "plan_id": st["plan_id"],
                }
                del plan, st      # keep the summary only, never the actions
            return summaries[wpm]["seconds"]

        def fits(wpm: int) -> bool:
            # Exactly the user-facing rule: typing time + countdown <= budget.
            return seconds(wpm) + countdown <= budget

        def lowest_in_range(lo_w: int, hi_w: int) -> int:
            """Smallest WPM in [lo_w, hi_w] meeting the budget; hi_w must meet it."""
            if fits(lo_w):
                return lo_w
            # Invariant: lo_w does not fit, hi_w fits. Duration is usually
            # close to A + B / wpm, so a secant step in 1/wpm often lands next
            # to the answer (then one neighbour probe settles it). Secant and
            # bisection steps alternate, so the search never needs more than
            # about twice the plans of plain bisection, even where gap limits
            # make the duration flat.
            step = 0
            while hi_w - lo_w > 1:
                step += 1
                guess = None
                if step % 2:
                    t_lo, t_hi = seconds(lo_w), seconds(hi_w)
                    target = budget - countdown
                    if t_lo > t_hi:
                        b = (t_lo - t_hi) / (1.0 / lo_w - 1.0 / hi_w)
                        a = t_hi - b / hi_w
                        if target > a and b > 0:
                            guess = int(math.ceil(b / (target - a)))
                    if guess is not None and not lo_w < guess < hi_w:
                        guess = None
                secant = guess is not None
                if not secant:
                    guess = (lo_w + hi_w) // 2
                if fits(guess):
                    hi_w = guess
                    if secant and guess - 1 > lo_w and not fits(guess - 1):
                        lo_w = guess - 1
                else:
                    lo_w = guess
                    if secant and guess + 1 < hi_w and fits(guess + 1):
                        hi_w = guess + 1
            return hi_w

        # The fastest plan of each range is at its top end; the overall minimum
        # duration is the smallest of those.
        tops = [(seconds(hi), hi) for _, hi in WPM_MONOTONIC_RANGES]
        fastest, fastest_wpm = min(tops)
        result: Dict[str, Any] = {
            "ok": True,
            "seed": seed,
            "budget_seconds": budget,
            "countdown": countdown,
            "min_seconds": fastest,
            "min_total_seconds": fastest + countdown,
            "min_wpm": fastest_wpm,
            "min_breakdown": _round_stats(summaries[fastest_wpm]["breakdown"]),
        }
        if countdown >= budget:
            result.update(achievable=False, reason=(
                f"The countdown alone ({countdown} s) uses the whole time budget."))
        elif not fits(fastest_wpm):
            result.update(achievable=False, reason=(
                f"Even at the fastest setting ({fastest_wpm} WPM) this text takes about "
                f"{_fmt_secs(fastest + countdown)} with the current profile, because pauses, "
                "newline and safety delays do not get shorter with speed."))
        else:
            found = None
            for lo_w, hi_w in WPM_MONOTONIC_RANGES:      # lowest range first
                if fits(hi_w):
                    found = lowest_in_range(lo_w, hi_w)
                    break
            assert found is not None
            best = summaries[found]
            result.update(
                achievable=True,
                required_wpm=found,
                predicted_seconds=best["seconds"],
                predicted_total_seconds=best["seconds"] + countdown,
                effective_wpm=round(best["effective_wpm"], 1),
                plan_id=best["plan_id"],
            )
        result["plans_evaluated"] = len(summaries)
        return result

    try:
        with coord.request(payload.get("channel")) as cancel:
            result = coord.run(cancel, lambda: run(cancel))
    except PlanningCancelled:
        return _SUPERSEDED
    except PlanVerificationError as exc:
        return HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)}
    for key in ("min_seconds", "min_total_seconds", "predicted_seconds",
                "predicted_total_seconds"):
        if key in result:
            result[key] = round(result[key], 3)
    return HTTPStatus.OK, result


def _fmt_secs(sec: float) -> str:
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s_ = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {s_:02d}s"
    if m:
        return f"{m}m {s_:02d}s"
    return f"{s_}s"


def validate_pacing_request(payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    try:
        if "document" in payload:
            parsed = parse_profile_document(payload["document"])
            return HTTPStatus.OK, {"ok": True, **parsed}
        lenient = payload.get("lenient", False) is True
        settings, warnings = resolve_pacing(
            payload.get("typing_profile") or "custom", payload.get("pacing"), lenient=lenient
        )
    except PacingValidationError as exc:
        return HTTPStatus.BAD_REQUEST, {"error": str(exc), "details": exc.errors}
    return HTTPStatus.OK, {
        "ok": True,
        "settings": settings.to_dict() if settings is not None else None,
        "warnings": warnings,
    }


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    manager: Optional[JobManager] = None,
) -> ThreadingHTTPServer:
    job_manager = manager or JobManager()
    estimates = EstimateCoordinator()
    server_ref: Dict[str, Optional[ThreadingHTTPServer]] = {"server": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, code: int, body: Dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # The browser gave up on this request (e.g. an estimate it
                # replaced with a newer one). Nothing left to answer.
                self.close_connection = True

        def _read_json(self) -> Optional[Dict[str, Any]]:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = -1
            if length < 0:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length."})
                return None
            if length == 0:
                return {}
            if length > 2 * 1024 * 1024:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Payload too large."})
                return None
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
                return None
            if not isinstance(data, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON root must be an object."})
                return None
            return data

        def _is_local_request(self) -> bool:
            # Block other websites (and DNS rebinding) from triggering keystrokes.
            port = self.server.server_address[1]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            if self.headers.get("Host") in allowed and (
                origin is None or origin in {f"http://{h}" for h in allowed}
            ):
                return True
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Cross-origin request blocked."})
            return False

        def do_GET(self) -> None:
            if not self._is_local_request():
                return
            if self.path in ("/", "/index.html"):
                if not UI_HTML_PATH.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "ui.html not found"})
                    return
                html = UI_HTML_PATH.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            elif self.path == "/health":
                self._send_json(HTTPStatus.OK, {"ok": True, "service": "code-autotyper",
                                                "estimates_in_flight": estimates.channels_in_flight()})
            elif self.path == "/info":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "host_os": platform.system(),
                        "python": platform.python_version(),
                        "backends": get_available_backends(),
                        "macos_accessibility": check_macos_accessibility(),
                    },
                )
            elif self.path == "/status":
                self._send_json(HTTPStatus.OK, job_manager.get_status())
            elif self.path == "/pacing/schema":
                doc = schema_document()
                doc["limits"] = {
                    "preview_max_chars": PREVIEW_MAX_CHARS,
                    "preview_max_events": PREVIEW_MAX_EVENTS,
                    "estimate_max_chars": ESTIMATE_MAX_CHARS,
                    "compare_max_chars": COMPARE_MAX_CHARS,
                    "budget_max_chars": BUDGET_MAX_CHARS,
                    "min_wpm": MIN_WPM,
                    "max_wpm": MAX_WPM,
                }
                self._send_json(HTTPStatus.OK, doc)
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._is_local_request():
                return
            try:
                self._handle_post()
            except Exception as exc:  # never drop the connection without a reply
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR,
                                {"error": f"Internal error: {type(exc).__name__}: {exc}"})

        def _handle_post(self) -> None:
            handlers = {
                "/type": job_manager.start_job,
                "/preview": lambda p: build_preview(p, estimates),
                "/estimate/compare": lambda p: compare_profiles(p, estimates),
                "/estimate/budget": lambda p: solve_time_budget(p, estimates),
                "/pacing/validate": validate_pacing_request,
            }
            if self.path in handlers:
                payload = self._read_json()
                if payload is None:
                    return
                handler = handlers[self.path]
                try:
                    code, resp = handler(payload)
                except (TypeError, ValueError, OverflowError) as exc:
                    code, resp = HTTPStatus.BAD_REQUEST, {"error": f"Invalid value: {exc}"}
                self._send_json(code, resp)
            elif self.path == "/pause":
                self._send_json(HTTPStatus.OK, job_manager.pause())
            elif self.path == "/resume":
                self._send_json(HTTPStatus.OK, job_manager.resume())
            elif self.path == "/stop":
                self._send_json(HTTPStatus.OK, job_manager.stop())
            elif self.path == "/shutdown":
                estimates.closing = True
                job_manager.shutdown()
                self._send_json(HTTPStatus.OK, {"ok": True, "message": "Shutting down..."})
                srv = server_ref["server"]
                if srv is not None:
                    threading.Thread(target=srv.shutdown, daemon=True).start()
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    server = ThreadingHTTPServer((host, port), Handler)
    server_ref["server"] = server
    return server


def run_server(port: int = 8765) -> None:
    server = create_http_server(host="127.0.0.1", port=port)
    actual_port = server.server_address[1]
    print(f"Code Autotyper App listening on http://127.0.0.1:{actual_port}", flush=True)
    print("Press Ctrl+C to quit.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.", flush=True)
    finally:
        server.server_close()
