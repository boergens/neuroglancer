# SPDX-License-Identifier: Apache-2.0

import json
import tempfile
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import patch

import numpy as np
from verify_demo import verify as verify_demo

from hdd.__main__ import TestPattern
from hdd.layout import ALIGNMENT, Index, Layout
from hdd.pack import check_file, cubes, load_manifest, pack, transfer_cube


def reference_half(a):
    padded = np.pad(a, [(0, n % 2) for n in a.shape], mode="edge")
    z, y, x = padded.shape
    average = padded.reshape(z // 2, 2, y // 2, 2, x // 2, 2).mean(axis=(1, 3, 5))
    return (average + 0.5).astype(np.uint8)


class PackTests(unittest.TestCase):
    def test_check_demo_against_independent_pattern(self):
        # Both the periodic reduction and the final replicated voxel matter.
        layout = Layout((521, 19, 21), (1, 2), ("full", 32), 16)
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            pack(TestPattern(layout.size), root, layout)
            report = verify_demo(root, 8, 4717, direct=False)
            self.assertEqual(
                report["sampled_tiles"], 8 * len(list(layout.levels())) * 3
            )
            manifest, index = load_manifest(root)
            tile = index.tile(0, 0, (0, 0, 0))
            with (root / manifest["files"][tile.block.disk]).open("r+b") as f:
                f.seek(tile.block.offset + tile.start)
                f.write(b"\xff")
            with self.assertRaisesRegex(ValueError, "Incorrect demo tile"):
                verify_demo(root, 8, 4717, direct=False)

    def test_parallel_transpose_and_recovery(self):
        # The first cube is over 8 MiB. Other cubes clip X, Y and the
        # final batch of X samples gathered for the YZ transpose.
        data = np.random.default_rng(313).integers(
            256, size=(139, 271, 265), dtype=np.uint8
        )
        layout = Layout(data.shape[::-1], (1, 1), 256, 128)

        def fail_one(files, index, level, view, *args, **kwargs):
            if view == 1:
                raise OSError("Failed XZ write")
            return transfer_cube(files, index, level, view, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("hdd.pack.transfer_cube", fail_one):
                with self.assertRaisesRegex(OSError, "Failed XZ"):
                    pack(data, root, layout, checkpoint_bytes=1)
            checkpoint, _ = load_manifest(root, "partial.json")
            self.assertEqual(checkpoint["completed_cubes"], 0)
            pack(data, root, layout, resume=True)
            self.verify(root, data)

    def test_edges_and_levels(self):
        # Include complete and partial blocks, odd sizes, three normal axes,
        # several blocks on the same spindle, and 4 KiB padding.
        for size in ((39, 19, 21), (128, 129, 3), (1, 1, 1), (3, 1, 47)):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                data = np.random.default_rng(42).integers(
                    256, size=size[::-1], dtype=np.uint8
                )
                side = 96 if size[0] > 64 else 8
                layout = Layout(size, grid=(2, 1), block_size=side, tile_size=side // 2)
                pack(data, root, layout)
                self.verify(root, data)

    def test_rectangular_blocks(self):
        # XZ and YZ share Z, which serves as height in one and width in
        # the other. Include partial bands in both packing orders.
        data = np.random.default_rng(551).integers(
            256, size=(39, 23, 29), dtype=np.uint8
        )
        for views in (
            ("xy",),
            ("xz",),
            ("yz",),
            ("xz", "yz"),
            ("xy", "xz"),
            ("xy", "xz", "yz"),
        ):
            for block in ((8, 16), (12, 8), (8, 12), (16, 8)):
                with (
                    self.subTest(views=views, block=block),
                    tempfile.TemporaryDirectory() as name,
                ):
                    path = Path(name)
                    layout = Layout(data.shape[::-1], (2, 2), block, 4, views)
                    pack(data, path, layout)
                    self.verify(path, data)
        for block in ((8,), (8, 0), (7, 8), (8, 7), (8, 10), (8, 2052), (8, 8, 8)):
            with self.assertRaises(ValueError):
                Layout(data.shape[::-1], (1, 1), block, 4)

    def test_full_width_bands(self):
        # Exercise clipped rows, partial columns, independent working
        # regions and full-width bands wider than the packer's buffers.
        for size, tile, h, views in (
            ((1111, 11, 2107), 32, 64, ("xy", "xz", "yz")),
            ((8351, 13, 7), 128, 256, ("xy",)),
            ((8263, 157, 5), 74, 148, ("xy",)),
            ((1077, 11, 191), 94, 188, ("xy", "xz", "yz")),
            ((157, 149, 29), 71, 142, ("xy", "xz", "yz")),
            ((17, 81, 93), 5, 10, ("yz",)),
            ((13, 109, 195), 32, 96, ("xz", "yz")),
        ):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as name:
                data = np.random.default_rng(27).integers(
                    256, size=size[::-1], dtype=np.uint8
                )
                root = Path(name)
                layout = Layout(size, (1, 5), ("full", h), tile, views)
                pack(data, root, layout)
                self.verify(root, data)
        for grid in ((2, 2), (1, 0), (1, 4097)):
            with self.assertRaises(ValueError):
                Layout((32, 32, 32), grid, ("full", 64), 32)

    def verify(self, root, data):
        manifest, index = load_manifest(root)
        files = []
        for disk, name in enumerate(manifest["files"]):
            path = root / name
            with path.open("rb") as f:
                check_file(f, manifest, index, disk)
            files.append(path.read_bytes())
        layout = index.layout
        for level, size in enumerate(index.sizes):
            for view, name in enumerate(layout.views):
                chunk = layout.chunk_shape(name)
                starts = (range(0, n, t) for n, t in zip(size, chunk))
                for xyz in product(*starts):
                    grid = tuple(i // t for i, t in zip(xyz, chunk))
                    b, start, length = index.tile(level, view, grid)
                    self.assertEqual(b.offset % ALIGNMENT, 0)
                    self.assertLessEqual(start + length, b.stride)
                    disk = files[b.disk]
                    actual = disk[b.offset + start : b.offset + start + length]
                    region = tuple(slice(i, i + t) for i, t in zip(xyz, chunk))
                    expected = data[region[::-1]].tobytes()
                    self.assertEqual(expected, actual, (name, level, xyz))
            data = reference_half(data)

    def test_resume(self):
        data = np.random.default_rng(43).integers(
            256, size=(19, 27, 22), dtype=np.uint8
        )
        layout = Layout(data.shape[::-1], grid=(1, 1), block_size=8, tile_size=4)

        class Interrupted:
            shape = data.shape
            dtype = data.dtype
            calls = 0

            def __getitem__(self, slices):
                self.calls += 1
                if self.calls == 5:
                    raise OSError("Disconnected")
                return data[slices]

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(OSError, "Disconnected"):
                pack(Interrupted(), root, layout, checkpoint_bytes=1)
            self.assertFalse((root / "manifest.json").exists())
            self.assertEqual(
                load_manifest(root, "partial.json")[0]["completed_cubes"], 4
            )
            with self.assertRaises(FileExistsError):
                pack(data, root, layout)
            with self.assertRaisesRegex(ValueError, "modified source"):
                pack(data, root, layout, resume=True, source_id={"path": "different"})
            pack(data, root, layout, resume=True)
            self.verify(root, data)
            with self.assertRaises(FileExistsError):
                pack(data, root, layout)

    def test_streams_first_two_levels_and_resumes_old_checkpoints(self):
        data = np.random.default_rng(53).integers(
            256, size=(17, 15, 25), dtype=np.uint8
        )
        layout = Layout(data.shape[::-1], grid=(1, 1), block_size=8, tile_size=4)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("hdd.pack.transfer_cube", wraps=transfer_cube) as transfer:
                pack(data, root, layout)
            # A fresh conversion must never read back a full-resolution block.
            self.assertTrue(
                all(
                    call.kwargs["write"] or call.args[2] > 0
                    for call in transfer.call_args_list
                )
            )
            self.verify(root, data)
            legacy = root / "legacy"

            def interrupted(source, files, index, skip, paired):
                for i, cube in enumerate(cubes(source, files, index, skip, False)):
                    if i == 10:
                        raise OSError("Test interruption")
                    yield cube

            with patch("hdd.pack.cubes", interrupted):
                with self.assertRaisesRegex(OSError, "Test interruption"):
                    pack(data, legacy, layout, checkpoint_bytes=1)
            partial = legacy / "partial.json"
            state = json.loads(partial.read_text())
            del state["paired"]
            partial.write_text(json.dumps(state))
            pack(data, legacy, layout, resume=True)
            self.verify(legacy, data)

    def test_single_seek_per_disk_at_all_zoom_levels(self):
        layout = Layout((200_003, 180_001, 187_003))
        index = Index(layout)
        self.assertEqual(index.bounds(1920, 1080)["max_reads_per_disk"], 1)
        for level, size in enumerate(index.sizes):
            for x0, y0 in product(range(4), range(3)):
                disks = set()
                for view in range(3):
                    for x, y in product(range(x0, x0 + 4), range(y0, y0 + 3)):
                        if max(x, y) * layout.block_size >= min(size):
                            continue
                        block = index.block(level, view, x, y, 0)
                        self.assertNotIn(block.disk, disks)
                        disks.add(block.disk)

    def test_bounds(self):
        index = Index(Layout((1234, 33, 77)))
        for params in (
            (0, 0, (-1, 0, 0)),
            (0, 0, (0, 0, 77)),
            (0, 0, (5, 0, 0)),
            (-1, 0, (0, 0, 0)),
            (0, 3, (0, 0, 0)),
        ):
            with self.assertRaises(ValueError):
                index.tile(*params)
