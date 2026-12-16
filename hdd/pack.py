# SPDX-License-Identifier: Apache-2.0
"""Build an immutable multiscale volume with bounded working memory."""

import errno
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from itertools import product
from pathlib import Path

import numpy as np

from .hardware import check_file_offset, independent_rotating, topology
from .layout import ALIGNMENT, AXES, FORMAT, Index, Layout

# Reorder a few planes at once, even on very deep stacks.
SLAB_BYTES = 16 << 20


def header(manifest: dict, disk: int) -> bytes:
    meta = {k: manifest[k] for k in ("format", "id", "layout")}
    digest = hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()
    return f"{FORMAT} {digest} {disk}\n".encode().ljust(ALIGNMENT, b"\0")


def load_manifest(folder: Path, name="manifest.json"):
    manifest = json.loads((folder / name).read_text())
    if manifest["format"] != FORMAT:
        raise ValueError("Incompatible pack format")
    if not re.fullmatch("[a-f0-9]{24}", manifest["id"]):
        raise ValueError("Invalid dataset ID")
    layout = Layout(**manifest["layout"])
    if len(manifest["files"]) != layout.disks or (
        "mirrors" in manifest and len(manifest["mirrors"]) != layout.disks
    ):
        raise ValueError("Incorrect spindle count")
    return manifest, Index(layout)


def check_file(f, manifest: dict, index: Index, disk: int):
    if f.read(ALIGNMENT) != header(manifest, disk):
        raise ValueError(f"Wrong dataset or spindle at {f.name}")
    if os.fstat(f.fileno()).st_size != index.lengths[disk]:
        raise ValueError(f"Unexpected file size at {f.name}")


def half(a: np.ndarray) -> np.ndarray:
    """Box average 2×2×2 cells, replicating the odd final sample at each edge."""
    shape = tuple((d + 1) // 2 for d in a.shape)
    total = np.zeros(shape, dtype=np.uint16)
    for offsets in product(range(2), repeat=3):
        part = a[tuple(slice(i, None, 2) for i in offsets)]
        # Avoid a padded copy of the entire volume. The last row/column
        # from an odd-sized dimension is present in the even half only.
        if part.shape == shape:
            total += part
        else:
            indices = [
                np.minimum(np.arange(k) * 2 + i, d - 1)
                for k, i, d in zip(shape, offsets, a.shape)
            ]
            total += a[np.ix_(*indices)]
    total += 4
    total >>= 3
    return total.astype(np.uint8)


def work_shape(layout):
    """XYZ conversion units, always a whole block wide in every packed plane."""
    w, h = layout.block_shape
    if layout.bands:
        if len(layout.views) == 1:
            # Stream long contiguous pieces while bounding a source region to
            # 256 MiB. Both in-plane sides are multiples of the tile side.
            u, v, n = AXES[layout.views[0]]
            step = [0, 0, 0]
            step[u] = (8192 // h) * h
            step[v] = h
            step[n] = min(256, 2 * ((128 << 20) // (step[u] * h)))
            return tuple(step)
        # XZ and YZ use Z for different axes. The same source region must
        # contain complete tile columns in both views.
        side = max(1, 1024 // h) * h
        return side, h, side
    if w == h:
        # Preserve the traversal order of existing square-pack checkpoints.
        return w, w, w
    if len(layout.views) == 1:
        u, v, n = AXES[layout.views[0]]
        step = [0, 0, 0]
        step[u], step[v], step[n] = w, h, 256
        return tuple(step)
    # The YZ view uses Z horizontally and XZ uses it vertically. When both
    # are packed, split XZ into bands of tile rows. This avoids a conversion
    # unit as deep as the least common multiple of the two block dimensions.
    return w, h, w if "yz" in layout.views else h


def transfer_cube(
    files, index: Index, level: int, view: int, origin, cube, *, write: bool
):
    """Move a ZYX region to or from the transposed disk layout."""
    layout = index.layout
    u, v, n = AXES[layout.views[view]]
    planes = cube.transpose(2 - n, 2 - v, 2 - u)
    w, h = layout.block_shape
    if layout.bands:
        transfer_columns(files, index, level, view, origin, planes, write)
        return
    assert origin[u] % w == 0
    top = 0
    while top < planes.shape[1]:
        by, local_y = divmod(origin[v] + top, h)
        block = index.block(level, view, origin[u] // w, by, origin[n])
        piece = planes[:, top : top + block.height - local_y]
        transfer_band(files, layout, block, piece, local_y, u < v, write)
        top += piece.shape[1]


def transfer_band(files, layout, block, planes, local_y, x_fastest, write):
    """Reorder a contiguous band. Full blocks transfer many planes in one I/O."""
    depth, height, width = planes.shape
    t = layout.tile_size
    assert width == block.width and height > 0 and local_y % t == 0
    assert height % t == 0 or local_y + height == block.height
    f = files[block.disk]
    outputs = [f]
    if write and len(files) == 2 * layout.disks:
        outputs.append(files[block.disk + layout.disks])
    full = height == block.height
    length = block.stride if full else width * height
    rows = max(1, SLAB_BYTES // length) if full else 1
    if not x_fastest:
        # Keep a short run of neighboring X coordinates together for YZ.
        rows = min(rows, 16)
    for start in range(0, depth, rows):
        if not full or start == 0:
            for output in outputs:
                output.seek(block.offset + start * block.stride + local_y * width)
        slab = planes[start : start + rows]
        data = np.empty((len(slab), length), dtype=np.uint8)
        if write and length > width * height:
            data[:, width * height :] = 0
        if not write and f.readinto(data) != data.nbytes:
            raise OSError(f"Short read from {f.name}")
        copy_tiles(slab, data, t, x_fastest, write)
        if write:
            for output in outputs:
                if output.write(data) != data.nbytes:
                    raise OSError(f"Short write to {output.name}")


def copy_tiles(slab, data, t, x_fastest, write, columns=False):
    """Move between ZYX-order voxels and a sequence of raw image tiles."""
    _, height, width = slab.shape
    tile_height = height if columns else t
    for y in range(0, height, tile_height):
        h = min(height - y, tile_height)
        for x in range(0, width, t):
            w = min(width - x, t)
            offset = y * width + x * h
            raw = data[:, offset : offset + w * h]
            # Neuroglancer's raw tiles have x fastest, then y, then z.
            tile = (
                raw.reshape(-1, h, w)
                if x_fastest
                else raw.reshape(-1, w, h).transpose(0, 2, 1)
            )
            voxels = slab[:, y : y + h, x : x + w]
            if write:
                if not x_fastest:
                    # Gather adjacent X samples before transposing the tile.
                    # Walking a full cube in YZ order has very poor locality.
                    voxels = np.ascontiguousarray(voxels.transpose(2, 1, 0)).transpose(
                        2, 1, 0
                    )
                tile[:] = voxels
            else:
                voxels[:] = tile


def transfer_columns(files, index, level, view, origin, planes, write):
    """Transfer a tile-aligned piece of a full-width band, one seek per plane."""
    layout = index.layout
    u, v, n = AXES[layout.views[view]]
    height = layout.block_shape[1]
    t = layout.tile_size
    assert origin[u] % t == 0 and origin[v] % height == 0
    depth, total, width = planes.shape
    for top in range(0, total, height):
        by = (origin[v] + top) // height
        part = planes[:, top : top + height]
        length = width * part.shape[1]
        rows = max(1, SLAB_BYTES // length)
        if u > v:
            rows = min(rows, 16)
        for start in range(0, depth, rows):
            slab = part[start : start + rows]
            data = np.empty((len(slab), length), dtype=np.uint8)
            if write:
                copy_tiles(slab, data, t, u < v, True, columns=True)
            for i, record in enumerate(data):
                block = index.block(level, view, 0, by, origin[n] + start + i)
                assert block.height == part.shape[1]
                offset = block.offset + origin[u] * block.height
                if write:
                    for disk in range(block.disk, len(files), layout.disks):
                        f = files[disk]
                        f.seek(offset)
                        if f.write(record) != length:
                            raise OSError(f"Short write to {f.name}")
                else:
                    f = files[block.disk]
                    f.seek(offset)
                    if f.readinto(record) != length:
                        raise OSError(f"Short read from {f.name}")
            if not write:
                copy_tiles(slab, data, t, u < v, False, columns=True)


def cube_shape(size, origin, steps):
    return tuple(min(s, n - i) for n, i, s in zip(size, origin, steps))[::-1]


def child_cubes(origin, size, steps):
    for delta in product(*[(0, s // 2) for s in steps]):
        src = tuple(2 * (i + d) for i, d in zip(origin, delta))
        if all(i < n for i, n in zip(src, size)):
            yield delta, src


def cubes(source, files, index: Index, skip, paired):
    """Stream the first two scales together, saving one full-volume disk pass.

    Hold one output cube and one source cube at a time. On resumption, recover
    the already written children of a partially finished parent from the pack.
    Legacy checkpoints used level order and must finish in that order.
    """
    steps = work_shape(index.layout)

    def input_cube(origin):
        # TensorStore requires the requested interval itself to be in bounds.
        selection = tuple(
            slice(i, min(i + s, n))
            for i, n, s in zip(origin[::-1], source.shape, steps[::-1])
        )
        data = np.ascontiguousarray(source[selection])
        if (
            data.shape != cube_shape(index.layout.size, origin, steps)
            or data.dtype != np.uint8
        ):
            raise ValueError(f"Invalid source region at {origin}")
        return data

    paired = paired and len(index.sizes) > 1
    for level, size in enumerate(index.sizes):
        starts = [range(0, d, s) for d, s in zip(size, steps)]
        print(
            f"Level {level}, {size}, {math.prod(map(len, starts))} cubes",
            file=sys.stderr,
        )
        if paired and level == 0:
            continue
        for origin in product(*starts):
            if level == 0:
                if skip:
                    skip -= 1
                else:
                    yield level, origin, input_cube(origin)
                continue
            previous = index.sizes[level - 1]
            children = list(child_cubes(origin, previous, steps))
            emit_children = paired and level == 1
            count = 1 + (len(children) if emit_children else 0)
            if skip >= count:
                skip -= count
                continue
            parent = np.empty(cube_shape(size, origin, steps), dtype=np.uint8)
            for delta, src in children:
                if emit_children and not skip:
                    child = input_cube(src)
                    yield 0, src, child
                else:
                    if emit_children:
                        skip -= 1
                    child = np.empty(cube_shape(previous, src, steps), dtype=np.uint8)
                    transfer_cube(files, index, level - 1, 0, src, child, write=False)
                reduced = half(child)
                del child
                region = tuple(
                    slice(i, i + k) for i, k in zip(delta[::-1], reduced.shape)
                )
                parent[region] = reduced
                del reduced
            yield level, origin, parent
            del parent
    if skip:
        raise ValueError("Checkpoint exceeds the number of cubes in this layout")


def save_manifest(path: Path, manifest: dict):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(manifest, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    os.replace(tmp, path)
    sync_directory(path.parent)


def sync_directory(folder):
    if not hasattr(os, "O_DIRECTORY"):
        return
    fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def writer_lock(folder):
    """Release the lock automatically on interruption, including process death."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".pack.lock").open("a+b") as lock:
        if os.name == "posix":
            import fcntl

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise RuntimeError(f"Another packer is writing {folder}") from e
        elif os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        yield


def check_drives(directories, lengths, *, require_hdd=False):
    """Match a pack's stripe order to mounted filesystems before writing."""
    devices = []
    by_device = {}
    for directory, count in zip(directories, lengths, strict=True):
        if not directory.is_dir():
            raise NotADirectoryError(directory)
        device = directory.stat().st_dev
        devices.append(device)
        _, total, maximum = by_device.get(device, (directory, 0, 0))
        by_device[device] = (directory, total + count, max(maximum, count))
    info = topology(devices)
    independent = independent_rotating(info, len(devices))
    if require_hdd and not independent:
        raise SystemExit(
            "Expected independent rotating devices for every stripe and copy"
        )
    remaining = []
    for directory, total, maximum in by_device.values():
        check_file_offset(directory, maximum)
        free = shutil.disk_usage(directory).free
        if total > free:
            raise OSError(
                errno.ENOSPC, f"Need {total:,} bytes, only {free:,} free on {directory}"
            )
        remaining.append(free - total)
    return dict(
        filesystem_devices=len(by_device),
        topology=info,
        independent_hdds_reported=independent,
        minimum_free_bytes_after_pack=min(remaining),
    )


def check_space(paths, lengths):
    check_drives([path.parent for path in paths], lengths)


def reserve(f, length):
    # Allocate extents once, before the interleaved writes. A single block
    # should not be scattered across the disk by sparse-file allocation.
    if hasattr(os, "posix_fallocate"):
        try:
            os.posix_fallocate(f.fileno(), 0, length)
            return
        except OSError as e:
            if e.errno not in (errno.ENOSYS, errno.EOPNOTSUPP):
                raise
    f.truncate(length)


def pack(
    source,
    folder: Path,
    layout: Layout,
    *,
    drives: list[Path] | None = None,
    mirror_drives: list[Path] | None = None,
    require_hdd=False,
    resume=False,
    source_id=None,
    checkpoint_bytes=8 << 30,
):
    """Pack a uint8 ZYX sliceable array. Use a new output directory for each dataset."""
    if tuple(source.shape) != tuple(layout.size[::-1]) or source.dtype != np.uint8:
        raise ValueError("Expected a uint8 array with the specified ZYX shape")
    with writer_lock(folder):
        return _pack(
            source,
            folder,
            layout,
            drives,
            mirror_drives,
            require_hdd,
            resume,
            source_id,
            checkpoint_bytes,
        )


def _pack(
    source,
    folder,
    layout,
    drives,
    mirror_drives,
    require_hdd,
    resume,
    source_id,
    checkpoint_bytes,
):
    index = Index(layout)
    partial = folder / "partial.json"
    complete = folder / "manifest.json"
    if complete.exists():
        raise FileExistsError(f"Already packed: {folder}")
    if resume:
        manifest, _ = load_manifest(folder, partial.name)
        if manifest.get("source_id") != source_id:
            raise ValueError("Cannot resume with a different or modified source")
        for key, directories in (("files", drives), ("mirrors", mirror_drives)):
            if directories is not None and [
                p.resolve(strict=True) for p in directories
            ] != [(folder / name).resolve().parent for name in manifest.get(key, [])]:
                raise ValueError("Cannot change drive order when resuming")
        if manifest["layout"] != json.loads(json.dumps(asdict(layout))):
            raise ValueError("Cannot change the layout of an interrupted run")
        if require_hdd:
            # The original files may already occupy all the required space.
            paths = manifest["files"] + manifest.get("mirrors", [])
            check_drives(
                [(folder / name).parent for name in paths],
                [0] * len(paths),
                require_hdd=True,
            )
    else:
        for directories in (drives, mirror_drives):
            if directories is not None and len(directories) != layout.disks:
                raise ValueError(
                    f"Expected {layout.disks} independent mount directories per copy"
                )
        if partial.exists():
            raise FileExistsError(
                f"Interrupted pack. Use --resume with the same source: {folder}"
            )
        dataset_id = secrets.token_hex(12)
        paths = []
        for i in range(layout.disks):
            name = f"ng-{dataset_id}-{i:03d}.pack"
            if drives is not None:
                root = drives[i].resolve(strict=True)
                paths.append(str(root / name))
            else:
                paths.append(name)
        manifest = {
            "format": FORMAT,
            "id": dataset_id,
            "layout": asdict(layout),
            "files": paths,
            "completed_cubes": 0,
            "paired": True,
            "allocated": False,
            "source_id": source_id,
        }
        if mirror_drives is not None:
            manifest["mirrors"] = [
                str(p.resolve(strict=True) / f"ng-{dataset_id}-{i:03d}-mirror.pack")
                for i, p in enumerate(mirror_drives)
            ]
        check_drives(
            [(folder / name).parent for name in paths + manifest.get("mirrors", [])],
            index.lengths * (2 if mirror_drives else 1),
            require_hdd=require_hdd,
        )
        save_manifest(partial, manifest)

    with ExitStack() as stack:
        files = []
        paths = manifest["files"] + manifest.get("mirrors", [])
        for i, path in enumerate(paths):
            disk = i % layout.disks
            target = folder / path
            allocating = not manifest.get("allocated", True)
            create = allocating and not (resume and target.exists())
            f = stack.enter_context(
                target.open("x+b" if create else "r+b", buffering=0)
            )
            if not allocating:
                check_file(f, manifest, index, disk)
            else:
                expected = header(manifest, disk)
                if create:
                    if f.write(expected) != len(expected):
                        raise OSError(f"Short header write at {target}")
                    os.fsync(f.fileno())
                    sync_directory(target.parent)
                elif f.read(ALIGNMENT) != expected:
                    raise ValueError(f"Unexpected file at {target}")
                reserve(f, index.lengths[disk])
            files.append(f)

        def checkpoint():
            # Never record progress past data that is durable on every drive.
            for f in files:
                os.fsync(f.fileno())
            save_manifest(partial, manifest)

        if not manifest.get("allocated", True):
            manifest["allocated"] = True
            checkpoint()
        count = manifest["completed_cubes"]
        pending = 0
        views = range(len(layout.views))
        writers = stack.enter_context(ThreadPoolExecutor(max_workers=len(views)))
        for level, origin, cube in cubes(
            source, files, index, count, manifest.get("paired", False)
        ):
            # Each orientation owns different files. Finish all writes before
            # advancing the checkpoint or reading back a lower-resolution level.
            if len(views) > 1 and cube.nbytes >= 8 << 20:
                writes = [
                    writers.submit(
                        transfer_cube,
                        files,
                        index,
                        level,
                        view,
                        origin,
                        cube,
                        write=True,
                    )
                    for view in views
                ]
                for work in writes:
                    work.result()
            else:
                for view in views:
                    transfer_cube(files, index, level, view, origin, cube, write=True)
            pending += cube.nbytes * len(layout.views) * (len(files) // layout.disks)
            del cube
            count += 1
            manifest["completed_cubes"] = count
            if pending >= checkpoint_bytes:
                checkpoint()
                pending = 0
                print(f"Wrote {count} cubes", file=sys.stderr)
        checkpoint()
    # Do not include the source path in the published metadata.
    manifest.pop("source_id", None)
    manifest.pop("paired", None)
    save_manifest(complete, manifest)
    partial.unlink()
    sync_directory(folder)
    return manifest
