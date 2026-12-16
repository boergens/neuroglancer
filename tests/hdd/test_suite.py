# SPDX-License-Identifier: Apache-2.0
"""Keep the single-command test comparable to standalone workloads."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from hdd.benchmark import SUITE, jump_cameras
from hdd.layout import Index, Layout
from hdd.pack import pack


class SuiteTests(unittest.TestCase):
    def test_refresh_and_scanout_deadline(self):
        try:
            import moderngl

            ctx = moderngl.create_standalone_context(backend="egl")
        except Exception as error:
            self.skipTest(f"No EGL device: {error}")
        ctx.release()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            layout = Layout((96, 81, 9), (1, 2), ("full", 64), 32, ("xy",))
            pack(np.zeros(layout.size[::-1], dtype=np.uint8), root, layout)
            for intervals in (1, 2):
                output = root / f"screen-{intervals}.json"
                args = [
                    sys.executable,
                    "-m",
                    "hdd",
                    "benchmark",
                    str(root),
                    "--screen",
                    "480x270",
                    "--count",
                    "6",
                    "--suite",
                    "--refresh-hz",
                    "10",
                    "--target-ms",
                    "200",
                    "--output",
                    str(output),
                    "--require-target",
                ]
                if intervals == 2:
                    args.append("--include-scanout")
                run = subprocess.run(args, capture_output=True)
                self.assertTrue(output.is_file(), run.stderr)
                data = json.loads(output.read_text())
                summary = data["summary"]
                self.assertEqual(summary["display_intervals"], intervals)
                misses = 0
                for name, group in summary["workloads"].items():
                    late = sum(
                        row["ms"] + 100 * intervals >= 200
                        for row in data["results"]
                        if row["workload"] == name
                    )
                    misses += late
                    self.assertEqual(group["modeled_misses_with_refresh"], late)
                self.assertEqual(summary["modeled_misses_with_refresh"], misses)
                self.assertEqual(run.returncode, int(bool(misses)))
                if intervals == 2:
                    self.assertEqual(misses, 24)

    def test_same_cameras_as_individual_benchmarks(self):
        index = Index(Layout((3456,) * 3, (1, 3), ("full", 384), 128))
        opts = dict(seed=518, count=12, screen=(1920, 1080))
        views = index.layout.views
        cases = list(jump_cameras(index, views, SimpleNamespace(**opts, suite=True)))
        self.assertEqual(len(cases), 48)
        for name, zoom, peak, distant in SUITE:
            individual = SimpleNamespace(
                **opts, suite=False, zoom=zoom, max_reads=peak, alternate_ends=distant
            )
            actual = [cam for key, cam in cases if key == name]
            self.assertEqual(
                actual, [cam for _, cam in jump_cameras(index, views, individual)]
            )
            if name == "sweep":
                self.assertEqual(
                    [cam.level(index) for cam in actual], [i // 2 for i in range(12)]
                )

    def test_file_and_failure_criteria(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            layout = Layout((179, 97, 17), (1, 3), ("full", 64), 32)
            pack(np.zeros(layout.size[::-1], dtype=np.uint8), root, layout)
            cmd = [
                sys.executable,
                "-m",
                "hdd",
                "benchmark",
                str(root),
                "--reads-only",
                "--suite",
            ]
            output = root / "sample.json"
            run = subprocess.run(
                [
                    *cmd,
                    "--count",
                    "8",
                    "--output",
                    str(output),
                    "--target-ms",
                    "0.000001",
                    "--require-target",
                ],
                capture_output=True,
            )
            self.assertEqual(run.returncode, 1)
            data = json.loads(output.read_text())
            self.assertEqual(data["summary"], json.loads(run.stdout))
            self.assertEqual(data["summary"]["count"], 32)
            self.assertEqual(data["summary"]["misses"], 32)
            self.assertEqual(len(data["results"]), 32)
            for name, *_ in SUITE:
                part = data["summary"]["workloads"][name]
                self.assertEqual(part["count"], 8)
                self.assertEqual(part["misses"], 8)
                self.assertEqual(sum(r["workload"] == name for r in data["results"]), 8)
            for bad, phrase in [
                (["--count", "1"], b"scale change"),
                (["--alternate-ends"], b"--suite chooses"),
                (["--include-scanout"], b"--include-scanout needs --refresh-hz"),
            ]:
                run = subprocess.run([*cmd, *bad], capture_output=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(phrase, run.stderr)
