"""lobster_roll/sim/control.py and SimServer's control port: the film truth, film, faults and restarts.

The protocol client talks to the simulator on the protocol port as the app does; the control port reads
what the device cannot see and does what a person does to it by hand. These tests run in real time,
with short moves.
"""

import io
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

from lobster_roll import DEVICE_ENV, SIMULATE_ENV, simulated_camera
from lobster_roll.advance.strip import SIM_MAX_STRIP_MM, UNCUT_FRAMES, uncut_length_mm
from lobster_roll.camera import base
from lobster_roll.camera.simulated import NO_FILM_MODEL, SimulatedBackend, SimulatedCamera
from lobster_roll.capture.manual import ManualMode
from lobster_roll.device import protocol as p
from lobster_roll.device.client import DeviceCommandError, RobolobsterClient
from lobster_roll.device.clock import RealClock, VirtualClock
from lobster_roll.device.transport import SerialTransport
from lobster_roll.sim import control
from lobster_roll.sim.control import ControlClient, ControlError, ControlHandler, control_url
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, STEPS_PER_MM, FilmTruth, SimRobolobster
from lobster_roll.sim.server import SimServer

REPO = Path(__file__).resolve().parents[2]


def exact_film() -> FilmTruth:
    """A film on rollers with no calibration error and no backlash: it moves exactly as commanded."""
    return FilmTruth(mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP), backlash_mm=(0.0, 0.0))


def wait_until(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def grey(jpeg: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"), np.float64)


class ControlTestCase(unittest.TestCase):
    def server(self, sim: SimRobolobster | None = None, **kwargs) -> SimServer:
        server = SimServer(sim, port=0, control=True, **kwargs).start()
        self.addCleanup(server.close)
        return server

    def control(self, server: SimServer) -> ControlClient:
        assert server.control_url is not None
        c = ControlClient(server.control_url)
        self.addCleanup(c.close)
        return c

    def device(self, server: SimServer) -> RobolobsterClient:
        self.events: list[p.Event] = []
        client = RobolobsterClient(SerialTransport(server.url), RealClock(), on_event=self.events.append)
        self.addCleanup(client.close)
        client.connect()
        return client


class ServerTest(ControlTestCase):
    def test_control_port_is_the_next_port_up(self):
        server = self.server()
        host, port = server.address
        self.assertEqual(server.control_address, (host, port + 1))
        self.assertEqual(server.control_url, control_url(server.url))
        self.assertEqual(control_url("socket://localhost:5555"), "socket://localhost:5556")
        with self.assertRaises(ValueError):
            control_url("/dev/cu.usbmodem1")

    def test_no_control_port_unless_asked(self):
        server = SimServer(port=0).start()
        self.addCleanup(server.close)
        self.assertIsNone(server.control_url)
        self.assertFalse(ControlClient(control_url(server.url)).answers())

    def test_command_line_prints_both_ports_and_control_port_0_turns_it_off(self):
        for extra, want_control in (([], True), (["--control-port", "0"], False)):
            with self.subTest(extra=extra):
                proc = subprocess.Popen(
                    [sys.executable, "-m", "lobster_roll.sim", "--tcp", "0", *extra],
                    cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    env={**os.environ, "PYTHONUNBUFFERED": "1"},
                )
                self.addCleanup(self._stop, proc)
                assert proc.stdout is not None
                ready, _, _ = select.select([proc.stdout], [], [], 15)
                self.assertTrue(ready, "the server did not say where it listens")
                url = proc.stdout.readline().decode().split()[-1]
                if want_control:
                    line = proc.stdout.readline().decode().strip()
                    self.assertEqual(line, f"control port on {control_url(url)}")
                    with ControlClient(control_url(url)) as c:
                        self.assertEqual(c.truth()["device"]["state"], "IDLE")
                else:
                    self.assertFalse(ControlClient(control_url(url)).answers())

    @staticmethod
    def _stop(proc: subprocess.Popen) -> None:
        proc.terminate()
        proc.communicate(timeout=10)

    def test_several_control_connections_at_once(self):
        server = self.server()
        a, b = self.control(server), self.control(server)
        a.load("120 6×6")
        self.assertEqual(b.truth()["film"]["format"], "120 6×6")


class TruthTest(ControlTestCase):
    def test_truth_reports_film_device_and_sections(self):
        server = self.server()
        t = self.control(server).truth()
        film = t["film"]
        self.assertEqual(film["format"], "35 mm")
        self.assertEqual((film["strip_mm"], film["leader_mm"], film["pitch_mm"]), (228.0, 0.0, 38.0))
        self.assertEqual(film["offset_mm"], -96.5)  # fed 5 mm past the first section, 101.5 mm out
        self.assertEqual(film["leading_edge_mm"], -96.5)
        self.assertEqual(film["trailing_edge_mm"], -96.5 - 228.0)
        self.assertEqual(film["holders"], "first")
        self.assertFalse(film["in_gate"])
        self.assertIsNone(film["frame_in_gate"])
        self.assertEqual(t["device"]["state"], "IDLE")
        self.assertEqual(t["device"]["drive"], "off")
        self.assertEqual([s["x_mm"] for s in t["sections"]], [-101.5, 101.5])
        self.assertEqual([s["steps"] for s in t["sections"]], [0, 0])
        self.assertEqual([s["holds_film"] for s in t["sections"]], [True, False])
        self.assertEqual([s["coil"] for s in t["sections"]], ["off", "off"])

    def test_truth_follows_a_move(self):
        sim = SimRobolobster(film=exact_film())
        server = self.server(sim)
        c, device = self.control(server), self.device(server)
        motion = device.move_mm(10.0)
        self.assertTrue(wait_until(lambda: c.truth()["device"]["drive"] == "on", 2.0))
        mid = c.truth()
        self.assertEqual([s["coil"] for s in mid["sections"]], ["on", "on"])
        motion.wait(10)
        t = c.truth()
        self.assertAlmostEqual(t["film"]["offset_mm"], -86.5, delta=0.05)
        self.assertAlmostEqual(t["device"]["pos_mm"], 10.0, delta=0.01)
        self.assertAlmostEqual(t["sections"][0]["steps"], 10 * STEPS_PER_MM, delta=1)
        self.assertGreater(t["sections"][1]["steps"], t["sections"][0]["steps"])  # downstream leads
        self.assertEqual(t["device"]["drive"], "off")


class LoadTest(ControlTestCase):
    def setUp(self):
        self.c = self.control(self.server())

    def test_uncut_rolls_default_to_the_first_frame_count_and_no_leader(self):
        for fmt, pitch in (("35 mm", 38.0), ("120 6×4.5", 47.0), ("120 6×6", 63.0), ("120 6×7", 77.0),
                           ("120 6×9", 92.0)):
            with self.subTest(fmt=fmt):
                film = self.c.load(fmt, uncut=True)["film"]
                frames = UNCUT_FRAMES[fmt][0]
                self.assertEqual(film["format"], fmt)
                self.assertTrue(film["uncut"])
                self.assertEqual(film["pitch_mm"], pitch)
                self.assertEqual(film["frames"], frames)
                self.assertEqual(film["strip_mm"], uncut_length_mm(frames, pitch))
                self.assertEqual(film["leader_mm"], 0.0)
                self.assertEqual(film["offset_mm"], -96.5)
        film = self.c.load("35 mm", uncut=True, frames=24)["film"]
        self.assertEqual((film["strip_mm"], film["frames"]), (912.0, 24))
        self.assertEqual(self.c.load("35 mm", uncut=True)["film"]["strip_mm"], 1368.0)
        self.assertEqual(self.c.load("35 mm", uncut=True, leader_mm=70)["film"]["leader_mm"], 70.0)

    def test_strips_by_length_by_frames_or_the_formats_default(self):
        film = self.c.load("35 mm", length_mm=150, leader_mm=70)["film"]
        self.assertEqual((film["strip_mm"], film["leader_mm"], film["length_mm"]), (150.0, 70.0, 220.0))
        self.assertFalse(film["uncut"])
        film = self.c.load("120 6×7", frames=2)["film"]
        self.assertEqual((film["strip_mm"], film["leader_mm"]), (154.0, 0.0))
        self.assertEqual(self.c.load("120 6×9")["film"]["strip_mm"], 184.0)  # 2 frames, the default strip
        self.assertEqual(self.c.load("35 mm", length_mm=SIM_MAX_STRIP_MM)["film"]["strip_mm"], SIM_MAX_STRIP_MM)

    def test_refusals(self):
        before = self.c.truth()
        for params in (
            {"format": "70 mm"},
            {"format": "35 mm", "length_mm": SIM_MAX_STRIP_MM + 1},
            {"format": "35 mm", "length_mm": 0},
            {"format": "35 mm", "length_mm": 200, "frames": 5},
            {"format": "35 mm", "uncut": True, "length_mm": 1368},
            {"format": "35 mm", "frames": 0},
            {"format": "35 mm", "frames": 2.5},
            {"format": "35 mm", "leader_mm": -1},
            {"format": "35 mm", "leader_mm": 1000},
            {"format": "35 mm", "colour": "red"},
            {},
        ):
            with self.subTest(params=params), self.assertRaises(ControlError):
                self.c.request("load", **params)
        self.assertEqual(self.c.truth(), before)

    def test_unload_empties_the_device_and_the_film_no_longer_moves(self):
        server = self.server()
        c, device = self.control(server), self.device(server)
        t = c.unload()
        self.assertIsNone(t["film"])
        self.assertEqual([s["holds_film"] for s in t["sections"]], [False, False])
        device.move_mm(2.0).wait(5)
        self.assertIsNone(c.truth()["film"])
        self.assertIsNone(c.film_offset_mm())
        self.assertIsNone(c.film_strip())
        self.assertEqual(c.load("35 mm")["film"]["offset_mm"], -96.5)


class FaultTest(ControlTestCase):
    def test_a_fault_through_the_control_port_reaches_the_protocol_client(self):
        server = self.server()
        c, device = self.control(server), self.device(server)
        c.fault("busy")
        with self.assertRaises(DeviceCommandError) as cm:
            device.move_mm(1.0)
        self.assertEqual(cm.exception.code, p.ErrorCode.BUSY)
        device.move_mm(1.0).wait(5)  # count=1: only the next one

    def test_a_jam_is_seen_only_in_the_truth_the_device_still_reports_done(self):
        server = self.server()
        c, device = self.control(server), self.device(server)
        c.fault("jam")
        self.assertTrue(c.truth()["film"]["jammed"])
        done = device.move_mm(5.0).wait(5)
        self.assertIsInstance(done, p.DoneEvent)
        self.assertEqual(c.truth()["film"]["offset_mm"], -96.5)
        c.clear("jam")
        self.assertFalse(c.truth()["film"]["jammed"])

    def test_slip_with_an_explicit_rate(self):
        c = self.control(self.server())
        c.fault("slip:rate=0.02")
        self.assertEqual(c.truth()["film"]["slip_rate"], 0.02)
        c.clear()
        self.assertEqual(c.truth()["film"]["slip_rate"], 0.0)

    def test_disconnect_drops_the_protocol_link(self):
        server = self.server()
        c = self.control(server)
        lost: list[str] = []
        device = RobolobsterClient(SerialTransport(server.url), RealClock(), on_disconnect=lost.append)
        self.addCleanup(device.close)
        device.connect()
        c.fault("disconnect")
        self.assertTrue(wait_until(lambda: bool(lost)))
        self.assertEqual(c.truth()["device"]["state"], "IDLE")  # the control port is not the device link

    def test_bad_faults_are_refused(self):
        c = self.control(self.server())
        for spec in ("melt", "slip:rate=2", "stall"):
            with self.subTest(spec=spec), self.assertRaises(ControlError):
                c.fault(spec)
        with self.assertRaises(ControlError):
            c.request("fault")


class ResetTest(ControlTestCase):
    def test_reset_restarts_the_device_fresh_with_the_same_film(self):
        server = self.server()
        c, device = self.control(server), self.device(server)
        c.load("120 6×6", leader_mm=70)
        device.set_config("pitch_mm", 63.0)
        device.move_mm(5.0).wait(5)
        c.fault("slip:rate=0.1")
        t = c.reset()
        self.assertEqual(t["film"]["format"], "120 6×6")
        self.assertEqual((t["film"]["leader_mm"], t["film"]["offset_mm"], t["film"]["slip_rate"]), (70.0, -96.5, 0.0))
        self.assertEqual(t["device"]["pos_mm"], 0.0)
        self.assertEqual([s["steps"] for s in t["sections"]], [0, 0])
        self.assertTrue(wait_until(lambda: any(isinstance(e, p.BootEvent) for e in self.events)))
        device.connect()
        self.assertIsNone(device.get_config("pitch_mm"))  # the settings are a new device's


class SubscribeTest(ControlTestCase):
    def test_pushes_on_change_at_most_20_a_second_and_none_while_idle(self):
        server = self.server()
        c, device = self.control(server), self.device(server)
        got: list[dict] = []
        sub = c.subscribe(got.append)
        self.assertTrue(wait_until(lambda: len(got) >= 1))  # the current truth first
        time.sleep(0.3)
        self.assertEqual(len(got), 1, "nothing changed, nothing sent")

        motion = device.move_mm(8.0)
        start, n0 = time.monotonic(), len(got)
        motion.wait(10)
        elapsed = time.monotonic() - start
        pushed = len(got) - n0
        self.assertGreater(pushed, 5)
        self.assertLessEqual(pushed, 20 * elapsed + 3)
        offsets = [t["film"]["offset_mm"] for t in got[n0:]]
        self.assertEqual(offsets, sorted(offsets))
        self.assertTrue(wait_until(lambda: got[-1]["device"]["state"] == "IDLE"))

        c.unload()
        self.assertTrue(wait_until(lambda: got[-1]["film"] is None))
        sub.close()
        count = len(got)
        c.load("35 mm")
        time.sleep(0.2)
        self.assertEqual(len(got), count, "a closed subscription sends nothing")


class LineTest(ControlTestCase):
    def test_raw_lines_unknown_commands_and_bad_json(self):
        server = self.server()
        assert server.control_address is not None
        with socket.create_connection(server.control_address, timeout=5) as s:
            f = s.makefile("rwb")

            def ask(raw: bytes) -> dict:
                f.write(raw + b"\n")
                f.flush()
                return json.loads(f.readline())

            self.assertEqual(ask(b'{"id":7,"cmd":"truth"}')["id"], 7)
            self.assertTrue(ask(b'{"id":7,"cmd":"truth"}')["ok"])
            self.assertEqual(ask(b'{"id":8,"cmd":"fly"}'), {"id": 8, "ok": False, "err": mock.ANY})
            self.assertFalse(ask(b"not json")["ok"])
            self.assertFalse(ask(b'{"id":9}')["ok"])
            self.assertFalse(ask(b'{"id":10,"cmd":"truth","x":1}')["ok"])

    def test_the_handler_works_in_process_without_a_server(self):
        sim = SimRobolobster(VirtualClock())
        h = ControlHandler(sim)
        self.assertEqual(h.request("load", format="35 mm", uncut=True)["truth"]["film"]["strip_mm"], 1368.0)
        h.request("fault", spec="jam")
        self.assertTrue(sim.film.jammed)
        with self.assertRaises(ControlError):
            h.request("subscribe")
        sim.close()


class CameraTest(ControlTestCase):
    def test_the_camera_frame_shifts_by_one_pitch_after_advance(self):
        server = self.server(SimRobolobster(film=exact_film()))
        c, device = self.control(server), self.device(server)
        device.set_config("pitch_mm", 38.0)
        device.set_config("cruise_mm_s", 9.0)  # the device's top speed: a shorter test
        device.move_mm(96.5 + 19.0).wait(30)  # frame 1 centred in the gate
        camera = SimulatedCamera(c.film_offset_mm, film=c.film_strip)
        before_offset = camera.film_offset_mm()
        assert before_offset is not None
        self.assertAlmostEqual(before_offset, 19.0, delta=0.05)
        before = camera.live_view_frame()
        device.advance(1).wait(30)
        after_offset = camera.film_offset_mm()
        assert after_offset is not None
        self.assertAlmostEqual(after_offset - before_offset, 38.0, delta=0.05)
        after = camera.live_view_frame()
        self.assertGreater(np.abs(grey(after) - grey(before)).mean(), 5.0, "the picture changed")
        # What a camera looking at the same strip one pitch on shows: the same image.
        strip = c.film_strip()
        expected = SimulatedCamera(lambda: 19.0 + 38.0, film=strip).live_view_frame()
        self.assertLess(np.abs(grey(after) - grey(expected)).mean(), 1.0)
        self.assertEqual(c.truth()["film"]["frame_in_gate"], 2.0)

    def test_attach_camera_follows_the_simulator_through_its_control_port(self):
        server = self.server()
        backend = SimulatedBackend()
        client = control.attach_camera(server.url, backend)
        self.addCleanup(control.attach_camera, "socket://127.0.0.1:1", SimulatedBackend())  # closes it
        self.assertIsNotNone(client)
        camera = backend.open(backend.info())
        self.assertIsNone(camera.test_pattern)
        self.assertEqual(camera.film_offset_mm(), -96.5)
        assert client is not None
        client.load("120 6×7")
        strip = camera.strip
        assert strip is not None
        self.assertEqual((strip.format.name, strip.format.width_mm, strip.strip_mm), ("120 6×7", 61.5, 154.0))

    def test_without_a_control_port_the_camera_shows_a_labelled_test_pattern(self):
        server = SimServer(port=0).start()  # what the firmware in QEMU looks like: no control port
        self.addCleanup(server.close)
        backend = SimulatedBackend()
        self.assertIsNone(control.attach_camera(server.url, backend))
        camera = backend.open(backend.info())
        self.assertEqual(camera.test_pattern, NO_FILM_MODEL)
        self.assertEqual(NO_FILM_MODEL, "Test pattern: this device has no film model (QEMU).")
        self.assertIsNone(camera.film_offset_mm())
        frame = np.asarray(Image.open(io.BytesIO(camera.live_view_frame())).convert("RGB"), np.float64)
        h, w, _ = frame.shape
        band = frame[: h // 20]
        self.assertLess(np.median(band), 40, "the label band is dark")
        self.assertGreater(band.max(), 200, "with light text in it")
        bars = frame[h // 3]
        self.assertGreater(np.ptp(bars[:, 0] - bars[:, 2]), 100, "colour bars")
        shot = camera.capture(Path(self.enterContext(tempfile.TemporaryDirectory())), "frame-01")
        self.assertTrue(shot.exists())
        self.assertIsNone(camera.shots[-1].film_offset_mm)
        backend.attach(None)
        self.assertIsNone(backend.open(backend.info()).test_pattern)

    def test_a_socket_device_selects_the_simulated_camera(self):
        cases = (
            ({DEVICE_ENV: "socket://localhost:5555"}, True),
            ({DEVICE_ENV: "/dev/cu.usbmodem1"}, False),
            ({SIMULATE_ENV: "1"}, True),
            ({}, False),
        )
        for env, expected in cases:
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                for key in (DEVICE_ENV, SIMULATE_ENV):
                    if key not in env:
                        os.environ.pop(key, None)
                self.assertIs(simulated_camera(), expected)
                if expected:
                    self.assertEqual([c.backend for c in base.list_cameras()], ["simulated"])

    def test_manual_mode_attaches_the_camera_to_a_socket_simulator(self):
        server = self.server()
        transport = SerialTransport(server.url)
        client = mock.Mock(transport=transport)
        with mock.patch.dict(os.environ, {DEVICE_ENV: server.url}), \
                mock.patch.object(control, "attach_camera") as attach:
            os.environ.pop(SIMULATE_ENV, None)
            ManualMode._attach_simulated_camera(client)
        attach.assert_called_once_with(server.url)


class SimRobolobsterTest(unittest.TestCase):
    """The simulator methods the control port is built on."""

    def test_load_film_keeps_the_rollers_and_power_cycle_keeps_the_film(self):
        sim = SimRobolobster(VirtualClock(), film=FilmTruth(mm_per_step=(0.01, 0.0099)))
        self.addCleanup(sim.close)
        sim.inject("jam")
        sim.load_film(control.film_to_load(sim.film, format="120 6×9", uncut=True))
        self.assertEqual(sim.film.mm_per_step, (0.01, 0.0099))
        self.assertFalse(sim.film.jammed)
        self.assertEqual((sim.film.strip_mm, sim.film.pitch_mm, sim.film.uncut), (736.0, 92.0, True))
        sim.request(p.ConfigSet(id=1, key="pitch_mm", value=92.0))
        sim.request(p.Move(id=2, mm=20.0))
        sim.run()
        self.assertGreater(sim.steps[0], 0)
        sim.power_cycle()
        self.assertEqual(sim.steps, [0.0, 0.0])
        self.assertEqual(sim.film.leading_edge_mm, -96.5)
        self.assertEqual((sim.film.format, sim.film.mm_per_step), ("120 6×9", (0.01, 0.0099)))
        self.assertIsNone(sim.config["pitch_mm"])
        self.assertIn(p.BootEvent(reason="por"), sim.drain_events())

    def test_empty_film_is_never_held(self):
        empty = FilmTruth.empty()
        self.assertFalse(empty.has_film)
        self.assertEqual(empty.holding(), ())
        self.assertEqual(empty.drive((100.0, 100.0), 1), 0.0)


if __name__ == "__main__":
    unittest.main()
