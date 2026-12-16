# SPDX-License-Identifier: Apache-2.0
"""Compare every output pixel with an independent NumPy reslice."""

import errno
import itertools
import os
import random
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from hdd.benchmark import RamReplay, max_file_step, sample_grid, target_camera
from hdd.layout import AXES, Index, Layout
from hdd.pack import pack
from hdd.reader import Reader
from hdd.render import SectionRenderer, color_target
from hdd.sample_readback import SampleReadback
from hdd.sections import Camera, panels, pick_position, visible_regions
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
        if not np.any((a >= 0) & (a < size[u])):
            col = panel.width // 2 if panel.direction > 0 else (panel.width - 1) // 2
            a[:, col] = camera.position[u]
        if not np.any((b >= 0) & (b < size[v])):
            b[panel.height // 2, :] = camera.position[v]
        valid = (a >= 0) & (a < size[u]) & (b >= 0) & (b < size[v])
        idx = [0, 0, 0]
        idx[u] = np.floor(a[valid] / (1 << level)).astype(int)
        idx[v] = np.floor(b[valid] / (1 << level)).astype(int)
        idx[n] = int(camera.position[n] / (1 << level))
        image[panel.top + y[valid], panel.left + x[valid]] = frame[tuple(idx)]
    return image


class SectionTests(unittest.TestCase):
    def test_both_sides_of_every_scale_change(self):
        rng = random.Random(741)
        for size in [(1, 1, 1), (3411, 3219, 3537), (2**24, 1000, 13)]:
            index = Index(Layout(size, (1, 3), ("full", 384), 128))
            levels = len(index.sizes)
            self.assertLessEqual(2 * levels, 48)
            for i in range(4 * levels):
                camera = target_camera(index, tuple(AXES), rng, i, "sweep")
                level = (i // 2) % levels
                self.assertEqual(camera.level(index), level)
                if i % 2:
                    self.assertLess(camera.zoom, 2**level * 1.5 / 1.1)
                elif level:
                    self.assertGreater(camera.zoom, 2 ** (level - 1) * 1.5 / 1.1)
                else:
                    self.assertEqual(camera.zoom, 1)
                regions = list(visible_regions(index, camera, 1920, 1080))
                self.assertGreater(len(regions), 0)
                self.assertEqual(len({r.block.disk for r in regions}), len(regions))

    def test_pick_orthogonal_voxel(self):
        size = (100, 100, 100)
        camera = Camera((50.25, 35.5, 48.75), 0.5, ("xy", "xz", "yz"))
        xy, xz, yz = panels(camera.views, 200, 200)
        # Pixel centers in the XY view are at offsets +1.5 and +3.5.
        self.assertEqual(
            pick_position(camera, xy, 51.7, 53.9, size), (51.5, 37.5, 48.75)
        )
        self.assertEqual(
            pick_position(camera, xz, 151.7, 53.9, size), (51.5, 35.5, 50.5)
        )
        # The YZ panel has Z increasing to the left.
        self.assertEqual(
            pick_position(camera, yz, 151.7, 153.9, size), (50.25, 37.5, 48.5)
        )
        self.assertIsNone(pick_position(camera, yz, 50, 150, size))
        self.assertIsNone(pick_position(camera, xy, 99, 49, (60, 100, 100)))
        far = Camera(camera.position, 2**24, camera.views)
        self.assertEqual(pick_position(far, xy, 50, 50, size), (50.5, 35.5, 48.75))
        self.assertEqual(pick_position(far, yz, 149, 150, size), (50.25, 35.5, 48.5))
        self.assertIsNone(pick_position(far, xy, 49, 50, size))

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
            ((6, 7, 5), ("full", 2)),
        ]:
            grid = (1, 4) if block == ("full", 2) else (2, 2)
            index = Index(Layout(size, grid, block, 2))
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
                    for end in (0, 0, -1, 1, -1, 1):
                        selected = peak_camera(index, camera, screen, rng, end)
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

    def test_peak_positions_at_alternating_ends(self):
        rng = random.Random(14)
        index = Index(Layout((12288, 9216, 1280), (5, 3), 768, 256, ("xy",)))
        base = Camera((0.5,) * 3, 1.3635, ("xy",))
        screen = (1920, 1080)
        heads = {}
        visited = set()
        for i in range(50):
            camera = peak_camera(index, base, screen, rng, 1 if i % 2 else -1)
            visited.add(camera.position)
            regions = list(visible_regions(index, camera, *screen))
            self.assertEqual(len({r.block.disk for r in regions}), 15)
            distance = max_file_step(index, camera, screen, heads)
            if i:
                self.assertGreater(distance, 50)
        self.assertGreater(len(visited), 45)

    def test_parallel_bands_and_transfer_bound(self):
        rng = random.Random(122)
        for count, height, tile, views in [
            (4, 512, 128, ("xy",)),
            (7, 256, 128, ("xy",)),
            (2, 768, 128, tuple(AXES)),
            (3, 384, 128, tuple(AXES)),
            (7, 246, 82, ("xy",)),
            (11, 148, 74, ("xy",)),
            (3, 370, 74, tuple(AXES)),
            (5, 188, 94, tuple(AXES)),
        ]:
            layout = Layout(
                (10000, 9613, 9827), (1, count), ("full", height), tile, views
            )
            index = Index(layout)
            limit = index.bounds(*((1920, 1080) if len(views) == 1 else (960, 540)))
            self.assertEqual(limit["max_reads_per_disk"], 1)
            base = Camera((0.5,) * 3, 1.3635, views)
            for i in range(140):
                if i < 20:
                    selected = peak_camera(index, base, (1920, 1080), rng)
                else:
                    at = tuple(rng.randrange(n) + 0.5 for n in layout.size)
                    selected = Camera(at, 2 ** rng.uniform(-5, 10), views)
                regions = list(visible_regions(index, selected, 1920, 1080))
                disks = {r.block.disk for r in regions}
                self.assertEqual(len(disks), len(regions))
                if i < 20:
                    self.assertEqual(disks, set(range(layout.disks)))
                for r in regions:
                    self.assertLessEqual(r.count, limit["max_bytes_per_read"])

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
    def test_verification_strip_matches_complete_rgba_readback(self):
        try:
            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as exc:
            self.skipTest(f"No EGL device: {exc}")
        self.addCleanup(ctx.release)
        layout = Layout((19, 7, 13), (1, 3), ("full", 64), 32)
        rng = np.random.default_rng(50)
        with ExitStack() as stack:
            for width, height in [(2, 2), (58, 34), (499, 293)]:
                size = width, height
                sampler = SampleReadback(ctx, stack, size)
                source = ctx.texture(size, 4)
                stack.callback(source.release)
                frame = ctx.framebuffer(source)
                stack.callback(frame.release)
                target = color_target(ctx, size)
                stack.callback(target.release)
                for count, zoom in [(1, 1), (2, 16), (3, 1), (3, 300), (3, 300)]:
                    # Distinct colors at flipped edges and new pixels for a reused grid.
                    source.write(rng.bytes(width * height * 4))
                    ctx.copy_framebuffer(target, frame)
                    screen = target.read(components=4, alignment=1)
                    camera = Camera((1, 2, 3), zoom, layout.views[:count])
                    grid = tuple(sample_grid(layout, camera, *size))
                    expected = bytearray()
                    for p, xs, ys in grid:
                        for y in ys:
                            for x in xs:
                                address = 4 * (
                                    (height - 1 - y - p.top) * width + x + p.left
                                )
                                expected.extend(screen[address : address + 4])
                    self.assertEqual(sampler.read(target, grid), expected)

    def mapped_reader(self, ctx, folder):
        if not hasattr(os, "O_DIRECT") or (
            ctx.version_code < 440 and "GL_ARB_buffer_storage" not in ctx.extensions
        ):
            self.skipTest("No direct or mapped OpenGL support")
        try:
            reader = Reader(folder, direct=True)
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                self.skipTest("No direct reads on this filesystem")
            raise
        self.addCleanup(reader.close)
        reader.enable_batches()
        if not reader.batch:
            self.skipTest("No Linux AIO support")
        return reader

    async def test_mapped_resize_and_fallback(self):
        # Some cameras need multiple reads per spindle. Exercise transitions
        # between texture sources and check every edge after each resize.
        await self.check_render(("full", 64), (1, 2), mapped=True)

    async def test_mapped_reuse(self):
        await self.check_reuse(mapped=True)

    async def test_many_small_reads_and_fallback(self):
        # A screen may cross more bands than fit the ordinary texture
        # cache. They can still fit comfortably in the mapped byte budget.
        try:
            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as exc:
            self.skipTest("No EGL device: " + str(exc))
        self.addCleanup(ctx.release)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        layout = Layout((121, 912, 3), (1, 40), ("full", 16), 16, ("xy",))
        data = np.random.default_rng(534).integers(
            256, size=layout.size[::-1], dtype=np.uint8
        )
        pack(data, folder, layout)
        reader = self.mapped_reader(ctx, folder)
        renderer = SectionRenderer(ctx, reader, mapped=True)
        self.addCleanup(renderer.release)
        target = ctx.simple_framebuffer((116, 560))
        self.addCleanup(target.release)

        async def draw(y, zoom, mapped):
            camera = Camera((60.5, y, 1.5), zoom, ("xy",))
            row = await renderer.frame(camera, target, reuse=True)
            self.assertEqual(row["mapped"], mapped)
            pixels = np.frombuffer(target.read(components=1), dtype=np.uint8)
            np.testing.assert_array_equal(
                pixels.reshape(560, 116)[::-1],
                reference(layout.size, [data], camera, *target.size),
            )
            self.assertEqual(ctx.error, "GL_NO_ERROR")
            return row

        first = await draw(400.25, 1, True)
        self.assertEqual(first["reads"], 36)
        self.assertEqual((await draw(400.25, 1, True))["reads"], 0)
        shifted = await draw(416.25, 1, True)
        self.assertEqual((shifted["reads"], shifted["reused"]), (1, 35))
        # More than 40 bands force a serial read on some drives. No
        # partial hits from the mapped pool may survive this transition.
        wide = await draw(416.25, 1.25, False)
        self.assertGreater(wide["reads"], 40)
        self.assertEqual(wide["reused"], 0)
        self.assertEqual((await draw(416.25, 1, True))["reads"], 36)

    async def test_instanced_yz_and_mirror_reuse(self):
        # Non-square viewport, reversed horizontal axis and more than
        # one group of draws. Each read may win from either destination.
        try:
            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as exc:
            self.skipTest("No EGL device: " + str(exc))
        self.addCleanup(ctx.release)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        layout = Layout((5, 205, 257), (10, 10), 16, 8, ("yz",))
        data = np.random.default_rng(85).integers(
            256, size=layout.size[::-1], dtype=np.uint8
        )
        pack(data, folder, layout, mirror_drives=[folder] * layout.disks)
        reader = self.mapped_reader(ctx, folder)
        renderer = SectionRenderer(ctx, reader, mapped=True)
        self.addCleanup(renderer.release)
        frames = []
        for plane, shift, zoom in [
            (2, 0, 1),
            (2, 16, 1),
            (2, 16, 0.34),
            (2, 16, 1),
            (1, 0, 1),
            (1, 0, 1),
            (3, 0, 1),
            (3, 0, 1.31),
            (0, 0, 1),
        ]:
            target = ctx.simple_framebuffer((127, 129))
            self.addCleanup(target.release)
            camera = Camera((plane + 0.5, 91.25, 127.25 + shift), zoom, layout.views)
            row = await renderer.frame(camera, target, reuse=True, finish=False)
            self.assertEqual(row["mapped"], zoom != 1.31)
            frames.append((target, camera, row))
        if ctx.info["GL_MAX_TEXTURE_BUFFER_SIZE"] >= 301 * 4096:
            self.assertIsNotNone(renderer.pool.shared)
        self.assertEqual(frames[0][2]["reads"], 72)
        self.assertGreater(frames[1][2]["reused"], 60)
        self.assertEqual(frames[5][2]["reused"], 72)
        for target, camera, _ in frames:
            pixels = np.frombuffer(target.read(components=1), dtype=np.uint8)
            np.testing.assert_array_equal(
                pixels.reshape(129, 127)[::-1],
                reference(layout.size, [data], camera, *target.size),
            )
        self.assertEqual(ctx.error, "GL_NO_ERROR")

    async def test_mapped_mirrors_resize_and_fallback(self):
        await self.check_render(("full", 64), (1, 2), mapped=True, mirrored=True)

    async def test_render(self):
        await self.check_render(96)

    async def test_widescreen_blocks(self):
        await self.check_render((96, 64))

    async def test_full_width_bands(self):
        await self.check_render(("full", 96), (1, 4))

    async def test_band_with_more_than_four_gibibytes_before_the_window(self):
        # Exercise a 16 GiB band without allocating an entire image. Generate
        # each requested byte independently from its offset in the column.
        try:
            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as exc:
            self.skipTest("No EGL device: " + str(exc))
        self.addCleanup(ctx.release)
        layout = Layout((2**24, 1024, 1), (1, 1), ("full", 1024), 256, ("xy",))
        index = Index(layout)
        source = RamReplay(index)
        renderer = SectionRenderer(ctx, source)
        self.addCleanup(renderer.release)
        target = ctx.simple_framebuffer((311, 123))
        self.addCleanup(target.release)
        for zoom in (0.125, 1, 1.3635):
            camera = Camera((2**24 - 500.5, 442.25, 0.5), zoom, ("xy",))
            (region,) = visible_regions(index, camera, *target.size)
            self.assertGreater(region.start, 2**32)
            self.assertLess(region.count, 1 << 20)
            byte = np.arange(region.start, region.start + region.count, dtype=np.int64)
            x = (byte // (1024 * 256)) * 256 + byte % 256
            y = (byte // 256) % 1024
            pixels = ((x * 17 + y * 23) % 256).astype(np.uint8)
            source.stage({region.block: (region.start, pixels, region.count)})
            pixels.fill(0)
            result = await renderer.frame(camera, target)
            self.assertEqual(result["bytes"], region.count)
            screen = np.frombuffer(target.read(components=4), np.uint8).reshape(
                123, 311, 4
            )[::-1]
            ax = np.floor(camera.position[0] + (np.arange(311) - 155) * zoom)
            ay = np.floor(camera.position[1] + (np.arange(123) - 61) * zoom)
            expected = ((ax * 17 + ay[:, None] * 23) % 256).astype(np.uint8)
            np.testing.assert_array_equal(screen[:, :, 0], expected)
            self.assertEqual(ctx.error, "GL_NO_ERROR")

    async def test_reuse_during_navigation(self):
        await self.check_reuse()

    async def check_reuse(self, mapped=False):
        try:
            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as exc:
            self.skipTest("No EGL device: " + str(exc))
        self.addCleanup(ctx.release)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        layout = Layout((439, 275, 5), (4, 3), (128, 96), 32, ("xy",))
        data = np.random.default_rng(56).integers(
            256, size=layout.size[::-1], dtype=np.uint8
        )
        pack(data, folder, layout)
        if mapped:
            reader = self.mapped_reader(ctx, folder)
        else:
            reader = Reader(folder)
            self.addCleanup(reader.close)
        renderer = SectionRenderer(ctx, reader, mapped=mapped)
        self.addCleanup(renderer.release)
        target = ctx.simple_framebuffer((140, 100))
        self.addCleanup(target.release)
        levels = [data, next_level(data)]

        async def draw(x, z=2, zoom=1, reuse=True):
            camera = Camera((x, 85.5, z + 0.5), zoom, ("xy",))
            reads = sum(reader.stats()["reads"])
            row = await renderer.frame(camera, target, reuse=reuse, finish=False)
            self.assertEqual(row["mapped"], mapped)
            self.assertEqual(row["reads"], sum(reader.stats()["reads"]) - reads)
            rendered = np.frombuffer(target.read(components=4), dtype=np.uint8).reshape(
                100, 140, 4
            )[::-1]
            expected = reference(layout.size, levels, camera, 140, 100)
            np.testing.assert_array_equal(rendered[:, :, 0], expected)
            return row

        first = await draw(192.5)
        self.assertEqual(first["reused"], 0)
        self.assertEqual((await draw(192.5))["reads"], 0)
        self.assertEqual((await draw(192.5, zoom=0.5))["reads"], 0)
        await draw(192.5)
        pan = await draw(356.5)
        self.assertGreater(pan["reads"], 0)
        self.assertGreater(pan["reused"], 0)
        self.assertEqual((await draw(356.5, z=3))["reused"], 0)
        self.assertEqual((await draw(356.5, z=3, zoom=2))["reused"], 0)
        self.assertEqual((await draw(356.5, z=3, zoom=2, reuse=False))["reused"], 0)

        if mapped:
            # Submit different slices into the same slots without a finish,
            # swap or readback in between. Every older target must retain
            # the right data even after all those slots have been replaced.
            pending = []
            for z in (0, 4, 2, 1, 3, 0, 2, 4):
                camera = Camera((192.5, 85.5, z + 0.5), 1, ("xy",))
                target = ctx.simple_framebuffer((140, 100))
                self.addCleanup(target.release)
                row = await renderer.frame(camera, target, finish=False, reuse=True)
                self.assertTrue(row["mapped"])
                self.assertTrue(renderer.pool.fence)
                pending.append((target, camera))
            renderer.pool.wait()
            self.assertIsNone(renderer.pool.fence)
            for target, camera in pending:
                pixels = np.frombuffer(target.read(components=1), dtype=np.uint8)
                np.testing.assert_array_equal(
                    pixels.reshape(100, 140)[::-1],
                    reference(layout.size, levels, camera, 140, 100),
                )
            self.assertEqual(ctx.error, "GL_NO_ERROR")

    async def check_render(self, block, grid=(3, 2), *, mapped=False, mirrored=False):
        try:
            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as exc:
            self.skipTest("No EGL device: " + str(exc))
        self.addCleanup(ctx.release)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        size = (287, 195, 37)
        layout = Layout(size, grid, block, 32)
        data = np.random.default_rng(7).integers(
            0, 256, size=size[::-1], dtype=np.uint8
        )
        pack(
            data,
            folder,
            layout,
            mirror_drives=[folder] * layout.disks if mirrored else None,
        )
        levels = [data]
        while max(levels[-1].shape) > layout.tile_size:
            levels.append(next_level(levels[-1]))
        if mapped:
            reader = self.mapped_reader(ctx, folder)
        else:
            reader = Reader(folder)
            self.addCleanup(reader.close)
        renderer = SectionRenderer(ctx, reader, mapped=mapped)
        self.addCleanup(renderer.release)
        modes = set()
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
                        2**24,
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
                    row = await renderer.frame(cam, fb, reuse=True)
                    modes.add(row["mapped"])
                    self.assertEqual(ctx.error, "GL_NO_ERROR")
                    result = np.frombuffer(
                        fb.read(components=4), dtype=np.uint8
                    ).reshape(height, width, 4)[::-1]
                    expected = reference(size, levels, cam, width, height)
                    with self.subTest(dims=(width, height), views=views, zoom=zoom):
                        for j in range(3):
                            np.testing.assert_array_equal(result[:, :, j], expected)
                        self.assertTrue(np.all(result[:, :, 3] == 255))
        self.assertEqual(modes, {False, True} if mapped else {False})
