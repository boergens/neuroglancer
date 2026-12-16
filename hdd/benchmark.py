# SPDX-License-Identifier: Apache-2.0
"""Repeatable read-to-GPU benchmark on the same section renderer as fullscreen."""

import asyncio
import json
import math
import random
import time
from collections import Counter
from contextlib import ExitStack, aclosing
from itertools import chain

from . import scratch
from .hardware import io_bytes
from .layout import ALIGNMENT, AXES, Index
from .reader import Reader, TrialFiles
from .render import MAX_TEXTURES, SectionRenderer, color_target
from .sections import Camera, panels, sample_axis, visible_regions
from .stress import peak_camera


def distribution(values):
    values = sorted(values)
    return {
        key: round(values[math.ceil(frac * len(values)) - 1], 3)
        for key, frac in (
            ("median", 0.5),
            ("p95", 0.95),
            ("p99", 0.99),
            ("p999", 0.999),
            ("max", 1),
        )
    }


async def wait_for_jump(origin, index, hz):
    """Keep a fixed timeline even after a miss. Never skip a slow request."""
    due = origin + index / hz
    while (delay := due - time.perf_counter()) > 0:
        # Selectors can round an event-loop timeout up to a whole ms.
        # Use the OS timer for the last 2 ms of this single-consumer test.
        if delay > 0.002:
            await asyncio.sleep(delay - 0.002)
        else:
            time.sleep(delay)
    return due, time.perf_counter()


def scheduled_timing(row, due, started, now):
    """Put all deadline and milestone times on the scheduled request clock."""
    lag = (started - due) * 1000
    row["start_lag_ms"] = lag
    row["work_ms"] = row["ms"]
    # Optional pixel checks and reference replays happen after the timed
    # frame. They can delay the next request, and must remain visible.
    row["diagnostic_ms"] = max(0.0, (now - started) * 1000 - row["work_ms"])
    for key in ("ms", "dispatch_ms", "last_read_ms", "submit_ms"):
        if key in row:
            row[key] += lag


def scheduled_summary(rows, hz):
    return {
        "jump_hz": hz,
        "arrivals_before_previous_completion": sum(
            row["ms"] > 1000 / hz for row in rows[:-1]
        ),
        **{
            key: distribution(row[key] for row in rows)
            for key in ("start_lag_ms", "work_ms", "diagnostic_ms")
        },
    }


def sweep_zoom(level, upper):
    """Straddle the 1.5 / 1.1 switch, far enough apart for float32 cameras."""
    if upper:
        return 1.3635 * (1 << level)
    return 1.3638 * (1 << (level - 1)) if level else 1


def target_camera(index, views, rng, i, zoom):
    layout = index.layout
    expected_level = None
    if zoom == "mixed":
        # Mix full-resolution, near-transition, high zoom and coarser levels.
        resolution = (i // 4) % len(index.sizes)
        zoom = [1, 1.3635, 0.25, 2**resolution * rng.uniform(0.7, 1.36)][i % 4]
    elif zoom == "sweep":
        expected_level = (i // 2) % len(index.sizes)
        zoom = sweep_zoom(expected_level, i % 2)
    else:
        zoom = float(zoom)
    pos = [rng.randrange(n) + 0.5 for n in layout.size]
    if i % 11 == 10:
        a = (i // 11) % 3
        pos[a] = layout.size[a] - 0.5 if i % 2 else 0.5
    camera = Camera.parse(dict(position=pos, views=views, zoom=zoom), layout)
    if expected_level is not None and camera.level(index) != expected_level:
        raise RuntimeError(
            f"Wrong scale at zoom {zoom}, expected level {expected_level}"
        )
    return camera


# Keep distant jumps together so successive accesses really do alternate.
# Start each workload at the same seed as a single-workload benchmark.
SUITE = (
    ("mixed", "mixed", False, False),
    ("peak", "1.3635", True, False),
    ("distant", "1.3635", True, True),
    ("sweep", "sweep", True, False),
)


def jump_cameras(index, views, args):
    cases = (
        SUITE
        if args.suite
        else [(None, args.zoom, args.max_reads, args.alternate_ends)]
    )
    for name, zoom, peak, distant in cases:
        rng = random.Random(args.seed)
        for i in range(args.count):
            camera = target_camera(index, views, rng, i, zoom)
            if peak or distant:
                end = (1 if i % 2 else -1) if distant else 0
                camera = peak_camera(index, camera, args.screen, rng, end)
            yield name, camera


def initial_camera(layout, views):
    return Camera.parse(
        dict(views=views, position=[n // 2 + 0.5 for n in layout.size], zoom=1), layout
    )


def check_suite(index, args):
    if args.suite and args.count < 2 * len(index.sizes):
        raise ValueError(
            f"Use --count {2 * len(index.sizes)} or higher to cover every scale change"
        )


def scheduled_ranges(index, args, *, max_reads=None, max_bytes=None):
    """Include startup and the warm-up frame, but count only timed reads."""
    views = index.layout.views
    first = initial_camera(index.layout, views)
    ranges = [[(0, min(2 * ALIGNMENT, length))] for length in index.lengths]
    total = 0
    cameras = chain([(None, first)], jump_cameras(index, views, args))
    for i, (_, camera) in enumerate(cameras):
        for j, r in enumerate(visible_regions(index, camera, *args.screen)):
            if max_reads is not None and j >= max_reads:
                raise ValueError("Planned peak read count exceeded")
            start = r.block.offset + r.start
            end = start + r.count
            if (
                r.count <= 0
                or (max_bytes is not None and r.count > max_bytes)
                or start < ALIGNMENT
                or end > index.lengths[r.block.disk]
            ):
                raise ValueError("Planned file or read length exceeded")
            ranges[r.block.disk].append((start, end))
            if i:
                total += r.count
    return ranges, total


def temporary_trial(stack, args):
    files = args.folder
    index = Index(files.layout)
    check_suite(index, args)
    if (
        args.max_span_bytes is not None
        and max(index.lengths) - ALIGNMENT > args.max_span_bytes
    ):
        raise ValueError("The largest stripe exceeds --max-span-bytes")
    ranges, _ = scheduled_ranges(index, args)
    reservations = scratch.prepare(
        stack,
        files.files + files.mirrors,
        index.lengths,
        ranges,
        seed=args.seed,
        require_hdd=args.require_hdd,
    )
    paths = tuple(r.path for r in reservations)
    n = files.layout.disks
    return TrialFiles(files.layout, paths[:n], paths[n:], reservations)


def sample_grid(layout, camera, width, height):
    """Grid in panel coordinates, including visible subpixel sections."""
    for p in panels(camera.views, width, height):
        u, v, _ = AXES[p.view]
        xs = range(0, p.width, max(1, p.width // 15))
        ys = range(0, p.height, max(1, p.height // 9))
        if min(layout.size[u], layout.size[v]) < camera.zoom:
            # Include the subpixel sample itself, even between grid lines.
            xs = sorted(set(xs) | {p.width // 2, (p.width - 1) // 2})
            ys = sorted(set(ys) | {p.height // 2})
        yield p, tuple(xs), tuple(ys)


def check_pixels(index, camera, target, capture, sampler=None):
    """Verify image samples against the actual bytes read, outside timed work."""
    width, height = target.size
    layout = index.layout
    samples = tuple(sample_grid(layout, camera, width, height))
    screen = (
        target.read(components=4, alignment=1)
        if sampler is None
        else sampler.read(target, samples)
    )
    level = camera.level(index)
    scale = 1 << level
    checked = 0
    for p, xs, ys in samples:
        u, v, _ = AXES[p.view]
        view = layout.views.index(p.view)
        shape = layout.chunk_shape(p.view)
        for y in ys:
            for x in xs:
                pos = list(camera.position)
                pos[u] = sample_axis(
                    pos[u],
                    (x + 0.5 - p.width / 2) * p.direction,
                    camera.zoom,
                    layout.size[u],
                )
                pos[v] = sample_axis(
                    pos[v], y + 0.5 - p.height / 2, camera.zoom, layout.size[v]
                )
                expected = 0
                if all(0 <= q < s for q, s in zip(pos, layout.size)):
                    indices = [math.floor(q / scale) for q in pos]
                    grid = tuple(q // d for q, d in zip(indices, shape))
                    tile = index.tile(level, view, grid)
                    begin, data, count = capture[tile.block]
                    offset = tile.start - begin
                    stride = 1
                    for q, d, s in zip(indices, shape, index.sizes[level]):
                        offset += q % d * stride
                        stride *= min(d, s - (q // d) * d)
                    if not 0 <= offset < count:
                        raise ValueError("Missing texel in the disk read")
                    expected = data[offset]
                where = (
                    checked * 4
                    if sampler is not None
                    else ((height - 1 - p.top - y) * width + p.left + x) * 4
                )
                pixel = screen[where : where + 4]
                if pixel != bytes((expected, expected, expected, 255)):
                    raise ValueError(
                        f"Wrong pixel in {p.view} at {x},{y} for {camera}: expected {expected}, got {list(pixel)}"
                    )
                checked += 1
    return checked


def max_file_step(index, camera, screen, heads):
    """Largest change of logical file position since the previous read.

    File offsets describe the access pattern, not physical head positions.
    Calculate after timing so diagnostics do not enter the measurements.
    """
    peak = 0.0
    for region in visible_regions(index, camera, *screen):
        disk = region.block.disk
        start = region.block.offset + region.start
        if disk in heads:
            peak = max(peak, abs(start - heads[disk]) / index.lengths[disk])
        heads[disk] = start + region.count
    return 100 * peak


async def read_frame(reader, camera, target):
    start = time.perf_counter()
    regions = list(visible_regions(reader.index, camera, *target))
    counts = Counter(r.block.disk for r in regions)
    async with aclosing(reader.read_regions(regions)) as reads:
        async for _ in reads:
            pass
    return dict(
        ms=(time.perf_counter() - start) * 1000,
        reads=len(regions),
        serial=max(counts.values(), default=0),
        bytes=sum(r.count for r in regions),
        level=camera.level(reader.index),
    )


class RamReplay:
    """Repeat the visible reads with ready-to-upload bytes in CPU RAM."""

    def __init__(self, index):
        self.index = index

    def stage(self, captured):
        # Copy only this frame's ranges. Never assume an AIO buffer stays
        # unchanged after the next primary frame begins.
        self.data = {
            block: (start, bytes(memoryview(raw)[:length]))
            for block, (start, raw, length) in captured.items()
        }

    async def read_regions(self, regions, on_submit):
        on_submit()
        for r in regions:
            start, data = self.data[r.block]
            if (r.start, r.count) != (start, len(data)):
                raise RuntimeError("RAM replay requested a different byte range")
            yield r, data

    async def compare(self, captured, disk, renderer, camera, target, output, overlay):
        """Time an independent upload of the same bytes after staging them."""
        self.stage(captured)
        ram = await timed_frame(renderer, camera, target, output, overlay)
        if (
            ram["reused"]
            or ram["bytes"] != disk["bytes"]
            or ram["reads"] != disk["reads"]
        ):
            raise RuntimeError("RAM replay must upload the identical ranges")
        return ram["ms"]


async def timed_frame(
    renderer, camera, target, output, overlay, capture=None, *, reuse=False
):
    """Time the same complete frame for both the CLI and the interactive test."""
    ctx = renderer.ctx
    start = time.perf_counter()
    row = await renderer.frame(
        camera, target, capture=capture, finish=False, reuse=reuse
    )
    output.use()
    ctx.copy_framebuffer(output, target)
    overlay.readout(target.size, camera, renderer.index.layout.voxel_nm)
    row["submit_ms"] = (time.perf_counter() - start) * 1000
    ctx.finish()
    row["ms"] = (time.perf_counter() - start) * 1000
    if ctx.error != "GL_NO_ERROR":
        raise RuntimeError("OpenGL error")
    return row


async def benchmark(args):
    if len(args.screen) != 2 or not all(2 <= d <= 16384 for d in args.screen):
        raise ValueError("Expected a screen size such as 1920x1080")
    total = args.count * (len(SUITE) if args.suite else 1)
    rate = args.jump_hz
    if rate is not None and not (0 < rate < math.inf and 1000 * total / rate <= 2**53):
        raise ValueError(
            "Use a finite positive --jump-hz with representable request times"
        )
    if not 0 < total <= 1000000 or not (0 < args.target_ms < math.inf):
        raise ValueError(
            "Use a positive target and between 1 and 1,000,000 jumps in total"
        )
    if args.reads_only and args.verify:
        raise ValueError("Pixel verification requires GPU rendering")
    if args.reads_only and args.compare_resident:
        raise ValueError("--compare-resident requires GPU rendering")
    if args.reads_only and args.compare_ram:
        raise ValueError("--compare-ram requires GPU rendering")
    if args.refresh_hz is not None and (
        args.reads_only or not 0 < args.refresh_hz < math.inf
    ):
        raise ValueError("Use a positive --refresh-hz with GPU rendering")
    if args.output and args.output.exists():
        raise FileExistsError(args.output)
    started = time.perf_counter()
    with ExitStack() as stack:
        folder = args.folder
        if isinstance(folder, TrialFiles) and getattr(args, "allocate_scratch", False):
            folder = temporary_trial(stack, args)
        reader = Reader(
            folder,
            direct=args.direct,
            simulation=args.simulate,
            read_from=args.read_from,
            stroke_percent=args.stroke_percent,
        )
        stack.callback(reader.close)
        reader.enable_batches(args.engine)
        index = reader.index
        layout = index.layout
        check_suite(index, args)
        overview = None
        if args.overview_mib:
            from .overview import Overview

            overview = Overview(reader, args.overview_mib << 20)
        views = tuple(args.views or layout.views)
        camera = initial_camera(layout, views)
        gpu = None
        if not args.reads_only:
            import moderngl

            from .overlay import Overlay

            ctx = moderngl.create_standalone_context(
                backend="egl", device_index=args.device
            )
            stack.callback(ctx.release)
            gpu = ctx.info["GL_RENDERER"]
            target = color_target(ctx, args.screen)
            stack.callback(target.release)
            output = color_target(ctx, args.screen)
            stack.callback(output.release)
            renderer = SectionRenderer(ctx, reader, mapped=args.mapped)
            stack.callback(renderer.release)
            if overview and overview.size:
                cached = SectionRenderer(ctx, overview)
                stack.callback(cached.release)
            if args.compare_ram:
                replay = RamReplay(index)
                ram_renderer = SectionRenderer(ctx, replay)
                stack.callback(ram_renderer.release)
            overlay = Overlay(ctx, max(1, min(2, args.screen[1] / 1200)))
            stack.callback(overlay.release)
            sampler = None
            if rate and args.verify:
                from .sample_readback import SampleReadback

                sampler = SampleReadback(ctx, stack, args.screen)
        sequence = jump_cameras(index, views, args)
        if rate:
            # Generating worst-case camera positions is a benchmark task.
            # Prepare only coordinates, never the requested volume bytes.
            sequence = list(sequence)
        initialized = time.perf_counter()
        rows = []
        heads = {}
        # Include the first image separately so setup and shader compilation
        # remain visible without being counted as an in-session random jump.
        cameras = chain([(None, camera)], sequence)
        origin = None
        for i, (workload, camera) in enumerate(cameras, -1):
            captured = {} if args.verify or args.compare_ram else None
            backing = [d.backing_ms for d in reader.disks]
            modeled = [d.modeled_ms for d in reader.disks]
            service = [d.service_ms for d in reader.disks]
            if rate and i >= 0:
                if origin is None:
                    origin = time.perf_counter()
                due, frame_start = await wait_for_jump(origin, i, rate)
            if args.reads_only:
                row = await read_frame(reader, camera, args.screen)
            else:
                row = await timed_frame(
                    renderer, camera, target, output, overlay, captured
                )
                if args.verify:
                    row["verified_pixels"] = check_pixels(
                        index, camera, target, captured, sampler
                    )
                if args.compare_ram:
                    row["ram_ms"] = await replay.compare(
                        captured, row, ram_renderer, camera, target, output, overlay
                    )
                    if args.verify:
                        row["ram_verified_pixels"] = check_pixels(
                            index, camera, target, captured, sampler
                        )
                if (
                    args.compare_resident
                    and i >= 0
                    and (row["mapped"] or row["reads"] <= MAX_TEXTURES)
                ):
                    resident = await timed_frame(
                        renderer, camera, target, output, overlay, reuse=True
                    )
                    if resident["reads"] or resident["reused"] != row["reads"]:
                        raise RuntimeError("Resident redraw triggered additional I/O")
                    row["resident_ms"] = resident["ms"]
                    if args.verify:
                        row["resident_verified_pixels"] = check_pixels(
                            index, camera, target, captured, sampler
                        )
                # Always time real reads first. Only replay a whole preloaded
                # level. Compare its pixels against the original disk reads.
                if overview and row["level"] >= overview.first:
                    replayed = await timed_frame(
                        cached, camera, target, output, overlay
                    )
                    row["overview_ms"] = replayed["ms"]
                    if args.verify:
                        row["overview_verified_pixels"] = check_pixels(
                            index, camera, target, captured, sampler
                        )
            row["max_backing_ms"] = max(
                d.backing_ms - t for d, t in zip(reader.disks, backing)
            )
            row["max_modeled_ms"] = max(
                d.modeled_ms - t for d, t in zip(reader.disks, modeled)
            )
            row["service_ms"] = max(
                d.service_ms - t for d, t in zip(reader.disks, service)
            )
            if not args.reads_only:
                row["viewer_ms"] = row["ms"] - row["service_ms"]
            if workload:
                row["workload"] = workload
            if (args.alternate_ends or args.suite) and (not rate or i < 0):
                row["max_file_step_percent"] = max_file_step(
                    index, camera, args.screen, heads
                )
            if i < 0:
                first = row
                await reader.finish_io()
                initial_bytes = io_bytes()
                initial_io = reader.stats()
            else:
                if rate:
                    scheduled_timing(row, due, frame_start, time.perf_counter())
                rows.append({**row, "position": camera.position, "zoom": camera.zoom})
        await reader.finish_io()
        final_bytes = io_bytes()
        if rate and (args.alternate_ends or args.suite):
            for row, (_, camera) in zip(rows, sequence, strict=True):
                row["max_file_step_percent"] = max_file_step(
                    index, camera, args.screen, heads
                )
        actual = (
            None
            if initial_bytes is None or final_bytes is None
            else final_bytes - initial_bytes
        )
        requested = sum(r["bytes"] for r in rows)
        final_io = reader.stats()
        physical_bytes = final_io["physical_bytes"] - initial_io["physical_bytes"]
        elapsed = [r["ms"] for r in rows]
        report = {
            "measurement": "read completion"
            if args.reads_only
            else "offscreen OpenGL completion including readout, before refresh and scanout",
            "gpu": gpu,
            "engine": "linux-aio" if reader.batch else "threads",
            "batched_frames_including_first": reader.batch_count,
            "mapped_requested": args.mapped,
            "mapped_frames": sum(bool(r.get("mapped")) for r in rows),
            "size": layout.size,
            "voxel_nm": layout.voxel_nm,
            "screen": args.screen,
            "views": views,
            "block": layout.block_size,
            "tile": layout.tile_size,
            "grid": layout.grid,
            "stripes": layout.disks,
            "copies": reader.copies,
            "physical_files": len(reader.physical),
            "read_errors": reader.stats()["read_errors"],
            "mirror_wins_including_first": reader.stats()["mirror_wins"],
            "topology": reader.topology,
            "independent_hdds_reported": reader.independent_hdds,
            "simulation": reader.simulation,
            "stroke_percent": reader.stroke_percent,
            "direct": reader.direct,
            "seed": args.seed,
            "zoom": "suite" if args.suite else args.zoom,
            "max_reads": args.max_reads or args.alternate_ends,
            "alternate_ends": args.alternate_ends,
            "count": total,
            "initialization_ms": round((initialized - started) * 1000, 3),
            "first_frame_ms": round(first["ms"], 3),
            "elapsed_ms": distribution(elapsed),
            "target_ms": args.target_ms,
            "misses": sum(t >= args.target_ms for t in elapsed),
            "peak_reads_per_stripe": max(row["serial"] for row in rows),
            "reads": distribution([row["reads"] for row in rows]),
            "bytes": distribution([row["bytes"] for row in rows]),
            "requested_bytes": requested,
            "physical_bytes": physical_bytes,
            "physical_reads": final_io["physical_reads"] - initial_io["physical_reads"],
            "placement": reader.placement,
            "guard_reads": final_io["guard_reads"] - initial_io["guard_reads"],
            "split_reads": final_io["split_reads"] - initial_io["split_reads"],
            "kernel_read_bytes": actual,
            "storage_io_accounted": None
            if actual is None
            else actual >= physical_bytes >= requested > 0,
            "levels": sorted(set(row["level"] for row in rows)),
            "verified_pixels": sum(row.get("verified_pixels", 0) for row in rows),
        }
        if rate:
            report.update(scheduled_summary(rows, rate))
            report["measurement"] = (
                f"From scheduled arrival at {rate:g} jumps/s through "
                + report["measurement"]
                + ". Includes delays from earlier frames, checks and replays. Display intervals are modeled separately."
            )
        for key in (
            "max_backing_ms",
            "max_modeled_ms",
            "max_file_step_percent",
            "dispatch_ms",
            "last_read_ms",
            "submit_ms",
        ):
            if key in first:
                report[key] = distribution(r[key] for r in rows)
        if isinstance(folder, TrialFiles):
            report["trial_files"] = True
            if folder.reservations:
                report["scratch"] = scratch.summary(folder.reservations)
            report["measurement"] = (
                (
                    "Layout trial on temporary files. Drive caches may retain recently written data. "
                    if folder.reservations
                    else "Layout trial on existing files with unrelated content. "
                )
                + "No packed volume or guard copies. "
                + report["measurement"]
            )
            report["stripe_bytes"] = index.lengths
        report["service_ms"] = distribution(r["service_ms"] for r in rows)
        if not args.reads_only:
            report["viewer_ms"] = distribution(r["viewer_ms"] for r in rows)
        if overview:
            matched = [r for r in rows if "overview_ms" in r]
            report["overview"] = {
                "budget_mib": args.overview_mib,
                "levels": list(range(overview.first, len(index.sizes))),
                "bytes": overview.size,
                "preload_ms": round(overview.load_ms, 3),
                "count": len(matched),
                "disk_ms": distribution(r["ms"] for r in matched) if matched else None,
                "elapsed_ms": distribution(r["overview_ms"] for r in matched)
                if matched
                else None,
                "verified_pixels": sum(
                    r.get("overview_verified_pixels", 0) for r in matched
                ),
            }
        if args.compare_ram:
            report["ram_replay"] = {
                "measurement": "CPU RAM ranges staged before each replay. Includes GPU upload, drawing, final copy and readout.",
                "count": len(rows),
                "elapsed_ms": distribution(r["ram_ms"] for r in rows),
                "disk_minus_ram_ms": distribution(r["ms"] - r["ram_ms"] for r in rows),
                "misses": sum(r["ram_ms"] >= args.target_ms for r in rows),
                "verified_pixels": sum(r.get("ram_verified_pixels", 0) for r in rows),
            }
        if args.compare_resident:
            resident_times = [r["resident_ms"] for r in rows if "resident_ms" in r]
            key = "texture_pool_redraw" if args.mapped else "gpu_resident_redraw"
            report[key] = {
                "count": len(resident_times),
                "skipped_over_texture_limit": len(rows) - len(resident_times),
                "max_blocks": max(
                    MAX_TEXTURES, renderer.pool.max_regions if renderer.pool else 0
                ),
                "elapsed_ms": distribution(resident_times) if resident_times else None,
                "verified_pixels": sum(
                    r.get("resident_verified_pixels", 0) for r in rows
                ),
            }
        if args.refresh_hz is not None:
            intervals = 2 if args.include_scanout else 1
            display_ms = 1000 * intervals / args.refresh_hz
            report["refresh_hz"] = args.refresh_hz
            report["display_intervals"] = intervals
            if rate and rate > args.refresh_hz:
                report["display_rate_warning"] = (
                    "Scheduled jumps exceed display refresh. The screen cannot keep up with every frame."
                )
            report["modeled_misses_with_refresh"] = sum(
                t + display_ms >= args.target_ms for t in elapsed
            )
        if args.suite:
            report["workloads"] = {}
            for name, *_ in SUITE:
                part = [r for r in rows if r["workload"] == name]
                times = [r["ms"] for r in part]
                group = dict(
                    count=len(part),
                    elapsed_ms=distribution(times),
                    levels=sorted(set(r["level"] for r in part)),
                    misses=sum(t >= args.target_ms for t in times),
                    peak_reads_per_stripe=max(r["serial"] for r in part),
                )
                if args.refresh_hz is not None:
                    group["modeled_misses_with_refresh"] = sum(
                        t + display_ms >= args.target_ms for t in times
                    )
                report["workloads"][name] = group
        print(json.dumps(report, indent=2))
        if args.output:
            with args.output.open("x") as stream:
                json.dump(dict(summary=report, results=rows), stream, indent=2)
        if isinstance(folder, TrialFiles):
            placement = reader.placement
            if args.require_contiguous and (
                placement["unknown"] or placement["breaks"]
            ):
                raise SystemExit("Expected consecutive filesystem blocks on each drive")
            if args.max_span_bytes is not None and (
                placement["unknown"] or placement["maxSpanBytes"] > args.max_span_bytes
            ):
                raise SystemExit("The filesystem span is unknown or too wide")
        if args.require_hdd and not (
            reader.independent_hdds
            and report["storage_io_accounted"]
            and not report["read_errors"]
        ):
            raise SystemExit(
                "Expected independent rotating devices, direct unsimulated reads, kernel I/O counters and no read errors."
            )
        if args.mapped and requested and not report["mapped_frames"]:
            raise SystemExit("No frames fit the mapped pool with one read per spindle.")
        if args.require_target and not requested:
            raise SystemExit("No reads were measured. Choose a visible zoom.")
        if args.require_target and "display_rate_warning" in report:
            raise SystemExit(report["display_rate_warning"])
        if args.require_target and report.get(
            "modeled_misses_with_refresh", report["misses"]
        ):
            raise SystemExit(1)
