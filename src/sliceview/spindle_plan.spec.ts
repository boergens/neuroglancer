// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import type { PanelSize, Plane, Size } from "#src/sliceview/spindle_plan.js";
import {
  capacityDrives,
  fastDrives,
  largestStripeBytes,
  pyramid,
  spindlePlan,
} from "#src/sliceview/spindle_plan.js";

const size: Size = [10000, 10000, 10000];
function panel(plane: Plane, width = 1920, height = 1080): PanelSize {
  return { plane, width, height, renderScaleTarget: 1 };
}
const three = (["xy", "xz", "yz"] as Plane[]).map((p) => panel(p, 960, 540));

describe("independent spindle planning", () => {
  it("accounts for the zoom transition and arbitrary block alignment", () => {
    const plan = spindlePlan(
      size,
      [panel("xy")],
      1024,
      256,
      fastDrives,
      [2, 2],
    );
    expect(plan.blockCount).toBe(12);
    expect(plan.recommended?.grid).toEqual([4, 3]);
    expect(plan.recommended?.latencyMs).toBeCloseTo(27.16, 2);
    expect(plan.installed).toMatchObject({ rounds: 4, onTime: false });
    const all = spindlePlan(size, three, 1024, 256, fastDrives);
    expect(all.recommended).toMatchObject({
      grid: [3, 2],
      spindles: 18,
      onTime: true,
    });
    expect(all.readBytes).toBe(18 * 1024 * 1024);
    expect(all.packedBytes / 1e12).toBeCloseTo(3.4287, 4);
    expect(
      spindlePlan(size, [panel("xy", 7680, 4320)], 1024, 256, fastDrives)
        .tileCount,
    ).toBeLessThanOrEqual(2048);
  });

  it("recognizes when even a single read cannot meet the target", () => {
    const plan = spindlePlan(size, [panel("xy")], 1024, 256, capacityDrives);
    expect(plan.recommended).toMatchObject({
      spindles: 12,
      onTime: false,
      rounds: 1,
    });
    expect(plan.bestTime.latencyMs).toBeCloseTo(47.21, 2);
    const slowBus = spindlePlan(size, three, 1024, 256, {
      ...fastDrives,
      controllerGB: 1,
    });
    expect(slowBus.recommended?.onTime).toBe(false);
    expect(slowBus.bestTime.transferMs).toBeCloseTo(18.87, 2);
    expect(
      spindlePlan(size, three, 1024, 256, { ...fastDrives, refreshHz: 60 })
        .recommended?.onTime,
    ).toBe(false);
  });

  it("bounds a read by the requested band of tile rows even with partial blocks", () => {
    const larger = spindlePlan(size, three, 1408, 128, fastDrives);
    expect(larger.recommended).toMatchObject({
      grid: [2, 2],
      spindles: 12,
      onTime: true,
      rounds: 1,
    });
    expect(larger.maxReadBytes).toBe(1408 * 7 * 128 + 4096);
    expect(larger.recommended?.latencyMs).toBeCloseTo(28.19, 2);
    const full = spindlePlan(size, [panel("xy")], 1408, 128, fastDrives);
    expect(full.maxReadBytes).toBe(1408 ** 2);
    expect(full.bestTime.onTime).toBe(false);
  });

  it("searches grids by capacity, maximum stripe length and permitted queue depth", () => {
    const big = spindlePlan(
      [50000, 50000, 50000],
      three,
      1024,
      256,
      fastDrives,
    );
    expect(big.capacityFloor).toBe(477);
    expect(big.recommended?.spindles).toBe(525);
    expect(big.recommended?.maxBytes).toBeLessThan(9e11);
    const relaxed = spindlePlan(size, [panel("xy")], 1024, 256, {
      ...fastDrives,
      targetMs: 50,
    });
    expect(relaxed.recommended).toMatchObject({
      rounds: 2,
      spindles: 6,
      onTime: true,
    });
    const tiny = spindlePlan([10, 7, 9], three, 1024, 256, fastDrives);
    expect(tiny.blockCount).toBe(3);
    expect(tiny.recommended?.spindles).toBe(3);
    expect(tiny.recommended?.maxBytes).toBe(4096 * 11);
    expect(tiny.packedBytes).toBe(4096 * (10 + 7 + 9));
    expect(
      spindlePlan(size, three, 1024, 256, { ...fastDrives, driveTB: 1e-8 })
        .recommended,
    ).toBeUndefined();
  });

  it("agrees with an explicit sum over packed partial blocks", () => {
    for (const dims of [
      [17, 29, 7],
      [127, 129, 265],
      [777, 311, 425],
    ] as Size[]) {
      const levels = pyramid(dims, 32);
      const side = 96;
      let expected = 4096;
      for (const [w, h, d] of levels) {
        for (let y = 0; y < h; y += side * 2)
          for (let x = 0; x < w; x += side * 3) {
            expected +=
              d *
              4096 *
              Math.ceil((Math.min(side, w - x) * Math.min(side, h - y)) / 4096);
          }
      }
      expect(largestStripeBytes(levels, "xy", side, [3, 2])).toBe(expected);
    }
  });

  it("rejects invalid input and views that would split the batch", () => {
    expect(() => spindlePlan(size, three, 1024, 300, fastDrives)).toThrow(
      /block side/i,
    );
    expect(() =>
      spindlePlan(size, [panel("xy"), panel("xy")], 1024, 256, fastDrives),
    ).toThrow(/one panel/i);
    expect(() =>
      spindlePlan(size, three, 1024, 256, { ...fastDrives, rpm: NaN }),
    ).toThrow(/positive/i);
    expect(() =>
      spindlePlan(size, three, 1024, 256, fastDrives, [0, 1]),
    ).toThrow(/grid/i);
    expect(() => spindlePlan(size, three, 1024, 16, fastDrives)).toThrow(
      /batch/,
    );
    expect(() => pyramid([0, 1, 1], 256)).toThrow(/dimensions/i);
  });

  it("includes both copies in drive count, space and shared controller traffic", () => {
    const single = spindlePlan(size, three, 768, 256, fastDrives);
    const double = spindlePlan(size, three, 768, 256, fastDrives, [3, 2], 2);
    expect(double.recommended?.spindles).toBe(36);
    expect(double.installed?.spindles).toBe(36);
    expect(double.readBytes).toBe(2 * single.readBytes);
    expect(double.packedBytes).toBe(2 * single.packedBytes);
    expect(double.capacityFloor).toBe(2 * single.capacityFloor);
    expect(double.controllerMs).toBe(2 * single.controllerMs);
    expect(double.bestTime.latencyMs).toBeGreaterThanOrEqual(
      single.bestTime.latencyMs,
    );
    expect(() =>
      spindlePlan(size, three, 768, 256, fastDrives, undefined, 3),
    ).toThrow(/copies/);
  });
});
