# SPDX-License-Identifier: Apache-2.0
"""Exercise read-only planning trials independently of the packer."""

import errno
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hdd.layout import Index, Layout
from hdd.reader import Reader, TrialFiles
from hdd.sections import Camera, visible_regions


@unittest.skipUnless(hasattr(os, "O_DIRECT"), "Direct reads unavailable")
class TrialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.layout = Layout((123, 145, 65), (1, 3), ("full", 64), 32, ("xy",))
        self.index = Index(self.layout)
        self.files = tuple(self.root / f"private{i}.dat" for i in range(6))
        rng = random.Random(42)
        self.contents = [
            rng.randbytes(length + 17) for length in self.index.lengths * 2
        ]
        for file, content in zip(self.files, self.contents):
            file.write_bytes(content)
        self.source = TrialFiles(self.layout, self.files[:3])
        try:
            Reader(self.source, direct=True).close()
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                self.skipTest("O_DIRECT unavailable on this filesystem")
            raise

    def test_count_and_mode(self):
        with self.assertRaisesRegex(ValueError, "3 files"):
            TrialFiles(self.layout, self.files[:2])
        with self.assertRaisesRegex(ValueError, "3 files"):
            TrialFiles(self.layout, self.files[:3], self.files[3:5])
        with self.assertRaisesRegex(ValueError, "unsimulated direct"):
            Reader(self.source)
        with self.assertRaisesRegex(ValueError, "unsimulated direct"):
            Reader(self.source, direct=True, simulation="15k")
        source = TrialFiles(self.layout, self.files[:3], self.files[:3])
        with self.assertRaisesRegex(ValueError, "distinct regular"):
            Reader(source, direct=True)

    def test_invalid_files(self):
        self.files[2].write_bytes(b"x")
        with self.assertRaisesRegex(ValueError, "Trial input 3.*Need at least"):
            Reader(self.source, direct=True)
        self.files[2].unlink()
        self.files[2].hardlink_to(self.files[0])
        with self.assertRaisesRegex(ValueError, "distinct regular"):
            Reader(self.source, direct=True)
        self.files[2].unlink()
        self.files[2].mkdir()
        with self.assertRaisesRegex(ValueError, "regular file"):
            Reader(self.source, direct=True)

    async def test_exact_offsets_and_no_modification(self):
        for source in [
            self.source,
            TrialFiles(self.layout, self.files[:3], self.files[3:]),
        ]:
            reader = Reader(source, direct=True)
            try:
                self.assertEqual(reader.copies, 2 if source.mirrors else 1)
                self.assertIsNone(reader.dataset_id)
                self.assertEqual(reader.placement["guardBytes"], 0)
                for i in range(len(self.index.sizes)):
                    camera = Camera((60.5, 71.5, 30.5), 2**i, ("xy",))
                    regions = list(visible_regions(self.index, camera, 128, 160))
                    seen = set()
                    async for region, data in reader.read_regions(regions):
                        seen.add(region)
                        start = region.block.offset + region.start
                        stop = start + region.count
                        self.assertIn(
                            bytes(data),
                            [
                                self.contents[region.block.disk + 3 * j][start:stop]
                                for j in range(reader.copies)
                            ],
                        )
                    self.assertEqual(seen, set(regions))
                await reader.finish_io()
            finally:
                reader.close()
        self.assertEqual(set(self.root.iterdir()), set(self.files))
        self.assertEqual([file.read_bytes() for file in self.files], self.contents)

    def test_command_suite_and_report(self):
        out = self.root / "report.json"
        args = [
            sys.executable,
            "-m",
            "hdd",
            "trial",
            *map(str, self.files[:3]),
            "--mirror-files",
            *map(str, self.files[3:]),
            "--size",
            "123x145x65",
            "--views",
            "xy",
            "--grid",
            "1x3",
            "--block",
            "fullx64",
            "--tile",
            "32",
            "--reads-only",
            "--suite",
            "--jump-hz",
            "120",
            "--count",
            "10",
            "--output",
            str(out),
        ]
        proc = subprocess.run(args, capture_output=True, text=True, check=True)
        self.assertNotIn("private", proc.stdout)
        raw = out.read_text()
        self.assertNotIn("private", raw)
        summary = json.loads(raw)["summary"]
        self.assertEqual(summary, json.loads(proc.stdout))
        self.assertTrue(summary["trial_files"])
        self.assertEqual(summary["stripe_bytes"], list(self.index.lengths))
        self.assertTrue(summary["direct"])
        self.assertFalse(summary["independent_hdds_reported"])
        self.assertEqual(summary["simulation"], "none")
        self.assertEqual(summary["physical_files"], 6)
        self.assertEqual(summary["count"], 40)
        self.assertEqual(summary["jump_hz"], 120)
        self.assertIn("start_lag_ms", summary)
        self.assertEqual(len(summary["workloads"]), 4)
        self.assertEqual(summary["read_errors"], 0)
        self.assertEqual([file.read_bytes() for file in self.files], self.contents)
        # Save usable observations even when a placement or hardware
        # requirement fails. Never overwrite an existing output file.
        for flags, message in [
            (["--max-span-bytes", "1"], "span is unknown or too wide"),
            (["--require-hdd"], "Expected independent rotating"),
        ]:
            path = self.root / f"{flags[0]}.json"
            proc = subprocess.run(
                [*args[:-1], str(path), *flags], capture_output=True, text=True
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(message, proc.stderr)
            self.assertEqual(len(json.loads(path.read_text())["results"]), 40)
        proc = subprocess.run(args, capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out.read_text(), raw)
