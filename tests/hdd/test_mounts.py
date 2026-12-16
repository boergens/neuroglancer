# SPDX-License-Identifier: Apache-2.0
"""Preflight target filesystems before partitioning a volume into stripes."""

import contextlib
import errno
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from hdd.__main__ import main
from hdd.hardware import check_file_offset
from hdd.pack import check_drives


class DrivePlanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.directories = [self.root / str(i) for i in range(4)]
        for root in self.directories:
            root.mkdir()
        self.args = (
            "--views xy --size 192x80x33 --block fullx64 --tile 64 --grid 1x2".split()
        )

    def run_command(self, *args):
        out = io.StringIO()
        with (
            patch.object(sys, "argv", ["hdd", *map(str, args)]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            main()
        return json.loads(out.getvalue())

    def test_shared_mounts_and_mirrors(self):
        base = self.run_command("plan", *self.args)
        self.assertNotIn("topology", base)
        report = self.run_command(
            "plan",
            *self.args,
            "--drives",
            *self.directories[:2],
            "--mirror-drives",
            *self.directories[2:],
        )
        self.assertEqual(report["total_bytes"], 2 * base["total_bytes"])
        self.assertEqual(report["spindles"], 4)
        self.assertEqual(report["filesystem_devices"], 1)
        self.assertGreater(report["minimum_free_bytes_after_pack"], 0)
        self.assertTrue(report["topology"]["shared"])
        self.assertFalse(report["independent_hdds_reported"])
        self.assertTrue(all(not list(p.iterdir()) for p in self.directories))

    def test_require_independent_before_allocation(self):
        for args in (["plan"], ["demo", self.root / "out"]):
            with (
                patch("hdd.pack.check_file_offset") as check,
                self.assertRaisesRegex(SystemExit, "independent rotating"),
            ):
                self.run_command(
                    *args,
                    *self.args,
                    "--require-hdd",
                    "--drives",
                    *self.directories[:2],
                )
            check.assert_not_called()
        self.assertFalse((self.root / "out" / "partial.json").exists())
        self.assertTrue(all(not list(p.iterdir()) for p in self.directories))

    def test_reject_missing_drives(self):
        for extra in [
            ["--require-hdd"],
            ["--drives", self.root],
            ["--mirror-drives", self.root],
            ["--drives", *self.directories[:2], "--mirror-drives", self.root],
        ]:
            with self.subTest(extra=extra), self.assertRaises(SystemExit):
                self.run_command("plan", *self.args, *extra)

    def test_total_space_and_largest_file(self):
        with (
            patch(
                "hdd.pack.shutil.disk_usage", return_value=SimpleNamespace(free=12288)
            ),
            patch("hdd.pack.check_file_offset") as check,
        ):
            note = check_drives(self.directories[:2], [8192, 4096])
            self.assertEqual(note["minimum_free_bytes_after_pack"], 0)
            self.assertEqual(check.call_args.args[1], 8192)
            self.assertEqual(check.call_count, 1)
            with self.assertRaisesRegex(OSError, "16,384 bytes"):
                check_drives(self.directories[:2], [8192, 8192])

    @unittest.skipUnless(sys.platform == "linux", "Linux file offset preflight")
    def test_file_limits_checked_on_an_empty_file(self):
        limit = (1 << 44) - 4096

        def seek(fd, offset, origin):
            self.assertEqual(os.fstat(fd).st_size, 0)
            self.assertEqual(origin, os.SEEK_SET)
            if offset >= limit:
                raise OSError(errno.EINVAL, "too far")
            return offset

        with patch("hdd.hardware.os.lseek", side_effect=seek):
            check_file_offset(self.root, limit)
            with self.assertRaisesRegex(OSError, "17,592,186,040,320") as caught:
                check_file_offset(self.root, 18 * 10**12)
            self.assertEqual(caught.exception.errno, errno.EFBIG)
        with patch(
            "hdd.hardware.os.lseek", side_effect=OSError(errno.EIO, "read error")
        ):
            with self.assertRaisesRegex(OSError, "read error"):
                check_file_offset(self.root, limit)
        self.assertCountEqual(self.root.iterdir(), self.directories)
