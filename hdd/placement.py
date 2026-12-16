# SPDX-License-Identifier: Apache-2.0
"""Inspect file allocation on Linux without reading raw devices or exposing LBAs.

A single logical range can cross a discontinuity in the filesystem's block
mapping. FIEMAP cannot tell us the real head position. It can catch some
violations of the one-seek and short-stroke assumptions before a benchmark.
"""

import os
import struct
import sys
from bisect import bisect_right
from dataclasses import dataclass

from .layout import ALIGNMENT

# Linux uapi linux/fiemap.h. Limit the work even on a heavily fragmented file.
HEADER = struct.Struct("=QQIIII")
EXTENT = struct.Struct("=QQQ16xI12x")
FS_IOC_FIEMAP = 0xC020660B
LAST = 0x1
UNWRITTEN = 0x800
SHARED = 0x2000
BATCH = 256
MAX_EXTENTS = 1 << 20


@dataclass(frozen=True)
class Placement:
    length: int
    low: int
    high: int
    breaks: tuple[int, ...]

    @property
    def span(self):
        return self.high - self.low

    def crosses(self, offset, count):
        i = bisect_right(self.breaks, offset)
        return i < len(self.breaks) and self.breaks[i] < offset + count


def extents(fd, length):
    """Yield (file offset, physical offset, byte count, flags). No sync or writes."""
    if sys.platform != "linux" or not hasattr(os, "pread"):
        raise OSError("FIEMAP requires Linux")
    import fcntl

    buf = bytearray(HEADER.size + BATCH * EXTENT.size)
    position = 0
    while position < length:
        HEADER.pack_into(buf, 0, position, length - position, 0, 0, BATCH, 0)
        fcntl.ioctl(fd, FS_IOC_FIEMAP, buf, True)
        count = HEADER.unpack_from(buf)[3]
        if not 0 < count <= BATCH:
            raise ValueError("No mapping for requested file range")
        for i in range(count):
            offset, physical, size, flags = EXTENT.unpack_from(
                buf, HEADER.size + i * EXTENT.size
            )
            if offset + size <= position:
                raise ValueError("Non-advancing extent map")
            yield offset, physical, size, flags
            position = offset + size
            if flags & LAST:
                return


def placement(records, length, *, reserved=False, header=0):
    """Merge adjacent extents. Require a known mapping for every requested byte."""
    low = high = previous = None
    position = 0
    breaks = []
    mask = LAST | SHARED | (UNWRITTEN if reserved else 0)
    for i, (offset, physical, size, flags) in enumerate(records):
        if (
            i >= MAX_EXTENTS
            or flags & ~mask
            or offset != position
            or size <= 0
            or offset % ALIGNMENT
            or physical % ALIGNMENT
        ):
            raise ValueError("Unsupported or incomplete extent map")
        end = min(length, offset + size)
        if previous is not None and previous != physical:
            breaks.append(offset)
        previous = physical + end - offset
        position = end
        # Headers are read only on open. A distant 4 KiB header should not
        # enlarge the reported head travel of subsequent image requests.
        if end > header:
            first = physical + max(0, header - offset)
            low = first if low is None else min(low, first)
            high = previous if high is None else max(high, previous)
        if end == length:
            return Placement(length, low or 0, high or 0, tuple(breaks))
    raise ValueError("Extent map does not cover the file")


def locate(fd, length, *, reserved=False, header=0):
    try:
        return placement(extents(fd, length), length, reserved=reserved, header=header)
    except (ImportError, OSError, ValueError, OverflowError):
        return None


def summarize(maps, *, header=0):
    """Return aggregate figures only, with no file names or sector addresses."""
    mapped = [m for m in maps if m is not None]
    counts = [sum(x > header for x in m.breaks) for m in mapped]
    return dict(
        files=len(maps),
        unknown=len(maps) - len(mapped),
        fragmented=sum(n > 0 for n in counts),
        breaks=sum(counts),
        maxSpanBytes=max((m.span for m in mapped), default=None),
    )
