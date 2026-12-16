# SPDX-License-Identifier: Apache-2.0
"""Map an orthogonal Neuroglancer camera to rectangular, aligned reads."""

import math
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np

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


def sample_axis(center, delta, zoom, extent):
    """Represent a subpixel extent at the positive central pixel if needed."""
    if delta == 0.5 and center - zoom / 2 < 0 and center + zoom / 2 >= extent:
        return center
    return center + delta * zoom


def pick_position(camera: Camera, panel: Panel, x, y, size):
    """Center the voxel sampled by a top-left-origin framebuffer pixel."""
    if not panel.contains(x, y):
        return None
    position = list(camera.position)
    u, v, _ = AXES[panel.view]
    dx = (math.floor(x) - panel.left - (panel.width - 1) / 2) * panel.direction
    dy = math.floor(y) - panel.top - (panel.height - 1) / 2
    for axis, delta in ((u, dx), (v, dy)):
        sampled = sample_axis(position[axis], delta, camera.zoom, size[axis])
        if not 0 <= sampled < size[axis]:
            return None
        position[axis] = math.floor(sampled) + 0.5
    return tuple(position)


class Region(NamedTuple):
    panel: Panel
    block: Block
    start: int
    count: int
    axis_row: int
    scissor: tuple[int, int, int, int]


def axis_blocks(n, center, pixels, zoom, scale, side, origin, flip, addresses):
    """Split a monotonic screen axis at the exact pixel centers crossing a block.

    Use double precision for both disk selection and texel addresses. A float
    shader computing the coordinate separately on either side of a block
    boundary can otherwise lose several columns at very high magnification.
    """
    pos = (np.arange(pixels, dtype=np.float64) - (pixels - 1) / 2) * zoom
    pos += center
    lo, hi = np.searchsorted(pos, (0, n)).tolist()
    if hi <= lo:
        # An even-size panel has no pixel at its exact center. At extreme
        # zoom-out, two neighboring samples can straddle the entire image.
        # Give the voxel under the camera one pixel along this axis.
        if not pixels or not 0 <= center < n:
            return []
        lo = pixels // 2
        hi = lo + 1
        pos[lo] = center
    indices = np.floor(pos[lo:hi] / scale).astype(np.int32)
    first = int(indices[0]) // side
    last = int(indices[-1]) // side
    edges = np.arange(first, last + 2, dtype=np.int32) * side
    offsets = np.searchsorted(indices, edges).tolist()
    if addresses is not None:
        addr = addresses[origin : origin + pixels]
        if flip:
            addr = addr[::-1]
        np.remainder(indices, side, out=addr[lo:hi])

    ranges = []
    for block, a, b in zip(range(first, last + 1), offsets, offsets[1:]):
        if a < b:
            start = pixels - lo - b if flip else lo + a
            ranges.append(
                (
                    block,
                    int(indices[a]) % side,
                    int(indices[b - 1]) % side,
                    origin + start,
                    b - a,
                )
            )
    return ranges


def visible_regions(
    index: Index, camera: Camera, width: int, height: int, addresses=None
):
    """Enumerate one aligned read and one exact screen rectangle per visible block."""
    level = camera.level(index)
    scale = 1 << level
    layout = index.layout
    bw, bh = layout.block_shape
    tile = layout.tile_size
    single_tile = bw == bh == tile
    for i, panel in enumerate(panels(camera.views, width, height)):
        u, v, n = AXES[panel.view]

        def axis(dim, pixels, origin, flip, row):
            return axis_blocks(
                layout.size[dim],
                camera.position[dim],
                pixels,
                camera.zoom,
                scale,
                bw if dim == u else bh,
                origin,
                flip,
                None if addresses is None else addresses[row],
            )

        bottom = height - panel.top - panel.height
        xs = axis(u, panel.width, panel.left, panel.direction < 0, 2 * i)
        ys = axis(v, panel.height, bottom, True, 2 * i + 1)
        plane = math.floor(camera.position[n] / scale)
        view = layout.views.index(panel.view)
        for by, y0, y1, y, h in ys:
            for bx, x0, x1, x, w in xs:
                block = index.block(level, view, bx, by, plane)
                if single_tile:
                    # The whole record is needed. Avoid resolving the same
                    # tile twice on layouts with hundreds of small blocks.
                    yield Region(panel, block, 0, block.stride, 2 * i, (x, y, w, h))
                    continue

                # Include all the intervening tiles in one continuous read.
                def tile_range(tx, ty):
                    if index.bands:
                        # The first and last columns can be cropped to the
                        # actual texels displayed, down to the alignment limit.
                        col = tx // tile * tile
                        tw = min(tile, block.width - col)
                        address = (
                            col * block.height + ty * tw + tx - col
                            if u < v
                            else tx * block.height + ty
                        )
                        return address, address + 1
                    tx = tx // tile * tile
                    ty = ty // tile * tile
                    tw, th = min(tile, block.width - tx), min(tile, block.height - ty)
                    start = ty * block.width + tx * th
                    return start, start + tw * th

                lo = tile_range(x0, y0)[0]
                hi = tile_range(x1, y1)[1]
                start = lo // ALIGNMENT * ALIGNMENT
                yield Region(
                    panel, block, start, align(hi) - start, 2 * i, (x, y, w, h)
                )
