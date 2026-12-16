// SPDX-License-Identifier: Apache-2.0
import { expect, it } from "vitest";
import { fastDrives } from "#src/sliceview/spindle_plan.js";
import {
  compareCounters,
  measuredBandPlan,
  nativePanels,
  percentile,
} from "#src/ui/spindle_timing.js";

it("sizes the measured OpenGL screen independently of the browser", () => {
  const views = nativePanels([1921, 1081], ["xy", "xz", "yz"]);
  expect(views.map((v) => [v.width, v.height])).toEqual([
    [960, 540],
    [961, 540],
    [961, 541],
  ]);
  const pair = nativePanels([1921, 1081], ["yz", "xz"]);
  expect(pair.map((v) => [v.plane, v.width, v.height])).toEqual([
    ["yz", 960, 1081],
    ["xz", 961, 1081],
  ]);
  const xy = nativePanels([3840, 2160], ["xy"]);
  const plan = (ms: number) =>
    measuredBandPlan([10000, 10000, 10000], xy, fastDrives, 1, ms);
  expect(plan(7)).toMatchObject({ spindles: 13, onTime: true });
  expect(plan(10)).toMatchObject({ spindles: 25, onTime: true });
  expect(plan(16)?.onTime).toBe(false);
});

it("distinguishes concurrent drive service from serial requests", () => {
  const before = { reads: [1, 2, 3], service_ms: [5, 7, 6] };
  const after = {
    reads: [2, 4, 3],
    service_ms: [10, 19, 6],
    mirror_wins: 2,
    read_errors: 1,
    guard_reads: 1,
    split_reads: 2,
  };
  expect(compareCounters(before, after)).toEqual({
    reads: 3,
    serial: 2,
    mirrorWins: 2,
    readErrors: 1,
    guardReads: 1,
    splitReads: 2,
    service: 12,
  });
  expect(compareCounters(after, after)).toEqual({
    reads: 0,
    serial: 0,
    mirrorWins: 0,
    readErrors: 0,
    guardReads: 0,
    splitReads: 0,
    service: 0,
  });
  expect(() => compareCounters(before, { reads: [], service_ms: [] })).toThrow(
    /layout changed/i,
  );
  expect(percentile([3, 1, 4, 2], 0.5)).toBe(2);
  expect(percentile([3, 1, 4, 2], 0.95)).toBe(4);
});
