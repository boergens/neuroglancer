# SPDX-License-Identifier: Apache-2.0
"""Compare every output pixel with an independent NumPy reslice."""

import itertools
import random
import tempfile
import unittest
from pathlib import Path

import numpy as np

from hdd.layout import AXES, Index, Layout
from hdd.pack import pack
from hdd.reader import Reader
from hdd.render import SectionRenderer
from hdd.sections import Camera, panels, visible_regions
from hdd.stress import peak_camera

try:
    import moderngl
except ImportError:
    moderngl = None


def next_level(data):
    a = np.pad(data, [(0, n % 2) for n in data.shape], mode="edge")
    z, y, x = a.shape
    box = a.reshape(z // 2, 2, y // 2, 2, x // 2, 2)
    return np.uint8(box.mean(axis=(1, 3, 5)) + 0.5)


def reference(size, levels, camera, width, height):
    image = np.zeros((height, width), dtype=np.uint8)
    level = min(range(len(levels)), key=lambda i: (abs(2**i - camera.zoom * 1.1), -i))
    frame = levels[level].transpose(2, 1, 0)
    for panel in panels(camera.views, width, height):
        u, v, n = AXES[panel.view]
        x, y = np.meshgrid(np.arange(panel.width), np.arange(panel.height))
        a = (
            camera.position[u]
            + (x + 0.5 - panel.width / 2) * camera.zoom * panel.direction
        )
        b = camera.position[v] + (y + 0.5 - panel.height / 2) * camera.zoom
        valid = (a >= 0) & (a < size[u]) & (b >= 0) & (b < size[v])
        idx = [0, 0, 0]
        idx[u] = np.floor(a[valid] / (1 << level)).astype(int)
        idx[v] = np.floor(b[valid] / (1 << level)).astype(int)
        idx[n] = int(camera.position[n] / (1 << level))
        image[panel.top + y[valid], panel.left + x[valid]] = frame[tuple(idx)]
    return image


class SectionTests(unittest.TestCase):
    def test_camera_validation_and_level_selection(self):
        layout = Layout((8001, 4096, 1), views=("xy",))
        index = Index(layout)
        for zoom, level in [
            (0.1, 0),
            (1, 0),
            (1.3635, 0),
            (1.3638, 1),
            (2.727, 1),
            (2.728, 2),
            (16, 4),
            (1e6, 5),
        ]:
            camera = Camera.parse(
                dict(position=[0, 1, 0.5], views=["xy"], zoom=zoom), layout
            )
            self.assertEqual(camera.level(index), level)
            for region in visible_regions(index, camera, 1920, 1080):
                self.assertEqual(region.count % 4096, 0)
                self.assertEqual(region.start % 4096, 0)
                self.assertLessEqual(region.start + region.count, region.block.stride)
        invalid = [
            dict(views=[]),
            dict(views=["yz"]),
            dict(views=["xy", "xy"]),
            dict(position=[0, 0, 1]),
            dict(position=[1, 2]),
            dict(position=[float("nan"), 0, 0]),
            dict(zoom=float("inf")),
            dict(zoom=-1),
        ]
        for values in invalid:
            with self.assertRaises(ValueError):
                Camera.parse(
                    {**dict(position=[0, 0, 0], views=["xy"], zoom=1), **values}, layout
                )

    def test_max_reads_against_every_center(self):
        rng = random.Random(13)
        for size, block in [
            ((7, 5, 3), 2),
            ((2, 4, 1), 2),
            ((5, 4, 7), (2, 4)),
            ((5, 7, 6), (4, 2)),
        ]:
            index = Index(Layout(size, (2, 2), block, 2))
            for views in (("xy",), ("xz", "yz"), tuple(AXES)):
                for zoom in (0.25, 1, 1.1, 1.3635, 2.75, 4.3, 1e6):
                    screen = (rng.randint(3, 14), rng.randint(3, 14))

                    def count(cam):
                        return sum(1 for _ in visible_regions(index, cam, *screen))

                    camera = Camera((0.5,) * 3, zoom, views)
                    expected = max(
                        count(Camera(tuple(x + 0.5 for x in pos), zoom, views))
                        for pos in itertools.product(*map(range, size))
                    )
                    for _ in range(6):
                        selected = peak_camera(index, camera, screen, rng)
                        self.assertEqual(count(selected), expected)

    def test_all_spindles_in_one_round(self):
        rng = random.Random(518)
        for views, grid, count in [(("xy",), (5, 3), 15), (tuple(AXES), (3, 2), 18)]:
            index = Index(Layout((10000,) * 3, grid, 768, 256, views))
            camera = Camera((0.5,) * 3, 1.3635, views)
            for _ in range(15):
                selected = peak_camera(index, camera, (1920, 1080), rng)
                reads = [
                    r.block.disk for r in visible_regions(index, selected, 1920, 1080)
                ]
                self.assertEqual(sorted(reads), list(range(count)))

    def test_bound_for_clipped_tile_rows(self):
        rng = random.Random(44)
        for block, tile in [
            (1536, 256),
            (1408, 128),
            (1344, 64),
            (480, 96),
            ((896, 1536), 128),
            ((1536, 768), 256),
        ]:
            index = Index(Layout((10000, 9103, 7979), (2, 2), block, tile))
            bounds = index.bounds(960, 540)
            for i in range(100):
                at = tuple(rng.randrange(n) + 0.5 for n in index.layout.size)
                zoom = (1.3635, 0.97, 2.72, 5.45, 32, 55)[i % 6]
                camera = Camera(at, zoom, tuple(AXES))
                for r in visible_regions(index, camera, 1920, 1080):
                    self.assertLessEqual(r.count, bounds["max_bytes_per_read"])
        index = Index(Layout((10000,) * 3, (2, 2), 1408, 128))
        self.assertEqual(index.bounds(960, 540)["max_bytes_per_read"], 1265664)


@unittest.skipUnless(moderngl, "Install hdd/requirements-native.txt for GPU tests")
class RenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_render(self):
        await self.check_render(96)

    async def test_widescreen_blocks(self):
        await self.check_render((96, 64))

    async def check_render(self, block):
        try:
            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as exc:
            self.skipTest("No EGL device: " + str(exc))
        self.addCleanup(ctx.release)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        size = (287, 195, 37)
        layout = Layout(size, (3, 2), block, 32)
        data = np.random.default_rng(7).integers(
            0, 256, size=size[::-1], dtype=np.uint8
        )
        pack(data, folder, layout)
        levels = [data]
        while max(levels[-1].shape) > layout.tile_size:
            levels.append(next_level(levels[-1]))
        reader = Reader(folder)
        self.addCleanup(reader.close)
        renderer = SectionRenderer(ctx, reader)
        self.addCleanup(renderer.release)
        for width, height in [(212, 128), (213, 127)]:
            fb = ctx.simple_framebuffer((width, height))
            self.addCleanup(fb.release)
            for views in [("xy",), ("xz",), ("yz",), ("xy", "yz"), ("xy", "xz", "yz")]:
                for i, zoom in enumerate(
                    [
                        0.125,
                        1,
                        1.359375,
                        1.375,
                        2.71875,
                        2.75,
                        4,
                        8,
                        16,
                        64,
                        2**-24,
                        2**-15,
                        0.2,
                        1.1,
                        1.3635,
                        4.3,
                    ]
                ):
                    center = [
                        (0.25, 0.5, 0.25),
                        (123.5, 127.5, 20.5),
                        (286.75, 194.75, 36.75),
                        (96.25, 129.25, 15.5),
                    ][i % 4]
                    if zoom < 0.01:
                        # An exact boundary at extreme zoom used to produce
                        # black columns on one side due to float32 rounding.
                        center = [96, 96, 10.5]
                    cam = Camera(center, zoom, views)
                    await renderer.frame(cam, fb)
                    self.assertEqual(ctx.error, "GL_NO_ERROR")
                    result = np.frombuffer(
                        fb.read(components=4), dtype=np.uint8
                    ).reshape(height, width, 4)[::-1]
                    expected = reference(size, levels, cam, width, height)
                    with self.subTest(dims=(width, height), views=views, zoom=zoom):
                        for j in range(3):
                            np.testing.assert_array_equal(result[:, :, j], expected)
                        self.assertTrue(np.all(result[:, :, 3] == 255))
