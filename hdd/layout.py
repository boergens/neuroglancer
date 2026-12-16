# SPDX-License-Identifier: Apache-2.0
"""Address a tile arithmetically. No index or per-tile file opens on a jump.

Disk coordinates and the public API use XYZ. NumPy arrays use ZYX.
Each view has an independent rectangular grid of spindles. Within a plane,
neighboring blocks cycle through that grid. Within each block, consecutive
planes are adjacent and a single plane contains a row-major array of tiles.
Full-width bands use column-major tiles and rotate drives across both the
normal axis and the vertical axis. A window can seek into a band anywhere.
"""

from dataclasses import dataclass
from functools import cached_property
from math import ceil
from typing import NamedTuple

ALIGNMENT = 4096
FORMAT = "neuroglancer-hdd-v1"
# Bound the payload of an in-flight view. Allow an entire 8K section of
# 256² tiles, including the extra tiles needed at a scale transition.
MAX_PENDING = 2048
MAX_PAYLOAD = 128 << 20
MAX_BAND_READ = 64 << 20
# Horizontal, vertical, normal axes of Neuroglancer's orthogonal panels.
AXES = {"xy": (0, 1, 2), "xz": (0, 2, 1), "yz": (2, 1, 0)}
XYZ = tuple[int, int, int]


def align(size: int) -> int:
    return (size + ALIGNMENT - 1) // ALIGNMENT * ALIGNMENT


class Block(NamedTuple):
    disk: int
    offset: int
    width: int
    height: int

    @property
    def stride(self):
        return align(self.width * self.height)


class Tile(NamedTuple):
    block: Block
    start: int
    length: int


@dataclass(frozen=True)
class Stripe:
    """One scale of one view on one spindle.

    Only the last block in a row or column can be short. This lets us
    compute the prefix sum of the padded sizes in constant time.
    """

    base: int
    width: int
    height: int
    depth: int
    block_width: int
    block_height: int

    def row_bytes(self, h: int) -> int:
        full, tail = divmod(self.width, self.block_width)
        return full * align(self.block_width * h) + align(tail * h)

    @cached_property
    def row_stride(self) -> int:
        return self.row_bytes(self.block_height)

    @property
    def end(self) -> int:
        full, tail = divmod(self.height, self.block_height)
        return self.base + self.depth * (full * self.row_stride + self.row_bytes(tail))

    def block(self, disk: int, col: int, row: int, plane: int) -> Block:
        w, h = self.block_width, self.block_height
        width = min(w, self.width - col * w)
        height = min(h, self.height - row * h)
        before = row * self.row_stride + col * align(w * height)
        offset = self.base + before * self.depth + plane * align(width * height)
        return Block(disk, offset, width, height)


def stripe_width(size: int, side: int, n: int, index: int) -> int:
    groups, tail = divmod(size, side * n)
    return groups * side + min(side, max(0, tail - side * index))


@dataclass(frozen=True)
class BandStripe:
    """A single scale on one drive. Row j of plane k uses (k - j) mod D.

    Store all planes belonging to the same band row and drive together.
    Every row contributes depth // D records per drive, with one extra
    for residues (j + drive) mod D below depth % D.
    """

    base: int
    width: int
    height: int
    depth: int
    side: int
    drives: int
    drive: int

    def before(self, rows: int) -> int:
        q, r = divmod(self.depth, self.drives)
        cycles, tail = divmod(rows + self.drive, self.drives)
        return rows * q + cycles * r + min(r, tail) - min(r, self.drive)

    @property
    def end(self) -> int:
        rows, tail = divmod(self.height, self.side)
        full = self.before(rows)
        extra = self.before(rows + 1) - full
        return (
            self.base
            + full * align(self.width * self.side)
            + extra * align(self.width * tail)
        )

    def block(self, disk: int, col: int, row: int, plane: int) -> Block:
        height = min(self.side, self.height - row * self.side)
        start = self.base + self.before(row) * align(self.width * self.side)
        start += (plane // self.drives) * align(self.width * height)
        return Block(disk, start, self.width, height)


@dataclass(frozen=True)
class Layout:
    size: XYZ
    grid: tuple[int, int] = (4, 3)
    block_size: int | tuple[int | str, int] = 1024
    tile_size: int = 256
    views: tuple[str, ...] = tuple(AXES)
    voxel_nm: float = 20

    def __post_init__(self):
        if len(self.size) != 3 or not all(
            type(n) is int and 0 < n <= 2**24 for n in self.size
        ):
            raise ValueError("Expected three positive dimensions up to 2^24 voxels")
        if isinstance(self.block_size, list):
            object.__setattr__(self, "block_size", tuple(self.block_size))
        limits = (1, 4096) if self.bands else (64, 64)
        if len(self.grid) != 2 or not all(
            type(n) is int and 0 < n <= limit for n, limit in zip(self.grid, limits)
        ):
            raise ValueError(
                "Use 1xN (1 to 4096 drives) for bands, or up to 64x64 for blocks"
            )
        if (
            not self.views
            or len(set(self.views)) != len(self.views)
            or any(v not in AXES for v in self.views)
        ):
            raise ValueError("Expected a nonempty subset of xy,xz,yz")
        if not (0 < self.voxel_nm < float("inf")):
            raise ValueError("Expected positive, finite voxel spacing")
        if not (
            (type(self.block_size) is int or isinstance(self.block_size, tuple))
            and len(self.block_shape) == 2
            and type(self.tile_size) is int
            and self.tile_size > 1
            and all(
                type(d) is int
                and self.tile_size <= d <= 2048
                and d % self.tile_size == 0
                and d % 2 == 0
                for d in (self.block_shape[1:] if self.bands else self.block_shape)
            )
        ):
            raise ValueError(
                "Each block side must be even, <=2048 and divisible by tile side >1"
            )

    @property
    def bands(self) -> bool:
        return (
            isinstance(self.block_size, tuple)
            and len(self.block_size) == 2
            and self.block_size[0] == "full"
        )

    @property
    def block_shape(self):
        if self.bands:
            # One horizontal block for every legal volume width.
            return 2**24, self.block_size[1]
        if isinstance(self.block_size, tuple):
            return self.block_size
        return self.block_size, self.block_size

    @property
    def max_block_bytes(self):
        w, h = self.block_shape
        if self.bands:
            # Only a window into the band is read. This covers a 16K-wide
            # panel at the largest supported band height near a scale change.
            return min(MAX_BAND_READ, align(max(self.size) * h))
        return align(w * h)

    @property
    def disks_per_view(self) -> int:
        return self.grid[0] * self.grid[1]

    @property
    def disks(self) -> int:
        return self.disks_per_view * len(self.views)

    @property
    def tile_height(self):
        return self.block_shape[1] if self.bands else self.tile_size

    @property
    def batch_limit(self):
        return min(MAX_PENDING, MAX_PAYLOAD // (self.tile_size * self.tile_height))

    def levels(self):
        size = self.size
        while True:
            yield size
            if max(size) <= self.tile_size:
                return
            size = tuple((n + 1) // 2 for n in size)

    def chunk_shape(self, view: str) -> XYZ:
        u, v, n = AXES[view]
        shape = [1, 1, 1]
        shape[u], shape[v] = self.tile_size, self.tile_height
        return tuple(shape)

    def info(self) -> dict:
        return {
            "@type": "neuroglancer_multiscale_volume",
            "type": "image",
            "data_type": "uint8",
            "num_channels": 1,
            "scales": [
                {
                    "key": str(level),
                    "encoding": "raw",
                    "resolution": [self.voxel_nm * (1 << level)] * 3,
                    "size": size,
                    "chunk_sizes": [self.chunk_shape(v) for v in self.views],
                }
                for level, size in enumerate(self.levels())
            ],
        }


class Index:
    """The in-memory table is O(number of spindles × pyramid depth)."""

    def __init__(self, layout: Layout):
        self.layout = layout
        self.bands = layout.bands
        self.sizes = list(layout.levels())
        self.stripes: list[list[Stripe | BandStripe]] = []
        self.lengths = [ALIGNMENT] * layout.disks  # one header per file
        nx, ny = layout.grid
        w, h = layout.block_shape
        self._tile_geometry = w, h, layout.tile_size, layout.tile_height
        for size in self.sizes:
            stripes = []
            for view in layout.views:
                u, v, n = AXES[view]
                for y in range(ny):
                    for x in range(nx):
                        disk = len(stripes)
                        if layout.bands:
                            stripe = BandStripe(
                                self.lengths[disk], size[u], size[v], size[n], h, ny, y
                            )
                        else:
                            stripe = Stripe(
                                self.lengths[disk],
                                stripe_width(size[u], w, nx, x),
                                stripe_width(size[v], h, ny, y),
                                size[n],
                                w,
                                h,
                            )
                        self.lengths[disk] = stripe.end
                        stripes.append(stripe)
            self.stripes.append(stripes)

    def block(self, level: int, view_index: int, bx: int, by: int, plane: int) -> Block:
        nx, ny = self.layout.grid
        if self.bands:
            col, row = 0, by
            disk = view_index * ny + (plane - by) % ny
        else:
            col, x = divmod(bx, nx)
            row, y = divmod(by, ny)
            disk = view_index * nx * ny + y * nx + x
        return self.stripes[level][disk].block(disk, col, row, plane)

    def tile(self, level: int, view_index: int, position: XYZ, lookup=None) -> Tile:
        """Resolve a validated chunk grid position to a bounded byte span."""
        if not 0 <= level < len(self.sizes) or not 0 <= view_index < len(
            self.layout.views
        ):
            raise ValueError("Unknown scale or view")
        u, v, n = AXES[self.layout.views[view_index]]
        bw, bh, t, th = self._tile_geometry
        x, y, z = position[u] * t, position[v] * th, position[n]
        size = self.sizes[level]
        if not (0 <= x < size[u] and 0 <= y < size[v] and 0 <= z < size[n]):
            raise ValueError("Outside the volume")
        bx, tx = divmod(x, bw)
        by, ty = divmod(y, bh)
        block = (lookup or self.block)(level, view_index, bx, by, z)
        w, h = min(t, block.width - tx), min(th, block.height - ty)
        return Tile(block, ty * block.width + tx * h, w * h)

    def bounds(self, panel_width: int, panel_height: int) -> dict:
        """Worst-case counts at any scale for isotropic data, default render target."""
        if min(panel_width, panel_height) <= 0:
            raise ValueError("Expected positive panel dimensions")
        bw, bh = self.layout.block_shape
        # Neuroglancer rounds to nearest voxel size with a 1.1 margin.
        width = ceil(panel_width * 1.5 / 1.1)
        height = ceil(panel_height * 1.5 / 1.1)
        nx, ny = self.layout.grid
        loads = []
        tile = self.layout.tile_size
        for view in self.layout.views:
            u, v, _ = AXES[view]
            w, h = self.layout.size[u], self.layout.size[v]
            x = min(ceil(w / bw), ceil(width / bw) + 1)
            y = min(ceil(h / bh), ceil(height / bh) + 1)
            tile_rows = min(ceil(h / tile), ceil(height / tile) + 1)
            block_width = min(bw, w)
            # Mirror the aligned tile-row span bound used in spindle_plan.ts.
            max_read = min(
                align(block_width * min(bh, h)),
                align(block_width * tile_rows * tile + ALIGNMENT - 1),
            )
            if self.layout.bands:
                columns = min(ceil(w / tile), ceil(width / tile) + 1)
                max_read = min(
                    align(w * min(h, bh)),
                    align(columns * tile * min(h, bh) + ALIGNMENT - 1),
                )
            loads.append(
                (
                    x * y,
                    ceil(x / nx) * ceil(y / ny),
                    max_read,
                )
            )
        return {
            "max_blocks_per_panel": max(v[0] for v in loads),
            "max_reads_per_disk": max(v[1] for v in loads),
            "max_bytes_per_read": max(v[2] for v in loads),
        }
