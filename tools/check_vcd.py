"""Check the Robolobster's coil lines in a Wokwi logic-analyser trace (VCD).

Run:  python tools/check_vcd.py coils.vcd [--serial-log serial.log] [--expect 10,?,?]

The Wokwi project (firmware/wokwi/) records the eight ULN2003 inputs, IN1..IN4 of the first nip
then of the second, on the logic analyser. Its smoke scenario (firmware/wokwi/scenarios/smoke.yaml)
makes three forward motions: a 10 mm move that ends in `done`, one cut by `estop`, and one ended by
the keep-alive fault. This script decodes the trace the way the custom chip does
(firmware/wokwi/chips/uln2003-28byj48.chip.c) and checks, for every motion:

- **Sequence:** each nip steps along the half-step table of components/stepper/stepper.c in table
  order (IN1 → IN1+IN2 → IN2 → … → IN4+IN1, film forward while BOARD_*_NIP_DIR_INVERT is 0), one
  place at a time: no reverse step, no skipped phase, no pattern outside the table.
- **Count:** each nip made the expected number of half-steps, ±1. The expected counts come from the
  motion's net film move (`--expect`, or the `moved_mm` of the device's `done` and `stopped` events
  in `--serial-log`) by the planner's rule for a forward move (components/motion/motion.c): the
  first nip (upstream) runs mm, the second (downstream) mm × (1 + lead_pct/100) + pretension_mm.
- **Coils off:** after the last half-step all eight lines go low within `--off-ms` (SPEC §9: 50 ms),
  and the trace does not end with a coil on. Together with the scenario's order of motions, that is
  "coils off after done, in ESTOP and in FAULT".

A motion is a stretch of the trace in which any line is high, between two stretches with all eight
low. The firmware writes a pattern one line at a time, so a change arrives as a burst of single-line
edges; a state counts only once the lines have been still for `--settle-us`.

Exit status 0 when every check passes, 1 when one fails, 2 when the input cannot be read.
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# components/stepper/stepper.c: bit 0 = IN1 ... bit 3 = IN4.
HALF_STEP = (0x1, 0x3, 0x2, 0x6, 0x4, 0xC, 0x8, 0x9)
PHASE = {pattern: i for i, pattern in enumerate(HALF_STEP)}

NIPS = ("nip1", "nip2")
# The logic analyser's channel names in firmware/wokwi/diagram.json, D0..D7 in this order; a VCD
# without them (no channelNames) uses the analyser's own D0..D7.
CHANNELS = tuple(f"{nip}_IN{i}" for nip in NIPS for i in range(1, 5))
FALLBACK_CHANNELS = tuple(f"D{i}" for i in range(8))

# The firmware's defaults (components/config/include/rl_config.h, rl_config.c).
HALF_STEPS_PER_MM = 102.2
LEAD_PCT = 0.3
PRETENSION_MM = 0.1

TIME_UNITS_NS = {"s": 1e9, "ms": 1e6, "us": 1e3, "ns": 1.0, "ps": 1e-3, "fs": 1e-6}


class VCDError(Exception):
    """The trace cannot be read."""


def expected_half_steps(mm, half_steps_per_mm=HALF_STEPS_PER_MM, lead_pct=LEAD_PCT,
                        pretension_mm=PRETENSION_MM):
    """(first nip, second nip) half-steps of a forward move of `mm` from a forward-loaded drive train,
    as motion.c plans it: the upstream nip runs mm, the downstream one leads by lead_pct and starts
    pretension_mm early."""
    if mm <= 0:
        return 0, 0
    first = round(mm * half_steps_per_mm)
    second = round((mm * (1 + lead_pct / 100) + min(mm, pretension_mm)) * half_steps_per_mm)
    return first, second


# --- Reading ------------------------------------------------------------------------------------

def read_vcd(text):
    """The trace as a sorted list of (time_ns, state), state an 8-bit int, bit i = CHANNELS[i]."""
    header, sep, body = text.partition("$enddefinitions")
    if not sep:
        raise VCDError("no $enddefinitions: not a VCD file")
    scale = 1.0
    match = re.search(r"\$timescale\s+(\d+)\s*([a-z]+)\s+\$end", header)
    if match:
        if match.group(2) not in TIME_UNITS_NS:
            raise VCDError(f"unknown timescale unit {match.group(2)!r}")
        scale = int(match.group(1)) * TIME_UNITS_NS[match.group(2)]
    names = {}
    for var in re.finditer(r"\$var\s+\S+\s+\d+\s+(\S+)\s+(\S+)(?:\s+\[[^\]]*\])?\s+\$end", header):
        names[var.group(1)] = var.group(2)
    bits = {}
    for channels in (CHANNELS, FALLBACK_CHANNELS):
        index = {name: i for i, name in enumerate(channels)}
        bits = {code: index[name] for code, name in names.items() if name in index}
        if bits:
            break
    if not bits:
        raise VCDError(f"none of the channels {', '.join(CHANNELS)} (or D0..D7) in the trace; found: "
                       f"{', '.join(sorted(names.values())) or 'none'}")

    state = 0
    now = 0.0
    trace = [(0.0, 0)]
    tokens = iter(body.split())
    next(tokens, None)  # the $end of $enddefinitions
    for token in tokens:
        if token.startswith("#"):
            now = float(token[1:]) * scale
            continue
        if token.startswith("$"):
            if token == "$comment":
                for skipped in tokens:
                    if skipped == "$end":
                        break
            continue  # $dumpvars, $dumpall, $end, ... wrap value changes; the changes are read below
        if token[0] in "bBrR":
            value, code = token[1:], next(tokens, "")
            high = value.lower().strip("0xz") != ""
        elif token[0] in "01xXzZ":
            high, code = token[0] == "1", token[1:]
        else:
            raise VCDError(f"cannot read {token!r} at {now:.0f} ns")
        if code not in bits:
            continue
        mask = 1 << bits[code]
        state = state | mask if high else state & ~mask
        if trace[-1][0] == now:
            trace[-1] = (now, state)
        else:
            trace.append((now, state))
    return trace


def read_serial_log(text):
    """The motion ends in the device's output, in order: a list of (event, moved_mm), event being
    "done" or "stopped (<reason>)". Lines that are not protocol events are ignored."""
    ends = []
    for line in text.splitlines():
        start = line.find("{")
        if start < 0:
            continue
        try:
            msg = json.loads(line[start:])
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("ev") in ("done", "stopped") and "moved_mm" in msg:
            label = "done" if msg["ev"] == "done" else f"stopped ({msg.get('reason')})"
            ends.append((label, float(msg["moved_mm"])))
    return ends


# --- Decoding -----------------------------------------------------------------------------------

@dataclass
class NipCount:
    forward: int = 0
    reverse: int = 0
    errors: list = field(default_factory=list)

    @property
    def net(self):
        return self.forward - self.reverse


@dataclass
class Motion:
    start_ns: float
    end_ns: float | None = None  # when all eight lines went low; None: still on at the end
    last_step_ns: float | None = None
    nips: tuple = field(default_factory=lambda: (NipCount(), NipCount()))


def settled(trace, settle_ns):
    """The states the lines stayed in for at least settle_ns (the last state always counts)."""
    out = []
    for i, (t, state) in enumerate(trace):
        if i + 1 < len(trace) and trace[i + 1][0] - t < settle_ns:
            continue
        if not out or out[-1][1] != state:
            out.append((t, state))
    return out


def decode(trace, settle_ns=50_000):
    """The motions in the trace, each nip's half-steps counted as the custom chip counts them."""
    motions = []
    phase: list[int | None] = [None, None]
    previous = 0
    for t, state in settled(trace, settle_ns):
        if state and not previous:
            motions.append(Motion(start_ns=t))
        if motions and motions[-1].end_ns is None:
            motion = motions[-1]
            for nip in range(2):
                pattern = (state >> (4 * nip)) & 0xF
                if pattern == (previous >> (4 * nip)) & 0xF or pattern == 0:
                    continue  # unchanged, or coils off: the phase holds
                count = motion.nips[nip]
                if pattern not in PHASE:
                    count.errors.append(f"pattern {pattern:04b} (IN4..IN1) at {t / 1e6:.3f} ms is not a half-step")
                    phase[nip] = None
                    continue
                held = phase[nip]
                phase[nip] = PHASE[pattern]
                if held is None:  # the first pattern sets the phase without a step
                    continue
                delta = (PHASE[pattern] - held) % len(HALF_STEP)
                if delta == 1:
                    count.forward += 1
                    motion.last_step_ns = t
                elif delta == len(HALF_STEP) - 1:
                    count.reverse += 1
                    motion.last_step_ns = t
                elif delta:
                    count.errors.append(f"skipped {min(delta, 8 - delta) - 1} phase(s) at {t / 1e6:.3f} ms")
            if not state:
                motion.end_ns = t
        previous = state
    return motions


# --- Checking -----------------------------------------------------------------------------------

def parse_expect(spec):
    """'10,?,?' → [10.0, None, None]."""
    out = []
    for item in spec.split(","):
        item = item.strip()
        try:
            out.append(None if item in ("?", "") else float(item))
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a number or '?': {item!r}") from None
    return out


def check(motions, expect, ends=None, tolerance=1, off_ms=50.0, half_steps_per_mm=HALF_STEPS_PER_MM,
          lead_pct=LEAD_PCT, pretension_mm=PRETENSION_MM):
    """The problems found, one line each, and a report line per motion. `expect` gives the net
    forward move of each motion in mm (None: count not checked); `ends`, from the serial log,
    replaces it with the device's own moved_mm."""
    expect = list(expect)
    problems = []
    report = []
    labels = [None] * len(expect)
    if ends is not None:
        if len(ends) != len(expect):
            problems.append(f"serial log: {len(ends)} motion end(s) (done or stopped), expected {len(expect)}")
        for i, (label, mm) in enumerate(ends[:len(expect)]):
            labels[i] = label
            expect[i] = mm
    if len(motions) != len(expect):
        problems.append(f"{len(motions)} motion(s) in the trace, expected {len(expect)}")

    for i, motion in enumerate(motions):
        name = f"motion {i + 1}" + (f" ({labels[i]})" if i < len(labels) and labels[i] else "")
        mm = expect[i] if i < len(expect) else None
        want = expected_half_steps(mm, half_steps_per_mm, lead_pct, pretension_mm) if mm is not None else None
        for nip, count in enumerate(motion.nips):
            who = f"{name}, {NIPS[nip]}"
            for error in count.errors:
                problems.append(f"{who}: phase error: {error}")
            if count.reverse:
                problems.append(f"{who}: {count.reverse} half-step(s) in reverse (IN4 → IN1); every motion "
                                "here is forward")
            if want is not None and abs(count.net - want[nip]) > tolerance:
                problems.append(f"{who}: {count.net} half-steps, expected {want[nip]} ±{tolerance} for {mm:g} mm")
        if motion.end_ns is None:
            problems.append(f"{name}: a coil is still on at the end of the trace")
        elif motion.last_step_ns is not None and motion.end_ns - motion.last_step_ns > off_ms * 1e6:
            problems.append(f"{name}: coils off {(motion.end_ns - motion.last_step_ns) / 1e6:.1f} ms after the "
                            f"last half-step, more than {off_ms:g} ms")
        steps = ", ".join(f"{NIPS[n]} {c.net:+d}" + (f" (want {want[n]})" if want else "")
                          for n, c in enumerate(motion.nips))
        off = "still on" if motion.end_ns is None else (
            f"off {(motion.end_ns - (motion.last_step_ns or motion.start_ns)) / 1e6:.1f} ms after the last step")
        report.append(f"{name}: {motion.start_ns / 1e6:.1f} ms, {steps}, {off}")
    return problems, report


def main(argv=None):
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("vcd", type=Path, help="the logic analyser's VCD (wokwi-cli --vcd-file)")
    parser.add_argument("--serial-log", type=Path,
                        help="the device's serial output (wokwi-cli --serial-log-file): take each motion's "
                             "net move from its done or stopped event")
    parser.add_argument("--expect", type=parse_expect, default=parse_expect("10,?,?"),
                        help="net forward move of each motion in mm, '?' when unknown; the number of "
                             "items is the number of motions (default: 10,?,? as in smoke.yaml)")
    parser.add_argument("--tolerance", type=int, default=1, help="allowed half-step error (default 1)")
    parser.add_argument("--off-ms", type=float, default=50.0,
                        help="coils off at most this long after the last half-step (default 50)")
    parser.add_argument("--settle-us", type=float, default=50.0,
                        help="lines still this long make a state (default 50; steps are ≥ 250 µs apart)")
    parser.add_argument("--half-steps-per-mm", type=float, default=HALF_STEPS_PER_MM)
    parser.add_argument("--lead-pct", type=float, default=LEAD_PCT)
    parser.add_argument("--pretension-mm", type=float, default=PRETENSION_MM)
    args = parser.parse_args(argv)

    try:
        trace = read_vcd(args.vcd.read_text(encoding="utf-8"))
        ends = read_serial_log(args.serial_log.read_text(encoding="utf-8", errors="replace")) \
            if args.serial_log else None
    except (OSError, VCDError) as e:
        print(f"check_vcd: {e}", file=sys.stderr)
        return 2
    motions = decode(trace, args.settle_us * 1e3)
    problems, report = check(motions, args.expect, ends, args.tolerance, args.off_ms,
                             args.half_steps_per_mm, args.lead_pct, args.pretension_mm)
    for line in report:
        print(line)
    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        print(f"{len(problems)} problem(s) in the coil trace.", file=sys.stderr)
        return 1
    print(f"Coil trace OK: {len(motions)} motion(s), sequence and counts as planned, coils off after each.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
