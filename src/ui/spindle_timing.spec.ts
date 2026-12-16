// SPDX-License-Identifier: Apache-2.0
import { expect, it } from "vitest";
import { compareCounters, percentile } from "#src/ui/spindle_timing.js";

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
