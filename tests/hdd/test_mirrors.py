# SPDX-License-Identifier: Apache-2.0
"""First successful read wins, even when one disk is stalled or fails."""

import asyncio
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from hdd.layout import Layout
from hdd.pack import load_manifest, pack
from hdd.reader import Reader


class MirrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.other = self.path / "mirror"
        self.other.mkdir()
        self.data = np.random.default_rng(319).integers(
            256, size=(5, 81, 130), dtype=np.uint8
        )
        self.layout = Layout(self.data.shape[::-1], (1, 1), 128, 64, ("xy",))
        self.manifest = pack(
            self.data, self.path, self.layout, mirror_drives=[self.other]
        )
        self.reader = Reader(self.path)
        self.addCleanup(self.reader.close)

    async def check_slice(self, z, reader=None):
        reader = reader or self.reader
        tile = reader.index.tile(0, 0, (0, 0, z))
        (chunk,) = await reader.read(tile.block, [tile])
        self.assertEqual(bytes(chunk), self.data[z, :64, :64].tobytes())

    async def test_slow_copy_does_not_block(self):
        primary, mirror = self.reader.physical
        first = primary.read_at
        second = mirror.read_at
        started = threading.Event()
        release = threading.Event()

        def slow(*args):
            started.set()
            if not release.wait(5):
                raise AssertionError("Reader waited for both copies")
            return first(*args)

        def other(*args):
            if not started.wait(5):
                raise AssertionError("Reads did not overlap")
            return second(*args)

        try:
            with (
                patch.object(primary, "read_at", slow),
                patch.object(mirror, "read_at", other),
            ):
                for z in (3, 4, 0):
                    await asyncio.wait_for(self.check_slice(z), timeout=2)
                stats = self.reader.stats()
                self.assertEqual(stats["mirror_wins"], 3)
                self.assertEqual(stats["reads"], [3])
                self.assertEqual(primary.reads, 0)
        finally:
            release.set()

    async def test_bad_copy_and_two_failures(self):
        primary, mirror = self.reader.physical
        failed = threading.Event()
        read = mirror.read_at

        def broken(*args):
            failed.set()
            raise OSError("primary failed")

        def backup(*args):
            self.assertTrue(failed.wait(2))
            return read(*args)

        with self.assertLogs("hdd.reader", level="ERROR"):
            with patch.object(primary, "read_at", broken):
                with patch.object(mirror, "read_at", backup):
                    await self.check_slice(4)
                with patch.object(
                    mirror, "read_at", side_effect=OSError("copy failed")
                ):
                    with self.assertRaisesRegex(OSError, "failed"):
                        await asyncio.wait_for(self.check_slice(0), timeout=1)
        self.assertEqual(self.reader.stats()["read_errors"], 3)
        self.assertEqual(self.reader.stats()["reads"], [1])
        await self.check_slice(2)

    async def test_identical_content_and_explicit_single_copy(self):
        manifest, index = load_manifest(self.path)
        first = self.path / manifest["files"][0]
        other = self.path / manifest["mirrors"][0]
        self.assertEqual(first.read_bytes(), other.read_bytes())
        self.assertEqual(first.stat().st_size, index.lengths[0])
        self.assertTrue(self.reader.topology["shared"])
        self.assertFalse(self.reader.independent_hdds)
        self.assertEqual(self.reader.copies, 2)
        with self.assertRaisesRegex(ValueError, "--direct"):
            self.reader.enable_batches("aio")
        for name in ("primary", "mirror"):
            reader = Reader(self.path, read_from=name)
            self.addCleanup(reader.close)
            self.assertEqual(reader.copies, 1)
            await self.check_slice(3, reader)

    async def test_offline_copy(self):
        # A normal start checks every participating file and fails clearly.
        # An operator can explicitly select the surviving set while restoring.
        for key, use in (("mirrors", "primary"), ("files", "mirror")):
            path = self.path / self.manifest[key][0]
            moved = path.rename(path.with_suffix(".offline"))
            try:
                with self.assertRaises(FileNotFoundError):
                    Reader(self.path)
                reader = Reader(self.path, read_from=use)
                self.addCleanup(reader.close)
                await self.check_slice(1, reader)
            finally:
                moved.rename(path)

    def test_mirrored_resume(self):
        path = self.path / "interrupted"
        with self.assertRaisesRegex(ValueError, "independent mount"):
            pack(self.data, path, self.layout, mirror_drives=[])
        with patch("hdd.pack.cubes", side_effect=OSError("stopped")):
            with self.assertRaisesRegex(OSError, "stopped"):
                pack(self.data, path, self.layout, mirror_drives=[self.other])
        with self.assertRaisesRegex(ValueError, "drive order"):
            pack(self.data, path, self.layout, mirror_drives=[path], resume=True)
        manifest = pack(self.data, path, self.layout, resume=True)
        self.assertEqual(
            (path / manifest["files"][0]).read_bytes(),
            (path / manifest["mirrors"][0]).read_bytes(),
        )

    async def test_cancellation_and_reuse(self):
        reader = Reader(self.path, simulation="15k-worst")
        self.addCleanup(reader.close)
        task = asyncio.create_task(self.check_slice(0, reader))
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(self.check_slice(3, reader), timeout=2)
        self.assertEqual(reader.stats()["reads"], [1])
