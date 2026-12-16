# SPDX-License-Identifier: Apache-2.0
"""First-completion Linux AIO with real direct reads and controlled stragglers."""

import asyncio
import errno
import mmap
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from hdd.direct import Completion
from hdd.layout import Layout
from hdd.pack import pack
from hdd.reader import Reader
from hdd.sections import Camera, visible_regions


@unittest.skipUnless(hasattr(os, "O_DIRECT"), "Direct I/O unsupported")
class RaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        layout = Layout((128, 128, 7), (1, 1), 128, 64, ("xy",))
        data = np.random.default_rng(434).integers(
            256, size=layout.size[::-1], dtype=np.uint8
        )
        self.data = data
        pack(data, self.path, layout, mirror_drives=[self.path])
        try:
            self.reader = Reader(self.path, direct=True)
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                self.skipTest("This filesystem does not support O_DIRECT")
            raise
        self.addCleanup(self.reader.close)
        self.reader.enable_batches()
        if not self.reader.batch:
            self.skipTest("No Linux AIO support")
        self.batch = self.reader.batch
        self.primary, self.mirror = self.reader.physical

    def region(self, plane):
        camera = Camera((64.0, 64.0, plane + 0.5), 1, ("xy",))
        (r,) = visible_regions(self.reader.index, camera, 128, 128)
        return r

    async def read(self, plane, buffers=None):
        r = self.region(plane)
        result = []
        async for region, raw in self.reader.read_regions([r], buffers=buffers):
            self.assertEqual(region, r)
            self.assertEqual(bytes(raw[:4096]), self.data[plane, :64, :64].tobytes())
            result.append(id(raw.obj))
        self.assertEqual(len(result), 1)
        return result[0]

    async def test_out_of_order(self):
        # Deliberately put the first copy behind. Do not add that delay
        # to the winner, including on the very next frame.
        with patch.object(self.primary, "modeled_time", return_value=2):
            for plane in [1, 5, 0]:
                winner = await asyncio.wait_for(self.read(plane), timeout=1)
                self.assertEqual(winner, id(self.mirror.buffer))
        self.assertEqual(self.reader.stats()["mirror_wins"], 3)
        self.reader.drain_mirrors()
        self.assertFalse(self.batch.pending)

    async def test_switch_back_to_aio_fences_losing_thread(self):
        # A frame with two regions on the same stripe falls back to
        # threads. The next direct batch will use the same buffers.
        started = threading.Event()
        resume = threading.Event()
        read = self.primary.read_at
        other = self.mirror.read_at

        def held(*args):
            started.set()
            if not resume.wait(timeout=5):
                raise TimeoutError("Test failed to release thread")
            return read(*args)

        def fast(*args):
            if not started.wait(timeout=5):
                raise TimeoutError("Primary did not start")
            return other(*args)

        with (
            patch.object(self.primary, "read_at", held),
            patch.object(self.mirror, "read_at", fast),
        ):
            try:
                regions = [self.region(i) for i in [1, 2]]
                actual = [r async for r, _ in self.reader.read_regions(regions)]
                self.assertCountEqual(actual, regions)
                self.assertEqual(self.reader.batch_count, 0)
                self.assertTrue(self.reader.threaded_mirrors)
                task = asyncio.create_task(self.read(4))
                await asyncio.sleep(0)
                self.assertEqual(self.reader.batch_count, 0)
            finally:
                resume.set()
            await asyncio.wait_for(task, timeout=2)
            self.assertEqual(self.reader.batch_count, 1)
            self.assertFalse(self.reader.threaded_mirrors)

    async def test_failed_reads(self):
        # Aligned reads past EOF return zero bytes from the real kernel.
        def eof(fd, offset, count):
            return fd, self.primary.size

        with self.assertLogs("hdd.race", level="ERROR"):
            with patch.object(self.primary.coverage, "route", eof):
                winner = await self.read(0)
                self.assertEqual(winner, id(self.mirror.buffer))
                self.reader.drain_mirrors()
                with patch.object(self.mirror.coverage, "route", eof):
                    with self.assertRaisesRegex(OSError, "Short"):
                        await asyncio.wait_for(self.read(4), timeout=2)
        self.assertEqual(self.reader.stats()["read_errors"], 3)
        self.assertFalse(self.batch.pending)
        self.assertFalse(self.batch.busy)
        self.assertFalse(self.batch.handle.value)
        self.assertEqual(self.reader.stats()["reads"], [1])

    async def test_bad_destinations(self):
        buf = self.primary.buffer
        for buffers in ([buf], [buf, buf], [buf, bytearray(20)]):
            with self.assertRaises(ValueError):
                await self.read(0, buffers)
        r = self.region(0)
        for regions in [[r, r], [r._replace(count=1)], [r._replace(start=-100000)]]:
            with self.assertRaises(ValueError):
                await anext(self.batch.read(regions))
        await self.read(1)

    async def test_late_destination_unavailable_across_frames(self):
        # Hold one actual completion until drain(). Through that point the
        # renderer must assume the kernel could still write to the buffer.
        held = []
        collect = self.batch.lib.io_getevents

        def filter_events(handle, minimum, maximum, events, timeout):
            if minimum and held:
                events[0] = held.pop()
                return 1
            count = collect(handle, minimum, maximum, events, timeout)
            keep = 0
            for i in range(count):
                if events[i].data == self.primary.disk and not minimum:
                    held.append(Completion.from_buffer_copy(events[i]))
                else:
                    events[keep] = events[i]
                    keep += 1
            return keep

        buffers = [mmap.mmap(-1, 16384) for _ in range(4)]
        for buf in buffers:
            self.addCleanup(buf.close)
        with patch.object(self.batch.lib, "io_getevents", filter_events):
            try:
                self.assertEqual(await self.read(3, buffers[:2]), id(buffers[1]))
                self.assertEqual(self.batch.reserved(), {id(buffers[0])})
                with self.assertRaisesRegex(ValueError, "Overlapping"):
                    await self.read(1, [buffers[3], buffers[0]])
                self.assertEqual(await self.read(4, buffers[2:]), id(buffers[3]))
                self.assertEqual(self.batch.reserved(), {id(buffers[0])})
                self.assertEqual(self.reader.stats()["reads"], [2])
            finally:
                self.reader.drain_mirrors()
        self.assertFalse(held)
        self.assertFalse(self.batch.reserved())
        await self.read(5, buffers[:2])

    async def test_cancellation_fences_both_destinations(self):
        def cancel():
            asyncio.current_task().cancel()

        with (
            patch.object(self.primary, "modeled_time", return_value=2),
            patch.object(self.mirror, "modeled_time", return_value=2),
        ):
            iterator = self.reader.read_regions([self.region(0)], on_submit=cancel)
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.create_task(anext(iterator))
        self.assertFalse(self.batch.pending)
        self.assertFalse(self.batch.handle.value)
