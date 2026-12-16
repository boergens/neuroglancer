# SPDX-License-Identifier: Apache-2.0
"""Preflight a proposed block size on existing data, before conversion."""

import json
import math
import mmap
import os
import random
import stat
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from .benchmark import distribution
from .hardware import independent_rotating, io_bytes, topology
from .layout import ALIGNMENT, MAX_BAND_READ
from .placement import locate, summarize


def offsets(rng, size, length, count):
    # Use unique sites in the two outer tenths, skipping the first block
    # because it was used to position each drive before the timed rounds.
    slots = size // (10 * length)
    high = iter(rng.sample(range(1, slots + 1), (count + 1) // 2))
    low = iter(rng.sample(range(1, slots), count // 2))
    for i in range(count):
        yield next(low) * length if i % 2 else size - next(high) * length


def read_at(fd, buffer, offset):
    start = time.perf_counter()
    if os.preadv(fd, [buffer], offset) != len(buffer):
        raise OSError("Short direct read during probe")
    return (time.perf_counter() - start) * 1000


def probe_files(args):
    length = args.read_bytes
    if not hasattr(os, "O_DIRECT") or not hasattr(os, "preadv"):
        raise OSError("Probe requires Linux with direct reads")
    if not ALIGNMENT <= length <= MAX_BAND_READ or length % ALIGNMENT:
        raise ValueError("Use a multiple of 4096 bytes up to 64 MiB")
    if not 0 < args.budget_ms < math.inf:
        raise ValueError("Enter a positive disk budget in milliseconds")
    if args.output and args.output.exists():
        raise FileExistsError(args.output)
    rng = random.Random(args.seed)
    fds, buffers, spans, devices = [], [], [], []
    locations = []
    seen = set()
    with ExitStack() as stack:
        for path in args.files:
            if not path.is_file():
                raise ValueError("Supply regular data files, one per drive")
            fd = os.open(path, os.O_RDONLY | os.O_DIRECT)
            stack.callback(os.close, fd)
            file = os.fstat(fd)
            if not stat.S_ISREG(file.st_mode) or (file.st_dev, file.st_ino) in seen:
                raise ValueError("Use distinct regular files")
            seen.add((file.st_dev, file.st_ino))
            span = args.span_bytes if args.span_bytes is not None else file.st_size
            if not 20 * length <= span <= file.st_size:
                raise ValueError(
                    "Each file must cover the span and at least 20 read lengths"
                )
            span -= span % ALIGNMENT
            if hasattr(os, "SEEK_HOLE"):
                try:
                    hole = os.lseek(fd, 0, os.SEEK_HOLE)
                except OSError:
                    hole = None
                if hole is not None and hole < span:
                    raise ValueError(
                        "Use fully written files without holes in the tested span"
                    )
            buffers.append(stack.enter_context(mmap.mmap(-1, length)))
            fds.append(fd)
            spans.append(span)
            locations.append(locate(fd, span))
            devices.append(file.st_dev)
        limit = min(2 * (s // (10 * length)) - 1 for s in spans)
        count = min(1000, limit) if args.count is None else args.count
        if not 0 < count <= min(limit, 1_000_000):
            raise ValueError(f"Use between 1 and {min(limit, 1_000_000)} unique rounds")
        sites = [offsets(rng, s, length, count) for s in spans]
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=len(fds)))
        # Initial reads fault in the buffers and start each file at the low end.
        list(pool.map(read_at, fds, buffers, [0] * len(fds)))
        initial = io_bytes()
        samples = []
        for positions in zip(*sites):
            start = time.perf_counter()
            times = list(pool.map(read_at, fds, buffers, positions))
            elapsed = (time.perf_counter() - start) * 1000
            samples.append(dict(ms=elapsed, drives_ms=times))
        final = io_bytes()
    info = topology(devices)
    independent = independent_rotating(info, len(devices))
    elapsed = [r["ms"] for r in samples]
    actual = None if initial is None or final is None else final - initial
    requested = count * len(devices) * length
    accounted = None if actual is None else actual >= requested
    report = dict(
        measurement="Concurrent direct reads on regular files, including dispatch. No rendering or simulation.",
        direct=True,
        topology=info,
        independent_hdds_reported=independent,
        span_bytes=spans,
        placement=summarize(locations),
        read_bytes=length,
        requested_bytes=requested,
        kernel_read_bytes=actual,
        storage_io_accounted=accounted,
        seed=args.seed,
        count=count,
        budget_ms=args.budget_ms,
        elapsed_ms=distribution(elapsed),
        device_service_ms=[
            distribution(r["drives_ms"][i] for r in samples)
            for i in range(len(devices))
        ],
        misses=sum(t >= args.budget_ms for t in elapsed),
    )
    print(json.dumps(report, indent=2))
    if args.output:
        with args.output.open("x") as stream:
            json.dump(dict(summary=report, results=samples), stream, indent=2)
    if accounted is False:
        raise SystemExit(
            "Kernel counters did not confirm all requested reads. Check the files and filesystem."
        )
    if args.require_hdd and not (independent and accounted):
        raise SystemExit(
            "Expected independent rotating devices and storage I/O counters."
        )
    if args.require_contiguous and (
        report["placement"]["unknown"] or report["placement"]["breaks"]
    ):
        raise SystemExit(
            "Expected consecutive filesystem blocks over the entire tested span"
        )
    if args.require_target and report["misses"]:
        raise SystemExit(1)
