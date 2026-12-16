# SPDX-License-Identifier: Apache-2.0
"""Address a tile arithmetically. No index or per-tile file opens on a jump.

Disk coordinates and the public API use XYZ. NumPy arrays use ZYX.
Each view has an independent rectangular grid of spindles. Within a plane,
neighboring blocks cycle through that grid. Within each block, consecutive
planes are adjacent and a single plane contains a row-major array of tiles.
"""

from dataclasses import dataclass
from math import ceil
from typing import NamedTuple

ALIGNMENT = 4096
FORMAT = "neuroglancer-hdd-v1"
# Bound the payload of an in-flight view. Allow an entire 8K section of
# 256² tiles, including the extra tiles needed at a scale transition.
MAX_PENDING = 2048
MAX_PAYLOAD = 128 << 20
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

    @property
    def end(self) -> int:
        full, tail = divmod(self.height, self.block_height)
        return self.base + self.depth * (
            full * self.row_bytes(self.block_height) + self.row_bytes(tail)
        )

    def block(self, disk: int, col: int, row: int, plane: int) -> Block:
        w, h = self.block_width, self.block_height
        width = min(w, self.width - col * w)
        height = min(h, self.height - row * h)
        before = row * self.row_bytes(h) + col * align(w * height)
        offset = self.base + before * self.depth + plane * align(width * height)
        return Block(disk, offset, width, height)


def stripe_width(size: int, side: int, n: int, index: int) -> int:
    groups, tail = divmod(size, side * n)
    return groups * side + min(side, max(0, tail - side * index))


@dataclass(frozen=True)
class Layout:
    size: XYZ
    grid: tuple[int, int] = (4, 3)
    block_size: int | tuple[int, int] = 1024
    tile_size: int = 256
    views: tuple[str, ...] = tuple(AXES)
    voxel_nm: float = 20

    def __post_init__(self):
        if len(self.size) != 3 or not all(
            type(n) is int and 0 < n <= 2**24 for n in self.size
        ):
            raise ValueError("Expected three positive dimensions up to 2^24 voxels")
        if len(self.grid) != 2 or not all(
            type(n) is int and 0 < n <= 64 for n in self.grid
        ):
            raise ValueError("Expected two grid dimensions from 1 to 64")
        if (
            not self.views
            or len(set(self.views)) != len(self.views)
            or any(v not in AXES for v in self.views)
        ):
            raise ValueError("Expected a nonempty subset of xy,xz,yz")
        if not (0 < self.voxel_nm < float("inf")):
            raise ValueError("Expected positive, finite voxel spacing")
        if isinstance(self.block_size, list):
            object.__setattr__(self, "block_size", tuple(self.block_size))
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
                for d in self.block_shape
            )
        ):
            raise ValueError(
                "Each block side must be even, <=2048 and divisible by tile side >1"
            )

    @property
    def block_shape(self):
        if isinstance(self.block_size, tuple):
            return self.block_size
        return self.block_size, self.block_size

    @property
    def max_block_bytes(self):
        w, h = self.block_shape
        return align(w * h)

    @property
    def disks_per_view(self) -> int:
        return self.grid[0] * self.grid[1]

    @property
    def disks(self) -> int:
        return self.disks_per_view * len(self.views)

    @property
    def batch_limit(self):
        return min(MAX_PENDING, MAX_PAYLOAD // self.tile_size**2)

    def levels(self):
        size = self.size
        while True:
            yield size
            if max(size) <= self.tile_size:
                return
            size = tuple((n + 1) // 2 for n in size)

    def chunk_shape(self, view: str) -> XYZ:
        normal = AXES[view][2]
        return tuple(1 if i == normal else self.tile_size for i in range(3))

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
        self.sizes = list(layout.levels())
        self.stripes: list[list[Stripe]] = []
        self.lengths = [ALIGNMENT] * layout.disks  # one header per file
        nx, ny = layout.grid
        w, h = layout.block_shape
        for size in self.sizes:
            stripes = []
            for view in layout.views:
                u, v, n = AXES[view]
                for y in range(ny):
                    for x in range(nx):
                        disk = len(stripes)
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
        col, x = divmod(bx, nx)
        row, y = divmod(by, ny)
        disk = view_index * nx * ny + y * nx + x
        return self.stripes[level][disk].block(disk, col, row, plane)

    def tile(self, level: int, view_index: int, position: XYZ) -> Tile:
        """Resolve a validated chunk grid position to a bounded byte span."""
        if not 0 <= level < len(self.sizes) or not 0 <= view_index < len(
            self.layout.views
        ):
            raise ValueError("Unknown scale or view")
        u, v, n = AXES[self.layout.views[view_index]]
        bw, bh = self.layout.block_shape
        t = self.layout.tile_size
        x, y, z = position[u] * t, position[v] * t, position[n]
        size = self.sizes[level]
        if not (0 <= x < size[u] and 0 <= y < size[v] and 0 <= z < size[n]):
            raise ValueError("Outside the volume")
        bx, tx = divmod(x, bw)
        by, ty = divmod(y, bh)
        block = self.block(level, view_index, bx, by, z)
        w, h = min(t, block.width - tx), min(t, block.height - ty)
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
