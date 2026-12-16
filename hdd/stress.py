# SPDX-License-Identifier: Apache-2.0
"""Find voxel centers maximizing visible block reads at the chosen zoom."""

from functools import lru_cache
from itertools import product
from math import prod
from typing import NamedTuple

import numpy as np

from .layout import AXES
from .sections import Camera, panels


def hit_intervals(n, period, pixels, zoom):
    """For each block, find the integer camera positions that sample it.

    When a block is at least one pixel wide, the hit intervals of consecutive
    screen pixels overlap. Only the two outer pixel centers matter. For a
    thinner clipped edge, or a terminal scale smaller than a pixel, keep the
    separate intervals to avoid counting a block the rasterizer can skip.
    """

    def boundary(edge, offset):
        # First integer q for which (q + 0.5) + offset >= edge. Evaluate
        # ties in the same floating point order as the pixel address map.
        q = np.clip(np.ceil(edge - offset - 0.5), 0, n)
        q -= q - 0.5 + offset >= edge
        q += q + 0.5 + offset < edge
        return np.clip(q, 0, n).astype(np.int32)

    if zoom > n:
        # The renderer retains a sample even if the image falls entirely
        # between two pixel centers. It fits in one block along this axis.
        return np.array([0], dtype=np.int32), np.array([n], dtype=np.int32)
    full, tail = divmod(n, period)
    # If zoom exceeds a whole block, the entire axis is on the terminal
    # level and fits in one block.
    if period < zoom:
        full, tail = 0, n
    edges = np.arange(full + 1, dtype=np.int64) * period
    if tail and tail >= zoom:
        edges = np.append(edges, np.int32(n))
        tail = 0
    radius = (pixels - 1) * zoom / 2
    lo = boundary(edges[:-1], radius)
    hi = boundary(edges[1:], -radius)
    if tail:
        offsets = ((pixels - 1) / 2 - np.arange(pixels)) * zoom
        lo = np.r_[lo, boundary(n - tail, offsets)]
        hi = np.sort(np.r_[hi, boundary(n, offsets)])
    return lo, hi


class Choice(NamedTuple):
    counts: tuple[int, ...]
    starts: np.ndarray
    stops: np.ndarray

    def sample(self, rng, end=0):
        lo, hi = int(self.starts[0]), int(self.stops[-1])
        a, b = 0, len(self.starts)
        if end:
            # Keep the first or last tenth of eligible positions. Vary the
            # center within the band to avoid alternating the same two frames.
            band = (hi - lo + 9) // 10
            if end < 0:
                hi = lo + band
                b = int(np.searchsorted(self.starts, hi))
            else:
                lo = hi - band
                a = int(np.searchsorted(self.stops, lo, side="right"))
        i = rng.randrange(a, b)
        return (
            rng.randrange(max(lo, int(self.starts[i])), min(hi, int(self.stops[i])))
            + 0.5
        )


def axis_choices(n, spans, zoom):
    # Counts change only at interval boundaries. At most two of the three
    # orthogonal panels use this axis in-plane. Keep only combinations for
    # which no other interval improves one count without reducing another.
    events = {
        k: hit_intervals(n, period, pixels, zoom)
        for k, (pixels, period) in enumerate(spans)
        if pixels
    }
    edges = np.unique(
        np.concatenate(
            [np.array([0, n], dtype=np.int32)] + [v for e in events.values() for v in e]
        )
    )
    starts, stops = edges[:-1], edges[1:]
    counts = [np.ones_like(starts)] * len(spans)
    for k, (lo, hi) in events.items():
        counts[k] = np.searchsorted(lo, starts, side="right") - np.searchsorted(
            hi, starts, side="right"
        )
    candidates = np.ones_like(starts, dtype=bool)
    while candidates.any():
        valid = candidates.copy()
        for count in counts:
            valid &= count == count[valid].max()
        i = valid.argmax()
        values = tuple(int(c[i]) for c in counts)
        yield Choice(values, starts[valid], stops[valid])
        candidates &= np.logical_or.reduce([c > v for c, v in zip(counts, values)])


@lru_cache(maxsize=4)
def peak_positions(size, periods, views, zoom, screen, bands=False):
    sections = panels(views, *screen)
    axes = []
    for dim, n in enumerate(size):
        spans = []
        for p in sections:
            u, v, _ = AXES[p.view]
            if dim == u:
                spans.append((p.width, periods[0]))
            elif dim == v:
                spans.append((p.height, periods[1]))
            else:
                spans.append((0, 0))
        axes.append(list(axis_choices(n, spans, zoom)))
    peak = (0, 0)
    options = []
    for cells in product(*axes):
        spans = list(zip(*(c.counts for c in cells)))
        columns = sum(prod(counts) for counts in spans)
        # A full-width band always uses one read. Break ties in read count
        # by preferring positions covering the most horizontal tile columns.
        reads = columns
        if bands:
            reads = sum(
                counts[AXES[panel.view][1]] if counts[AXES[panel.view][0]] else 0
                for panel, counts in zip(sections, spans)
            )
        score = (reads, columns)
        if score > peak:
            peak = score
            options.clear()
        if score == peak:
            options.append(cells)
    return options


def peak_camera(index, camera, screen, rng, end=0):
    level = camera.level(index)
    w, h = index.layout.block_shape
    periods = (
        (index.layout.tile_size if index.layout.bands else w) << level,
        h << level,
    )
    options = peak_positions(
        tuple(index.layout.size),
        periods,
        tuple(camera.views),
        camera.zoom,
        tuple(screen),
        index.layout.bands,
    )
    position = tuple(c.sample(rng, end) for c in rng.choice(options))
    return Camera(position, camera.zoom, camera.views)
