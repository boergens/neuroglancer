# SPDX-License-Identifier: Apache-2.0
"""Check the read-only Linux drive screening command."""

import contextlib
import errno
import io
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hdd.probe import offsets, probe_files


class OffsetTests(unittest.TestCase):
    def test_opposite_ends_without_repetition(self):
        length = 4096
        size = 1000 * length
        sites = list(offsets(random.Random(85), size, length, 199))
        self.assertEqual(len(set(sites)), 199)
        for i, address in enumerate(sites):
            self.assertEqual(address % length, 0)
            self.assertGreaterEqual(address, length)
            self.assertLessEqual(address + length, size)
            if i % 2:
                self.assertLessEqual(address + length, size // 10)
            else:
                self.assertGreaterEqual(address, 9 * size // 10)


@unittest.skipUnless(hasattr(os, "O_DIRECT"), "Direct reads unavailable")
class ProbeTests(unittest.TestCase):
    def setUp(self):
        # /tmp is often tmpfs, which accepts O_DIRECT yet issues no storage IO.
        folder = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.files = [self.folder / f"{i}.data" for i in range(2)]
        self.data = os.urandom(256 * 4096)
        for path in self.files:
            path.write_bytes(self.data)
        try:
            os.close(os.open(self.files[0], os.O_RDONLY | os.O_DIRECT))
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                self.skipTest("O_DIRECT unavailable on this filesystem")
            raise

    def probe(self, **changes):
        options = dict(
            files=self.files,
            read_bytes=4096,
            span_bytes=None,
            count=7,
            output=None,
            require_hdd=False,
            require_contiguous=False,
            require_target=False,
            budget_ms=25,
            seed=12,
        )
        with contextlib.redirect_stdout(io.StringIO()) as buffer:
            probe_files(SimpleNamespace(**(options | changes)))
        return json.loads(buffer.getvalue())

    def test_temporary_ranges(self):
        root = self.files[0].parent
        before = set(root.iterdir())
        with contextlib.redirect_stderr(io.StringIO()):
            result = self.probe(
                files=[root, root], allocate_scratch=True, span_bytes=1048579
            )
        self.assertEqual(result["scratch"]["reserved_bytes"], 2097152)
        self.assertEqual(result["scratch"]["written_bytes"], 8 * 2 * 4096)
        self.assertEqual(result["requested_bytes"], 7 * 2 * 4096)
        self.assertEqual(set(root.iterdir()), before)
        with self.assertRaisesRegex(ValueError, "span-bytes"):
            self.probe(files=[root], allocate_scratch=True)

    def test_read_only(self):
        times = [f.stat().st_mtime_ns for f in self.files]
        output = self.folder / "test.json"
        report = self.probe(output=output, span_bytes=150 * 4096 + 77)
        self.assertTrue(report["direct"])
        self.assertEqual(report["span_bytes"], [150 * 4096, 150 * 4096])
        self.assertEqual(report["requested_bytes"], 7 * 4096 * 2)
        self.assertIsNot(report["storage_io_accounted"], False)
        self.assertTrue(report["topology"]["shared"])
        self.assertEqual(report["placement"]["files"], 2)
        self.assertFalse(report["independent_hdds_reported"])
        result = json.loads(output.read_text())
        self.assertEqual(result["summary"], report)
        self.assertEqual(len(result["results"]), 7)
        self.assertTrue(all(len(r["drives_ms"]) == 2 for r in result["results"]))
        self.assertEqual([f.stat().st_mtime_ns for f in self.files], times)
        for path in self.files:
            self.assertEqual(path.read_bytes(), self.data)
        with self.assertRaises(FileExistsError):
            self.probe(output=output)

    def test_guardrails(self):
        for values in [
            {"files": self.files[:1] * 2},
            {"files": [self.folder]},
            {"count": 51},
            {"count": 0},
            {"read_bytes": 5000},
            {"read_bytes": (64 << 20) + 4096},
            {"span_bytes": len(self.data) + 1},
            {"span_bytes": 19 * 4096},
            {"budget_ms": float("nan")},
        ]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.probe(**values)
        with self.assertRaisesRegex(SystemExit, "rotating"):
            self.probe(require_hdd=True)
        with self.assertRaises(SystemExit) as caught:
            self.probe(budget_ms=1e-9, require_target=True)
        self.assertEqual(caught.exception.code, 1)
        with (
            patch("hdd.probe.io_bytes", side_effect=[0, 0]),
            self.assertRaisesRegex(SystemExit, "Kernel counters"),
        ):
            self.probe()

    @unittest.skipUnless(hasattr(os, "SEEK_HOLE"), "Hole checks unavailable")
    def test_sparse(self):
        path = self.files[0]
        with path.open("wb") as file:
            file.truncate(len(self.data))
            try:
                if os.lseek(file.fileno(), 0, os.SEEK_HOLE) != 0:
                    self.skipTest("Filesystem cannot identify an unallocated hole")
            except OSError:
                self.skipTest("Filesystem does not support SEEK_HOLE")
        with self.assertRaisesRegex(ValueError, "holes"):
            self.probe()
