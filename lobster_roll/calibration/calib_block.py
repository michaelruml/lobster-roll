"""The `calib` block (protocol/CALIB.md): encode and decode, the same as the firmware's calib.c.

The block is what the calibration wizard writes with `config.set calib` and what the device keeps in
its non-volatile storage: version 2, 24 bytes of fixed-point fields and a CRC-32, sent as 32
characters of base64. The app UI never reads it; the wizard encodes it, and the simulator decodes it
as the firmware does. `protocol/examples/calib/vectors.ndjson` holds the golden vectors both sides
are tested against.
"""

from __future__ import annotations

import base64
import binascii
import math
import struct
import zlib
from dataclasses import dataclass

__all__ = [
    "BACKLASH_SCALE",
    "BLOCK_BYTES",
    "BLOCK_LEN",
    "MAGIC",
    "MAX_BACKLASH_MM",
    "MM_PER_STEP_SCALE",
    "TRIM_SCALE",
    "VERSION",
    "CalibBlock",
    "CalibBlockError",
]

MAGIC = b"LR"
VERSION = 2
BLOCK_BYTES = 24  # magic, version, reserved, four u32 fields, CRC-32
BLOCK_LEN = 32  # characters of base64
MM_PER_STEP_SCALE = 10**9  # film mm per step, in units of 1e-9 mm (picometres)
TRIM_SCALE = 10**9  # the trim, in units of 1e-9
BACKLASH_SCALE = 10**6  # backlash_mm, in units of 1e-6 mm (nanometres)
MAX_BACKLASH_MM = 5.0  # the range of the backlash_mm setting (SPEC §5.10)
U32_MAX = 0xFFFFFFFF

ESTIMATE_STEPS_PER_MM = 102.2  # the built-in estimate at each section (LH-AIO §3, est.)
DEFAULT_BACKLASH_MM = 0.5  # the backlash_mm default (SPEC §5.12, est.)

_BODY = struct.Struct("<2sBBIIII")  # bytes 0-19; the CRC-32 follows as one more "<I"


class CalibBlockError(ValueError):
    """The block cannot be read, or the values cannot be encoded. The message is the reason the device
    gives after "calib block not readable: " (the same text as calib.c)."""


@dataclass(frozen=True)
class CalibBlock:
    """What the block holds: film mm per step of each section (first, second), the trim, a factor on
    the second section's steps on top of its own mm per step, and the backlash in mm. The values are
    those the block can hold: `decode` returns them quantised to the fixed-point units."""

    mm_per_step: tuple[float, float] = (1 / ESTIMATE_STEPS_PER_MM, 1 / ESTIMATE_STEPS_PER_MM)
    trim: float = 1.0
    backlash_mm: float = DEFAULT_BACKLASH_MM

    @classmethod
    def estimate(cls) -> CalibBlock:
        """The built-in estimate, as decoded from the block a device holds before calibration."""
        return cls.decode(cls().encode())

    def encode(self) -> str:
        """The block as its 32-character base64 text. Raises CalibBlockError for a value it cannot hold."""
        first, second = (_fixed(v, MM_PER_STEP_SCALE, "film mm per step") for v in self.mm_per_step)
        trim = _fixed(self.trim, TRIM_SCALE, "trim")
        if not (math.isfinite(self.backlash_mm) and 0.0 <= self.backlash_mm <= MAX_BACKLASH_MM):
            raise CalibBlockError("backlash_mm must be 0 to 5")
        backlash = round(self.backlash_mm * BACKLASH_SCALE)
        body = _BODY.pack(MAGIC, VERSION, 0, first, second, trim, backlash)
        raw = body + struct.pack("<I", zlib.crc32(body))
        return base64.b64encode(raw).decode("ascii")

    @classmethod
    def decode(cls, block: str) -> CalibBlock:
        """Read a block. Raises CalibBlockError, with the device's reason, when it is not readable."""
        try:
            raw = base64.b64decode(block.encode("ascii"), validate=True)
        except (UnicodeEncodeError, binascii.Error):
            raise CalibBlockError("not base64") from None
        if base64.b64encode(raw).decode("ascii") != block:  # one spelling only, as calib.c checks
            raise CalibBlockError("not base64")
        if len(raw) < 3 or raw[:2] != MAGIC:
            raise CalibBlockError("not a calibration block")
        if raw[2] != VERSION:
            raise CalibBlockError("not a version 2 calibration block")
        if len(raw) != BLOCK_BYTES:
            raise CalibBlockError("not 24 bytes")
        (crc,) = struct.unpack_from("<I", raw, 20)
        if zlib.crc32(raw[:20]) != crc:
            raise CalibBlockError("checksum does not match")
        _, _, reserved, first, second, trim, backlash = _BODY.unpack_from(raw)
        if reserved != 0:
            raise CalibBlockError("reserved byte is not 0")
        if first == 0 or second == 0:
            raise CalibBlockError("film mm per step must be above 0")
        if trim == 0:
            raise CalibBlockError("trim must be above 0")
        if backlash > MAX_BACKLASH_MM * BACKLASH_SCALE:
            raise CalibBlockError("backlash_mm must be 0 to 5")
        return cls(
            mm_per_step=(first / MM_PER_STEP_SCALE, second / MM_PER_STEP_SCALE),
            trim=trim / TRIM_SCALE,
            backlash_mm=backlash / BACKLASH_SCALE,
        )


def _fixed(value: float, scale: int, name: str) -> int:
    """`value` in fixed-point units: above 0 and at most what a u32 holds."""
    units = round(value * scale) if math.isfinite(value) else 0
    if units <= 0:
        raise CalibBlockError(f"{name} must be above 0")
    if units > U32_MAX:
        raise CalibBlockError(f"{name} must be at most 4.294967295")
    return units
