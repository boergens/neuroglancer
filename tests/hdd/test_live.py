# SPDX-License-Identifier: Apache-2.0
"""Exercise the optical marker and callback-to-swap timing without a GPU."""

import unittest

from hdd.live import LiveJumps, display_estimates


class Screen:
    def __init__(self):
        self.rectangles = {}

    def clear(self, *color, viewport):
        self.rectangles[viewport] = color


class LiveJumpTests(unittest.TestCase):
    def test_hidden_frames_include_planned_and_reported_rates(self):
        times = [5, 20, 20.01, 30]
        self.assertEqual(
            display_estimates(times, 30, 200, 2, 60),
            [
                "Plan 200 Hz   +10.00 ms refresh + scanout   3/4 modeled misses",
                "Mode 60 Hz   +33.33 ms refresh + scanout   4/4 modeled misses",
            ],
        )
        for mode in (None, 0, 200):
            self.assertEqual(
                display_estimates(times, 30, 200, 1, mode),
                ["Plan 200 Hz   +5.00 ms refresh   1/4 modeled misses"],
            )

    def test_ticket_only_for_presented_jump(self):
        test = LiveJumps()
        screen = Screen()
        size = (1920, 1080)
        self.assertIsNone(test.mark(screen, size, "A", None))
        self.assertEqual(
            screen.rectangles,
            {(1888, 0, 32, 32): (0, 0, 0, 1), (1888, 1048, 32, 32): (0, 0, 0, 1)},
        )
        test.request("B", 1.9)
        test.request("C", 2.0)
        ticket = test.mark(screen, size, "C", {"reads": 5})
        self.assertEqual(ticket, (2.0, 5))
        self.assertTrue(test.white)
        self.assertEqual(set(screen.rectangles.values()), {(1, 1, 1, 1)})
        test.swapped(ticket, 2.031)
        # Repainting the HUD or changing the camera by dragging the mouse
        # must never toggle the marker or create a timing sample.
        self.assertIsNone(test.mark(screen, size, "C", None))
        test.request("D", 3)
        self.assertIsNone(test.mark(screen, size, "E", {"reads": 3}))
        self.assertTrue(test.white)
        test.request("F", 4)
        ticket = test.mark(screen, size, "F", {"reads": 0})
        self.assertFalse(test.white)
        test.swapped(ticket, 4.004)
        text = " ".join(test.report(30))
        self.assertIn("1 with reads, 1 reused, 2 skipped", text)
        self.assertIn("Median 31.0", text)
        self.assertIn("Reused   Median 4.0", text)
        self.assertIn("1 missed 30 ms", text)
        self.assertIn("0 missed 32 ms", " ".join(test.report(32)))

    def test_empty_timing_and_redraw(self):
        test = LiveJumps()
        screen = Screen()
        test.request("A", 0)
        self.assertIsNone(test.mark(screen, (2, 2), "A", None))
        self.assertEqual(set(screen.rectangles), {(1, 0, 1, 1), (1, 1, 1, 1)})
        self.assertEqual(test.skipped, 1)
        self.assertNotIn("Median", " ".join(test.report(30)))
