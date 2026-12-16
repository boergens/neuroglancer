# SPDX-License-Identifier: Apache-2.0
"""Optional Linux AIO for frames with at most one direct read per spindle.

The standalone renderer owns its Reader and waits for one frame at a time.
This makes the existing page-aligned buffers safe to reuse for GPU uploads.
A thread per active drive remains available for other layouts and systems.
"""

import asyncio
import ctypes as c
import ctypes.util
import heapq
import os
import sys
import time

from .layout import ALIGNMENT


# Linux UAPI linux/aio_abi.h, 64-bit little-endian hosts. An uninitialized
# opcode is IOCB_CMD_PREAD (0). Every descriptor is opened read-only.
class Read(c.Structure):
    _fields_ = [
        ("data", c.c_uint64),
        ("key", c.c_uint32),
        ("rw_flags", c.c_uint32),
        ("opcode", c.c_uint16),
        ("priority", c.c_int16),
        ("fd", c.c_uint32),
        ("buffer", c.c_uint64),
        ("count", c.c_uint64),
        ("offset", c.c_int64),
        ("reserved", c.c_uint64),
        ("flags", c.c_uint32),
        ("eventfd", c.c_uint32),
    ]


class Completion(c.Structure):
    _fields_ = [
        ("data", c.c_uint64),
        ("object", c.c_uint64),
        ("result", c.c_int64),
        ("extra", c.c_int64),
    ]


def check(result):
    if result < 0:
        raise OSError(-result, os.strerror(-result))
    return result


def library():
    if (
        sys.platform != "linux"
        or sys.byteorder != "little"
        or not hasattr(os, "eventfd")
        or c.sizeof(c.c_long) != 8
        or c.sizeof(Read) != 64
        or c.sizeof(Completion) != 32
    ):
        raise OSError("Linux AIO requires 64-bit little-endian Linux with eventfd")
    name = ctypes.util.find_library("aio")
    if not name:
        raise OSError("libaio not found")
    lib = c.CDLL(name)
    handle = c.c_ulong
    lib.io_setup.argtypes = (c.c_int, c.POINTER(handle))
    lib.io_destroy.argtypes = (handle,)
    lib.io_submit.argtypes = (handle, c.c_long, c.POINTER(c.POINTER(Read)))
    lib.io_getevents.argtypes = (
        handle,
        c.c_long,
        c.c_long,
        c.POINTER(Completion),
        c.c_void_p,
    )
    return lib


class DirectBatch:
    def __init__(self, disks):
        self.lib = library()
        self.disks = disks
        self.capacity = min(2048, len(disks))
        self.jobs = (Read * self.capacity)()
        self.addresses = (c.POINTER(Read) * self.capacity)()
        self.events = (Completion * self.capacity)()
        for i, job in enumerate(self.jobs):
            self.addresses[i] = c.pointer(job)
            job.data = i
            job.flags = 1  # IOCB_FLAG_RESFD
        self.handle = c.c_ulong()
        self.busy = False
        self.fd = os.eventfd(0, os.EFD_CLOEXEC | os.EFD_NONBLOCK)
        try:
            check(self.lib.io_setup(self.capacity, c.byref(self.handle)))
        except BaseException:
            os.close(self.fd)
            raise

    def close(self):
        # io_destroy waits for in-flight writes to the read buffers before
        # their enclosing Reader can release the memory maps and descriptors.
        if self.handle.value:
            check(self.lib.io_destroy(self.handle))
            self.handle.value = 0
            os.close(self.fd)

    async def read(self, regions, on_submit=None):
        n = len(regions)
        if self.busy or not self.handle.value or not 0 < n <= self.capacity:
            raise RuntimeError("Invalid direct batch state")
        jobs, addresses, events = self.jobs, self.addresses, self.events
        delays = []
        seen = set()
        for i, region in enumerate(regions):
            disk = region.block.disk
            drive = self.disks[disk]
            offset = region.block.offset + region.start
            count = region.count
            if (
                disk in seen
                or offset < ALIGNMENT
                or offset + count > drive.size
                or not 0 < count <= len(drive.buffer)
                or offset % ALIGNMENT
                or count % ALIGNMENT
            ):
                raise ValueError("Overlapping or invalid direct read")
            seen.add(disk)
            job = jobs[i]
            job.key = 0
            job.fd, job.offset = drive.coverage.route(drive.fd, offset, count)
            job.buffer = c.addressof(c.c_char.from_buffer(drive.buffer))
            job.count = count
            job.eventfd = self.fd
            delays.append(drive.modeled_time(offset, count))

        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        loop.add_reader(self.fd, changed.set)
        self.busy = True
        remaining = n
        try:
            start = time.perf_counter()
            submitted = check(self.lib.io_submit(self.handle, n, addresses))
            if submitted != n:
                raise OSError("Incomplete direct I/O submission")
            if on_submit is not None:
                on_submit()
            ready = []
            while remaining or ready:
                now = time.perf_counter()
                if ready and ready[0][0] <= now:
                    _, i = heapq.heappop(ready)
                    region = regions[i]
                    drive = self.disks[region.block.disk]
                    drive.record(start, region.count)
                    # The renderer consumes the view before requesting the next
                    # completion. No per-tile slicing or data copy is needed.
                    with memoryview(drive.buffer)[: region.count] as view:
                        yield region, view
                    continue
                if not remaining:
                    await asyncio.sleep(ready[0][0] - now)
                    continue
                if not changed.is_set():
                    if ready:
                        wait = ready[0][0] - now
                        try:
                            await asyncio.wait_for(changed.wait(), wait)
                        except TimeoutError:
                            continue
                    else:
                        await changed.wait()
                changed.clear()
                try:
                    os.eventfd_read(self.fd)
                except BlockingIOError:
                    continue
                count = check(
                    self.lib.io_getevents(self.handle, 0, remaining, events, None)
                )
                for j in range(count):
                    event = events[j]
                    i = event.data
                    if check(event.result) != regions[i].count:
                        raise OSError("Short direct I/O completion")
                    drive = self.disks[regions[i].block.disk]
                    drive.backing_ms += (time.perf_counter() - start) * 1000
                    heapq.heappush(ready, (start + delays[i], i))
                remaining -= count
        finally:
            loop.remove_reader(self.fd)
            self.busy = False
            if remaining:
                self.close()
