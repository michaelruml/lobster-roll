"""lobster_roll/calibration/calib_block.py: the `calib` block of protocol/CALIB.md, against the golden
vectors in protocol/examples/calib/vectors.ndjson that the firmware's calib.c is tested against too
(firmware/test/host/test_calib.c). Writing a block to the simulator makes `hello` report
`calibrated: true`."""

import base64
import json
import os
import struct
import unittest
import zlib

from lobster_roll.calibration.calib_block import BLOCK_LEN, CalibBlock, CalibBlockError
from lobster_roll.device import protocol as p
from lobster_roll.device.clock import VirtualClock
from lobster_roll.sim.robolobster import DEFAULT_MM_PER_STEP, SimRobolobster

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VECTORS = os.path.join(REPO, "protocol", "examples", "calib", "vectors.ndjson")


def load_vectors() -> list[dict]:
    with open(VECTORS, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class GoldenVectorsTest(unittest.TestCase):
    def setUp(self):
        self.vectors = load_vectors()
        self.readable = [v for v in self.vectors if "why" not in v]
        self.refused = [v for v in self.vectors if "why" in v]

    def test_the_vectors_cover_both_kinds(self):
        self.assertGreaterEqual(len(self.readable), 5)
        self.assertGreaterEqual(len(self.refused), 10)
        self.assertEqual(len({v["name"] for v in self.vectors}), len(self.vectors))

    def test_readable_blocks_decode_to_exactly_their_values(self):
        for v in self.readable:
            with self.subTest(v["name"]):
                self.assertEqual(len(v["block"]), BLOCK_LEN)
                c = CalibBlock.decode(v["block"])
                self.assertEqual(c.mm_per_step, tuple(v["mm_per_step"]))
                self.assertEqual(c.trim, v["trim"])
                self.assertEqual(c.backlash_mm, v["backlash_mm"])

    def test_their_values_encode_to_exactly_the_block(self):
        for v in self.readable:
            with self.subTest(v["name"]):
                c = CalibBlock(mm_per_step=tuple(v["mm_per_step"]), trim=v["trim"], backlash_mm=v["backlash_mm"])
                self.assertEqual(c.encode(), v["block"])

    def test_refused_blocks_give_the_vectors_reason(self):
        for v in self.refused:
            with self.subTest(v["name"]):
                with self.assertRaises(CalibBlockError) as cm:
                    CalibBlock.decode(v["block"])
                self.assertEqual(str(cm.exception), v["why"])

    def test_the_estimate_is_the_first_vector(self):
        first = self.vectors[0]
        self.assertEqual(CalibBlock().encode(), first["block"])
        self.assertEqual(CalibBlock(mm_per_step=(DEFAULT_MM_PER_STEP, DEFAULT_MM_PER_STEP)).encode(), first["block"])
        est = CalibBlock.estimate()
        self.assertEqual(est, CalibBlock.decode(first["block"]))
        self.assertAlmostEqual(est.mm_per_step[0], 1 / 102.2, delta=1e-9)
        self.assertEqual((est.trim, est.backlash_mm), (1.0, 0.5))


class LayoutTest(unittest.TestCase):
    """The bytes of CALIB.md's layout table, read without calib_block.py."""

    def test_layout(self):
        block = CalibBlock(mm_per_step=(0.0098, 0.0099), trim=1.002, backlash_mm=0.62).encode()
        raw = base64.b64decode(block)
        self.assertEqual(len(raw), 24)
        magic, version, reserved, first, second, trim, backlash, crc = struct.unpack("<2sBBIIIII", raw)
        self.assertEqual((magic, version, reserved), (b"LR", 2, 0))
        self.assertEqual((first, second, trim, backlash), (9_800_000, 9_900_000, 1_002_000_000, 620_000))
        self.assertEqual(crc, zlib.crc32(raw[:20]))

    def test_every_single_bit_change_is_refused(self):
        raw = base64.b64decode(CalibBlock(mm_per_step=(0.0098, 0.0099), trim=1.002, backlash_mm=0.62).encode())
        for byte in range(len(raw)):
            for bit in range(8):
                bad = bytearray(raw)
                bad[byte] ^= 1 << bit
                with self.subTest(byte=byte, bit=bit), self.assertRaises(CalibBlockError):
                    CalibBlock.decode(base64.b64encode(bytes(bad)).decode())

    def test_encode_refuses_what_the_block_cannot_hold(self):
        cases = [
            (CalibBlock(mm_per_step=(0.0, 0.01)), "film mm per step must be above 0"),
            (CalibBlock(mm_per_step=(0.01, -0.01)), "film mm per step must be above 0"),
            (CalibBlock(mm_per_step=(0.01, 4e-10)), "film mm per step must be above 0"),  # rounds to 0 units
            (CalibBlock(mm_per_step=(float("nan"), 0.01)), "film mm per step must be above 0"),
            (CalibBlock(mm_per_step=(4.3, 0.01)), "film mm per step must be at most 4.294967295"),
            (CalibBlock(trim=0.0), "trim must be above 0"),
            (CalibBlock(trim=5.0), "trim must be at most 4.294967295"),
            (CalibBlock(backlash_mm=-0.1), "backlash_mm must be 0 to 5"),
            (CalibBlock(backlash_mm=5.1), "backlash_mm must be 0 to 5"),
            (CalibBlock(backlash_mm=float("inf")), "backlash_mm must be 0 to 5"),
        ]
        for c, why in cases:
            with self.subTest(c), self.assertRaises(CalibBlockError) as cm:
                c.encode()
            self.assertEqual(str(cm.exception), why)

    def test_non_ascii_text_is_not_base64(self):
        with self.assertRaises(CalibBlockError) as cm:
            CalibBlock.decode("TFICAECJlQDgD5cAgE65O+B1CQBNZH6é")
        self.assertEqual(str(cm.exception), "not base64")

    def test_values_round_to_the_nearest_unit(self):
        c = CalibBlock.decode(CalibBlock(mm_per_step=(0.0098000004, 0.0098000006), backlash_mm=0.6000004).encode())
        self.assertEqual(c.mm_per_step, (0.0098, 0.009800001))
        self.assertEqual(c.backlash_mm, 0.6)


class DeviceTest(unittest.TestCase):
    """What a device does with a written block (the simulator here; test_protocol.c for the firmware)."""

    def setUp(self):
        self.sim = SimRobolobster(VirtualClock())
        self._id = 0

    def req(self, cls, **fields):
        self._id += 1
        return self.sim.request(cls(id=self._id, **fields))

    def calibrated(self) -> tuple[bool, bool]:
        """`calibrated` as `hello` and `status` report it."""
        hello = self.req(p.Hello, proto=p.PROTOCOL, client="test")
        status = self.req(p.Status)
        assert isinstance(hello, p.HelloReply) and isinstance(status, p.StatusReply)
        return hello.calibrated, status.calibrated

    def setting(self, key: str) -> p.ConfigValue:
        reply = self.req(p.ConfigGet, key=key)
        assert isinstance(reply, p.ConfigReply)
        return reply.value

    def test_writing_a_measured_block_makes_hello_report_calibrated(self):
        self.assertEqual(self.calibrated(), (False, False))
        block = CalibBlock(mm_per_step=(0.009980431, 0.009589041), backlash_mm=0.6).encode()
        self.assertEqual(self.req(p.ConfigSet, key="calib", value=block), p.ConfigReply(id=self._id, key="calib", value=block))
        self.assertEqual(self.calibrated(), (True, True))
        self.assertEqual(self.setting("calib"), block)
        self.assertEqual(self.setting("backlash_mm"), 0.6)

    def test_a_refused_block_changes_nothing(self):
        before = dict(self.sim.config)
        reply = self.req(p.ConfigSet, key="calib", value="TFICAKBNlQCgTZUAAMqaOyChBwAAAAAA")
        assert isinstance(reply, p.ErrorReply)
        self.assertEqual(reply.msg, "calib block not readable: checksum does not match")
        self.assertEqual(self.sim.config, before)
        self.assertEqual(self.calibrated(), (False, False))

if __name__ == "__main__":
    unittest.main()
