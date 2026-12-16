# SPDX-License-Identifier: Apache-2.0
"""Bounded, exact overview levels for browser tiles and native sections.

Each stripe ends with all of its coarser scales in decreasing resolution.
Use the same offsets as the disk reader. A frame is either entirely covered
by this cache or entirely delegated to the disk renderer.
"""

import logging
import mmap
import os
import sys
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


def ram_file():
    """Some portable Python builds lack os.memfd_create even on Linux."""
    name = "neuroglancer-overview"
    if hasattr(os, "memfd_create"):
        return os.memfd_create(name)
    if sys.platform != "linux":
        raise OSError("Shared overview requires memfd")
    import ctypes as c

    create = getattr(c.CDLL(None, use_errno=True), "memfd_create", None)
    if create is None:
        raise OSError("memfd_create is unavailable")
    create.argtypes = [c.c_char_p, c.c_uint]
    create.restype = c.c_int
    fd = create(name.encode(), 1)  # MFD_CLOEXEC from linux/memfd.h
    if fd < 0:
        code = c.get_errno()
        raise OSError(code, os.strerror(code))
    return fd


def server_overview(reader, budget, native):
    """Share a single preload across window launches on Linux. On systems
    without memfd keep the original native-only preload when --native is set.
    """
    if not budget:
        return None
    fd = None
    if native:
        _, size = overview_levels(reader.index, budget)
        if not size:
            return None
        try:
            fd = ram_file()
        except OSError:
            logging.warning(
                "Shared overview unavailable. Preloading in the local window only."
            )
            return None
        reader.resources.callback(os.close, fd)
        os.ftruncate(fd, size)
    overview = Overview(reader, budget, shared_fd=fd)
    reader.resources.callback(overview.stripes.clear)
    return overview


class Overview:
    def __init__(self, reader, budget, *, shared_fd=None, attach=False):
        start = time.perf_counter()
        self.index = index = reader.index
        self.first, self.size = overview_levels(index, budget)
        self.stripes = []
        self.shared_fd = shared_fd
        self.tiles_served = 0
        if attach and shared_fd is None:
            raise ValueError("Missing overview descriptor")
        if shared_fd is not None and (
            not self.size or os.fstat(shared_fd).st_size != self.size
        ):
            raise ValueError("Shared overview size does not match this pack")
        if self.size:
            if shared_fd is None:
                # One allocation needs at most one page of slack for direct reads.
                data = np.empty(self.size + ALIGNMENT - 1, dtype=np.uint8)
                offset = -data.ctypes.data % ALIGNMENT
            else:
                # NumPy keeps the mapping alive for the lifetime of its views.
                mapping = mmap.mmap(
                    shared_fd,
                    self.size,
                    access=mmap.ACCESS_READ if attach else mmap.ACCESS_WRITE,
                )
                data = np.frombuffer(mapping, dtype=np.uint8)
                offset = 0
            jobs = []
            # A mirrored pack needs only one resident copy per stripe.
            for i, stripe in enumerate(index.stripes[self.first]):
                size = index.lengths[i] - stripe.base
                dest = data[offset : offset + size]
                self.stripes.append((stripe.base, dest))
                if size and not attach:
                    secondary = (
                        reader.physical[len(index.lengths) + i].fd
                        if reader.copies == 2
                        else None
                    )
                    jobs.append((reader.physical[i].fd, secondary, stripe.base, dest))
                offset += size
            if jobs:
                with ThreadPoolExecutor(max_workers=min(32, len(jobs))) as workers:
                    list(workers.map(load_stripe, *zip(*jobs)))
            data.flags.writeable = False
            for _, dest in self.stripes:
                dest.flags.writeable = False
        self.load_ms = (time.perf_counter() - start) * 1000

    def tiles(self, block, tiles):
        """Return exact bytes for a cached block, or defer the request to disk."""
        if not self.size:
            return None
        base, data = self.stripes[block.disk]
        start = block.offset - base
        if start < 0:
            return None
        if start + block.stride > len(data):
            raise RuntimeError("Block outside preloaded levels")
        view = memoryview(data)[start:]
        self.tiles_served += len(tiles)
        return [view[t.start : t.start + t.length] for t in tiles]

    async def read_regions(self, regions, on_submit):
        on_submit()
        for region in regions:
            base, data = self.stripes[region.block.disk]
            start = region.block.offset + region.start - base
            end = start + region.count
            if start < 0 or end > len(data):
                raise RuntimeError("Section outside preloaded levels")
            yield region, data[start:end]
