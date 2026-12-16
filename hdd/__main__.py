# SPDX-License-Identifier: Apache-2.0
"""Command line interface for the local disk viewer."""

import argparse
import asyncio
import errno
import json
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from .layout import AXES, Index, Layout
from .pack import check_drives, pack
from .reader import PROFILES, TrialFiles
from .server import serve


def dimensions(text):
    return tuple(int(v) for v in text.lower().split("x"))


def block_size(text):
    if text.lower().startswith("fullx"):
        return ("full", int(text[5:]))
    return dimensions(text) if "x" in text.lower() else int(text)


class TestPattern:
    """Generate a reproducible dataset one cube at a time, without a source file."""

    dtype = np.uint8

    def __init__(self, size):
        self.shape = size[::-1]

    def __getitem__(self, selection):
        z, y, x = [
            np.arange(*s.indices(d)).astype(np.uint8)
            for s, d in zip(selection, self.shape)
        ]
        return ((x * 7) ^ (y[:, None] * 11)) + z[:, None, None] * 13


def open_source(args, stack):
    path = args.source
    if args.size:
        source = np.memmap(path, mode="r", dtype=np.uint8, shape=args.size[::-1])
        if source.nbytes != path.stat().st_size:
            raise ValueError("Raw file size must equal X × Y × Z bytes")
        return source
    if path.suffix == ".npy":
        return np.load(path, mmap_mode="r", allow_pickle=False)
    if path.suffix.lower() in (".tif", ".tiff"):
        import tifffile

        return tifffile.memmap(path, mode="r")
    if path.suffix.lower() in (".h5", ".hdf5"):
        import h5py

        f = stack.enter_context(h5py.File(path, "r"))
        return f[args.array]
    if (path / "info").is_file():
        import tensorstore as ts

        # Precomputed uses XYZC with a possibly nonzero origin.
        store = ts.open(
            {
                "driver": "neuroglancer_precomputed",
                "kvstore": {"driver": "file", "path": str(path.resolve()) + "/"},
                "scale_index": 0,
            },
            open=True,
        ).result()
        if store.shape[3] != 1:
            raise ValueError("Expected one image channel")
        store = store[ts.d[:].translate_to[0]][:, :, :, 0].T

        class TensorSource:
            shape = tuple(store.shape)
            dtype = store.dtype.numpy_dtype

            def __getitem__(self, selection):
                return store[selection].read().result()

        return TensorSource()
    if path.is_dir():
        import zarr

        source = zarr.open(path, mode="r")
        return source[args.array] if args.array else source
    raise ValueError(
        "Use .npy, uncompressed TIFF, HDF5, Zarr, Precomputed or --size XxYxZ for raw files"
    )


def layout_options(p):
    p.add_argument(
        "--grid",
        type=dimensions,
        help="Spindles per view. Defaults to 4x3 for blocks or 1x7 for bands",
    )
    p.add_argument(
        "--block",
        type=block_size,
        default=1024,
        help="Block dimensions (768 or 1536x768) or a full-width band (fullx512)",
    )
    p.add_argument(
        "--tile",
        type=int,
        default=256,
        help="Tile width in voxels. Height equals band height for full-width bands, otherwise width",
    )
    p.add_argument("--views", type=lambda v: tuple(v.split(",")), default=tuple(AXES))
    p.add_argument("--voxel-nm", type=float, default=20)


def make_layout(args, size):
    return Layout(
        size,
        args.grid
        or (
            (1, 7)
            if isinstance(args.block, tuple) and args.block[:1] == ("full",)
            else (4, 3)
        ),
        args.block,
        args.tile,
        args.views,
        args.voxel_nm,
    )


def main():
    parser = argparse.ArgumentParser(prog="python -m hdd")
    sub = parser.add_subparsers(required=True, dest="command")
    for name in ("plan", "pack", "demo"):
        p = sub.add_parser(name)
        if name == "pack":
            p.add_argument("source", type=Path, help="Input volume in ZYX order")
            p.add_argument(
                "--size", type=dimensions, help="Headerless raw input size XxYxZ"
            )
            p.add_argument("--array", default="", help="Array path inside HDF5 or Zarr")
        else:
            p.add_argument(
                "--size", type=dimensions, default=(1024, 1024, 257), help="XxYxZ"
            )
        p.add_argument(
            "--drives",
            nargs="+",
            type=Path,
            help="One directory per spindle, in grid order. With plan, check mounts, space and file offsets without allocating the pack.",
        )
        p.add_argument(
            "--mirror-drives",
            nargs="+",
            type=Path,
            help="Optional second set of independent directories for racing reads",
        )
        p.add_argument(
            "--require-hdd",
            action="store_true",
            help="Require a separate reported rotating drive per stripe and copy",
        )
        if name == "plan":
            p.add_argument(
                "--panel", type=dimensions, default=(1920, 1080), help="WxH pixels"
            )
        else:
            p.add_argument("folder", type=Path)
            p.add_argument(
                "--resume",
                action="store_true",
                help="Resume an interrupted pack of the same data",
            )
        layout_options(p)
    server = sub.add_parser(
        "serve", help="Open a pack in the local Neuroglancer viewer"
    )
    audit = sub.add_parser(
        "audit", help="Inspect placement of existing pack and guard files on Linux"
    )
    guard = sub.add_parser(
        "guard",
        help="Copy windows around fragmented pack boundaries into consecutive filesystem blocks",
    )
    for p in (audit, guard):
        p.add_argument("folder", type=Path)
        p.add_argument(
            "--read-bytes",
            type=int,
            required=p is guard,
            help="Maximum aligned read from the planner",
        )
        p.add_argument(
            "--verify",
            action="store_true",
            help="Compare every guard byte with the primary data",
        )
    guard.add_argument(
        "--slack-percent",
        type=float,
        default=25,
        help="Maximum extra space for guard-file alignment as a percentage of the required copy bytes",
    )
    audit.add_argument(
        "--require-contiguous",
        action="store_true",
        help="Fail on any unknown placement or uncovered filesystem discontinuity",
    )
    audit.add_argument(
        "--max-span-bytes",
        type=int,
        help="Fail if any file and its guard span more than this much filesystem address space",
    )
    probe = sub.add_parser(
        "probe",
        help="Measure direct reads on existing or temporary files before packing (Linux)",
    )
    probe.add_argument(
        "files",
        type=Path,
        nargs="+",
        help="One existing, fully written file per independent drive",
    )
    probe.add_argument(
        "--read-bytes",
        type=int,
        default=768**2,
        help="Aligned bytes per read from the planner",
    )
    probe.add_argument(
        "--span-bytes",
        type=int,
        help="Restrict reads to this many bytes from the start of each file",
    )
    probe.add_argument(
        "--count",
        type=int,
        help="Concurrent read rounds, default up to 1000 with unique addresses",
    )
    probe.add_argument(
        "--budget-ms",
        type=float,
        default=30 - 7 - 1000 / 240,
        help="Disk time available per round",
    )
    probe.add_argument("--seed", type=int, default=42)
    probe.add_argument(
        "--require-target",
        action="store_true",
        help="Fail if any read round misses the disk budget",
    )
    probe.add_argument(
        "--require-hdd",
        action="store_true",
        help="Check independent rotating drives and kernel I/O counters",
    )
    probe.add_argument(
        "--require-contiguous",
        action="store_true",
        help="Require consecutive filesystem blocks over the span used for a short-stroke test",
    )
    probe.add_argument(
        "--output", type=Path, help="Write timing samples to a new JSON file"
    )
    # A pre-conversion trial and a packed benchmark run the same workloads.
    bench = argparse.ArgumentParser(add_help=False)
    for p in (server, bench):
        p.add_argument(
            "--mapped",
            action="store_true",
            help="Read directly into OpenGL buffers with Linux AIO and GL_ARB_buffer_storage",
        )
    bench.add_argument(
        "--screen", type=dimensions, default=(1920, 1080), help="Total display size WxH"
    )
    bench.add_argument("--engine", choices=("auto", "aio", "threads"), default="auto")
    bench.add_argument(
        "--count", type=int, default=100, help="Jumps per workload (default 100)"
    )
    bench.add_argument(
        "--jump-hz",
        type=float,
        help="Schedule jumps at this rate. Include queueing in deadlines and keep every request.",
    )
    bench.add_argument(
        "--suite",
        action="store_true",
        help="Run mixed zooms, peak reads, alternating ends and scale changes in one session",
    )
    bench.add_argument("--seed", type=int, default=42)
    bench.add_argument(
        "--zoom",
        default="mixed",
        help="mixed, sweep across both sides of every scale change, or voxels per screen pixel",
    )
    bench.add_argument(
        "--max-reads",
        action="store_true",
        help="Choose random voxel centers maximizing visible block reads at each zoom",
    )
    bench.add_argument(
        "--alternate-ends",
        action="store_true",
        help="Stress long seeks by alternating distant high-read positions (implies --max-reads)",
    )
    bench.add_argument("--target-ms", type=float, default=30)
    bench.add_argument(
        "--refresh-hz",
        type=float,
        help="Include one modeled display interval in the --require-target check",
    )
    bench.add_argument(
        "--include-scanout",
        action="store_true",
        help="With --refresh-hz, add a second display interval for scanout",
    )
    bench.add_argument(
        "--require-hdd",
        action="store_true",
        help="Require direct reads and a distinct reported HDD per file, without simulation",
    )
    bench.add_argument(
        "--output", type=Path, help="Write raw per-jump JSON to a new file"
    )
    bench.add_argument("--device", type=int, default=0, help="EGL device index")
    bench.add_argument(
        "--reads-only",
        action="store_true",
        help="Measure just disk reads without a GPU",
    )
    bench.add_argument(
        "--verify",
        action="store_true",
        help="Sample rendered pixels after each timed jump",
    )
    bench.add_argument(
        "--compare-ram",
        action="store_true",
        help="Repeat each image with the requested packed bytes staged in CPU RAM",
    )
    bench.add_argument(
        "--compare-resident",
        action="store_true",
        help="Also redraw from the texture pool when the view fits, timed separately",
    )
    bench.add_argument(
        "--require-target",
        action="store_true",
        help="Exit with failure if any jump misses the target",
    )
    trial = sub.add_parser(
        "trial",
        parents=[bench],
        help="Time a proposed layout on existing or temporary files before packing (Linux)",
        description="Read existing files at the proposed stripe offsets or explicitly allocate temporary files. No pack, image decoding, guards or simulated delays.",
    )
    trial.add_argument(
        "files",
        nargs="+",
        type=Path,
        help="One fully written regular file per stripe in grid order",
    )
    trial.add_argument(
        "--mirror-files",
        nargs="+",
        type=Path,
        help="Optional second set of files on independent drives",
    )
    trial.add_argument(
        "--size",
        type=dimensions,
        required=True,
        help="Volume to model in voxels, XxYxZ",
    )
    trial.add_argument(
        "--max-span-bytes",
        type=int,
        help="Require a known filesystem address span within this limit for each stripe",
    )
    trial.add_argument(
        "--require-contiguous",
        action="store_true",
        help="Fail the trial on any unknown placement or non-consecutive file extents",
    )
    layout_options(trial)
    for command in (trial, probe):
        command.add_argument(
            "--allocate-scratch",
            action="store_true",
            help="Supply directories instead of files. Reserve the full span of each stripe in a new temporary file and write all test ranges. For probe, specify --span-bytes.",
        )
    trial.set_defaults(
        direct=True,
        simulate="none",
        read_from=None,
        stroke_percent=None,
        overview_mib=0,
    )
    bench = sub.add_parser(
        "benchmark",
        parents=[bench],
        help="Time random jumps on the disks and native GPU renderer",
    )
    bench.add_argument(
        "--views",
        type=lambda v: tuple(v.split(",")),
        help="Defaults to all packed views",
    )
    for p in (server, bench):
        p.add_argument("folder", type=Path)
        p.add_argument(
            "--read-from",
            choices=("primary", "mirror"),
            help="Read just one copy of a mirrored pack (default races both)",
        )
        p.add_argument(
            "--direct",
            action="store_true",
            help="Bypass the OS file cache with Linux O_DIRECT",
        )
        p.add_argument(
            "--overview-mib",
            type=int,
            default=0,
            help="Preload complete coarse levels in RAM for the browser and native window. Benchmarks time those replays separately.",
        )
        p.add_argument(
            "--simulate",
            choices=["none", *PROFILES, *(v + "-worst" for v in PROFILES)],
            default="none",
        )
        p.add_argument(
            "--stroke-percent",
            type=float,
            help="For simulation only. Restrict seeks to this percentage of full travel, on the slow end of the disk",
        )
    server.add_argument(
        "--viewer",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "dist/client",
    )
    server.add_argument("--port", type=int, default=0)
    server.add_argument(
        "--native",
        nargs="?",
        const="fullscreen",
        choices=("fullscreen", "window"),
        help="Enable the local OpenGL section window from the HDD dialog",
    )
    args = parser.parse_args()
    if getattr(args, "include_scanout", False) and args.refresh_hz is None:
        parser.error("--include-scanout needs --refresh-hz")
    if getattr(args, "suite", False) and (
        args.zoom != "mixed" or args.max_reads or args.alternate_ends
    ):
        parser.error("--suite chooses the zooms, read counts and alternating positions")
    if getattr(args, "overview_mib", 0):
        if args.overview_mib < 0:
            parser.error("--overview-mib must be nonnegative")
        if args.command == "benchmark" and args.reads_only:
            parser.error("--overview-mib requires GPU rendering")
    if getattr(args, "mapped", False):
        if not args.direct:
            parser.error("--mapped requires --direct")
        if args.command == "serve" and not args.native:
            parser.error("--mapped requires --native for interactive use")
        if args.command in ("benchmark", "trial") and (
            args.reads_only or args.engine == "threads"
        ):
            parser.error("--mapped requires GPU rendering and Linux AIO")

    if args.command in ("audit", "guard"):
        from .guard import inspect, protect

        if args.command == "guard":
            protect(args.folder, args.read_bytes, slack=args.slack_percent)
        report = inspect(args.folder, args.read_bytes, verify=args.verify)
        print(json.dumps(report, indent=2))
        placement = report["placement"]
        if (args.command == "guard" or args.require_contiguous) and (
            placement["unknown"] or placement["uncovered"]
        ):
            raise SystemExit("Incomplete coverage of the requested read size")
        if (
            args.command == "audit"
            and args.max_span_bytes is not None
            and (
                placement["unknown"] or placement["maxSpanBytes"] > args.max_span_bytes
            )
        ):
            raise SystemExit("The filesystem span is unknown or too wide")
        return

    if args.command == "probe":
        from .probe import probe_files

        probe_files(args)
        return
    if args.command in ("benchmark", "trial"):
        from .benchmark import benchmark

        if args.command == "trial":
            args.folder = TrialFiles(
                make_layout(args, args.size),
                tuple(args.files),
                tuple(args.mirror_files or ()),
            )

        asyncio.run(benchmark(args))
        return
    if args.command == "serve":
        try:
            asyncio.run(
                serve(
                    args.folder,
                    args.viewer,
                    args.port,
                    args.direct,
                    args.simulate,
                    args.native,
                    args.read_from,
                    args.stroke_percent,
                    mapped=args.mapped,
                    overview_mib=args.overview_mib,
                )
            )
        except KeyboardInterrupt:
            pass
        return
    with ExitStack() as stack:
        source = (
            open_source(args, stack)
            if args.command == "pack"
            else TestPattern(args.size)
        )
        layout = make_layout(args, tuple(source.shape[::-1]))
        index = Index(layout)
        copies = 2 if getattr(args, "mirror_drives", None) else 1
        placement = {}
        if args.command == "plan":
            if not args.drives and (args.require_hdd or args.mirror_drives):
                parser.error("Supply --drives for the primary stripes")
            if args.drives:
                for roots in (args.drives, args.mirror_drives):
                    if roots is not None and len(roots) != layout.disks:
                        parser.error(f"Expected {layout.disks} directories per copy")
                placement = check_drives(
                    args.drives + (args.mirror_drives or []),
                    index.lengths * copies,
                    require_hdd=args.require_hdd,
                )
        print(
            json.dumps(
                {
                    "size": layout.size,
                    "spindles": layout.disks * copies,
                    "copies": copies,
                    "levels": len(index.sizes),
                    "total_bytes": sum(index.lengths) * copies,
                    "largest_spindle_bytes": max(index.lengths),
                    **placement,
                    **(index.bounds(*args.panel) if args.command == "plan" else {}),
                },
                indent=2,
            ),
            flush=True,
        )
        if args.command != "plan":
            source_id = {"pattern": 1}
            if args.command == "pack":
                path = args.source.resolve()
                stamp = path.stat()
                source_id = {
                    "path": str(path),
                    "array": args.array,
                    "size": stamp.st_size,
                    "mtime_ns": stamp.st_mtime_ns,
                }
            pack(
                source,
                args.folder,
                layout,
                drives=args.drives,
                mirror_drives=args.mirror_drives,
                require_hdd=args.require_hdd,
                resume=args.resume,
                source_id=source_id,
            )


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        if error.errno not in (errno.EFBIG, errno.ENOSPC):
            raise
        raise SystemExit(str(error)) from error
