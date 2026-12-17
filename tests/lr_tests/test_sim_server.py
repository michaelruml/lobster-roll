"""lobster_roll/sim/__main__.py and server.py: the simulator served over TCP (`socket://`).

The client reaches it with the same `SerialTransport` it uses for QEMU and the real device. These
tests run in real time, with short moves.
"""

import io
import os
import select
import socket
import subprocess
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from lobster_roll.device import protocol as p
from lobster_roll.device.client import DeviceCommandError, RobolobsterClient
from lobster_roll.device.clock import RealClock
from lobster_roll.device.transport import SerialTransport
from lobster_roll.sim.__main__ import main
from lobster_roll.sim.robolobster import GARBAGE, STEPS_PER_MM, SimRobolobster
from lobster_roll.sim.server import SimServer, SocketTransport, parse_fault

REPO = Path(__file__).resolve().parents[2]


def steps(mm: float) -> float:
    """`mm` rounded to whole drive steps at the built-in calibration, as the device reports it."""
    return round(round(mm * STEPS_PER_MM) / STEPS_PER_MM, 3)


def wait_until(predicate, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class ServerTestCase(unittest.TestCase):
    def client(self, url: str) -> RobolobsterClient:
        self.events: list[p.Event] = []
        self.lost: list[str] = []
        client = RobolobsterClient(
            SerialTransport(url), RealClock(), on_event=self.events.append, on_disconnect=self.lost.append
        )
        self.addCleanup(client.close)
        return client

    def server(self, **kwargs) -> SimServer:
        server = SimServer(port=0, **kwargs).start()
        self.addCleanup(server.close)
        return server


class CommandLineTest(ServerTestCase):
    def test_serves_hello_and_move_on_a_random_port(self):
        proc = subprocess.Popen(
            [sys.executable, "-m", "lobster_roll.sim", "--tcp", "0"],
            cwd=REPO,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        self.addCleanup(self.stop, proc)
        assert proc.stdout is not None
        ready, _, _ = select.select([proc.stdout], [], [], 15)
        self.assertTrue(ready, "the server did not say where it listens")
        banner = proc.stdout.readline().decode().strip()
        self.assertRegex(banner, r"^listening on socket://127\.0\.0\.1:\d+$")
        url = banner.split()[-1]
        self.assertNotEqual(url.rsplit(":", 1)[1], "0")

        client = self.client(url)
        hello = client.connect()
        self.assertEqual(hello.device, "Robolobster")
        self.assertTrue(client.ready)
        self.assertFalse(client.unverified)
        end = client.move_mm(2.0).wait(10)
        self.assertIsInstance(end, p.DoneEvent)
        self.assertAlmostEqual(end.moved_mm, steps(2.0), places=3)
        self.assertAlmostEqual(client.status().pos_mm, steps(2.0), places=3)
        client.close()

        proc.terminate()
        _, err = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 0, err.decode())

    @staticmethod
    def stop(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=5)  # also closes the pipes

    def test_a_bad_fault_is_refused_before_listening(self):
        for spec in ("cosmic_ray", "slip:rate=2", "jam:at_mm=-1", "busy:count", "slow:ms=1,extra=2"):
            with self.subTest(spec=spec):
                with self.assertRaises(SystemExit) as caught, redirect_stderr(io.StringIO()):
                    main(["--tcp", "0", "--fault", spec])
                self.assertEqual(caught.exception.code, 2)


class ParseFaultTest(unittest.TestCase):
    def test_kinds_and_values(self):
        self.assertEqual(parse_fault("long_line"), ("long_line", {}))
        self.assertEqual(parse_fault("jam:at_mm=30"), ("jam", {"at_mm": 30}))
        self.assertEqual(parse_fault("slip:rate=0.05"), ("slip", {"rate": 0.05}))
        self.assertEqual(parse_fault("busy:count=none"), ("busy", {"count": None}))
        self.assertEqual(
            parse_fault("reset: reason=brownout, at_mm=2.5"), ("reset", {"reason": "brownout", "at_mm": 2.5})
        )
        self.assertEqual(parse_fault("garbage:data=\\xff\\xfe\\n"), ("garbage", {"data": b"\xff\xfe\n"}))

    def test_refuses_nonsense(self):
        for spec in ("", "nope", "jam:at_mm", "jam:=3"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                parse_fault(spec)


class ServerTest(ServerTestCase):
    def test_the_device_outlives_a_connection(self):
        server = self.server()
        first = self.client(server.url)
        first.connect()
        first.move_mm(1.0).wait(10)
        self.assertTrue(wait_until(lambda: any(isinstance(e, p.BootEvent) for e in self.events)))
        first.close()

        second = self.client(server.url)  # a new link, the same device: no second boot
        second.connect()
        self.assertAlmostEqual(second.status().pos_mm, steps(1.0), places=3)
        time.sleep(0.1)
        self.assertFalse(any(isinstance(e, p.BootEvent) for e in self.events))
        self.assertTrue(wait_until(lambda: server.connections == 2))

    def test_faults_from_the_command_line_apply_to_the_first_client(self):
        server = self.server(faults=[parse_fault("busy"), parse_fault("garbage")])
        client = self.client(server.url)
        client.connect()  # the garbage line is logged and skipped
        with self.assertRaises(DeviceCommandError) as caught:
            client.move_mm(1.0)
        self.assertEqual(caught.exception.code, p.ErrorCode.BUSY)
        self.assertIsInstance(client.move_mm(1.0).wait(10), p.DoneEvent)

    def test_a_disconnect_drops_the_client_and_the_next_one_gets_in(self):
        server = self.server(faults=[parse_fault("disconnect:at_mm=1")])
        client = self.client(server.url)
        client.connect()
        client.move_mm(5.0)
        self.assertTrue(wait_until(lambda: bool(self.lost)), "the client did not notice the hang-up")
        self.assertFalse(client.connected)

        again = self.client(server.url)
        again.connect()
        status = again.status()
        self.assertEqual(status.state, p.State.IDLE)
        self.assertLess(status.pos_mm, 2.0)  # stopped where the cable came out

    def test_unverified(self):
        server = self.server(sim=SimRobolobster(pinmap_verified=False))
        client = self.client(server.url)
        client.connect()
        self.assertTrue(client.unverified)
        with self.assertRaises(DeviceCommandError) as caught:
            client.move_mm(1.0)
        self.assertEqual(caught.exception.code, p.ErrorCode.NOT_CONFIGURED)


class SocketTransportTest(unittest.TestCase):
    def setUp(self):
        a, b = socket.socketpair()
        self.peer = a
        self.transport = SocketTransport(b, "pair")
        self.addCleanup(a.close)
        self.addCleanup(self.transport.close)

    def test_lines_raw_bytes_and_timeout(self):
        self.transport.write_line(b'{"ev":"boot"}')
        self.transport.write_raw(GARBAGE)
        self.assertEqual(self.peer.recv(4096), b'{"ev":"boot"}\n' + GARBAGE)
        self.peer.sendall(b"one\r\ntw")
        self.assertEqual(self.transport.read_line(1), b"one")
        self.assertIsNone(self.transport.read_line(0.05))  # half a line is not a line
        self.peer.sendall(b"o\n")
        self.assertEqual(self.transport.read_line(1), b"two")

    def test_hang_up(self):
        self.peer.sendall(b"last\n")
        self.peer.close()
        self.assertEqual(self.transport.read_line(1), b"last")
        with self.assertRaises(OSError):
            self.transport.read_line(1)
        self.assertTrue(self.transport.ended.is_set())
        self.assertFalse(self.transport.is_open)

    def test_close_from_another_thread_ends_a_read(self):
        threading.Timer(0.05, self.transport.close).start()
        with self.assertRaises(OSError):
            self.transport.read_line(None)


if __name__ == "__main__":
    unittest.main()
