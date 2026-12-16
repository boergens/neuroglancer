# SPDX-License-Identifier: Apache-2.0
"""Exercise the input adapters with real files, including partial edge cubes."""

import json
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from importlib.util import find_spec
from pathlib import Path

import numpy as np

from hdd.__main__ import open_source
from hdd.layout import Layout
from hdd.pack import load_manifest, pack, transfer_cube


class InputTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.data = np.random.default_rng(48).integers(
            256, size=(5, 17, 23), dtype=np.uint8
        )

    def check(self, path, size=None, array=""):
        args = Namespace(source=path, size=size, array=array)
        dest = self.folder / (path.name + "-packed")
        layout = Layout(self.data.shape[::-1], grid=(1, 1), block_size=16, tile_size=8)
        with ExitStack() as stack:
            source = open_source(args, stack)
            pack(source, dest, layout)
        result = np.empty_like(self.data)
        manifest, index = load_manifest(dest)
        with ExitStack() as stack:
            files = [
                stack.enter_context((dest / name).open("rb"))
                for name in manifest["files"]
            ]
            for x in (0, 16):
                for y in (0, 16):
                    transfer_cube(
                        files,
                        index,
                        0,
                        0,
                        (x, y, 0),
                        result[:, y : y + 16, x : x + 16],
                        write=False,
                    )
        np.testing.assert_array_equal(result, self.data)

    def test_npy_and_raw(self):
        path = self.folder / "data.npy"
        np.save(path, self.data)
        self.check(path)
        path = self.folder / "data.raw"
        self.data.tofile(path)
        self.check(path, self.data.shape[::-1])
        with self.assertRaisesRegex(ValueError, "size"):
            self.check(path, (22, 17, 5))

    @unittest.skipUnless(find_spec("tifffile"), "Install tifffile")
    def test_tiff(self):
        import tifffile

        path = self.folder / "image.tif"
        tifffile.imwrite(
            path, self.data, photometric="minisblack", metadata={"axes": "ZYX"}
        )
        self.check(path)

    @unittest.skipUnless(find_spec("h5py"), "Install h5py")
    def test_hdf5(self):
        import h5py

        path = self.folder / "data.h5"
        with h5py.File(path, "w") as output:
            output.create_dataset("/group/data", data=self.data, chunks=(3, 4, 8))
        self.check(path, array="/group/data")

    @unittest.skipUnless(find_spec("zarr"), "Install zarr")
    def test_zarr(self):
        import zarr

        path = self.folder / "image.zarr"
        output = zarr.open(
            str(path), mode="w", shape=self.data.shape, chunks=(2, 8, 7), dtype="uint8"
        )
        output[:] = self.data
        self.check(path)

    @unittest.skipUnless(find_spec("tensorstore"), "Install tensorstore")
    def test_precomputed(self):
        path = self.folder / "ng"
        level = path / "L0"
        level.mkdir(parents=True)
        info = {
            "@type": "neuroglancer_multiscale_volume",
            "type": "image",
            "data_type": "uint8",
            "num_channels": 1,
            "scales": [
                {
                    "key": "L0",
                    "encoding": "raw",
                    "voxel_offset": [101, 200, 98],
                    "resolution": [20, 20, 20],
                    "size": [23, 17, 5],
                    "chunk_sizes": [[23, 17, 5]],
                }
            ],
        }
        (path / "info").write_text(json.dumps(info))
        (level / "101-124_200-217_98-103").write_bytes(self.data.tobytes())
        self.check(path)
