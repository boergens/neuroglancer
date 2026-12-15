# SPDX-License-Identifier: Apache-2.0
"""One queue per independent drive. Combine tiles in the same physical block."""

import asyncio
import math
import mmap
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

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

    def read(self, offset: int, count: int):
        start = time.perf_counter()
        data = self.read_at(offset, count)
        self.backing_ms += (time.perf_counter() - start) * 1000
        if self.profile:
            track = offset / self.size
            delay = self.profile.service_ms(
                1 if self.worst else abs(self.head - track),
                1 if self.worst else self.rng.random(),
                1 if self.worst else track,
                count,
            )
            # Do not deliver bytes before the modeled seek, full transfer
            # and rotation have elapsed. The real backing read happens
            # inside that interval. A slow backing store can still overrun it.
            remaining = delay / 1000 - (time.perf_counter() - start)
            if remaining > 0:
                time.sleep(remaining)
            self.modeled_ms += delay
            self.head = (offset + count) / self.size
        self.reads += 1
        self.bytes += count
        self.service_ms += (time.perf_counter() - start) * 1000
        return data


def byte_span(tiles: list[Tile]) -> tuple[int, int]:
    first = min(t.start for t in tiles)
    start = first // ALIGNMENT * ALIGNMENT
    end = align(max(t.start + t.length for t in tiles))
    return start, end - start


class Reader:
    def __init__(self, folder: Path, direct=False, simulation="none"):
        manifest, self.index = load_manifest(folder)
        self.dataset_id = manifest["id"]
        if simulation != "none" and simulation.removesuffix("-worst") not in PROFILES:
            raise ValueError("Unknown drive profile")
        self.simulation = simulation
        self.direct = direct
        self.disks = []
        devices = set()
        with ExitStack() as stack:
            for disk, name in enumerate(manifest["files"]):
                path = folder / name
                with path.open("rb") as f:
                    check_file(f, manifest, self.index, disk)
                    devices.add(os.fstat(f.fileno()).st_dev)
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
        self.devices = len(devices)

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
            "reads": [d.reads for d in self.disks],
            "bytes": [d.bytes for d in self.disks],
            "service_ms": [d.service_ms for d in self.disks],
            "modeled_ms": [d.modeled_ms for d in self.disks],
            "backing_ms": [d.backing_ms for d in self.disks],
        }
