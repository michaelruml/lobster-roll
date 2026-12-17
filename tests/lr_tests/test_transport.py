"""lobster_roll/device/transport.py: line framing (SPEC §1), SerialTransport over a fake pyserial
port, the in-memory LoopbackTransport pair, and discover_devices over fake port listings."""

import socket
import threading
import time
import unittest
from types import SimpleNamespace

from lobster_roll.device import protocol as p
from lobster_roll.device.protocol import MAX_LINE, ErrorCode, ProtocolError
from lobster_roll.device.transport import (
    LineSplitter,
    LoopbackTransport,
    SerialTransport,
    Transport,
    TransportError,
    discover_devices,
)


class FakeSerial:
    """Stands in for what serial_for_url returns: bytes to read are queued with `incoming`."""

    def __init__(self, url, **kwargs):
        self.url = url
        self.kwargs = kwargs
        self.is_open = False
        self.written = bytearray()
        self._rx = bytearray()
        self._cond = threading.Condition()
        self.fail_open = False
        self.fail_read = False
        self.opens = 0

    def open(self):
        if self.fail_open:
            raise OSError("no such device")
        self.is_open = True
        self.opens += 1

    def close(self):
        self.is_open = False

    def incoming(self, data: bytes):
        with self._cond:
            self._rx += data
            self._cond.notify_all()

    @property
    def in_waiting(self):
        return len(self._rx)

    def read(self, size=1):
        if self.fail_read:
            raise OSError("device disconnected")
        with self._cond:
            if not self._rx:
                self._cond.wait(self.kwargs.get("timeout") or 0)
            data = bytes(self._rx[:size])
            del self._rx[:size]
            return data

    def write(self, data):
        self.written += data
        return len(data)

    def flush(self):
        pass


class SplitterTest(unittest.TestCase):
    def lines(self, *chunks: bytes) -> list[bytes]:
        s = LineSplitter()
        for chunk in chunks:
            s.feed(chunk)
        out = []
        while (line := s.next_line()) is not None:
            out.append(line)
        return out

    def test_lines_across_chunks(self):
        self.assertEqual(self.lines(b'{"a"', b':1}\n{"b":2}\n{"c"'), [b'{"a":1}', b'{"b":2}'])

    def test_crlf_and_empty_lines(self):
        self.assertEqual(self.lines(b"x\r\n\n\r\ny\n"), [b"x", b"", b"", b"y"])

    def test_longest_line_passes(self):
        line = b"a" * (MAX_LINE - 1)  # with its "\n", exactly MAX_LINE bytes
        self.assertEqual(self.lines(line + b"\n"), [line])

    def test_overlong_line_is_discarded_up_to_the_next_newline(self):
        out = self.lines(b"b" * 300, b"b" * 300, b"tail\n{}\n")
        self.assertEqual(len(out), 2)
        self.assertEqual(len(out[0]), MAX_LINE)
        self.assertEqual(out[1], b"{}")
        # the cut line still reads as too long, so the device answers LINE_TOO_LONG
        with self.assertRaises(ProtocolError) as cm:
            p.decode_request(out[0])
        self.assertEqual(cm.exception.code, ErrorCode.LINE_TOO_LONG)
        self.assertIsNone(cm.exception.id)


class SerialTransportTest(unittest.TestCase):
    def setUp(self):
        self.ports: list[FakeSerial] = []

        def factory(url, **kwargs):
            port = FakeSerial(url, **kwargs)
            self.ports.append(port)
            return port

        self.t = SerialTransport("/dev/cu.usbmodemTEST", factory=factory)
        self.addCleanup(self.t.close)

    def test_is_a_transport(self):
        self.assertIsInstance(self.t, Transport)
        self.assertIsInstance(LoopbackTransport.pair()[0], Transport)

    def test_open_passes_url_and_does_not_open_early(self):
        self.assertFalse(self.t.is_open)
        self.t.open()
        self.assertTrue(self.t.is_open)
        port = self.ports[0]
        self.assertEqual(port.url, "/dev/cu.usbmodemTEST")
        self.assertTrue(port.kwargs["do_not_open"])
        self.assertEqual(port.opens, 1)
        self.t.open()  # opening again is a no-op
        self.assertEqual(len(self.ports), 1)

    def test_open_failure_raises_transport_error(self):
        def factory(url, **kwargs):
            port = FakeSerial(url, **kwargs)
            port.fail_open = True
            return port

        t = SerialTransport("/dev/cu.gone", factory=factory)
        with self.assertRaises(TransportError):
            t.open()
        self.assertFalse(t.is_open)

    def test_write_line_adds_newline_once(self):
        self.t.open()
        self.t.write_line(b'{"id":1,"cmd":"ping"}')
        self.t.write_line(b'{"id":2,"cmd":"ping"}\n')
        self.assertEqual(bytes(self.ports[0].written), b'{"id":1,"cmd":"ping"}\n{"id":2,"cmd":"ping"}\n')

    def test_read_line(self):
        self.t.open()
        self.ports[0].incoming(b'{"id":1,"ok":true,"pong":true}\r\n{"ev":"log"')
        self.assertEqual(self.t.read_line(1.0), b'{"id":1,"ok":true,"pong":true}')
        self.assertIsNone(self.t.read_line(0.1))  # the second line is not complete yet
        self.ports[0].incoming(b',"level":"info","msg":"x"}\n')
        self.assertEqual(self.t.read_line(1.0), b'{"ev":"log","level":"info","msg":"x"}')

    def test_read_line_times_out(self):
        self.t.open()
        start = time.monotonic()
        self.assertIsNone(self.t.read_line(0.15))
        self.assertGreaterEqual(time.monotonic() - start, 0.14)

    def test_read_line_waits_for_a_late_line(self):
        self.t.open()
        timer = threading.Timer(0.1, self.ports[0].incoming, args=(b"late\n",))
        timer.start()
        self.addCleanup(timer.cancel)
        self.assertEqual(self.t.read_line(2.0), b"late")

    def test_reopen_drops_a_partial_line(self):
        self.t.open()
        self.ports[0].incoming(b"half a li")
        self.assertIsNone(self.t.read_line(0.05))
        self.t.close()
        self.t.open()
        self.ports[1].incoming(b"ne\n{}\n")
        # the buffered "half a li" is gone; the device's "ne" is read as its own (broken) line
        self.assertEqual(self.t.read_line(1.0), b"ne")
        self.assertEqual(self.t.read_line(1.0), b"{}")

    def test_closed_or_broken_port_raises(self):
        with self.assertRaises(TransportError):
            self.t.write_line(b"{}")
        with self.assertRaises(TransportError):
            self.t.read_line(0.1)
        self.t.open()
        self.ports[0].fail_read = True
        with self.assertRaises(TransportError):
            self.t.read_line(0.1)
        self.t.close()
        self.assertFalse(self.t.is_open)
        self.t.close()  # closing twice is fine

    def test_socket_url_against_a_real_server(self):
        """pyserial's own socket:// handler, against a one-line echo server on a free port."""
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        port = server.getsockname()[1]

        def echo():
            conn, _ = server.accept()
            with conn:
                data = b""
                while not data.endswith(b"\n"):
                    data += conn.recv(64)
                conn.sendall(data.upper())

        thread = threading.Thread(target=echo, daemon=True)
        thread.start()
        t = SerialTransport(f"socket://127.0.0.1:{port}")
        t.open()
        self.addCleanup(t.close)
        t.write_line(b'{"id":1}')
        self.assertEqual(t.read_line(5.0), b'{"ID":1}')
        thread.join(5)


class LoopbackTransportTest(unittest.TestCase):
    def setUp(self):
        self.host, self.dev = LoopbackTransport.pair()

    def test_both_ways(self):
        self.assertTrue(self.host.is_open and self.dev.is_open)
        self.host.write_line(b'{"id":1,"cmd":"hello"}')
        self.assertEqual(self.dev.read_line(1.0), b'{"id":1,"cmd":"hello"}')
        self.dev.write_line(b'{"id":1,"ok":true}\n')
        self.assertEqual(self.host.read_line(1.0), b'{"id":1,"ok":true}')

    def test_timeout(self):
        self.assertIsNone(self.host.read_line(0.05))

    def test_raw_bytes_are_framed_like_serial(self):
        self.dev.write_raw(b"\x00\xffgar")
        self.dev.write_raw(b"bage\n" + b"x" * 600 + b"\n{}\n")
        self.assertEqual(self.host.read_line(1.0), b"\x00\xffgarbage")
        self.assertEqual(len(self.host.read_line(1.0) or b""), MAX_LINE)
        self.assertEqual(self.host.read_line(1.0), b"{}")

    def test_blocking_read_wakes_on_write_from_another_thread(self):
        timer = threading.Timer(0.05, self.dev.write_line, args=(b"hi",))
        timer.start()
        self.assertEqual(self.host.read_line(None), b"hi")

    def test_close_hangs_up_after_the_lines_already_sent(self):
        self.dev.write_line(b"last")
        self.dev.close()
        self.assertFalse(self.dev.is_open)
        self.assertEqual(self.host.read_line(1.0), b"last")
        with self.assertRaises(TransportError):
            self.host.read_line(1.0)
        self.assertFalse(self.host.is_open)
        with self.assertRaises(TransportError):
            self.host.write_line(b"anyone?")
        with self.assertRaises(TransportError):
            self.host.open()

    def test_hang_up_wakes_a_blocked_reader(self):
        threading.Timer(0.05, self.dev.close).start()
        with self.assertRaises(TransportError):
            self.host.read_line(None)

    def test_closed_end_refuses(self):
        self.host.close()
        with self.assertRaises(TransportError):
            self.host.write_line(b"{}")
        with self.assertRaises(TransportError):
            self.host.read_line(0.05)

    def test_unpaired_end_cannot_open(self):
        with self.assertRaises(TransportError):
            LoopbackTransport().open()


def port(device, product, vid: int | None = 0x303A, pid: int | None = 0x1001, serial_number: str | None = "F412FA6B1C30"):
    return SimpleNamespace(
        device=device, product=product, vid=vid, pid=pid, serial_number=serial_number, description=str(product)
    )


class DiscoverTest(unittest.TestCase):
    PORTS = [
        port("/dev/cu.usbmodem2", "Robolobster", serial_number="B"),
        port("/dev/cu.Bluetooth-Incoming-Port", None, vid=None, pid=None, serial_number=None),
        port("/dev/cu.usbmodem1", "Robolobster", serial_number="A"),
        port("/dev/cu.usbserial-1", "CP2102 USB to UART", vid=0x10C4, pid=0xEA60),
        port("/dev/cu.usbmodem3", "Robolobster", vid=0x1209, pid=0x0001, serial_number="C"),
    ]

    def test_matches_product_string_sorted(self):
        found = discover_devices(ports=lambda: self.PORTS)
        self.assertEqual([d.url for d in found], ["/dev/cu.usbmodem1", "/dev/cu.usbmodem2", "/dev/cu.usbmodem3"])
        self.assertEqual(found[0].serial_number, "A")
        self.assertEqual(found[0].vid, 0x303A)

    def test_vid_pid_narrow_the_match(self):
        self.assertEqual([d.url for d in discover_devices(vid=0x1209, ports=lambda: self.PORTS)], ["/dev/cu.usbmodem3"])
        self.assertEqual(len(discover_devices(vid=0x303A, pid=0x1001, ports=lambda: self.PORTS)), 2)
        self.assertEqual(discover_devices(pid=0x9999, ports=lambda: self.PORTS), [])

    def test_real_port_listing_runs(self):
        self.assertIsInstance(discover_devices(), list)


if __name__ == "__main__":
    unittest.main()
