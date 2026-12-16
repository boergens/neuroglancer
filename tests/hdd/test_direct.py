# SPDX-License-Identifier: Apache-2.0
"""Exercise real aligned AIO when supported by the filesystem and runtime."""

import asyncio
import errno
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from hdd.layout import Layout
from hdd.pack import pack
from hdd.reader import Reader
from hdd.sections import Camera, visible_regions


@unittest.skipUnless(hasattr(os, "O_DIRECT"), "Direct I/O unsupported")
class DirectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.layout = Layout(
            (317, 272, 7), grid=(2, 2), block_size=128, tile_size=64, views=("xy",)
        )
        data = np.random.default_rng(525).integers(
            0, 256, self.layout.size[::-1], dtype=np.uint8
        )
        pack(data, self.path, self.layout)
        try:
            self.reader = Reader(self.path, direct=True, simulation="15k-worst")
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                self.skipTest("This filesystem does not support O_DIRECT")
            raise
        self.addCleanup(self.reader.close)
        self.reader.enable_batches()
        if not self.reader.batch:
            self.skipTest("No Linux AIO support")
        self.camera = Camera((120.5, 124.5, 6.5), 1.0, ("xy",))

    async def test_completion_and_fallback(self):
        for width, expected_batches in [(180, 1), (460, 1), (180, 2)]:
            regions = list(visible_regions(self.reader.index, self.camera, width, 256))
            before = asyncio.get_running_loop().time()
            found = set()
            async for r, view in self.reader.read_regions(regions):
                arrival = asyncio.get_running_loop().time() - before
                self.assertGreaterEqual(arrival, 0.011 + r.count / 210e6)
                block = r.block
                path = sorted(self.path.glob("*.pack"))[block.disk]
                with path.open("rb") as f:
                    f.seek(block.offset + r.start)
                    self.assertEqual(f.read(r.count), bytes(view))
                found.add(r)
            self.assertEqual(set(regions), found)
            self.assertEqual(self.reader.batch_count, expected_batches)
        self.assertEqual(sum(self.reader.stats()["reads"]), 14)

    async def test_invalid_ranges_and_duplicate_disk(self):
        region = next(visible_regions(self.reader.index, self.camera, 120, 100))
        for regions in (
            [region._replace(count=1)],
            [region._replace(start=-999999)],
            [region, region],
            [region._replace(count=1 << 25)],
        ):
            with self.assertRaises(ValueError):
                await anext(self.reader.batch.read(regions))

    async def test_external_buffers(self):
        regions = list(visible_regions(self.reader.index, self.camera, 180, 100))
        self.assertTrue(self.reader.can_batch(regions))
        buffers = [d.buffer for d in self.reader.disks][::-1]
        self.assertEqual(len(regions), len(buffers))
        count = 0
        async for r, view in self.reader.read_regions(regions, buffers=buffers):
            self.assertIs(view.obj, buffers[regions.index(r)])
            count += 1
        self.assertEqual(count, len(regions))
        for bad in (
            buffers[:-1],
            [buffers[0]] * len(regions),
            [bytearray(1)] + buffers[1:],
        ):
            with self.assertRaises(ValueError):
                await anext(self.reader.read_regions(regions, buffers=bad))
        with memoryview(buffers[0])[1:] as unaligned:
            with self.assertRaisesRegex(ValueError, "Unaligned"):
                await anext(
                    self.reader.batch.read(
                        [regions[0]._replace(count=4096)], buffers=[unaligned]
                    )
                )
        with self.assertRaisesRegex(ValueError, "direct batch"):
            await anext(self.reader.read_regions([regions[0]] * 2, buffers=buffers))

    async def test_cancellation(self):
        regions = list(visible_regions(self.reader.index, self.camera, 128, 128))
        it = self.reader.read_regions(regions)
        task = asyncio.create_task(anext(it))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await it.aclose()
        self.assertFalse(self.reader.batch.busy)
        self.reader.close()
        self.assertFalse(self.reader.batch.handle.value)

    async def test_prepare_during_reads(self):
        regions = list(visible_regions(self.reader.index, self.camera, 180, 100))
        calls = []

        def prepare():
            calls.append(self.reader.batch.busy)

        for requested in (regions, []):
            blocks = [r async for r, _ in self.reader.read_regions(requested, prepare)]
            self.assertEqual(set(blocks), set(requested))
        self.assertEqual(calls, [True, False])
