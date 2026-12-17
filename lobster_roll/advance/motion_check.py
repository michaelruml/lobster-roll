"""The "image did not move" check: compare the live view from before a move with the one after it.

    correction = check(before, after)       # QImage, numpy array or None each
    if correction is not None:              # Verdict.JAM: the scan pauses with correction.reason
        ...

There are no film sensors (LH-AIO §8): the Robolobster reports `done` when its motors have turned, even
if the film jammed or slipped and did not move. The camera is the only witness. A move of one frame
changes the picture in the gate completely, so two live-view frames that are almost the same, one from
before the move and one from after it, mean the film stayed where it was.

Both frames are made grey and shrunk to `SIZE` pixels across before they are compared, which evens out
live-view noise and JPEG blocks. The difference is the mean absolute difference of the two, 0 (the
same) to 1. Under `THRESHOLD` is a jam. A frame missing on either side (no live view) is no verdict.

This check does not say how far the film moved. A move of exactly one 35 mm pitch puts the next frame's
gaps and perforations where the last frame's were, so only the picture inside the frame changes, and
that is enough here. Finding the frame gap is `FrameDetection`'s work.

`RollJob` runs `check` after every frame-to-frame move unless it is given another `frame_check`, with
live frames taken after the film has stopped (`FRESH_LIVE_FRAMES`).
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np

from lobster_roll.advance.strategy import Correction, Verdict

__all__ = ["JAM_TEXT", "SIZE", "THRESHOLD", "check", "difference", "grey"]

log = logging.getLogger("lobster_roll.advance.motion_check")

SIZE = 64                  # pixels across the shrunk frame; enough to see a picture change, not noise
THRESHOLD = 0.01           # mean absolute difference (0..1) under which the image did not move (est.)
JAM_TEXT = "The image did not move: the film may be jammed or slipping."


def grey(image: Any, size: int | None = SIZE) -> np.ndarray | None:
    """`image` as a float array (h, w), 0..1, shrunk to `size` pixels across (None: full size). A
    `QImage`, or a numpy array (h, w) or (h, w, channels) of 0..255 integers or 0..1 floats. None for no
    image."""
    if image is None:
        return None
    if isinstance(image, np.ndarray):
        a = image.astype(np.float32)
        if image.dtype.kind in "ui":
            a /= 255.0
        if a.ndim == 3:
            a = a[..., :3].mean(axis=2)
    else:
        a = _qimage_grey(image)
        if a is None:
            return None
    if a.ndim != 2 or a.size == 0:
        return None
    return a if size is None else _shrink(a, size)


def _qimage_grey(image: Any) -> np.ndarray | None:
    from PySide6.QtGui import QImage

    if not isinstance(image, QImage) or image.isNull():
        return None
    g = image.convertToFormat(QImage.Format.Format_Grayscale8)
    h, w, stride = g.height(), g.width(), g.bytesPerLine()
    rows = np.frombuffer(g.constBits(), np.uint8, count=stride * h).reshape(h, stride)
    return rows[:, :w].astype(np.float32) / 255.0


def _shrink(a: np.ndarray, size: int = SIZE) -> np.ndarray:
    """Block means, `size` blocks across (fewer for a smaller image), square blocks."""
    h, w = a.shape
    block = max(1, w // size)
    hh, ww = h // block * block, w // block * block
    if hh == 0 or ww == 0:
        return a
    return a[:hh, :ww].reshape(hh // block, block, ww // block, block).mean(axis=(1, 3))


def difference(before: Any, after: Any) -> float | None:
    """How different two live-view frames are, 0 (the same) to 1; None when either is missing or their
    sizes differ (live view restarted at another size: nothing to compare)."""
    a, b = grey(before), grey(after)
    if a is None or b is None or a.shape != b.shape:
        return None
    return float(np.abs(a - b).mean())


def check(before: Any, after: Any, threshold: float = THRESHOLD) -> Correction | None:
    """A `Correction` with `Verdict.JAM` when the image did not move; None when it did, or when there is
    nothing to compare. A `RollJob` `frame_check`."""
    d = difference(before, after)
    if d is None:
        return None
    if d < threshold:
        log.info("the image did not move: difference %.4f < %.4f", d, threshold)
        return Correction(None, confidence=1.0 - d / threshold, verdict=Verdict.JAM, reason=JAM_TEXT)
    return None
