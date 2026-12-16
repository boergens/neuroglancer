# SPDX-License-Identifier: Apache-2.0
"""Bounded, exact overview levels for the native renderer.

Each stripe ends with all of its coarser scales in decreasing resolution.
Use the same offsets as the disk reader. A frame is either entirely covered
by this cache or entirely delegated to the disk renderer.
"""

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .layout import ALIGNMENT


def overview_levels(index, budget):
    """Take only whole levels in all orientations, always leaving level 0 on disk."""
    first = len(index.sizes)
    total = 0
    for level in range(first - 1, 0, -1):
        size = sum(
            end - stripe.base
            for end, stripe in zip(index.lengths, index.stripes[level])
        )
        if size > budget:
            break
        first, total = level, size
    return first, total


def load_range(fd, offset, dest):
    """Read a single stripe's tail once in sequential, page-aligned ranges."""
    step = 8 << 20
    for start in range(0, len(dest), step):
        view = dest[start : start + step]
        if hasattr(os, "preadv"):
            n = os.preadv(fd, [view], offset + start)
        else:
            # Each worker owns its descriptor and no interactive read
            # starts until all of these jobs finish.
            os.lseek(fd, offset + start, os.SEEK_SET)
            data = os.read(fd, len(view))
            n = len(data)
            if n == len(view):
                view[:] = np.frombuffer(data, dtype=np.uint8)
        if n != len(view):
            raise OSError("Incomplete overview preload")


def load_stripe(primary, secondary, offset, dest):
    try:
        load_range(primary, offset, dest)
    except OSError:
        if secondary is None:
            raise
        logging.warning(
            "Reading the overview from the mirror after a primary read failure"
        )
        # Discard any partial copy and restart at the same offset on the mirror.
        load_range(secondary, offset, dest)


class Overview:
    def __init__(self, reader, budget):
        start = time.perf_counter()
        self.index = index = reader.index
        self.first, self.size = overview_levels(index, budget)
        self.stripes = []
        if self.size:
            # Keep the working copy for the lifetime of this window. One
            # allocation needs at most one page of slack for direct reads.
            data = np.empty(self.size + ALIGNMENT - 1, dtype=np.uint8)
            offset = -data.ctypes.data % ALIGNMENT
            jobs = []
            # A mirrored pack needs only one resident copy per stripe.
            for i, stripe in enumerate(index.stripes[self.first]):
                size = index.lengths[i] - stripe.base
                dest = data[offset : offset + size]
                self.stripes.append((stripe.base, dest))
                if size:
                    secondary = (
                        reader.physical[len(index.lengths) + i].fd
                        if reader.copies == 2
                        else None
                    )
                    jobs.append((reader.physical[i].fd, secondary, stripe.base, dest))
                offset += size
            with ThreadPoolExecutor(max_workers=min(32, len(jobs))) as workers:
                list(workers.map(load_stripe, *zip(*jobs)))
            data.flags.writeable = False
            for _, dest in self.stripes:
                dest.flags.writeable = False
        self.load_ms = (time.perf_counter() - start) * 1000

    async def read_regions(self, regions, on_submit):
        on_submit()
        for region in regions:
            base, data = self.stripes[region.block.disk]
            start = region.block.offset + region.start - base
            end = start + region.count
            if start < 0 or end > len(data):
                raise RuntimeError("Section outside preloaded levels")
            yield region, data[start:end]
