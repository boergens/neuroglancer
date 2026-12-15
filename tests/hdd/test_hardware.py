# SPDX-License-Identifier: Apache-2.0

import os
import tempfile
import unittest
from pathlib import Path

from hdd.hardware import topology


class TopologyTests(unittest.TestCase):
    def test_unsupported_filesystems(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = topology([1, 1, 2], Path(tmp))
            self.assertEqual(result["unknownStripes"], 3)
            self.assertTrue(result["shared"])
            self.assertEqual(result["rotating"], 0)

    @unittest.skipUnless(
        hasattr(os, "makedev") and os.name == "posix", "Needs POSIX device numbers"
    )
    def test_partitions_and_stacked_devices(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, flag in [(1, 1), (2, 1), (3, 0)]:
                disk = root / f"disk{i}"
                (disk / "slaves").mkdir(parents=True)
                (disk / "queue").mkdir()
                (disk / "queue/rotational").write_text(str(flag))
                (root / f"8:{i}").symlink_to(disk)
            for i in [4, 5]:
                part = root / f"disk1/part{i}"
                part.mkdir()
                (part / "partition").write_text(str(i - 3))
                (root / f"8:{i}").symlink_to(part)
            raid = root / "8:6"
            (raid / "slaves").mkdir(parents=True)
            (raid / "slaves/a").symlink_to(root / "disk1/part4")
            (raid / "slaves/b").symlink_to(root / "disk2")

            def check(*ids):
                return topology([os.makedev(8, i) for i in ids], root)

            self.assertEqual(
                check(1, 2, 3),
                dict(
                    rotating=2,
                    nonRotating=1,
                    unknownStripes=0,
                    shared=False,
                    multiDevice=False,
                ),
            )
            self.assertTrue(check(4, 5)["shared"])
            self.assertEqual(check(4, 5)["rotating"], 1)
            self.assertTrue(check(1, 6)["shared"])
            self.assertTrue(check(6)["multiDevice"])
            self.assertEqual(check(6)["rotating"], 2)
            self.assertEqual(check(6, 7)["unknownStripes"], 1)
            (raid / "slaves/c").symlink_to(raid)
            self.assertEqual(check(6)["unknownStripes"], 1)
