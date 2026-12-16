# SPDX-License-Identifier: Apache-2.0
"""Safety and range checks for temporary spindle tests."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hdd import scratch
from hdd.hardware import check_data_file
from hdd.layout import Index, Layout


class RangeTests(unittest.TestCase):
    def test_merge_and_validate(self):
        self.assertEqual(
            scratch.merge(
                [(4096, 8192), (0, 4096), (4096, 12288), (16384, 20480)], 20480
            ),
            ((0, 12288), (16384, 20480)),
        )
        for spans in [
            [],
            [(0, 0)],
            [(1, 4096)],
            [(0, 4097)],
            [(0, 12288)],
            [(-4096, 8192)],
        ]:
            with self.assertRaises(ValueError):
                scratch.merge(spans, 8192)


@unittest.skipUnless(sys.platform == "linux", "Requires Linux fallocate")
class ScratchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.existing = self.root / "existing"
        self.existing.write_bytes(b"keep")

    def tearDown(self):
        self.assertEqual(list(self.root.iterdir()), [self.existing])
        self.assertEqual(self.existing.read_bytes(), b"keep")

    def prepare(self, stack, *, require_hdd=False):
        with contextlib.redirect_stderr(io.StringIO()):
            return scratch.prepare(
                stack,
                [self.root] * 4,
                [65536, 131072],
                [[(0, 4096), (20480, 24576)], [(4096, 12288)]],
                require_hdd=require_hdd,
                seed=5,
            )

    def test_mirrors_and_window_boundaries(self):
        with contextlib.ExitStack() as stack:
            files = self.prepare(stack)
            self.assertEqual(
                scratch.summary(files),
                dict(reserved_bytes=393216, written_bytes=32768, windows=6),
            )
            for a, b in zip(files[:2], files[2:]):
                self.assertNotEqual(a.file_id, b.file_id)
                self.assertEqual(a.path.read_bytes(), b.path.read_bytes())
                self.assertNotEqual(a.path.read_bytes()[:8192], bytes(8192))
            a = files[0]
            with a.path.open("rb") as f:
                check_data_file(f.fileno(), 65536, set(), reservation=a)
                with (
                    patch("hdd.scratch.os.lseek", return_value=20480),
                    self.assertRaisesRegex(ValueError, "Hole"),
                ):
                    a.check(f.fileno(), 65536)
            for start in [0, 20480]:
                a.require(start, 4096)
            for start, count in [
                (-4096, 4096),
                (4096, 4096),
                (20480, 8192),
                (0, 0),
                (0, 65536),
            ]:
                with self.assertRaisesRegex(ValueError, "outside"):
                    a.require(start, count)
            with (
                files[2].path.open("rb") as f,
                self.assertRaisesRegex(ValueError, "changed"),
            ):
                a.check(f.fileno(), 65536)

    def test_preflight_checks_all_files_before_allocation(self):
        with contextlib.ExitStack() as stack, patch("hdd.scratch.populate") as allocate:
            with (
                patch("hdd.scratch.independent_rotating", return_value=False),
                self.assertRaisesRegex(SystemExit, "rotating"),
            ):
                self.prepare(stack, require_hdd=True)
            with (
                patch(
                    "hdd.scratch.os.statvfs",
                    return_value=SimpleNamespace(f_bavail=64, f_frsize=4096),
                ),
                self.assertRaisesRegex(OSError, "free space"),
            ):
                self.prepare(stack)
            with self.assertRaisesRegex(ValueError, "directory"):
                scratch.prepare(
                    stack,
                    [self.existing],
                    [4096],
                    [[(0, 4096)]],
                    seed=1,
                    require_hdd=False,
                )
            allocate.assert_not_called()

    def test_failure_removes_all_temporary_files(self):
        with (
            self.assertRaisesRegex(OSError, "Short test write"),
            contextlib.ExitStack() as stack,
            patch("hdd.scratch.os.pwrite", return_value=0),
        ):
            self.prepare(stack)

    def test_mirrored_suite_commands(self):
        layout = Layout((512, 321, 45), (1, 3), ("full", 96), 48, ("xy",))
        args = [
            sys.executable,
            "-m",
            "hdd",
            "trial",
            "--allocate-scratch",
            *([str(self.root)] * 3),
            "--mirror-files",
            *([str(self.root)] * 3),
            "--size",
            "512x321x45",
            "--views",
            "xy",
            "--grid",
            "1x3",
            "--block",
            "fullx96",
            "--tile",
            "48",
            "--screen",
            "192x128",
            "--suite",
            "--count",
            "10",
            "--reads-only",
        ]
        result = subprocess.run(args, capture_output=True, text=True, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(
            report["scratch"]["reserved_bytes"], sum(Index(layout).lengths) * 2
        )
        self.assertLess(
            report["scratch"]["written_bytes"], report["scratch"]["reserved_bytes"]
        )
        self.assertTrue(report["trial_files"])
        self.assertEqual(report["copies"], 2)
        self.assertEqual(report["count"], 40)
        self.assertEqual(report["read_errors"], 0)
        self.assertNotIn(str(self.root), result.stdout)
        failed = subprocess.run(
            [*args, "--target-ms", "0.00001", "--require-target"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(json.loads(failed.stdout)["misses"], 40)
