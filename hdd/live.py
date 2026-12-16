# SPDX-License-Identifier: Apache-2.0
"""Measure interactive jumps and mark the corresponding frame for a camera."""

from collections import deque

from .benchmark import distribution


def display_estimates(elapsed, target_ms, refresh_hz, intervals, monitor_hz):
    """Apply the planner's display budget to hidden frames, never to live swaps."""
    lines = []
    rates = [("Plan", refresh_hz)]
    if monitor_hz and monitor_hz > 0 and monitor_hz != refresh_hz:
        rates.append(("Mode", monitor_hz))
    for label, hz in rates:
        display_ms = 1000 * intervals / hz
        misses = sum(t + display_ms >= target_ms for t in elapsed)
        allowance = "refresh + scanout" if intervals == 2 else "refresh"
        lines.append(
            f"{label} {hz:g} Hz   +{display_ms:.2f} ms {allowance}   "
            f"{misses}/{len(elapsed)} modeled misses"
        )
    return lines


class LiveJumps:
    """One timestamp per explicit jump, with no per-pixel timing or forced sync."""

    def __init__(self):
        self.pending = None
        self.white = False
        self.skipped = 0
        self.samples = deque(maxlen=10000)

    def request(self, camera, start):
        if self.pending is not None:
            self.skipped += 1
        self.pending = camera, start

    def mark(self, screen, size, camera, row):
        """Draw only in the back buffer of a complete frame before swapping."""
        ticket = None
        if self.pending is not None:
            requested, start = self.pending
            self.pending = None
            if requested == camera and row is not None:
                self.white = not self.white
                ticket = start, row["reads"]
            else:
                self.skipped += 1
        shade = float(self.white)
        width, height = size
        side = max(1, min(32, width // 4, height // 4))
        for y in (0, height - side):
            screen.clear(shade, shade, shade, 1, viewport=(width - side, y, side, side))
        return ticket

    def swapped(self, ticket, end):
        start, reads = ticket
        self.samples.append(((end - start) * 1000, reads))

    def report(self, target_ms):
        samples = [ms for ms, reads in self.samples if reads]
        total = len(self.samples)
        lines = [
            f"Live timing   /   Last {total} jumps",
            "Input callback to buffer swap return, in ms",
            f"{len(samples)} with reads, {total - len(samples)} reused, {self.skipped} skipped",
        ]
        if samples:
            stats = distribution(samples)
            misses = sum(ms >= target_ms for ms in samples)
            lines += [
                f"With reads   Median {stats['median']:.1f}   p95 {stats['p95']:.1f}   Max {stats['max']:.1f}",
                f"{misses} missed {target_ms:g} ms",
            ]
        if total > len(samples):
            reused = distribution(ms for ms, reads in self.samples if not reads)
            lines.append(
                f"Reused   Median {reused['median']:.1f}   p95 {reused['p95']:.1f}   Max {reused['max']:.1f}"
            )
        lines += [
            "A swap can return before physical display.",
            "Check the recorded markers for visible latency.",
            "Esc  Dismiss    L  New test",
        ]
        return lines
