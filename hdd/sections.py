# SPDX-License-Identifier: Apache-2.0
"""Map an orthogonal Neuroglancer camera to rectangular, aligned reads."""

import math
from dataclasses import dataclass
from typing import NamedTuple

from .layout import ALIGNMENT, AXES, Block, Index, Layout, align


@dataclass(frozen=True)
class Camera:
    position: tuple[float, float, float]
    zoom: float
    views: tuple[str, ...]

    @classmethod
    def parse(cls, state, layout: Layout):
        if not isinstance(state, dict):
            raise ValueError("Expected a camera object")
        position, zoom, views = (state.get(k) for k in ("position", "zoom", "views"))
        if (
            not isinstance(position, (list, tuple))
            or len(position) != 3
            or not all(
                type(v) in (int, float) and 0 <= v < n
                for v, n in zip(position, layout.size)
            )
        ):
            raise ValueError("Choose XYZ coordinates inside the volume")
        if type(zoom) not in (int, float) or not (2**-24 <= zoom <= 2**24):
            raise ValueError("Zoom must be between 2⁻²⁴ and 2²⁴ voxels per pixel")
        if (
            not isinstance(views, (list, tuple))
            or not 1 <= len(views) <= 3
            or any(v not in layout.views for v in views)
            or len(set(views)) != len(views)
        ):
            raise ValueError("Select one or more packed views")
        return cls(tuple(position), zoom, tuple(views))

    def level(self, index: Index):
        # filterVisibleSources uses a 10% margin and picks the closer
        # resolution, preferring the coarser level at an exact tie.
        level = 0
        while level + 1 < len(index.sizes) and self.zoom * 1.1 >= 1.5 * (1 << level):
            level += 1
        return level


class Panel(NamedTuple):
    view: str
    left: int
    top: int
    width: int
    height: int

    @property
    def direction(self):
        # Neuroglancer's default YZ panel has Z increasing to the left.
        return -1 if self.view == "yz" else 1

    def contains(self, x, y):
        return (
            self.left <= x < self.left + self.width
            and self.top <= y < self.top + self.height
        )


def panels(views, width, height):
    if len(views) == 1:
        return [Panel(views[0], 0, 0, width, height)]
    w = width // 2
    if len(views) == 2:
        return [
            Panel(views[0], 0, 0, w, height),
            Panel(views[1], w, 0, width - w, height),
        ]
    h = height // 2
    return [
        Panel("xy", 0, 0, w, h),
        Panel("xz", w, 0, width - w, h),
        Panel("yz", w, h, width - w, height - h),
    ]


class Region(NamedTuple):
    panel: Panel
    block: Block
    start: int
    count: int
    center: tuple[float, float]
    clip: tuple[float, float]
    step: float


def visible_regions(index: Index, camera: Camera, width: int, height: int):
    """Enumerate one read per visible block, including partial tiles at edges."""
    level = camera.level(index)
    scale = 1 << level
    step = camera.zoom / scale
    layout = index.layout
    side, tile = layout.block_size, layout.tile_size
    for panel in panels(camera.views, width, height):
        u, v, n = AXES[panel.view]

        def axis(dim, pixels):
            center = camera.position[dim] / scale
            radius = step * (pixels - 1) * 0.5
            low = max(0, math.floor(center - radius))
            high = min(index.sizes[level][dim] - 1, math.floor(center + radius))
            return center, low, high

        cx, x0, x1 = axis(u, panel.width)
        cy, y0, y1 = axis(v, panel.height)
        plane = math.floor(camera.position[n] / scale)
        view = layout.views.index(panel.view)
        for by in range(y0 // side, y1 // side + 1):
            y = by * side
            for bx in range(x0 // side, x1 // side + 1):
                x = bx * side
                block = index.block(level, view, bx, by, plane)

                # The first and last requested tiles delimit a contiguous
                # interval in the pack. Intervening padding is inexpensive.
                def tile_range(tx, ty):
                    tx = (tx - x) // tile * tile
                    ty = (ty - y) // tile * tile
                    w, h = min(tile, block.width - tx), min(tile, block.height - ty)
                    start = ty * block.width + tx * h
                    return start, start + w * h

                lo = tile_range(max(x, x0), max(y, y0))[0]
                hi = tile_range(
                    min(x + block.width - 1, x1), min(y + block.height - 1, y1)
                )[1]
                start = lo // ALIGNMENT * ALIGNMENT
                yield Region(
                    panel,
                    block,
                    start,
                    align(hi) - start,
                    (cx - x, cy - y),
                    (
                        min(block.width, layout.size[u] / scale - x),
                        min(block.height, layout.size[v] / scale - y),
                    ),
                    step,
                )
