"""The simulator's control port: what the device cannot tell, and what a person does to it by hand.

`python -m lobster_roll.sim --tcp PORT` serves the Robolobster protocol on PORT and this control port on
PORT + 1 (`--control-port`; 0 turns it off). The Robolobster has no sensors, so the protocol cannot say
where the film really is; the control port can, because it reads the simulator's hidden `FilmTruth`. It
also loads and unloads film, injects faults and restarts the device, as the Simulator window does.

JSON lines, one request per line and one reply per line (docs/SIMULATOR.md, "Control port"):

    {"id": 1, "cmd": "truth"}                      -> {"id": 1, "ok": true, "truth": {...}}
    {"id": 2, "cmd": "load", "format": "35 mm", "uncut": true}
    {"id": 2, "cmd": "load", "format": "120 6×7", "uncut": true, "pitch_drift_mm_per_frame": 0.3,
     "camera": {"latency_s": true, "noise": 0.02, "crop": "perforations"}}
    {"id": 3, "cmd": "unload"}
    {"id": 4, "cmd": "fault", "spec": "jam:at_mm=30"}       (the text `--fault` takes)
    {"id": 5, "cmd": "clear", "kind": "jam"}                (kind left out: every fault)
    {"id": 6, "cmd": "reset"}                               (switched off and on, same film)
    {"id": 7, "cmd": "subscribe"}                  -> then {"ev": "truth", "truth": {...}} on every change
    a refusal                                      -> {"id": 8, "ok": false, "err": "..."}

`ControlHandler` answers the commands on a `SimRobolobster` (the Simulator window uses it in-process,
`SimServer` on its control port); `ControlClient` is the other end, for the app's simulated camera,
the Simulator window and the tests. With `attach_camera()` the simulated camera follows the film of a
simulator reached over TCP; a device with no control port (the firmware in QEMU) gets a test pattern.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from lobster_roll.advance.strategy import LEADER_MAX_MM, LEADER_MIN_MM, PITCH_MAX_MM, PITCH_MIN_MM, PRESETS
from lobster_roll.advance.strip import (
    SIM_MAX_STRIP_MM,
    UNCUT_FRAMES,
    UNCUT_LEADER_MM,
    frames_length_mm,
)
from lobster_roll.device.transport import SerialTransport, Transport, TransportError
from lobster_roll.sim.robolobster import FilmTruth, SimRobolobster

__all__ = [
    "CONTROL_MAX_LINE",
    "SUBSCRIBE_INTERVAL_S",
    "ControlClient",
    "ControlError",
    "ControlHandler",
    "Watch",
    "attach_camera",
    "control_url",
    "film_to_load",
    "serve_session",
    "watch_truth",
]

log = logging.getLogger("lobster_roll.sim.control")

CONTROL_MAX_LINE = 16384  # a `truth` line is longer than the protocol's 512 bytes
SUBSCRIBE_INTERVAL_S = 0.05  # `subscribe` sends at most 20 truth lines a second
REQUEST_TIMEOUT_S = 2.0
RETRY_S = 1.0  # a camera source whose control port went away tries again after this long
EFFECTS_MAX_AGE_S = 0.5  # the camera's effects change only with `load`: read them at most twice a second
PITCH_RANGE_MM = (PITCH_MIN_MM, PITCH_MAX_MM)  # every frame spacing, as Settings takes a pitch
MAX_DRIFT_MM = 5.0  # spool drift per frame the simulator takes, either way (a placeholder bound)
READ_POLL_S = 0.2  # how often a session looks whether the server is closing


class ControlError(Exception):
    """The control port refused a request (`ok: false`), or cannot be reached."""


def control_url(device_url: str) -> str:
    """The control port of the simulator at `device_url` (`socket://host:port`): the next port up."""
    parts = urlsplit(device_url.strip())
    if parts.scheme != "socket" or not parts.hostname or parts.port is None:
        raise ValueError(f"{device_url!r} is not a socket://host:port address")
    return f"socket://{parts.hostname}:{parts.port + 1}"


# --- The simulator's end ---------------------------------------------------------------------------


def film_to_load(
    like: FilmTruth,
    *,
    format: str,
    length_mm: float | None = None,
    uncut: bool = False,
    frames: int | None = None,
    leader_mm: float | None = None,
    frame_pitches: list[float] | tuple[float, ...] | None = None,
    pitch_drift_mm_per_frame: float | None = None,
) -> FilmTruth:
    """The film `load` puts in, on `like`'s rollers. Raises ValueError for one the simulator refuses.

    The pitch is the format's reviewed default (`strategy.PRESETS`). An uncut roll is `frames` (default
    the first of `UNCUT_FRAMES`) times the pitch long, with no leader unless one is given
    (`UNCUT_LEADER_MM`). A strip is `length_mm` long, or `frames` times the pitch, or the format's
    default strip; its leader is `leader_mm` (default none). Lengths are capped at `SIM_MAX_STRIP_MM`.

    `frame_pitches` (the spacing after each frame, frame 1 to 2 first; the format's pitch past the
    list's end) and `pitch_drift_mm_per_frame` (spool drift, added per frame) space the frames unevenly;
    "frames times the pitch" is then the length those frames fill (`advance/strip.py`).
    """
    preset = PRESETS.get(format)
    if preset is None:
        raise ValueError(f"unknown format {format!r}; one of {', '.join(PRESETS)}")
    pitch = preset.pitch_mm
    pitches = _pitches(frame_pitches)
    drift = 0.0 if pitch_drift_mm_per_frame is None else _number("pitch_drift_mm_per_frame", pitch_drift_mm_per_frame)
    if abs(drift) > MAX_DRIFT_MM:
        raise ValueError(f"pitch_drift_mm_per_frame must be -{MAX_DRIFT_MM:g} to {MAX_DRIFT_MM:g}, not {drift:g}")
    if frames is not None and (isinstance(frames, bool) or not isinstance(frames, int) or frames < 1):
        raise ValueError(f"frames must be a whole number of at least 1, not {frames!r}")
    if uncut:
        if length_mm is not None:
            raise ValueError("an uncut roll is frames × pitch long: give frames, not length_mm")
        length = frames_length_mm(frames if frames is not None else UNCUT_FRAMES[format][0], pitch, pitches, drift)
        leader = UNCUT_LEADER_MM if leader_mm is None else leader_mm
    else:
        if length_mm is not None and frames is not None:
            raise ValueError("give length_mm or frames for a strip, not both")
        if frames is not None:
            length = frames_length_mm(frames, pitch, pitches, drift)
        elif length_mm is not None:
            length = _number("length_mm", length_mm)
        else:
            length = preset.strip_mm
        leader = 0.0 if leader_mm is None else leader_mm
    leader = _number("leader_mm", leader)
    if not 0 < length <= SIM_MAX_STRIP_MM:
        raise ValueError(f"the film must be more than 0 and at most {SIM_MAX_STRIP_MM:g} mm long, not {length:g} mm")
    if not LEADER_MIN_MM <= leader <= LEADER_MAX_MM:
        raise ValueError(f"leader_mm must be {LEADER_MIN_MM:g} to {LEADER_MAX_MM:g}, not {leader:g}")
    film = like.reloaded(strip_mm=float(length), pitch_mm=pitch, leader_mm=leader, format=format, uncut=uncut,
                         frame_pitches=pitches, pitch_drift_mm_per_frame=drift)
    if film.uneven:
        lo, hi = PITCH_RANGE_MM
        worst = [film.spacing_mm(k) for k in range(1, max(1, film.frames) + 1)]
        if min(worst) < lo or max(worst) > hi:
            raise ValueError(f"every frame spacing must be {lo:g} to {hi:g} mm; these run "
                             f"{min(worst):g} to {max(worst):g} mm")
    return film


def _pitches(value: object) -> tuple[float, ...]:
    if value is None:
        return ()
    if not isinstance(value, list | tuple):
        raise ValueError(f"frame_pitches must be a list of numbers, not {value!r}")
    return tuple(_number("each of frame_pitches", v) for v in value)


def _number(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{name} must be a number, not {value!r}")
    return float(value)


def _mm(value: float) -> float:
    return round(value, 3) + 0.0  # + 0.0 turns -0.0 into 0.0


def _format_name(film: FilmTruth) -> str | None:
    if film.format is not None:
        return film.format
    return next((name for name, preset in PRESETS.items() if preset.pitch_mm == film.pitch_mm), None)


def truth(sim: SimRobolobster) -> dict[str, Any]:
    """One moment of the simulator, as `truth` reports it: the hidden film truth (`film`, None when the
    device is empty), the simulated camera's live-view effects (`camera`, empty when off), the device's
    own state (`device`), and each section (`sections`)."""
    with sim.synced():
        f = sim.film
        held = f.holding()
        film = None
        if f.has_film:
            film = {
                "format": _format_name(f),
                "uncut": f.uncut,
                "strip_mm": _mm(f.strip_mm),
                "leader_mm": _mm(f.leader_mm),
                "length_mm": _mm(f.length_mm),
                "pitch_mm": f.pitch_mm,
                "frame_pitches": list(f.frame_pitches),
                "pitch_drift_mm_per_frame": f.pitch_drift_mm_per_frame,
                "frames": f.frames,
                "offset_mm": _mm(f.film_offset_mm()),
                "leading_edge_mm": _mm(f.leading_edge_mm),
                "trailing_edge_mm": _mm(f.trailing_edge_mm),
                "holders": f.holders(),
                "in_gate": f.in_gate(),
                "frame_in_gate": round(f.frame_at_gate(), 3) if f.in_gate() else None,
                "jammed": f.jammed,
                "slip_rate": f.slip_rate,
            }
        coil = "on" if sim.coils_energised else "off"
        return {
            "film": film,
            "camera": dict(sim.camera_options),
            "device": {
                "state": str(sim.state),
                "pos_mm": sim.pos_mm,
                "fault": None if sim.fault is None else str(sim.fault),
                "zeroed": sim.zeroed,
                "calibrated": sim.calibrated,
                "drive": coil,
                "linked": sim.linked,
                "faults": sim.active_faults(),
                "faults_injected": sim.faults_injected,
            },
            "sections": [
                {"x_mm": x, "steps": round(sim.steps[i]), "coil": coil, "holds_film": i in held}
                for i, x in enumerate(f.section_x)
            ],
        }


class ControlHandler:
    """Answers control requests on `sim`, in-process. It has `ControlClient`'s `request`, `truth`,
    `subscribe` and `close`, so the Simulator window drives either one the same way. The `subscribe`
    request is the session's (`serve_session`); `subscribe()` here watches the simulator directly."""

    COMMANDS = ("truth", "load", "unload", "fault", "clear", "reset", "subscribe")

    def __init__(self, sim: SimRobolobster):
        self.sim = sim
        self._watches: list[Watch] = []

    def __repr__(self) -> str:
        return f"ControlHandler({self.sim!r})"

    def truth(self) -> dict[str, Any]:
        return truth(self.sim)

    def subscribe(self, on_truth: Callable[[dict[str, Any]], None]) -> Watch:
        """Call `on_truth(truth)` (on a background thread) on every change, at most 20 times a second,
        as the control port's `subscribe` does, until the watch or this handler is closed."""
        watch = Watch(self.truth, on_truth)
        self._watches.append(watch)
        return watch

    def close(self) -> None:
        for watch in self._watches:
            watch.close()
        self._watches.clear()

    def request(self, cmd: str, **params: Any) -> dict[str, Any]:
        """Run one command; returns the reply's fields after `ok: true`. Raises ControlError."""
        try:
            return self._run(cmd, params)
        except ControlError:
            raise
        except (ValueError, TypeError, RuntimeError, KeyError) as e:
            raise ControlError(str(e)) from e

    def _run(self, cmd: str, params: dict[str, Any]) -> dict[str, Any]:
        sim = self.sim
        if cmd == "truth":
            _no_params(cmd, params)
            return {"truth": self.truth()}
        if cmd == "load":
            from lobster_roll.camera.simulated import LiveViewEffects  # numpy and PIL only when loading

            extra = set(params) - {"format", "length_mm", "uncut", "frames", "leader_mm", "frame_pitches",
                                   "pitch_drift_mm_per_frame", "camera"}
            if extra:
                raise ControlError(f"load: unexpected parameter(s) {', '.join(sorted(extra))}")
            if "format" not in params:
                raise ControlError(f"load: give a format, one of {', '.join(PRESETS)}")
            effects = LiveViewEffects.from_options(params.pop("camera", None))
            film = film_to_load(sim.film, **params)
            sim.camera_options = effects.to_options()
            sim.load_film(film)
            return {"truth": self.truth()}
        if cmd == "unload":
            _no_params(cmd, params)
            sim.load_film(FilmTruth.empty(sim.film))
            return {"truth": self.truth()}
        if cmd == "fault":
            from lobster_roll.sim.server import parse_fault  # the server imports this module

            spec = params.pop("spec", None)
            _no_params(cmd, params)
            if not isinstance(spec, str):
                raise ControlError('fault: give "spec", the text --fault takes, e.g. "jam:at_mm=30"')
            kind, fault_params = parse_fault(spec)
            sim.inject(kind, **fault_params)
            return {}
        if cmd == "clear":
            kind = params.pop("kind", None)
            _no_params(cmd, params)
            sim.clear(kind)
            return {}
        if cmd == "reset":
            _no_params(cmd, params)
            sim.power_cycle()
            return {"truth": self.truth()}
        if cmd == "subscribe":
            raise ControlError("subscribe works only on a control connection")
        raise ControlError(f"unknown command {cmd!r}; known: {', '.join(self.COMMANDS)}")

    def handle_line(self, line: bytes) -> tuple[dict[str, Any], bool]:
        """One request line -> its reply, and whether it asked to subscribe."""
        req_id = None
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ControlError("a request is a JSON object")
            req_id = req.pop("id", None)
            cmd = req.pop("cmd", None)
            if not isinstance(cmd, str):
                raise ControlError('a request needs "cmd"')
            if cmd == "subscribe":
                _no_params(cmd, req)
                return {"id": req_id, "ok": True}, True
            return {"id": req_id, "ok": True, **self.request(cmd, **req)}, False
        except json.JSONDecodeError as e:
            return {"id": None, "ok": False, "err": f"not JSON: {e}"}, False
        except ControlError as e:
            return {"id": req_id, "ok": False, "err": str(e)}, False


def _no_params(cmd: str, params: dict[str, Any]) -> None:
    if params:
        raise ControlError(f"{cmd}: unexpected parameter(s) {', '.join(sorted(params))}")


def encode(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"


def serve_session(sim: SimRobolobster, transport: Transport, closing: threading.Event) -> None:
    """Answer one control connection until it closes or `closing` is set (`SimServer` runs this)."""
    handler = ControlHandler(sim)
    pusher: threading.Thread | None = None
    try:
        while not closing.is_set():
            line = transport.read_line(READ_POLL_S)
            if line is None or not line.strip():
                continue
            reply, subscribe = handler.handle_line(line)
            transport.write_line(encode(reply))
            if subscribe and pusher is None:
                pusher = threading.Thread(
                    target=_push_truth, args=(handler, transport, closing), name="sim-control-push", daemon=True
                )
                pusher.start()
    except TransportError:
        pass  # the client has gone
    finally:
        transport.close()


def watch_truth(
    read: Callable[[], dict[str, Any]],
    on_change: Callable[[dict[str, Any]], None],
    stop: threading.Event,
    alive: Callable[[], bool] = lambda: True,
) -> None:
    """`subscribe`: `on_change(truth)` whenever the truth changed, looked at no more than 20 times a
    second, until `stop` is set or `alive()` turns False. The simulator sends no change events of its
    own (the film moves continuously during a motion), so this samples it at that bounded rate."""
    last = None
    while not stop.is_set() and alive():
        now = read()
        if now != last:
            on_change(now)
            last = now
        stop.wait(SUBSCRIBE_INTERVAL_S)


def _push_truth(handler: ControlHandler, transport: Transport, closing: threading.Event) -> None:
    """A control connection's `subscribe`: a truth line on every change."""
    try:
        watch_truth(
            handler.truth,
            lambda now: transport.write_line(encode({"ev": "truth", "truth": now})),
            closing,
            lambda: transport.is_open,
        )
    except TransportError:
        pass  # the client has gone


class Watch:
    """`ControlHandler.subscribe()`: `watch_truth` on a thread of its own; `close()` ends it."""

    def __init__(self, read: Callable[[], dict[str, Any]], on_truth: Callable[[dict[str, Any]], None]):
        self._stop = threading.Event()
        self._on_truth = on_truth
        self._thread = threading.Thread(
            target=watch_truth, args=(read, self._deliver, self._stop), name="sim-truth-watch", daemon=True
        )
        self._thread.start()

    def _deliver(self, now: dict[str, Any]) -> None:
        try:
            self._on_truth(now)
        except Exception:  # noqa: BLE001 — a failing receiver must not end the watch
            log.exception("truth subscriber failed")

    def close(self) -> None:
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(2.0)


# --- The client's end ------------------------------------------------------------------------------


class Subscription:
    """A `subscribe` running on its own connection; `close()` ends it."""

    def __init__(self, transport: SerialTransport, on_truth: Callable[[dict[str, Any]], None]):
        self._transport = transport
        self._on_truth = on_truth
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sim-control-subscription", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                line = self._transport.read_line(READ_POLL_S)
            except TransportError:
                return
            if line is None:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log.warning("control port sent a line that is not JSON: %r", line[:120])
                continue
            if isinstance(msg, dict) and msg.get("ev") == "truth":
                try:
                    self._on_truth(msg["truth"])
                except Exception:  # noqa: BLE001 — a failing receiver must not end the subscription
                    log.exception("truth subscriber failed")

    def close(self) -> None:
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(2.0)
        self._transport.close()


class ControlClient:
    """A connection to a simulator's control port, `socket://host:port` (see `control_url`).

    `request(cmd, **params)` sends one request and returns the reply; the helpers below wrap it.
    Thread-safe: one request at a time. `film_offset_mm` and `film_strip` are the simulated camera's
    sources: they never raise, and give an empty gate while the control port cannot be reached.
    """

    def __init__(self, url: str, timeout: float = REQUEST_TIMEOUT_S):
        self.url = url if "://" in url else f"socket://{url}"
        self.timeout = timeout
        self._transport: SerialTransport | None = None
        self._lock = threading.Lock()
        self._next_id = 0
        self._failed_at: float | None = None  # when the camera sources last failed to reach it
        self._effects: tuple[float, Any] | None = None  # (read at, LiveViewEffects)
        self._subscriptions: list[Subscription] = []

    def __repr__(self) -> str:
        return f"ControlClient({self.url!r})"

    def _open(self) -> SerialTransport:
        transport = SerialTransport(self.url, max_line=CONTROL_MAX_LINE)
        try:
            transport.open()
        except TransportError as e:
            raise ControlError(f"no simulator control port at {self.url} ({e})") from e
        return transport

    def connect(self) -> ControlClient:
        """Open the connection now (it is also opened by the first request). Raises ControlError."""
        with self._lock:
            if self._transport is None:
                self._transport = self._open()
        return self

    def answers(self) -> bool:
        """Whether a simulator answers on this control port."""
        try:
            self.request("truth")
        except ControlError:
            return False
        return True

    def close(self) -> None:
        for sub in self._subscriptions:
            sub.close()
        self._subscriptions.clear()
        with self._lock:
            transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()

    def __enter__(self) -> ControlClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def request(self, cmd: str, **params: Any) -> dict[str, Any]:
        """Send `{"cmd": cmd, ...params}`; the reply (`ok: true`). Raises ControlError on a refusal,
        a timeout or a lost connection (the next request connects again)."""
        with self._lock:
            if self._transport is None:
                self._transport = self._open()
            transport = self._transport
            self._next_id += 1
            req_id = self._next_id
            try:
                transport.write_line(encode({"id": req_id, "cmd": cmd, **params}))
                deadline = time.monotonic() + self.timeout
                while True:
                    line = transport.read_line(max(0.0, deadline - time.monotonic()))
                    if line is None:
                        raise ControlError(f"{cmd}: no answer from {self.url} within {self.timeout:g} s")
                    reply = json.loads(line)
                    if isinstance(reply, dict) and reply.get("id") == req_id:
                        break  # an older request's late reply is skipped
            except (TransportError, json.JSONDecodeError, ControlError) as e:
                self._transport = None
                transport.close()
                if isinstance(e, ControlError):
                    raise
                raise ControlError(f"{cmd}: {self.url}: {e}") from e
        if not reply.get("ok"):
            raise ControlError(str(reply.get("err", "refused")))
        return reply

    # --- Commands -------------------------------------------------------------------------------

    def truth(self) -> dict[str, Any]:
        return self.request("truth")["truth"]

    def load(self, format: str, **params: Any) -> dict[str, Any]:
        """Load film (`length_mm`, `uncut`, `frames`, `leader_mm`, `frame_pitches`,
        `pitch_drift_mm_per_frame` as `film_to_load`; `camera`, the live-view effects); the new truth."""
        return self.request("load", format=format, **params)["truth"]

    def unload(self) -> dict[str, Any]:
        return self.request("unload")["truth"]

    def fault(self, spec: str) -> None:
        """Inject a fault, written as `--fault` takes it (`jam:at_mm=30`, `slip:rate=0.02`)."""
        self.request("fault", spec=spec)

    def clear(self, kind: str | None = None) -> None:
        self.request("clear", **({} if kind is None else {"kind": kind}))

    def reset(self) -> dict[str, Any]:
        """Switch the simulated device off and on, with the same film."""
        return self.request("reset")["truth"]

    def subscribe(self, on_truth: Callable[[dict[str, Any]], None]) -> Subscription:
        """Call `on_truth(truth)` (on a background thread) on every change, at most 20 times a second,
        until the subscription or this client is closed. Raises ControlError."""
        transport = self._open()
        try:
            transport.write_line(encode({"id": 0, "cmd": "subscribe"}))
            line = transport.read_line(self.timeout)
            reply = json.loads(line) if line is not None else None
        except (TransportError, json.JSONDecodeError) as e:
            transport.close()
            raise ControlError(f"subscribe: {self.url}: {e}") from e
        if not isinstance(reply, dict) or not reply.get("ok"):
            transport.close()
            raise ControlError(f"subscribe refused: {reply!r}")
        sub = Subscription(transport, on_truth)
        self._subscriptions.append(sub)
        return sub

    # --- The simulated camera's sources ---------------------------------------------------------

    def _film(self) -> dict[str, Any] | None:
        if self._failed_at is not None and time.monotonic() - self._failed_at < RETRY_S:
            return None
        try:
            film = self.truth()["film"]
        except ControlError as e:
            if self._failed_at is None:
                log.warning("the simulated camera cannot read the film: %s", e)
            self._failed_at = time.monotonic()
            return None
        self._failed_at = None
        return film

    def camera_effects(self) -> Any:
        """The simulated camera's `LiveViewEffects` set by `load` (off while not reachable); read at
        most every `EFFECTS_MAX_AGE_S`."""
        from lobster_roll.camera.simulated import LiveViewEffects

        now = time.monotonic()
        if self._effects is not None and now - self._effects[0] < EFFECTS_MAX_AGE_S:
            return self._effects[1]
        effects = LiveViewEffects()
        if self._failed_at is None or now - self._failed_at >= RETRY_S:
            try:
                effects = LiveViewEffects.from_options(self.truth().get("camera"))
            except (ControlError, ValueError) as e:
                log.debug("the simulated camera's effects cannot be read: %s", e)
        self._effects = (now, effects)
        return effects

    def film_offset_mm(self) -> float | None:
        """Where the gate centre is from the film's leading edge (None: no film, or not reachable)."""
        film = self._film()
        return None if film is None else film["offset_mm"]

    def film_strip(self) -> Any:
        """The `FilmStrip` in the simulator (None: no film, or not reachable)."""
        from lobster_roll.camera.simulated import FilmStrip

        film = self._film()
        return None if film is None else FilmStrip.from_truth(SimpleNamespace(**film))


_attached: ControlClient | None = None  # the control client the simulated camera reads, if any


def attach_camera(device_url: str, backend: Any = None) -> ControlClient | None:
    """Point the simulated camera at the film of the simulator at `device_url` (`socket://host:port`).

    When its control port answers, the camera follows that simulator's film and the client is
    returned. When it does not (the firmware in QEMU has no film model), the camera shows a labelled
    test pattern and None is returned. `backend` defaults to the simulated camera's.
    """
    global _attached
    from lobster_roll.camera import simulated

    backend = backend if backend is not None else simulated.BACKEND
    if _attached is not None:
        _attached.close()
        _attached = None
    try:
        client = ControlClient(control_url(device_url))
    except ValueError:
        client = None
    if client is not None and client.answers():
        backend.attach(client.film_offset_mm, film=client.film_strip, effects=client.camera_effects)
        _attached = client
        log.info("the simulated camera follows the film at %s", client.url)
        return client
    backend.show_test_pattern(simulated.NO_FILM_MODEL)
    log.info("no simulator control port next to %s: the simulated camera shows a test pattern", device_url)
    return None
