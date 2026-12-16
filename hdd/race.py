# SPDX-License-Identifier: Apache-2.0
"""Race two independent Linux AIO reads for each visible block.

A request that loses the race can still be writing to its destination. Keep
the control block, the buffer and its physical drive reserved until the kernel
reports completion, even if several new frames have been drawn in the meantime.
"""

import asyncio
import ctypes as c
import heapq
import logging
import os
import time
from dataclasses import dataclass

from .direct import DirectBatch, check
from .layout import ALIGNMENT

LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class Request:
    frame: int
    region: object
    copy: int
    buffer: object
    address: int
    start: float = 0
    delay: float = 0


class MirrorBatch(DirectBatch):
    def __init__(self, disks):
        # One long-lived iocb per physical drive. At most one request can
        # use that drive, including any unfinished read from a prior frame.
        super().__init__(disks, depth=2 * len(disks))
        self.pending: dict[int, Request] = {}
        self.available = [0.0] * len(self.jobs)
        self.frame = 0

    def close(self):
        super().close()
        self.pending.clear()

    def _drive(self, req):
        return self.disks[req.region.block.disk].drives[req.copy]

    def _submit(self, requests):
        if not requests:
            return
        for i, req in enumerate(requests):
            drive = self._drive(req)
            b = req.region.block
            slot = drive.disk
            if slot in self.pending:
                raise RuntimeError("Drive is already reading")
            job = self.jobs[slot]
            job.key = 0
            offset = b.offset + req.region.start
            job.fd, job.offset = drive.coverage.route(
                drive.fd, offset, req.region.count
            )
            job.buffer = req.address
            job.count = req.region.count
            job.eventfd = self.fd
            self.addresses[i] = c.pointer(job)
            req.delay = drive.modeled_time(offset, job.count)
        start = time.perf_counter()
        for req in requests:
            slot = self._drive(req).disk
            self.pending[slot] = req
            req.start = start
            # A simulated loser must finish its seek before doing another.
            due = max(start, self.available[slot]) + req.delay
            req.delay = due - start
            self.available[slot] = due
        count = len(requests)
        if check(self.lib.io_submit(self.handle, count, self.addresses)) != count:
            raise OSError("Incomplete mirrored I/O submission")

    def _collect(self, block=False):
        if not self.pending:
            return []
        try:
            os.eventfd_read(self.fd)
        except BlockingIOError:
            pass
        n = check(
            self.lib.io_getevents(
                self.handle, int(block), len(self.pending), self.events, None
            )
        )
        now = time.perf_counter()
        results = []
        for i in range(n):
            event = self.events[i]
            req = self.pending.pop(event.data)
            drive = self._drive(req)
            count = req.region.count
            error = None
            try:
                if check(event.result) != count:
                    raise OSError("Short direct read")
            except OSError as exc:
                LOG.error("Read failed on physical drive %d: %s", drive.disk, exc)
                drive.failures += 1
                error = exc
                ready = now
            else:
                ready = max(now, req.start + req.delay)
                drive.record(req.start, count, ready)
            backing = (now - req.start) * 1000
            drive.backing_ms += backing
            results.append((ready, req, backing, error))
        return results

    def reserved(self):
        """Return outstanding destinations before assigning the next frame."""
        if self.busy:
            raise RuntimeError("Overlapping mirror frames")
        self._collect()
        return {id(req.buffer) for req in self.pending.values()}

    def drain(self):
        """Fence outstanding writes before unmapping or using threaded I/O."""
        if self.busy:
            raise RuntimeError("Cannot drain an active frame")
        while self.pending:
            self._collect(block=True)

    def _plan(self, regions, buffers):
        if buffers is not None and len(buffers) != 2 * len(regions):
            raise ValueError("Expected two destinations per mirrored region")
        seen = set()
        ranges = []
        requests, deferred = [], {}
        if buffers is not None:
            ranges.extend(
                (r.address, r.address + r.region.count) for r in self.pending.values()
            )
        for i, region in enumerate(regions):
            disk = region.block.disk
            offset = region.block.offset + region.start
            count = region.count
            if disk in seen:
                raise ValueError("Overlapping or invalid direct read")
            seen.add(disk)
            for copy, drive in enumerate(self.disks[disk].drives):
                data = drive.buffer if buffers is None else buffers[2 * i + copy]
                if (
                    offset < ALIGNMENT
                    or offset + count > drive.size
                    or not 0 < count <= min(len(drive.buffer), len(data))
                    or offset % ALIGNMENT
                    or count % ALIGNMENT
                ):
                    raise ValueError("Overlapping or invalid direct read")
                address = c.addressof(c.c_char.from_buffer(data))
                if address % ALIGNMENT:
                    raise ValueError("Unaligned direct read buffer")
                ranges.append((address, address + count))
                req = Request(self.frame, region, copy, data, address)
                if drive.disk in self.pending:
                    # Submit the other copy now. Only start this one when
                    # its old read finishes, if we still need the data.
                    deferred[drive.disk] = req
                else:
                    requests.append(req)
        ranges.sort()
        if any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
            raise ValueError("Overlapping direct read buffers")
        return seen, requests, deferred

    async def read(self, regions, on_submit=None, buffers=None):
        if self.busy or not self.handle.value:
            raise RuntimeError("Invalid direct batch state")
        if not 0 < len(regions) <= self.capacity:
            raise ValueError("Invalid region count for a mirrored batch")
        self.frame += 1
        self._collect()
        needed, requests, deferred = self._plan(regions, buffers)
        loop = asyncio.get_running_loop()
        changed = asyncio.Event()
        loop.add_reader(self.fd, changed.set)
        self.busy = True
        failures = set()
        ready = []
        order = 0
        try:
            self._submit(requests)
            if on_submit is not None:
                on_submit()
            while needed:
                changed.clear()
                more = []
                for when, req, backing, error in self._collect():
                    disk = req.region.block.disk
                    if disk not in needed:
                        continue
                    if req.frame != self.frame:
                        new = deferred.pop(self._drive(req).disk, None)
                        if new is not None:
                            more.append(new)
                        continue
                    if error is not None:
                        if disk in failures:
                            raise error
                        failures.add(disk)
                        continue
                    order += 1
                    heapq.heappush(ready, (when, order, req, backing))
                self._submit(more)
                while ready and ready[0][0] <= time.perf_counter():
                    when, _, req, backing = heapq.heappop(ready)
                    region = req.region
                    disk = region.block.disk
                    if disk not in needed:
                        continue
                    needed.remove(disk)
                    stripe = self.disks[disk]
                    stripe.wins[req.copy] += 1
                    stripe.reads += 1
                    stripe.bytes += region.count
                    stripe.backing_ms += backing
                    stripe.modeled_ms += req.delay * 1000
                    stripe.service_ms += (when - req.start) * 1000
                    with memoryview(req.buffer).cast("B")[: region.count] as view:
                        yield region, view
                if not needed:
                    break
                timeout = ready[0][0] - time.perf_counter() if ready else None
                if not self.pending:
                    if timeout is None:
                        raise RuntimeError("No outstanding read for a mirrored region")
                    await asyncio.sleep(timeout)
                else:
                    try:
                        async with asyncio.timeout(timeout):
                            await changed.wait()
                    except TimeoutError:
                        pass
        finally:
            loop.remove_reader(self.fd)
            self.busy = False
            if needed:
                # Cancellation or failure. Destroy the context before the
                # renderer can release any of the kernel's destinations.
                self.close()
