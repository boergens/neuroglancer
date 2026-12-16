# SPDX-License-Identifier: Apache-2.0
"""One queue per independent drive. Combine tiles in the same physical block."""

import asyncio
import logging
import math
import mmap
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, aclosing
from dataclasses import dataclass
from pathlib import Path

from .guard import Coverage, aggregate, default_read, load_catalog
from .hardware import check_data_file, independent_rotating, topology
from .layout import ALIGNMENT, Block, Index, Layout, Tile, align
from .pack import check_file, load_manifest
from .scratch import Reservation, identity


@dataclass(frozen=True)
class Profile:
    rpm: int
    near_ms: float
    far_ms: float
    inner_mb_s: float
    outer_mb_s: float

    def service_ms(self, distance: float, rotation: float, track: float, count: int):
        seek = self.near_ms + (self.far_ms - self.near_ms) * math.sqrt(distance)
        wait = 60_000 / self.rpm * rotation
        rate = self.outer_mb_s + (self.inner_mb_s - self.outer_mb_s) * track
        return seek + wait + count / (1_000 * rate)


# Illustrative assumptions, not measurements. See hdd/README.md.
PROFILES = {
    "15k": Profile(15000, 0.6, 7, 210, 315),
    "7200": Profile(7200, 1, 18, 108, 270),
}

LOG = logging.getLogger(__name__)


class Spindle:
    def __init__(
        self,
        path,
        size,
        disk,
        resources,
        direct,
        simulation,
        max_read,
        stroke,
        coverage,
    ):
        self.size = size
        self.disk = disk
        self.coverage = coverage
        flags = os.O_RDONLY
        if direct:
            if not hasattr(os, "O_DIRECT"):
                raise OSError(
                    "Direct I/O unavailable. Select buffered reads on this platform."
                )
            flags |= os.O_DIRECT
        self.fd = os.open(path, flags)
        resources.callback(os.close, self.fd)
        if (
            coverage.reservation
            and identity(os.fstat(self.fd)) != coverage.reservation.file_id
        ):
            raise ValueError(
                "Temporary test file changed before opening for direct reads"
            )
        if direct:
            # Reuse a page-aligned buffer. The executor is serial per disk.
            self.buffer = resources.enter_context(mmap.mmap(-1, max_read))
        elif hasattr(os, "posix_fadvise"):
            os.posix_fadvise(self.fd, 0, 0, os.POSIX_FADV_RANDOM)
        self.pool = resources.enter_context(
            ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"disk-{disk}")
        )
        self.direct = direct
        self.rng = random.Random(2718 + disk)
        self.head = self.rng.random()
        self.worst = simulation.endswith("-worst")
        self.profile = PROFILES.get(simulation.removesuffix("-worst"))
        self.stroke = stroke
        self.reads = self.bytes = 0
        self.failures = 0
        self.service_ms = self.modeled_ms = self.backing_ms = 0.0
        if direct:
            # Test aligned direct I/O and finish startup inside the image
            # span. The separate header can be far from the data extents.
            self.read_at(ALIGNMENT if size > ALIGNMENT else 0, ALIGNMENT)

    def read_at(self, offset: int, count: int) -> bytes:
        fd, offset = self.coverage.route(self.fd, offset, count)
        if self.direct:
            with memoryview(self.buffer)[:count] as buffer:
                n = os.preadv(fd, [buffer], offset)
                if n != count:
                    raise OSError(f"Short direct read on disk {self.disk}")
                return bytes(buffer)
        if hasattr(os, "pread"):
            data = os.pread(fd, count, offset)
        else:
            # The executor serializes access to this descriptor.
            os.lseek(fd, offset, os.SEEK_SET)
            data = os.read(fd, count)
        if len(data) != count:
            raise OSError(f"Short read on disk {self.disk}")
        return data

    def modeled_time(self, offset: int, count: int):
        """Minimum duration in seconds of this read on a simulated spindle."""
        if self.profile:
            track = offset / self.size
            delay = self.profile.service_ms(
                self.stroke * (1 if self.worst else abs(self.head - track)),
                1 if self.worst else self.rng.random(),
                # Assume the slow, inner end of the disk. Reducing travel
                # does not entitle the estimate to outer-track bandwidth.
                1 if self.worst else 1 - self.stroke * (1 - track),
                count,
            )
            self.modeled_ms += delay
            self.head = (offset + count) / self.size
            return delay / 1000
        return 0

    def record(self, start, count, ready=None):
        self.reads += 1
        self.bytes += count
        if ready is None:
            ready = time.perf_counter()
        self.service_ms += (ready - start) * 1000

    def read(self, offset: int, count: int):
        start = time.perf_counter()
        try:
            data = self.read_at(offset, count)
        except OSError:
            self.failures += 1
            LOG.exception("Read failed on physical drive %d", self.disk)
            raise
        self.backing_ms += (time.perf_counter() - start) * 1000
        # Never deliver before both the modeled service and backing read finish.
        remaining = self.modeled_time(offset, count) - (time.perf_counter() - start)
        if remaining > 0:
            time.sleep(remaining)
        self.record(start, count)
        return data

    def submit(self, loop, offset, count):
        return loop.run_in_executor(self.pool, self.read, offset, count)

    def timed_read(self, offset, count):
        before = self.backing_ms, self.modeled_ms, self.service_ms
        data = self.read(offset, count)
        return (
            time.perf_counter(),
            data,
            self.backing_ms - before[0],
            self.modeled_ms - before[1],
            self.service_ms - before[2],
        )


class MirroredStripe:
    """Use the first successful completion from two independently queued drives."""

    def __init__(self, primary, mirror):
        self.drives = (primary, mirror)
        self.reads = self.bytes = 0
        self.backing_ms = self.modeled_ms = self.service_ms = 0.0
        self.wins = [0, 0]

    def submit(self, loop, offset, count):
        # Return an ordinary future so the same caller can wait for completions
        # from every stripe, including reads with a slow or failing copy.
        result = loop.create_future()
        copies = [
            loop.run_in_executor(d.pool, d.timed_read, offset, count)
            for d in self.drives
        ]

        def complete(_):
            good = []
            errors = []
            for i, f in enumerate(copies):
                if not f.done() or f.cancelled():
                    continue
                error = f.exception()
                if error is not None:
                    errors.append(error)
                else:
                    good.append((f.result()[0], i))
            if result.done():
                return
            if good:
                _, i = min(good)
                _, data, backing, modeled, service = copies[i].result()
                self.wins[i] += 1
                self.reads += 1
                self.bytes += count
                self.backing_ms += backing
                self.modeled_ms += modeled
                self.service_ms += service
                result.set_result(data)
            elif len(errors) == 2:
                result.set_exception(errors[0])

        def discard(_):
            # Cancel queued work. A seek already in progress can finish safely
            # because each physical drive owns its own buffer and serial queue.
            for f in copies:
                if not f.done():
                    f.cancel()

        result.add_done_callback(discard)
        for f in copies:
            f.add_done_callback(complete)
        return result


def byte_span(tiles: list[Tile]) -> tuple[int, int]:
    first = min(t.start for t in tiles)
    start = first // ALIGNMENT * ALIGNMENT
    end = align(max(t.start + t.length for t in tiles))
    return start, end - start


@dataclass(frozen=True)
class TrialFiles:
    """Explicit local inputs for a read-only benchmark before conversion."""

    layout: Layout
    files: tuple[Path, ...]
    mirrors: tuple[Path, ...] = ()
    reservations: tuple[Reservation, ...] = ()

    def __post_init__(self):
        count = self.layout.disks
        if len(self.files) != count or (self.mirrors and len(self.mirrors) != count):
            raise ValueError(f"Provide {count} files per copy in grid order")
        if self.reservations and len(self.reservations) != count + len(self.mirrors):
            raise ValueError("Expected one temporary file per drive")


class Reader:
    def __init__(
        self,
        folder: Path | TrialFiles,
        direct=False,
        simulation="none",
        read_from=None,
        stroke_percent=None,
    ):
        self.batch = None
        self.batch_count = 0
        self.threaded_mirrors = set()
        if simulation != "none" and simulation.removesuffix("-worst") not in PROFILES:
            raise ValueError("Unknown drive profile")
        self.simulation = simulation
        self.stroke_percent = stroke_percent
        self.simulation_label = simulation
        if stroke_percent is not None:
            if simulation == "none" or not 0 < stroke_percent <= 100:
                raise ValueError(
                    "Use --stroke-percent above 0 and up to 100 with --simulate"
                )
            self.simulation_label += f" ({stroke_percent:g}% stroke)"
        self.direct = direct
        self.read_from = read_from
        if read_from not in (None, "primary", "mirror"):
            raise ValueError("Expected primary or mirror")
        if isinstance(folder, TrialFiles):
            if not direct or simulation != "none" or read_from is not None:
                raise ValueError("Array trials require unsimulated direct reads")
            self.index = Index(folder.layout)
            self.folder = self.dataset_id = None
            manifest = catalog = None
            paths = folder.files + folder.mirrors
        else:
            manifest, self.index = load_manifest(folder)
            self.folder = folder.resolve()
            self.dataset_id = manifest["id"]
            if read_from == "mirror" and not manifest.get("mirrors"):
                raise ValueError("This pack has no mirror files")
            names = [] if read_from == "mirror" else manifest["files"]
            if read_from != "primary":
                names = names + manifest.get("mirrors", [])
            paths = [folder / name for name in names]
            catalog = load_catalog(folder, manifest)
        physical = []
        devices = []
        seen = set()
        with ExitStack() as stack:
            for i, path in enumerate(paths):
                disk = i % self.index.layout.disks
                reservation = (
                    folder.reservations[i]
                    if manifest is None and folder.reservations
                    else None
                )
                if manifest is None and not path.is_file():
                    raise ValueError(f"Trial input {i + 1} must be a regular file")
                with path.open("rb") as f:
                    if manifest is None:
                        try:
                            info = check_data_file(
                                f.fileno(),
                                self.index.lengths[disk],
                                seen,
                                reservation=reservation,
                            )
                        except ValueError as e:
                            raise ValueError(f"Trial input {i + 1}. {e}") from e
                    else:
                        check_file(f, manifest, self.index, disk)
                        info = os.fstat(f.fileno())
                    devices.append(info.st_dev)
                    number = i + (
                        self.index.layout.disks if read_from == "mirror" else 0
                    )
                    coverage = Coverage(
                        f,
                        self.index.lengths[disk],
                        path,
                        catalog,
                        number,
                        stack,
                        direct=direct,
                        reservation=reservation,
                    )
                physical.append(
                    Spindle(
                        path,
                        self.index.lengths[disk],
                        i,
                        stack,
                        direct,
                        simulation,
                        self.index.layout.max_block_bytes,
                        1 if stroke_percent is None else stroke_percent / 100,
                        coverage,
                    )
                )
                if not os.path.samestat(info, os.fstat(physical[-1].fd)):
                    raise OSError("File changed while opening the array")
            self.placement = aggregate(
                [d.coverage for d in physical],
                catalog["read_bytes"] if catalog else default_read(self.index),
            )
            self.resources = stack.pop_all()
        self.physical = physical
        n = self.index.layout.disks
        self.copies = len(physical) // n
        self.disks = (
            [MirroredStripe(p, m) for p, m in zip(physical[:n], physical[n:])]
            if self.copies == 2
            else physical
        )
        self.devices = len(set(devices))
        self.topology = topology(devices)

    @property
    def independent_hdds(self):
        return (
            self.direct
            and self.simulation == "none"
            and independent_rotating(self.topology, len(self.physical))
        )

    def enable_batches(self, engine="auto"):
        """The native renderer exclusively owns this reader for one frame at a time."""
        if engine == "threads":
            return
        if not self.direct:
            if engine == "aio":
                raise ValueError("Linux AIO requires --direct")
            return
        from .direct import DirectBatch
        from .race import MirrorBatch

        try:
            self.batch = (MirrorBatch if self.copies == 2 else DirectBatch)(self.disks)
        except OSError:
            if engine == "aio":
                raise
        else:
            self.resources.callback(self.batch.close)

    def drain_mirrors(self):
        if self.copies == 2 and self.batch:
            self.batch.drain()

    async def finish_io(self):
        """Fence the slower copies when changing engines or sampling I/O totals."""
        self.drain_mirrors()
        if self.threaded_mirrors:
            # Cancelling a future cannot stop a preadv already running.
            # Each spindle has its own single-worker FIFO, so a no-op
            # following those reads also fences the corresponding buffer.
            loop = asyncio.get_running_loop()
            await asyncio.gather(
                *(
                    loop.run_in_executor(drive.pool, lambda: None)
                    for stripe in self.threaded_mirrors
                    for drive in stripe.drives
                )
            )
            self.threaded_mirrors.clear()

    def can_batch(self, regions):
        return bool(
            self.batch
            and self.batch.handle.value
            and 0 < len(regions) <= self.batch.capacity
            and len({r.block.disk for r in regions}) == len(regions)
        )

    async def read_regions(self, regions, on_submit=None, *, buffers=None):
        """Run optional GPU preparation while the physical reads are in flight."""
        if self.can_batch(regions):
            if self.threaded_mirrors:
                await self.finish_io()
            self.batch_count += 1
            async with aclosing(self.batch.read(regions, on_submit, buffers)) as reads:
                async for value in reads:
                    yield value
            return
        if buffers is not None:
            raise ValueError("Mapped destinations require a direct batch")
        # Threads use the same per-drive buffers as unmapped AIO.
        if regions:
            self.drain_mirrors()
        loop = asyncio.get_running_loop()
        futures = {}
        for region in regions:
            b = region.block
            drive = self.disks[b.disk]
            if self.copies == 2:
                self.threaded_mirrors.add(drive)
            f = drive.submit(loop, b.offset + region.start, region.count)
            futures[f] = region
        try:
            if on_submit is not None:
                on_submit()
            while futures:
                done, _ = await asyncio.wait(
                    futures, return_when=asyncio.FIRST_COMPLETED
                )
                for future in done:
                    yield futures.pop(future), future.result()
        finally:
            for future in futures:
                # Several drives can fail in the same event-loop iteration.
                # Propagate the first error and retrieve the rest as well.
                if future.done() and not future.cancelled():
                    future.exception()
                else:
                    future.cancel()

    def close(self):
        self.resources.close()

    async def read(self, block: Block, tiles: list[Tile]):
        self.drain_mirrors()
        start, count = byte_span(tiles)
        if count > self.index.layout.max_block_bytes:
            # A browser can ask for two remote tiles in the same long band,
            # e.g. in several unrelated panels. Bound both the physical span
            # and the direct buffer in this case, preserving request order.
            if len(tiles) < 2:
                raise ValueError("Single tile exceeds the read buffer")
            ordered = sorted(tiles, key=lambda t: t.start)
            mid = len(ordered) // 2
            data = {}
            for half in (ordered[:mid], ordered[mid:]):
                data.update(zip(half, await self.read(block, half)))
            return [data[t] for t in tiles]
        disk = self.disks[block.disk]
        if self.batch and self.copies == 2:
            self.threaded_mirrors.add(disk)
        data = await disk.submit(
            asyncio.get_running_loop(), block.offset + start, count
        )
        view = memoryview(data)
        return [view[t.start - start : t.start - start + t.length] for t in tiles]

    def stats(self):
        return {
            "placement": self.placement,
            "guard_reads": sum(d.coverage.redirected for d in self.physical),
            "split_reads": sum(d.coverage.split for d in self.physical),
            "simulation": self.simulation_label,
            "direct": self.direct,
            "devices": self.devices,
            "topology": self.topology,
            "copies": self.copies,
            "mirror_wins": sum(d.wins[1] for d in self.disks)
            if self.copies == 2
            else 0,
            "read_errors": sum(d.failures for d in self.physical),
            "physical_reads": sum(d.reads for d in self.physical),
            "physical_bytes": sum(d.bytes for d in self.physical),
            "reads": [d.reads for d in self.disks],
            "bytes": [d.bytes for d in self.disks],
            "service_ms": [d.service_ms for d in self.disks],
            "modeled_ms": [d.modeled_ms for d in self.disks],
            "backing_ms": [d.backing_ms for d in self.disks],
        }
