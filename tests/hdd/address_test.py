# SPDX-License-Identifier: Apache-2.0
"""Test a large layout's actual file offsets without storing an entire volume.

Use PYTHONPATH=. python tests/hdd/address_test.py --help. This synthetic test
only writes the ranges needed by a deterministic camera sequence. Never serve
these temporary files. Use hdd trial or benchmark to test real drives.
"""

import argparse
import json
import math
import os
import secrets
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from dataclasses import asdict
from itertools import chain
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from hdd.benchmark import jump_cameras
from hdd.layout import ALIGNMENT, FORMAT, Index, Layout
from hdd.pack import header
from hdd.reader import PROFILES
from hdd.sections import Camera, visible_regions


def settings(plan):
    """Cross-check the JS planner and Python layout before creating files."""
    best = plan["recommended"]
    if not best or plan["copies"] != 1:
        raise ValueError("Choose a plan that fits with one copy")
    views = tuple(plan["views"])
    layout = Layout(
        tuple(plan["size"]), tuple(best["grid"]), plan["block"], plan["tile"], views
    )
    index = Index(layout)
    if (
        max(index.lengths) != best["maxBytes"]
        or layout.disks != best["spindles"]
        or sum(index.lengths) != plan["packedBytes"] + layout.disks * ALIGNMENT
    ):
        raise ValueError("Planner and packer disagree on file lengths")
    panels = plan["panels"]
    if [p["plane"] for p in panels] != list(views) or len(
        {(p["width"], p["height"]) for p in panels}
    ) != 1:
        raise ValueError("Use one panel per view, all the same size")
    w, h = panels[0]["width"], panels[0]["height"]
    screen = (w * (2 if len(views) > 1 else 1), h * (2 if len(views) > 2 else 1))
    if not all(type(d) is int and 2 <= d <= 16384 for d in screen):
        raise ValueError("Invalid test display size")
    hw = plan["hardware"]
    for name, profile in PROFILES.items():
        if (
            hw["rpm"] == profile.rpm
            and hw["seekMs"] == profile.far_ms
            and hw["rateMB"] == profile.inner_mb_s
            and hw.get("nearSeekMs", profile.near_ms) == profile.near_ms
            and not hw.get("probe")
        ):
            break
    else:
        raise ValueError("For simulation choose a stock 15k or 7200 profile")
    options = [
        "--simulate",
        name + "-worst",
        "--refresh-hz",
        str(hw["refreshHz"]),
        "--target-ms",
        str(hw["targetMs"]),
    ]
    if hw.get("displayIntervals") == 2:
        options.append("--include-scanout")
    if "nearSeekMs" in hw:
        options.extend(
            ["--stroke-percent", str(math.ceil(best["fraction"] * 10000) / 100)]
        )
    return index, screen, options


def requests(index, screen, count, seed, plan):
    views = index.layout.views
    args = SimpleNamespace(count=count, seed=seed, suite=True, screen=screen)
    first = Camera(tuple(int(n / 2) + 0.5 for n in index.layout.size), 1, views)
    # Reader also does one startup read per file after the header.
    ranges = [
        [(0, 2 * ALIGNMENT if n > ALIGNMENT else ALIGNMENT)] for n in index.lengths
    ]
    total = 0
    for workload, camera in chain([(None, first)], jump_cameras(index, views, args)):
        regions = list(visible_regions(index, camera, *screen))
        if len(regions) > plan["readCount"]:
            raise ValueError("Planned peak read count exceeded")
        for r in regions:
            start = r.block.offset + r.start
            end = start + r.count
            if (
                not 0 < r.count <= plan["maxReadBytes"]
                or start < ALIGNMENT
                or end > index.lengths[r.block.disk]
            ):
                raise ValueError("Planned file or read length exceeded")
            ranges[r.block.disk].append((start, end))
            if workload is not None:
                total += r.count
    return ranges, total


def materialize(path, manifest, disk, length, spans, rng):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(end, merged[-1][1])
        else:
            merged.append([start, end])
    with path.open("x+b", buffering=0) as f:
        # Fail on filesystems without sparse support before extending to TB.
        f.truncate(1 << 20)
        if os.lseek(f.fileno(), 0, os.SEEK_HOLE) != 0:
            raise OSError("Scratch filesystem needs sparse files and SEEK_HOLE")
        f.truncate(length)
        if os.pwrite(f.fileno(), header(manifest, disk), 0) != ALIGNMENT:
            raise OSError("Short header write")
        written = 0
        for start, end in merged:
            start = max(start, ALIGNMENT)
            size = end - start
            if (
                size
                and os.pwrite(
                    f.fileno(), rng.integers(0, 256, size, dtype=np.uint8), start
                )
                != size
            ):
                raise OSError("Short test write")
            written += size
        os.fsync(f.fileno())
        for start, end in merged:
            if os.lseek(f.fileno(), start, os.SEEK_HOLE) < end:
                raise OSError("Hole within a scheduled read")
    return written, len(merged)


def run(args):
    if args.output.exists():
        raise FileExistsError(args.output)
    plan = json.loads(args.plan.read_text())
    index, screen, options = settings(plan)
    if not 2 * len(index.sizes) <= args.count <= 250000:
        raise ValueError("Choose a suite count covering all levels, up to 250000")
    ranges, total = requests(index, screen, args.count, args.seed, plan)
    print(
        f"Testing {index.layout.disks} logical files, {total:,} scheduled bytes. Only requested ranges will be written.",
        flush=True,
    )
    with ExitStack() as stack:
        roots = [
            Path(stack.enter_context(tempfile.TemporaryDirectory(dir=root))).resolve()
            for root in args.scratch
        ]
        folder = roots[0]
        paths = [
            roots[i % len(roots)] / f"stripe-{i}.test"
            for i in range(index.layout.disks)
        ]
        manifest = dict(
            format=FORMAT,
            id=secrets.token_hex(12),
            layout=asdict(index.layout),
            files=list(map(str, paths)),
        )
        rng = np.random.default_rng(args.seed)
        filled = windows = 0
        for i, path in enumerate(paths):
            size, n = materialize(path, manifest, i, index.lengths[i], ranges[i], rng)
            filled += size
            windows += n
        (folder / "manifest.json").write_text(json.dumps(manifest))
        obs = folder / "test.json"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "hdd",
                "benchmark",
                str(folder),
                "--direct",
                "--engine",
                "aio",
                "--mapped",
                "--screen",
                f"{screen[0]}x{screen[1]}",
                "--verify",
                "--compare-ram",
                "--compare-resident",
                "--suite",
                "--count",
                str(args.count),
                "--seed",
                str(args.seed),
                "--output",
                str(obs),
                *options,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        result = json.loads(obs.read_text())
        summary = result["summary"]
        if (
            not summary["storage_io_accounted"]
            or summary["physical_bytes"] != total
            or summary["kernel_read_bytes"] < total
            or summary["count"] != 4 * args.count
            or summary["read_errors"]
        ):
            raise RuntimeError(
                "Scheduled bytes, storage counters or completed frames disagree"
            )
        summary["address_test"] = dict(
            filled_bytes=filled,
            windows=windows,
            scheduled_bytes=total,
            volume_bytes=sum(index.lengths),
            max_planned_reads=plan["readCount"],
            max_read_bytes=plan["maxReadBytes"],
            max_file_bytes=max(index.lengths),
            devices=len({root.stat().st_dev for root in roots}),
        )
    with args.output.open("x") as f:
        json.dump(result, f)
    print(
        "Sparse address test with simulated delays. Real array performance remains unverified."
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="JSON from node hdd/plan.mjs --json")
    parser.add_argument(
        "--output", type=Path, required=True, help="New benchmark JSON file"
    )
    parser.add_argument(
        "--scratch",
        type=Path,
        nargs="+",
        required=True,
        help="Directories on Linux filesystems with sparse files and O_DIRECT",
    )
    parser.add_argument("--count", type=int, default=64, help="Jumps per workload")
    parser.add_argument("--seed", type=int, default=518)
    run(parser.parse_args())
