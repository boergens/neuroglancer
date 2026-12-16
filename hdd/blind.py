# SPDX-License-Identifier: Apache-2.0
"""Randomized comparisons of jumps from storage and preloaded memory."""

import math
import random
from contextlib import aclosing
from dataclasses import dataclass, replace

from .benchmark import distribution
from .layout import AXES
from .sections import Camera, visible_regions

PAIRS = 20


@dataclass(frozen=True)
class Pair:
    cameras: tuple[Camera, Camera]
    disk: int  # zero-based index of the interval that will issue reads

    @property
    def ram(self):
        return self.cameras[1 - self.disk]


def destinations(index, anchor, rng):
    """Sample at the current zoom without revisiting planes when possible."""
    scale = 1 << anchor.level(index)
    count = PAIRS * 2
    columns = []
    for n, origin in zip(index.layout.size, anchor.position):
        planes = (n + scale - 1) // scale
        skip = int(origin // scale)
        if planes > count:
            # range supports sampling without a volume-sized allocation.
            ids = [k + (k >= skip) for k in rng.sample(range(planes - 1), count)]
        else:
            ids = []
            while len(ids) < count:
                ids.extend(rng.sample(range(planes), min(planes, count - len(ids))))
        columns.append(
            [rng.randrange(i * scale, min(n, (i + 1) * scale)) + 0.5 for i in ids]
        )
    return [replace(anchor, position=p) for p in zip(*columns)]


class Comparison:
    """One hidden coin flip per pair, with no feedback until the end."""

    def __init__(self, index, anchor, rng=None):
        rng = rng or random.Random()
        cameras = destinations(index, anchor, rng)
        self.pairs = [
            Pair((a, b), rng.randrange(2)) for a, b in zip(cameras[::2], cameras[1::2])
        ]
        scale = 1 << anchor.level(index)
        self.repeated = False
        for view in anchor.views:
            normal = AXES[view][2]
            planes = {int(c.position[normal] // scale) for c in [anchor, *cameras]}
            if len(planes) <= len(cameras):
                self.repeated = True
        self.correct = 0
        self.disk = []
        self.ram = []

    def answer(self, guess, times):
        pair = self.pairs[len(self.disk)]
        self.correct += guess == pair.disk
        self.disk.append(times[pair.disk])
        self.ram.append(times[1 - pair.disk])

    def report(self, reader, target_ms):
        n = len(self.disk)
        if n != PAIRS:
            raise ValueError("Finish the comparison before revealing the score")
        chance = sum(math.comb(n, k) for k in range(self.correct, n + 1)) / 2**n
        mode = "Direct" if reader.direct else "Buffered"
        if reader.simulation != "none":
            mode += " with simulated " + reader.simulation_label + " delays"
        else:
            mode += " file reads"
        lines = [
            f"Disk or RAM?    Disk picked as slower {self.correct}/{n}",
            f"Chance of this many or more by guessing   {100 * chance:.3g}%",
            mode,
            "Input callback to swap return, ms",
        ]
        for name, times in [("Disk", self.disk), ("RAM ", self.ram)]:
            stats = distribution(times)
            missed = sum(ms >= target_ms for ms in times)
            lines.append(
                f"{name}  Median {stats['median']:.1f}   Max {stats['max']:.1f}"
                f"   {missed} missed {target_ms:g} ms"
            )
        if self.repeated:
            lines.append("Some planes repeated. Drive caches can affect results.")
        lines += [
            "Swap can return before the screen changes.",
            "A short test cannot establish identical performance.",
            "Esc  Dismiss    B  New test",
        ]
        return lines


async def stage(reader, replay, camera, size):
    """Hold one camera's exact byte ranges in CPU memory for a future upload."""
    replay.data = {}
    regions = list(visible_regions(reader.index, camera, *size))
    async with aclosing(reader.read_regions(regions)) as reads:
        async for r, data in reads:
            # AIO slots may be reused for the next submission.
            replay.data[r.block] = r.start, bytes(data)
    await reader.finish_io()
