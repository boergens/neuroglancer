# SPDX-License-Identifier: Apache-2.0
"""Read back samples from every scale, orientation and copy of an hdd demo pack.

Run with PYTHONPATH=. python tests/hdd/verify_demo.py PATH [PATH ...].
The reference image is independent of the packer's conversion and reduction code.
"""

import argparse
import json
import mmap
import os
import random
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from hdd.layout import ALIGNMENT, align
from hdd.pack import check_file, load_manifest


def addresses(points, size, period):
    # Each axis is periodic apart from the very last voxel, which may be a
    # replicated edge. Keep an extra slot for it when it falls past one period.
    return np.where(points == size - 1, min(period, size - 1), points % period)


def samples(size, period):
    result = np.arange(min(size, period))
    return np.append(result, size - 1) if size > period else result


def reference(sizes):
    """One period and the edges, independent of total dataset size."""
    period = 256
    size = sizes[0]
    x, y, z = (samples(n, period) for n in size)
    data = (((7 * x) ^ (11 * y[:, None])) + 13 * z[:, None, None]).astype(np.uint8)
    yield data, period
    for smaller in sizes[1:]:
        child_period = max(1, period // 2)
        axes = []
        for n, length in zip(size, smaller):
            positions = samples(length, child_period)
            pairs = np.minimum(positions[:, None] * 2 + [0, 1], n - 1)
            axes.append(addresses(pairs.ravel(), n, period))
        pairs = data[np.ix_(*axes[::-1])]
        new_shape = tuple(k for n in pairs.shape for k in (n // 2, 2))
        sums = pairs.reshape(new_shape).sum(axis=(1, 3, 5), dtype=np.uint16)
        data = ((sums + 4) // 8).astype(np.uint8)
        period, size = child_period, smaller
        yield data, period


def verify(folder, count, seed, direct):
    manifest, index = load_manifest(folder)
    layout = index.layout
    rng = random.Random(seed)
    total = checks = 0
    flags = os.O_RDONLY | (os.O_DIRECT if direct else 0)
    with ExitStack() as stack:
        files = []
        for key in ("files", "mirrors"):
            if key not in manifest:
                continue
            handles = []
            for disk, name in enumerate(manifest[key]):
                path = folder / name
                with path.open("rb") as f:
                    check_file(f, manifest, index, disk)
                handle = os.open(path, flags)
                stack.callback(os.close, handle)
                handles.append(handle)
            files.append(handles)
        capacity = align(layout.tile_size * layout.tile_height + ALIGNMENT - 1)
        buf = stack.enter_context(mmap.mmap(-1, capacity))
        for level, (data, period) in enumerate(reference(index.sizes)):
            size = index.sizes[level]
            for v, view in enumerate(layout.views):
                shape = layout.chunk_shape(view)
                last = tuple((n - 1) // step for n, step in zip(size, shape))
                for i in range(count):
                    if i == 0:
                        position = (0, 0, 0)
                    elif i == 1:
                        position = last
                    else:
                        position = tuple(rng.randrange(a + 1) for a in last)
                    tile = index.tile(level, v, position)
                    axes = [
                        addresses(np.arange(k * d, min(k * d + d, n)), n, period)
                        for k, d, n in zip(position, shape, size)
                    ]
                    expected = data[np.ix_(*axes[::-1])].tobytes()
                    offset = tile.block.offset + tile.start
                    skip = offset % ALIGNMENT
                    length = align(skip + tile.length)
                    for handles in files:
                        with memoryview(buf)[:length] as dst:
                            got = os.preadv(
                                handles[tile.block.disk], [dst], offset - skip
                            )
                        if got != length or buf[skip : skip + tile.length] != expected:
                            raise ValueError(
                                f"Incorrect demo tile at level {level}, {view}, {position}, "
                                f"spindle {tile.block.disk}, offset {offset}"
                            )
                        total += len(expected)
                        checks += 1
    return dict(
        size=layout.size,
        block=layout.block_size,
        tile=layout.tile_size,
        views=layout.views,
        grid=layout.grid,
        levels=len(index.sizes),
        copies=len(files),
        pack_bytes=sum(index.lengths) * len(files),
        sampled_tiles=checks,
        verified_bytes=total,
        direct=direct,
        seed=seed,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument(
        "--count", type=int, default=128, help="Tiles per scale and view"
    )
    parser.add_argument("--seed", type=int, default=4717)
    parser.add_argument("--direct", action="store_true", help="Linux O_DIRECT")
    args = parser.parse_args()
    if args.count < 2:
        parser.error("Choose at least two tiles to include both edges")
    if args.direct and not hasattr(os, "O_DIRECT"):
        parser.error("This system does not support O_DIRECT")
    print(
        json.dumps(
            [verify(p, args.count, args.seed, args.direct) for p in args.folders],
            indent=2,
        )
    )
