# The `calib` block, version 2

`calib` is the device setting that holds the film transport's calibration (SPEC §5.10). The host
writes it with `config.set calib` and reads it with `config.get calib`; the app's UI never looks
inside it. Only two pieces of software read the fields: the calibration wizard, which encodes a
block from what the user measured, and the device (firmware or simulator), which decodes it and
moves the film by it. Both sides are tested against the same golden vectors,
[examples/calib/vectors.ndjson](examples/calib/vectors.ndjson).

| Side | Encode and decode | Tests |
|---|---|---|
| App and simulator | `lobster_roll/calibration/calib_block.py` (`CalibBlock`) | `tests/lr_tests/test_calib_block.py` |
| Firmware | `firmware/components/config/calib.c` (`rl_calib_encode`, `rl_calib_decode`) | `firmware/test/host/test_calib.c` |

## Text form

The block travels and is stored as **standard base64** (RFC 4648 §4, `A–Z a–z 0–9 + /`, `=`
padding) of 24 bytes: exactly **32 characters**, well under the setting's 400-character cap. There
is one spelling only: a block whose bytes, encoded again, do not give the same text (whitespace,
a line break, missing padding, stray bits in the last character) is refused as `not base64`.

## Layout

24 bytes, little-endian:

| Offset | Size | Field | Unit and range |
|---|---|---|---|
| 0 | 2 | magic | ASCII `LR` |
| 2 | 1 | version | `2` |
| 3 | 1 | reserved | `0` |
| 4 | 4 | first section: film mm per step | unsigned, units of 10⁻⁹ mm (picometres); ≥ 1 |
| 8 | 4 | second section: film mm per step | as above |
| 12 | 4 | trim | unsigned, units of 10⁻⁹; ≥ 1 (1.0 is 1 000 000 000) |
| 16 | 4 | `backlash_mm` | unsigned, units of 10⁻⁶ mm (nanometres); 0 … 5 000 000 (0 … 5 mm, the setting's range) |
| 20 | 4 | CRC-32 | over bytes 0–19 |

- **CRC-32** is the common one (IEEE 802.3, as zlib's `crc32` and Python's `zlib.crc32`:
  reflected polynomial `0xEDB88320`, initial value and final XOR `0xFFFFFFFF`). It matters here
  because the device keeps the block in non-volatile storage: a block damaged there must not move
  the film by a wrong distance.
- **Fixed point.** The encoder rounds each value to the nearest unit. The decoder returns exactly
  `units / scale` (10⁹ or 10⁶), so the values a device runs on are the ones the vectors show, on
  every side. The built-in estimate of 102.2 steps per mm is 1/102.2 = 0.009784736 mm per step.
- **Film mm per step** of a section is how far that section moves the film for one drive step, as
  measured with only that section holding the film.
- **Trim** is a factor on the second section's steps, on top of its own mm per step: a film move of
  `mm` turns the first section `mm / first` steps and the second `mm × trim / second` steps (before
  the lead, `lead_pct`, of the section pulling the film). With both sections measured on their own
  the trim is 1.0; it is there for a residual mismatch found with both sections holding the film.
- **`backlash_mm`** is the play measured at the film. Writing the block also sets the device's
  `backlash_mm` setting to it, so the reverse overshoot and the take-up after a change of direction
  (SPEC §5.2, §8) use the measured value. A later `config.set backlash_mm` changes the setting
  again but not the stored block.

## Reading a block

A device reads a block in this order and refuses it with the first reason that applies. The reason
text is the same on every side: `config.set calib` answers `BAD_ARG` with the message
`calib block not readable: <reason>`.

| Check | Reason |
|---|---|
| Base64, one spelling | `not base64` |
| At least 3 bytes, magic `LR` | `not a calibration block` |
| Version 2 | `not a version 2 calibration block` |
| 24 bytes | `not 24 bytes` |
| CRC-32 | `checksum does not match` |
| Reserved byte 0 | `reserved byte is not 0` |
| Both film mm per step above 0 | `film mm per step must be above 0` |
| Trim above 0 | `trim must be above 0` |
| `backlash_mm` at most 5 mm | `backlash_mm must be 0 to 5` |

An encoder refuses the values it cannot hold with the same reasons (a value that rounds to 0 units,
or more than 4.294967295 for the 10⁻⁹ fields).

## On the device

- Before calibration the device holds the built-in estimate: 0.009784736 mm per step at both
  sections, trim 1.0, `backlash_mm` 0.5 (`TFICAKBNlQCgTZUAAMqaOyChBwC/T2St`), and reports
  `calibrated: false`.
- Writing a readable block with `config.set calib` (the wizard writes only measured ones) stores it,
  sets `backlash_mm`, and makes `hello` and `status` report `calibrated: true`, also after a
  restart.
- A stored block the device cannot read (damaged, or an older version) is replaced by the built-in
  estimate, with `calibrated: false`, so the app asks for calibration again.
- Version 1, the JSON object `{"v":1,"mm_per_step":[a,b],"trim":t}` that the simulator and the
  firmware used before, has no checksum and is no longer read.

```internal
Internal: "first section" is the left nip (x -101.5 mm), "second section" the right nip
(x +101.5 mm); a drive step is one half-step of that nip's 28BYJ-48. The trim multiplies the right
nip's step targets (motion.c, motion_plan_targets; the simulator's _drive).
```

## Golden vectors

[examples/calib/vectors.ndjson](examples/calib/vectors.ndjson) has one JSON object per line:

- a readable block: `name`, `block`, and the values it holds, `mm_per_step` (first, second),
  `trim` and `backlash_mm`. Decoding `block` must give exactly these values, and encoding them must
  give exactly `block`.
- a block that is refused: `name`, `block` and `why`, the reason a decoder must give.

The first line is the built-in estimate; encoding 1/102.2 mm per step must give its block too.
