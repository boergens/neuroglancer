# SPDX-License-Identifier: Apache-2.0
"""Temporary, fully allocated files for testing empty drives before packing."""

import ctypes
import os
import sys
import tempfile
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .hardware import check_file_offset, independent_rotating, topology
from .layout import ALIGNMENT


def merge(spans, length):
    """Merge touching windows and reject any read outside the planned file."""
    merged = []
    for start, end in sorted(spans):
        if not 0 <= start < end <= length or start % ALIGNMENT or end % ALIGNMENT:
            raise ValueError("Invalid test range")
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    if not merged:
        raise ValueError("Missing test ranges")
    return tuple(merged)


def identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns


@dataclass(frozen=True)
class Reservation:
    path: Path
    file_id: tuple[int, int, int, int]
    windows: tuple[tuple[int, int], ...]

    def check(self, fd, length):
        if identity(os.fstat(fd)) != self.file_id or self.file_id[2] != length:
            raise ValueError("Temporary test file changed")
        for start, end in self.windows:
            if os.lseek(fd, start, os.SEEK_HOLE) < end:
                raise ValueError("Hole within a scheduled read")

    def require(self, start, count):
        # The renderer must never benchmark a read of an unwritten extent.
        i = bisect_right(self.windows, start, key=lambda w: w[0]) - 1
        if i < 0 or count <= 0 or start + count > self.windows[i][1]:
            raise ValueError("Read outside the prepared test ranges")


def summary(files):
    return dict(
        reserved_bytes=sum(f.file_id[2] for f in files),
        written_bytes=sum(b - a for f in files for a, b in f.windows),
        windows=sum(len(f.windows) for f in files),
    )


def reserve(fd, length):
    # Use Linux fallocate directly. A libc fallback for posix_fallocate
    # could write the whole file on a filesystem without native support.
    libc = ctypes.CDLL(None, use_errno=True)
    allocate = getattr(libc, "fallocate64", None)
    if not allocate and ctypes.sizeof(ctypes.c_long) == 8:
        allocate = getattr(libc, "fallocate", None)
    if not allocate:
        raise OSError("Temporary tests require Linux fallocate with 64-bit offsets")
    allocate.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_longlong,
        ctypes.c_longlong,
    ]
    allocate.restype = ctypes.c_int
    if allocate(fd, 0, 0, length) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    info = os.fstat(fd)
    if info.st_size != length or info.st_blocks * 512 < length:
        raise OSError("Filesystem did not reserve the full test span")


def populate(path, length, windows, seed):
    rng = np.random.default_rng(seed)
    with path.open("xb", buffering=0) as f:
        fd = f.fileno()
        reserve(fd, length)
        for start, end in windows:
            while start < end:
                n = min(end - start, 4 << 20)
                if os.pwrite(fd, rng.bytes(n), start) != n:
                    raise OSError("Short test write")
                start += n
        os.fsync(fd)
        return Reservation(path, identity(os.fstat(fd)), windows)


def prepare(stack, directories, lengths, ranges, *, seed, require_hdd):
    """Create private files only. The caller's ExitStack owns their lifetime."""
    if sys.platform != "linux" or not hasattr(os, "SEEK_HOLE"):
        raise OSError("Temporary tests require Linux with SEEK_HOLE")
    if not lengths or len(directories) not in (len(lengths), 2 * len(lengths)):
        raise ValueError("Expected one directory per physical drive")
    devices = []
    required = {}
    maximum = {}
    for i, root in enumerate(directories):
        if not root.is_dir():
            raise ValueError(f"Expected a mounted directory for drive {i + 1}")
        device = root.stat().st_dev
        devices.append(device)
        length = lengths[i % len(lengths)]
        if not 0 < length < 2**63 or length % ALIGNMENT:
            raise ValueError("Invalid test file length")
        required[device] = required.get(device, 0) + length
        if device not in maximum or length > maximum[device][1]:
            maximum[device] = (root, length)
        free = os.statvfs(root)
        if required[device] > free.f_bavail * free.f_frsize:
            raise OSError(
                f"Insufficient free space on the filesystem for drive {i + 1}"
            )
    if require_hdd and not independent_rotating(topology(devices), len(devices)):
        raise SystemExit(
            "Expected independent rotating devices before allocating test files"
        )
    for root, length in maximum.values():
        check_file_offset(root, length)

    windows = [merge(spans, size) for spans, size in zip(ranges, lengths, strict=True)]
    writes = sum(b - a for spans in windows for a, b in spans) * (
        len(devices) // len(lengths)
    )
    print(
        f"Reserving {sum(required.values()):,} bytes and writing {writes:,} bytes "
        f"in {len(devices)} temporary files. Drive caches may retain recently written data.",
        file=sys.stderr,
    )
    # Register every temporary directory before writing. On failure wait
    # for all writers before the stack removes the files.
    files = []
    for root in directories:
        folder = stack.enter_context(
            tempfile.TemporaryDirectory(prefix=".neuroglancer-test-", dir=root)
        )
        files.append(Path(folder) / "ranges.bin")
    with ThreadPoolExecutor(max_workers=min(len(files), 16)) as pool:
        jobs = []
        for i, path in enumerate(files):
            disk = i % len(lengths)
            # Both members of a mirror must have identical contents.
            jobs.append(
                pool.submit(
                    populate, path, lengths[disk], windows[disk], (seed % 2**64, disk)
                )
            )
        try:
            for i, ready in enumerate(as_completed(jobs), 1):
                ready.result()
                if i == len(jobs) or i % max(1, len(jobs) // 10) == 0:
                    print(f"Prepared {i}/{len(jobs)} test files.", file=sys.stderr)
        finally:
            for job in jobs:
                job.cancel()
        # Preserve physical stripe order independently of completion order.
        return tuple(job.result() for job in jobs)
