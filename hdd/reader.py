# SPDX-License-Identifier: Apache-2.0
"""One queue per independent drive. Combine tiles in the same physical block."""

import asyncio
import math
import mmap
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, aclosing
from dataclasses import dataclass
from pathlib import Path

from .hardware import topology
from .layout import ALIGNMENT, Block, Tile, align
from .pack import check_file, load_manifest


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


class Spindle:
    def __init__(self, path, size, disk, resources, direct, simulation, max_read):
        self.size = size
        self.disk = disk
        flags = os.O_RDONLY
        if direct:
            if not hasattr(os, "O_DIRECT"):
                raise OSError(
                    "Direct I/O unavailable. Select buffered reads on this platform."
                )
            flags |= os.O_DIRECT
        self.fd = os.open(path, flags)
        resources.callback(os.close, self.fd)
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
        self.reads = self.bytes = 0
        self.service_ms = self.modeled_ms = self.backing_ms = 0.0
        if direct:
            # Fail at startup for filesystems without aligned direct reads.
            self.read_at(0, ALIGNMENT)

    def read_at(self, offset: int, count: int) -> bytes:
        if self.direct:
            with memoryview(self.buffer)[:count] as buffer:
                n = os.preadv(self.fd, [buffer], offset)
                if n != count:
                    raise OSError(f"Short direct read on disk {self.disk}")
                return bytes(buffer)
        if hasattr(os, "pread"):
            data = os.pread(self.fd, count, offset)
        else:
            # The executor serializes access to this descriptor.
            os.lseek(self.fd, offset, os.SEEK_SET)
            data = os.read(self.fd, count)
        if len(data) != count:
            raise OSError(f"Short read on disk {self.disk}")
        return data

    def modeled_time(self, offset: int, count: int):
        """Minimum duration in seconds of this read on a simulated spindle."""
        if self.profile:
            track = offset / self.size
            delay = self.profile.service_ms(
                1 if self.worst else abs(self.head - track),
                1 if self.worst else self.rng.random(),
                1 if self.worst else track,
                count,
            )
            self.modeled_ms += delay
            self.head = (offset + count) / self.size
            return delay / 1000
        return 0

    def record(self, start, count):
        self.reads += 1
        self.bytes += count
        self.service_ms += (time.perf_counter() - start) * 1000

    def read(self, offset: int, count: int):
        start = time.perf_counter()
        data = self.read_at(offset, count)
        self.backing_ms += (time.perf_counter() - start) * 1000
        # Never deliver before both the modeled service and backing read finish.
        remaining = self.modeled_time(offset, count) - (time.perf_counter() - start)
        if remaining > 0:
            time.sleep(remaining)
        self.record(start, count)
        return data


def byte_span(tiles: list[Tile]) -> tuple[int, int]:
    first = min(t.start for t in tiles)
    start = first // ALIGNMENT * ALIGNMENT
    end = align(max(t.start + t.length for t in tiles))
    return start, end - start


class Reader:
    def __init__(self, folder: Path, direct=False, simulation="none"):
        manifest, self.index = load_manifest(folder)
        self.folder = folder.resolve()
        self.batch = None
        self.batch_count = 0
        self.dataset_id = manifest["id"]
        if simulation != "none" and simulation.removesuffix("-worst") not in PROFILES:
            raise ValueError("Unknown drive profile")
        self.simulation = simulation
        self.direct = direct
        self.disks = []
        devices = []
        with ExitStack() as stack:
            for disk, name in enumerate(manifest["files"]):
                path = folder / name
                with path.open("rb") as f:
                    check_file(f, manifest, self.index, disk)
                    devices.append(os.fstat(f.fileno()).st_dev)
                self.disks.append(
                    Spindle(
                        path,
                        self.index.lengths[disk],
                        disk,
                        stack,
                        direct,
                        simulation,
                        align(self.index.layout.block_size**2),
                    )
                )
            self.resources = stack.pop_all()
        self.devices = len(set(devices))
        self.topology = topology(devices)

    @property
    def independent_hdds(self):
        t = self.topology
        return (
            self.direct
            and self.simulation == "none"
            and not t["unknownStripes"]
            and not t["multiDevice"]
            and not t["shared"]
            and t["nonRotating"] == 0
            and t["rotating"] == len(self.disks)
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

        try:
            self.batch = DirectBatch(self.disks)
        except OSError:
            if engine == "aio":
                raise
        else:
            self.resources.callback(self.batch.close)

    async def read_regions(self, regions):
        if (
            self.batch
            and self.batch.handle.value
            and 0 < len(regions) <= self.batch.capacity
            and len({r.block.disk for r in regions}) == len(regions)
        ):
            self.batch_count += 1
            async with aclosing(self.batch.read(regions)) as reads:
                async for value in reads:
                    yield value
            return
        loop = asyncio.get_running_loop()
        futures = {}
        for region in regions:
            b = region.block
            drive = self.disks[b.disk]
            f = loop.run_in_executor(
                drive.pool, drive.read, b.offset + region.start, region.count
            )
            futures[f] = region
        try:
            while futures:
                done, _ = await asyncio.wait(
                    futures, return_when=asyncio.FIRST_COMPLETED
                )
                for future in done:
                    yield futures.pop(future), future.result()
        finally:
            for future in futures:
                future.cancel()

    def close(self):
        self.resources.close()

    async def read(self, block: Block, tiles: list[Tile]):
        start, count = byte_span(tiles)
        disk = self.disks[block.disk]
        data = await asyncio.get_running_loop().run_in_executor(
            disk.pool, disk.read, block.offset + start, count
        )
        view = memoryview(data)
        return [view[t.start - start : t.start - start + t.length] for t in tiles]

    def stats(self):
        return {
            "simulation": self.simulation,
            "direct": self.direct,
            "devices": self.devices,
            "topology": self.topology,
            "reads": [d.reads for d in self.disks],
            "bytes": [d.bytes for d in self.disks],
            "service_ms": [d.service_ms for d in self.disks],
            "modeled_ms": [d.modeled_ms for d in self.disks],
            "backing_ms": [d.backing_ms for d in self.disks],
        }
