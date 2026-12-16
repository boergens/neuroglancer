# SPDX-License-Identifier: Apache-2.0

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from hdd.layout import ALIGNMENT, Index, Layout
from hdd.overview import (
    Overview,
    load_range,
    load_stripe,
    overview_levels,
    server_overview,
)
from hdd.pack import pack
from hdd.reader import Reader
from hdd.sections import Camera, visible_regions


class OverviewTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(sys.platform == "linux", "Linux shared RAM")
    def test_share_all_coarse_tiles_with_native_without_reloading(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            size = (311, 171, 39)
            volume = np.random.default_rng(42).integers(
                256, size=size[::-1], dtype=np.uint8
            )
            layout = Layout(size, (1, 3), ("full", 70), 35)
            pack(volume, path, layout)
            reader = Reader(path)
            self.addCleanup(reader.close)
            parent = server_overview(reader, 32 << 20, native=True)
            fd = parent.shared_fd
            self.assertIsNotNone(fd)
            self.assertFalse(os.get_inheritable(fd))
            with patch(
                "hdd.overview.load_range",
                side_effect=AssertionError("Unexpected reload"),
            ):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    Overview(reader, 0, shared_fd=fd, attach=True)
                child = Overview(reader, 32 << 20, shared_fd=fd, attach=True)
            self.assertFalse(any(data.flags.writeable for _, data in child.stripes))
            coarse = 0
            for level, dims in enumerate(reader.index.sizes):
                for i, view in enumerate(layout.views):
                    steps = layout.chunk_shape(view)
                    shape = tuple((n + t - 1) // t for n, t in zip(dims, steps))
                    for position in np.ndindex(shape):
                        tile = reader.index.tile(level, i, position)
                        expected = parent.tiles(tile.block, [tile])
                        if level == 0:
                            self.assertIsNone(expected)
                            continue
                        self.assertTrue(expected[0].readonly)
                        self.assertEqual(len(expected[0]), tile.length)
                        self.assertEqual(
                            bytes(expected[0]),
                            bytes(child.tiles(tile.block, [tile])[0]),
                        )
                        coarse += 1
            self.assertGreater(coarse, 100)
            self.assertEqual(parent.tiles_served, coarse)
            reader.close()
            with self.assertRaises(OSError):
                os.fstat(fd)
            self.assertEqual(parent.stripes, [])

    def test_native_fallback_does_not_allocate_second_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            layout = Layout((127, 65, 3), (1, 1), 64, 32)
            pack(np.zeros((3, 65, 127), np.uint8), path, layout)
            reader = Reader(path)
            self.addCleanup(reader.close)
            with (
                patch("os.memfd_create", side_effect=OSError, create=True),
                self.assertLogs(level="WARNING"),
            ):
                self.assertIsNone(server_overview(reader, 1 << 20, native=True))
            self.assertIsNone(server_overview(reader, 0, native=False))
            cache = server_overview(reader, 1 << 20, native=False)
            self.assertIsNone(cache.shared_fd)
            self.assertEqual(cache.first, 1)

    def test_budget_uses_whole_levels_in_all_views(self):
        for index in (
            Index(Layout((1, 1, 1))),
            Index(Layout((3456,) * 3, (1, 3), ("full", 384), 128)),
            Index(Layout((21000, 71, 813), (4, 1), (1024, 128), 64)),
        ):
            self.assertEqual(overview_levels(index, 0), (len(index.sizes), 0))
            for level in range(1, len(index.sizes)):
                required = sum(
                    stripe.end - stripe.base
                    for scale in index.stripes[level:]
                    for stripe in scale
                )
                self.assertEqual(overview_levels(index, required), (level, required))
                self.assertEqual(overview_levels(index, required - 1)[0], level + 1)
            self.assertEqual(overview_levels(index, sum(index.lengths))[0], 1)

    async def test_cached_regions_survive_closing_reader(self):
        size = (235, 101, 7)
        image = np.random.default_rng(42).integers(256, size=size[::-1], dtype=np.uint8)
        for block, grid in ((("full", 64), (1, 5)), ((64, 128), (3, 1))):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder)
                layout = Layout(size, grid, block, 32)
                pack(image, path, layout)
                reader = Reader(path)
                expected = {}
                try:
                    cache = Overview(reader, 64 << 20)
                    index = reader.index
                    self.assertEqual(cache.first, 1)
                    self.assertEqual(cache.size, sum(len(d) for _, d in cache.stripes))
                    for level in range(1, len(index.sizes)):
                        camera = Camera((117.5, 55.5, 5.5), 2**level, layout.views)
                        regions = list(visible_regions(index, camera, 115, 105))
                        async for region, data in reader.read_regions(regions):
                            expected[region] = bytes(data)
                finally:
                    reader.close()
                submitted = []
                async for region, data in cache.read_regions(
                    list(expected), lambda: submitted.append(True)
                ):
                    self.assertEqual(submitted, [True])
                    self.assertEqual(data.ctypes.data % ALIGNMENT, 0)
                    self.assertFalse(data.flags.writeable)
                    self.assertEqual(bytes(data), expected.pop(region))
                self.assertFalse(expected)
                camera = Camera((117.5, 55.5, 5.5), 1, layout.views)
                with self.assertRaisesRegex(RuntimeError, "outside preloaded"):
                    async for _ in cache.read_regions(
                        visible_regions(index, camera, 115, 105), lambda: None
                    ):
                        self.fail("Level 0 should stay on disk")

    def test_short_read_does_not_publish_uninitialized_pixels(self):
        with patch("os.preadv", return_value=1, create=True):
            with self.assertRaisesRegex(OSError, "Incomplete"):
                load_range(1, 0, np.empty(ALIGNMENT, dtype=np.uint8))

    def test_mirror_replaces_a_failed_preload(self):
        data = np.empty(ALIGNMENT, dtype=np.uint8)

        def read(fd, offset, dest):
            self.assertEqual(offset, ALIGNMENT)
            dest[:] = fd
            if fd == 1:
                raise OSError("Failed after a partial copy")

        with patch("hdd.overview.load_range", side_effect=read):
            with self.assertRaises(OSError):
                load_stripe(1, None, ALIGNMENT, data)
            with self.assertLogs(level="WARNING"):
                load_stripe(1, 2, ALIGNMENT, data)
        self.assertTrue(np.all(data == 2))
