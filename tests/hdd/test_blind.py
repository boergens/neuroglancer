# SPDX-License-Identifier: Apache-2.0
"""Check blind trial design, scoring and byte provenance without a GPU."""

import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from hdd.benchmark import RamReplay
from hdd.blind import PAIRS, Comparison, stage
from hdd.layout import AXES, Index, Layout
from hdd.pack import pack
from hdd.reader import Reader
from hdd.sections import Camera, visible_regions


class BlindTests(unittest.IsolatedAsyncioTestCase):
    def test_destination_planes(self):
        for size in [(2**24, 7201, 11129), (163, 163, 161)]:
            index = Index(Layout(size, (1, 4), ("full", 64), 32))
            for zoom in (0.1, 1, 1.5, 4):
                camera = Camera((0.5, size[1] - 0.5, 63.5), zoom, tuple(AXES))
                scale = 1 << camera.level(index)
                trial = Comparison(index, camera, random.Random(428))
                self.assertFalse(trial.repeated)
                self.assertEqual({pair.disk for pair in trial.pairs}, {0, 1})
                seen = [{int(p // scale)} for p in camera.position]
                for pair in trial.pairs:
                    self.assertIs(pair.ram, pair.cameras[1 - pair.disk])
                    for dest in pair.cameras:
                        self.assertEqual(dest.views, camera.views)
                        self.assertEqual(dest.zoom, zoom)
                        for n, coord, planes in zip(size, dest.position, seen):
                            self.assertTrue(0 < coord < n)
                            plane = int(coord // scale)
                            self.assertNotIn(plane, planes)
                            planes.add(plane)

    def test_repeated_planes_and_scoring(self):
        reader = SimpleNamespace(
            direct=True, simulation="15k", simulation_label="15k (7% stroke)"
        )
        index = Index(Layout((1, 3, 55)))
        anchor = Camera((0.5, 1.5, 32.5), 1, ("xy",))
        self.assertFalse(Comparison(index, anchor).repeated)
        for correct, chance in [(0, "100%"), (15, "2.07%"), (20, "9.54e-05%")]:
            trial = Comparison(index, Camera(anchor.position, 1, tuple(AXES)))
            self.assertTrue(trial.repeated)
            with self.assertRaisesRegex(ValueError, "Finish"):
                trial.report(reader, 30)
            for i, pair in enumerate(trial.pairs):
                times = [2, 2]
                times[pair.disk] = 30 if i < 3 else 12
                trial.answer(pair.disk if i < correct else 1 - pair.disk, times)
            self.assertEqual(trial.correct, correct)
            self.assertEqual(trial.ram, [2] * PAIRS)
            self.assertEqual(trial.disk, [30] * 3 + [12] * (PAIRS - 3))
            text = " ".join(trial.report(reader, 30))
            for part in [
                f"slower {correct}/20",
                "3 missed 30 ms",
                "0 missed 30 ms",
                "planes repeated",
                "simulated 15k (7% stroke)",
                chance,
            ]:
                self.assertIn(part, text)

    async def test_only_ram_ranges_staged(self):
        size = (247, 197, 67)
        layout = Layout(size, (1, 3), ("full", 64), 32)
        camera = Camera((43.5, 36.5, 47.5), 1.25, layout.views)
        screen = (185, 165)
        image = np.random.default_rng(7).integers(256, size=size[::-1], dtype=np.uint8)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            pack(image, path, layout)
            reader = Reader(path)
            self.addCleanup(reader.close)
            index = reader.index
            replay = RamReplay(index)
            pair = Comparison(index, camera, random.Random(17)).pairs[0]
            expected = list(visible_regions(index, pair.ram, *screen))
            storage = list(visible_regions(index, pair.cameras[pair.disk], *screen))
            await stage(reader, replay, pair.ram, screen)
            self.assertEqual(sum(d.reads for d in reader.disks), len(expected))
            self.assertEqual(replay.data.keys(), {r.block for r in expected})
            self.assertTrue(replay.data.keys().isdisjoint(r.block for r in storage))
            reference = {}
            async for region, data in reader.read_regions(expected):
                reference[region] = bytes(data)
            async for region, _ in reader.read_regions(storage):
                pass
            async for region, data in replay.read_regions(expected, lambda: None):
                self.assertEqual(reference.pop(region), data)
            self.assertFalse(reference)
