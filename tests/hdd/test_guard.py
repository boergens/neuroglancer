# SPDX-License-Identifier: Apache-2.0
"""Independent of real fragmentation, with actual copied files and read data."""

import errno
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from hdd.guard import arrange, inspect, protect, windows
from hdd.layout import ALIGNMENT as P
from hdd.layout import Layout
from hdd.pack import pack
from hdd.placement import LAST, UNWRITTEN, Placement, placement
from hdd.reader import Reader
from hdd.sections import Camera, visible_regions


class MappingTests(unittest.TestCase):
    def test_distant_header_is_outside_the_image_span(self):
        runs = [(0, 15 * P, P, 0), (P, 2 * P, 3 * P, LAST)]
        self.assertEqual(placement(runs, 4 * P).span, 14 * P)
        self.assertEqual(placement(runs, 4 * P, header=P).span, 3 * P)
        self.assertEqual(placement([(0, 3 * P, P, LAST)], P, header=P).span, 0)

    def test_merge_extents_and_bound_ranges(self):
        m = placement(
            [(0, 9 * P, 2 * P, 0), (2 * P, 11 * P, P, 0), (3 * P, 4 * P, 8 * P, LAST)],
            6 * P,
        )
        self.assertEqual(m.breaks, (3 * P,))
        self.assertEqual(m.span, 8 * P)
        self.assertTrue(m.crosses(2 * P, 2 * P))
        self.assertFalse(m.crosses(3 * P, P))
        self.assertFalse(m.crosses(0, 3 * P))
        for flags in (2, 4, 8, UNWRITTEN):
            with self.assertRaises(ValueError):
                placement([(0, 0, P, flags)], P)
        placement([(0, 0, P, UNWRITTEN)], P, reserved=True)
        with self.assertRaises(ValueError):
            placement([(0, 0, P, 0), (2 * P, P, P, 0)], 3 * P)
        with self.assertRaises(ValueError):
            placement([(0, 0, P, 0)], 2 * P)

    def test_every_aligned_window_is_covered(self):
        m = Placement(24 * P, 0, 48 * P, tuple(k * P for k in (1, 2, 6, 8, 9, 18, 23)))
        for pages in range(1, 25):
            spans = list(windows(m, pages * P))
            for left in range(1, 24):
                for count in range(1, min(pages, 24 - left) + 1):
                    start, stop = left * P, (left + count) * P
                    if m.crosses(start, count * P):
                        self.assertTrue(any(a <= start and stop <= b for a, b in spans))
        with self.assertRaises(ValueError):
            list(windows(m, 4097))

    def test_skip_discontinuous_runs_in_copy(self):
        m = Placement(20 * P, 0, 30 * P, (4 * P, 7 * P, 19 * P))
        result = arrange(m, [(2 * P, 7 * P), (4 * P, 11 * P)])
        self.assertEqual(result, [[2 * P, 7 * P, 7 * P], [4 * P, 11 * P, 12 * P]])
        self.assertIsNone(arrange(m, [(0, 13 * P)]))


def fake_allocation(fd, size, *, reserved=False, header=0):
    if reserved:
        return Placement(size, 70 * P, 70 * P + size, ())
    return Placement(size, 0, size + 4 * P, (4 * P, 5 * P, 26 * P, size - P))


class GuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        dims = (256, 256, 5)
        data = np.random.default_rng(13).integers(0, 256, dims[::-1], dtype=np.uint8)
        layout = Layout(dims, (1, 1), ("full", 128), 64, ("xy",))
        pack(data, self.folder, layout, mirror_drives=[self.folder])
        self.files = sorted(self.folder.glob("*.pack"))
        self.raw = {path: path.read_bytes() for path in self.files}
        self.catalog = self.folder / "guards.json"
        mapping = patch("hdd.guard.locate", side_effect=fake_allocation)
        mapping.start()
        self.addCleanup(mapping.stop)

    def test_copy_mirror_and_fallback(self):
        before = inspect(self.folder, 4 * P)
        self.assertEqual(before["placement"]["uncovered"], 8)
        protect(self.folder, 4 * P)
        with self.assertRaises(FileExistsError):
            protect(self.folder, 4 * P)
        after = inspect(self.folder, verify=True)
        self.assertEqual(after["placement"]["uncovered"], 0)
        self.assertGreater(after["verified_bytes"], 0)
        self.assertGreater(inspect(self.folder, 8 * P)["placement"]["uncovered"], 0)
        for path, data in self.raw.items():
            self.assertEqual(path.read_bytes(), data)
        for which in ("primary", "mirror", None):
            r = Reader(self.folder, read_from=which)
            try:
                for drive in r.physical:
                    raw = self.raw[self.files[0]]
                    for page in range(1, len(raw) // P):
                        for count in range(1, min(len(raw) // P - page, 4) + 1):
                            self.assertEqual(
                                drive.read_at(page * P, count * P),
                                raw[page * P : (page + count) * P],
                            )
                    self.assertGreater(drive.coverage.redirected, 0)
                    self.assertEqual(drive.coverage.split, 0)
                    self.assertEqual(drive.read_at(P, 8 * P), raw[P : 9 * P])
                    self.assertEqual(drive.coverage.split, 1)
            finally:
                r.close()

    def test_changed_allocation_and_verification(self):
        protect(self.folder, 4 * P)
        with patch("hdd.guard.locate", return_value=None):
            report = inspect(self.folder)
            self.assertEqual(report["placement"]["unknown"], 2)
            reader = Reader(self.folder)
            try:
                self.assertEqual(
                    reader.physical[0].read_at(3 * P, 3 * P),
                    self.raw[self.files[0]][3 * P : 6 * P],
                )
                self.assertEqual(reader.stats()["guard_reads"], 0)
            finally:
                reader.close()
        path = next(self.folder.glob("*.guard"))
        with path.open("r+b") as f:
            f.seek(P)
            first = f.read(1)[0]
            f.seek(P)
            f.write(bytes([first ^ 1]))
        with self.assertRaisesRegex(ValueError, "Incorrect guard bytes"):
            inspect(self.folder, verify=True)
        with path.open("r+b") as f:
            f.write(b"?")
        with self.assertRaisesRegex(ValueError, "Incorrect guard file"):
            Reader(self.folder)

    def test_failed_allocation_and_bad_catalog(self):
        with patch("hdd.guard.write_file", side_effect=OSError("No space")):
            with self.assertRaisesRegex(OSError, "No space"):
                protect(self.folder, 4 * P)
        self.assertFalse(self.catalog.exists())
        self.assertFalse(list(self.folder.glob("*.guard")))
        protect(self.folder, 4 * P)
        catalog = json.loads(self.catalog.read_text())
        catalog["files"][0][0][2] = -P
        self.catalog.write_text(json.dumps(catalog))
        with self.assertRaisesRegex(ValueError, "outside the pack"):
            Reader(self.folder)

    @unittest.skipUnless(hasattr(os, "O_DIRECT"), "Direct I/O unavailable")
    async def test_aligned_aio_route(self):
        protect(self.folder, 8 * P)
        try:
            r = Reader(self.folder, direct=True, read_from="mirror")
        except OSError as e:
            if e.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                self.skipTest("Filesystem does not support direct I/O")
            raise
        self.addCleanup(r.close)
        r.enable_batches()
        if not r.batch:
            self.skipTest("Linux AIO unavailable")
        cam = Camera((128, 64, 0.5), 1, ("xy",))
        regions = list(visible_regions(r.index, cam, 256, 128))
        self.assertEqual(len(regions), 1)
        raw = self.raw[self.files[0]]
        async for region, data in r.read_regions(regions):
            offset = region.block.offset + region.start
            self.assertEqual(bytes(data), raw[offset : offset + region.count])
        self.assertEqual(r.batch_count, 1)
        self.assertEqual(r.stats()["guard_reads"], 1)
        self.assertEqual(r.stats()["split_reads"], 0)
