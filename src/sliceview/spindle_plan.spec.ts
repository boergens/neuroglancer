// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import type {
  BlockSize,
  PanelSize,
  Plane,
  Size,
} from "#src/sliceview/spindle_plan.js";
import {
  blockOptions,
  capacityDrives,
  compareBlockOptions,
  deadlineGap,
  deadlineSearches,
  deadlineTime,
  displayAdvice,
  driveTest,
  fastDrives,
  findLayouts,
  largestStripeBytes,
  optimizedLayouts,
  pyramid,
  simulatedSpan,
  spindlePlan,
  viewerBudgets,
} from "#src/sliceview/spindle_plan.js";

const size: Size = [10000, 10000, 10000];
function panel(plane: Plane, width = 1920, height = 1080): PanelSize {
  return { plane, width, height, renderScaleTarget: 1 };
}
const three = (["xy", "xz", "yz"] as Plane[]).map((p) => panel(p, 960, 540));

describe("independent spindle planning", () => {
  it("keeps near misses distinct from margins below the displayed precision", () => {
    expect(deadlineTime(29.999, 30)).toBe("<30");
    expect(deadlineTime(30, 30)).toBe("30.00");
    expect(deadlineTime(30.002, 30)).toBe(">30");
    expect(deadlineTime(29.99, 30, 1)).toBe("<30");
    expect(deadlineTime(30.002, 30.002)).toBe("30.002");
    expect(deadlineTime(29.99, 30)).toBe("29.99");
    expect(deadlineGap(34.996, 35)).toBe("<0.01");
    expect(deadlineGap(35.004, 35)).toBe("<0.01");
    expect(deadlineGap(35, 35)).toBe("0.00");
  });
  it("checks measured refresh thresholds against the strict deadline", () => {
    expect(displayAdvice(30, 30, 2)).toMatch(/Changing refresh/);
    expect(displayAdvice(20, 30, 2)).toContain("201 Hz");
    expect(displayAdvice(20, 30, 1)).toContain("101 Hz");
    expect(displayAdvice(23.09, 30, 2)).toContain("290 Hz");
    expect(displayAdvice(20.01, 30, 2)).toContain("201 Hz");
    expect(displayAdvice(20, 21, 2)).toContain("2001 Hz");
    expect(displayAdvice(29.99999, 30, 1)).toMatch(/less than/);
  });
  it("optimizes independently at each deadline, even with a bay limit", () => {
    const hardware = {
      ...fastDrives,
      targetMs: 30.25,
      displayIntervals: 2,
      driveLimit: 10,
    };
    const request = {
      size,
      panels: three,
      hardware,
      copies: 2,
      readLimit: 12,
      tile: 256,
    };
    const queries = deadlineSearches(request);
    expect(queries.map((q) => q.hardware.targetMs)).toEqual([
      30.25, 35.25, 40.25, 45.25,
    ]);
    expect(queries.every((q) => q.hardware.driveLimit === undefined)).toBe(
      true,
    );
    expect(hardware.driveLimit).toBe(10);
    expect(hardware.targetMs).toBe(30.25);
    const results = queries.map((q) => findLayouts(q).options[0]);
    expect(results[0].onTime).toBe(false);
    for (const plan of results.slice(1)) {
      expect(plan).toMatchObject({
        tile: 256,
        spindles: 12,
        grid: [1, 2],
        readCount: 12,
        onTime: true,
      });
    }
    expect(findLayouts({ ...queries[1], readLimit: 11 }).options).toEqual([]);
  });

  it("rechecks the grid for the new budget instead of filtering the original options", () => {
    const hardware = { ...fastDrives, displayIntervals: 2, targetMs: 30 };
    const requests = deadlineSearches({
      size,
      panels: three,
      hardware,
      copies: 1,
      tile: 128,
    });
    const plans = requests.map((q) => findLayouts(q).options[0]);
    expect(plans.map((p) => p.spindles)).toEqual([9, 6, 6, 6]);
    for (const [i, p] of plans.entries()) {
      const { recommended } = spindlePlan(
        size,
        three,
        p.block,
        p.tile,
        requests[i].hardware,
      );
      expect(p.grid).toEqual(recommended!.grid);
      expect(p.latencyMs).toBeLessThan(requests[i].hardware.targetMs);
    }
  });

  it("keeps the calibrated drive span and rejects a tie at the first deadline", () => {
    const probe = {
      spanBytes: 900000000000,
      readBytes: 1024 ** 2,
      roundMs: 13,
      drives: 10,
      count: 100,
      contiguous: true,
    };
    // 7 ms in the viewer, 10 ms for two intervals and a 13 ms round.
    const hardware = {
      ...fastDrives,
      probe,
      refreshHz: 200,
      displayIntervals: 2,
    };
    const queries = deadlineSearches({
      size,
      panels: three,
      hardware,
      copies: 1,
      tile: 128,
    });
    const plans = queries.map((q) => findLayouts(q).options[0]);
    expect(plans[0].latencyMs).toBe(30);
    expect(plans[0].onTime).toBe(false);
    for (const plan of plans.slice(1)) {
      expect(plan.onTime).toBe(true);
      expect(plan.maxBytes).toBeLessThanOrEqual(probe.spanBytes);
      const detail = spindlePlan(
        size,
        three,
        plan.block,
        plan.tile,
        queries[1].hardware,
      );
      expect(detail.maxReadBytes).toBeLessThanOrEqual(probe.readBytes);
    }
  });

  it("finds the fastest grid in a fixed number of drive bays, including serial reads", () => {
    const dimensions: Size = [13001, 8816, 7909];
    for (const panels of [three, [panel("xz")]]) {
      for (const copies of [1, 2]) {
        for (const driveLimit of [1, 5, 8, 13, 24]) {
          for (const nearSeekMs of [undefined, 0.6]) {
            const hw = {
              ...fastDrives,
              ...(nearSeekMs ? { nearSeekMs } : {}),
              driveLimit,
              displayIntervals: 2,
            };
            const blocks: BlockSize[] = [768, [1280, 384], ["full", 256]];
            for (const block of blocks) {
              const actual = spindlePlan(
                dimensions,
                panels,
                block,
                128,
                hw,
                undefined,
                copies,
              );
              // Independently enumerate all allowed grids. Include odd bay
              // counts, ties and layouts that cannot satisfy the time limit.
              const available = Math.floor(driveLimit / copies / panels.length);
              const maxX =
                Array.isArray(block) && block[0] === "full" ? 1 : available;
              const grids = [];
              for (let x = 1; x <= maxX; ++x) {
                for (let y = 1; x * y <= available; ++y) {
                  const grid = spindlePlan(
                    dimensions,
                    panels,
                    block,
                    128,
                    hw,
                    [x, y],
                    copies,
                  ).installed!;
                  if (grid.fits) grids.push(grid);
                }
              }
              grids.sort(
                (a, b) =>
                  a.latencyMs - b.latencyMs ||
                  a.spindles - b.spindles ||
                  a.maxBytes - b.maxBytes,
              );
              expect(actual.recommended).toEqual(grids[0]);
            }
          }
        }
      }
    }
  });

  it("respects both physical limits when optimizing, even on a mirrored array", () => {
    const hw = { ...fastDrives, displayIntervals: 2, driveLimit: 25 };
    const options = [...optimizedLayouts(size, three, hw, 2)];
    const [first] = compareBlockOptions(options, undefined, hw.driveLimit);
    expect(first).toMatchObject({
      spindles: 24,
      grid: [1, 4],
      block: ["full", 246],
      onTime: true,
    });
    expect(first.latencyMs).toBeCloseTo(27.99);
    const [fewer] = compareBlockOptions(options, 18, hw.driveLimit);
    expect(fewer).toMatchObject({ spindles: 18, readCount: 18 });
    const [late] = compareBlockOptions(options, 12, hw.driveLimit);
    expect(late).toMatchObject({ spindles: 12, readCount: 12, onTime: false });
    for (const driveLimit of [0, -2, 4.2, NaN, Infinity])
      expect(() =>
        spindlePlan(size, three, 128, 128, { ...hw, driveLimit }),
      ).toThrow(/drive limit/);
  });

  it("limits physical reads per jump independently of total capacity", () => {
    const dims: Size = [50000, 50000, 50000];
    const hw = { ...fastDrives, displayIntervals: 2 };
    const choices = [...optimizedLayouts(dims, three, hw)];
    for (const [readCount, rows, tile] of [
      [39, 64, 64],
      [15, 188, 94],
      [9, 370, 74],
    ]) {
      const result = compareBlockOptions(choices, readCount);
      expect(result[0]).toMatchObject({
        spindles: 477,
        readCount,
        tile,
        block: ["full", rows],
        onTime: true,
      });
      expect(result.every((x) => x.readCount <= readCount)).toBe(true);
    }
    expect(compareBlockOptions(choices, 3)).toEqual([]);
    const mirrored = [...blockOptions(dims, three, hw, 2, [128], true)];
    expect(compareBlockOptions(mirrored, 18)[0]).toMatchObject({
      readCount: 18,
      spindles: 954,
    });
    for (const n of [0, -1, 0.5, NaN, Infinity]) {
      expect(() => compareBlockOptions(choices, n)).toThrow(/read limit/);
    }
  });
  it("matches the fixed travel used for test packs without scaling seek twice", () => {
    const hw = simulatedSpan("7200-worst (0.58% stroke)", 0.58);
    expect(hw).toEqual({ ...capacityDrives, seekMs: 2.295, driveTB: 0.1044 });
    expect(simulatedSpan("15k (25% stroke)", 25)).toEqual({
      ...fastDrives,
      seekMs: 3.8,
      driveTB: 0.225,
    });
    expect(simulatedSpan("7200", 100)).toEqual(capacityDrives);
    expect(() => simulatedSpan("15k", 101)).toThrow(/travel/);
    const layouts = optimizedLayouts(size, [panel("xy")], {
      ...hw,
      displayIntervals: 2,
    });
    expect(compareBlockOptions([...layouts])[0]).toMatchObject({
      spindles: 11,
      onTime: true,
    });
  });

  it("includes narrow bands in the extended search and honors a fixed width", () => {
    const hw = { ...capacityDrives, nearSeekMs: 1, displayIntervals: 2 };
    const xy = [panel("xy")];
    const layouts = [...optimizedLayouts(size, xy, hw)];
    expect(layouts).toHaveLength(4690);
    const best = compareBlockOptions(layouts)[0];
    expect(best).toMatchObject({
      spindles: 11,
      block: ["full", 148],
      tile: 74,
      grid: [1, 11],
      onTime: true,
    });
    expect(best.latencyMs).toBeCloseTo(29.75, 2);
    expect(
      compareBlockOptions(optimizedLayouts(size, three, hw))[0],
    ).toMatchObject({
      spindles: 15,
      block: ["full", 188],
      tile: 94,
      grid: [1, 5],
      onTime: true,
    });
    expect([...optimizedLayouts(size, xy, hw, 2, 71)]).toEqual([
      ...blockOptions(size, xy, hw, 2, [71]),
    ]);
  });
  it("keeps the fullest band stripe nonincreasing with clipped rows and planes", () => {
    for (const dims of [
      [421, 8711, 111],
      [182, 4319, 24],
      [91, 1, 4],
    ] as Size[]) {
      const sizes = pyramid(dims, 71);
      for (const { plane } of three) {
        let previous = Infinity;
        for (let n = 1; n <= 130; ++n) {
          const current = largestStripeBytes(
            sizes,
            plane,
            ["full", 142],
            [1, n],
          );
          expect(current).toBeLessThanOrEqual(previous);
          previous = current;
        }
      }
    }
  });
  it("reserves a second interval for scanout in sizing and probe budgets", () => {
    const hw = { ...fastDrives, displayIntervals: 2 };
    const xy = compareBlockOptions(blockOptions(size, [panel("xy")], hw));
    expect(xy[0].spindles).toBe(7);
    expect(xy[0].latencyMs).toBeCloseTo(29.79, 2);
    const triple = compareBlockOptions(blockOptions(size, three, hw));
    expect(triple[0].spindles).toBe(9);
    expect(triple[0].latencyMs).toBeCloseTo(29.16, 2);
    const plan = spindlePlan(size, three, ["full", 384], 128, hw);
    expect(plan.fixedMs).toBeCloseTo(7 + 2000 / 240);
    expect(driveTest(plan)?.command).toContain("--budget-ms 14.666 ");
    expect(
      spindlePlan(size, three, ["full", 384], 128, { ...hw, refreshHz: 480 })
        .fixedMs,
    ).toBe(spindlePlan(size, three, ["full", 384], 128, fastDrives).fixedMs);
    expect(() =>
      spindlePlan(size, three, ["full", 384], 128, {
        ...hw,
        displayIntervals: 3,
      }),
    ).toThrow(/one or two/);
  });

  it("sizes the viewer budget from complete per-jump overhead samples", () => {
    const costs = [8.21, ...Array(19).fill(3.22)];
    expect(viewerBudgets(costs)).toEqual({ max: 8.3, p95: 3.3 });
    expect(costs[0]).toBe(8.21);
    expect(viewerBudgets(costs.slice(0, 9))).toBeUndefined();
    for (const invalid of [NaN, Infinity, -1])
      expect(viewerBudgets([...costs, invalid])).toBeUndefined();
  });

  it("can limit head motion to the occupied fraction of a dedicated drive", () => {
    const hardware = { ...capacityDrives, nearSeekMs: 1 };
    const xy = compareBlockOptions(blockOptions(size, [panel("xy")], hardware));
    expect(xy[0]).toMatchObject({
      grid: [1, 7],
      block: ["full", 256],
      spindles: 7,
      onTime: true,
    });
    expect(xy[0].latencyMs).toBeCloseTo(28.83, 2);
    const plan = spindlePlan(size, three, ["full", 384], 128, hardware, [1, 2]);
    expect(plan.recommended).toMatchObject({
      spindles: 9,
      maxBytes: 381188186112,
    });
    expect(plan.recommended!.seekMs).toBeCloseTo(3.474, 3);
    expect(plan.recommended!.latencyMs).toBeCloseTo(28.47, 2);
    expect(driveTest(plan)?.description).toContain("2.12%");
    expect(plan.installed!.onTime).toBe(false);
    expect(plan.installed!.seekMs).toBeGreaterThan(plan.recommended!.seekMs);
    expect(() =>
      spindlePlan(size, three, 768, 256, { ...hardware, nearSeekMs: 19 }),
    ).toThrow(/full seek/);
    const equal = spindlePlan(size, three, 768, 256, {
      ...hardware,
      nearSeekMs: 18,
    });
    expect(equal.recommended).toEqual(
      spindlePlan(size, three, 768, 256, capacityDrives).recommended,
    );
  });
  it("can allocate additional drives just to limit travel in both layouts", () => {
    for (const block of [["full", 256] as ["full", number], 896]) {
      const hardware = { ...capacityDrives, nearSeekMs: 1 };
      const volume: Size = [20000, 20000, 20000];
      const p = spindlePlan(volume, [panel("xy")], block, 128, hardware);
      expect(p.recommended?.onTime).toBe(true);
      expect(p.recommended!.spindles).toBeGreaterThan(p.blockCount);
      expect(p.recommended!.spindles).toBeGreaterThan(p.capacityFloor);
      const cap = typeof block === "number" ? 64 : 1;
      for (let x = 1; x <= cap; x++) {
        for (
          let y = 1;
          y <= (cap === 1 ? 4096 : 64) && x * y < p.recommended!.spindles;
          y++
        ) {
          const installed = spindlePlan(
            volume,
            [panel("xy")],
            block,
            128,
            hardware,
            [x, y],
          ).installed!;
          expect(installed.fits && installed.onTime).toBe(false);
        }
      }
    }
  });
  it("translates the timing target into a disk budget and a reproducible probe", () => {
    const fast = spindlePlan(size, three, 768, 256, fastDrives);
    expect(driveTest(fast)?.command).toContain(
      "--read-bytes 589824 --span-bytes " +
        fast.recommended!.maxBytes +
        " --budget-ms 18.833 --require-hdd --require-target",
    );
    const capacity = spindlePlan(size, three, 768, 256, capacityDrives);
    expect(capacity.recommended!.seekBudgetMs).toBeCloseTo(5.03867, 5);
    const slowScreen = spindlePlan(size, three, 768, 256, {
      ...fastDrives,
      refreshHz: 30,
    });
    expect(driveTest(slowScreen)?.command).toBeUndefined();
    expect(driveTest(slowScreen)?.description).toContain("no time");
    const multiple = spindlePlan(size, three, 768, 256, {
      ...fastDrives,
      targetMs: 50,
    });
    expect(multiple.recommended!.rounds).toBe(2);
    expect(driveTest(multiple)?.command).toContain("--budget-ms 19.416 ");
  });
  it("keeps faster alternatives to the smallest array and explains unreachable targets", () => {
    const options = [...blockOptions(size, [panel("xy")], fastDrives)];
    expect(options).toHaveLength(344);
    const choices = compareBlockOptions(options);
    expect(choices[0]).toMatchObject({
      spindles: 4,
      block: ["full", 512],
      tile: 128,
      grid: [1, 4],
      onTime: true,
    });
    for (let i = 1; i < choices.length; ++i) {
      expect(choices[i].spindles).toBeGreaterThan(choices[i - 1].spindles);
      expect(choices[i].latencyMs).toBeLessThan(choices[i - 1].latencyMs);
    }
    const largeTiles = compareBlockOptions(
      blockOptions(size, three, fastDrives, 2, [256]),
    );
    expect(largeTiles[0]).toMatchObject({
      spindles: 12,
      block: ["full", 768],
      tile: 256,
      onTime: true,
    });
    const slow = compareBlockOptions(blockOptions(size, three, capacityDrives));
    expect(slow).toHaveLength(1);
    expect(slow[0].onTime).toBe(false);
    expect(compareBlockOptions([undefined, undefined])).toEqual([]);
    expect(() => [...blockOptions(size, three, fastDrives, 1, [0])]).toThrow(
      /tile size/,
    );
  });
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

  it("uses full-width bands to read only visible columns on independent drives", () => {
    const single = spindlePlan(
      size,
      [panel("xy")],
      ["full", 512],
      128,
      fastDrives,
      [1, 3],
    );
    expect(single.recommended).toMatchObject({
      grid: [1, 4],
      rounds: 1,
      maxBytes: 285735886848,
      onTime: true,
    });
    expect(single.installed?.rounds).toBe(2);
    expect(single.packedBytes + 4096 * 4).toBe(1142940254208);
    expect(single.maxReadBytes).toBe(1445888);
    const triple = spindlePlan(size, three, ["full", 384], 128, fastDrives);
    expect(triple.recommended).toMatchObject({
      grid: [1, 3],
      spindles: 9,
      maxBytes: 381188186112,
      rounds: 1,
    });
    expect(triple.maxReadBytes).toBe(593920);
    expect(triple.packedBytes + 4096 * 9).toBe(3430671630336);
    expect(() =>
      spindlePlan(size, three, ["full", 384], 128, fastDrives, [2, 2]),
    ).toThrow(/grid/);
    const large = spindlePlan(
      [50000, 50000, 50000],
      three,
      ["full", 384],
      128,
      fastDrives,
    );
    expect(large.recommended?.grid[1]).toBeGreaterThan(64);
    expect(large.recommended?.maxBytes).toBeLessThanOrEqual(9e11);
  });

  it("computes the fullest band drive exactly including clipped corners", () => {
    for (const dims of [
      [1, 11, 7],
      [211, 193, 79],
      [543, 129, 12],
      [77, 41, 1],
    ] as Size[]) {
      const sizes = pyramid(dims, 16);
      for (let d = 1; d <= 24; d++) {
        const bytes = Array<number>(d).fill(4096);
        for (const [x, y, z] of sizes) {
          for (let row = 0; row * 48 < y; row++) {
            for (let plane = 0; plane < z; plane++) {
              bytes[(plane + d - (row % d)) % d] +=
                4096 * Math.ceil((x * Math.min(48, y - 48 * row)) / 4096);
            }
          }
        }
        expect(largestStripeBytes(sizes, "xy", ["full", 48], [1, d])).toBe(
          Math.max(...bytes),
        );
      }
    }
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

  it("sizes rectangular blocks and agrees with the Python packer at clipped edges", () => {
    const eight = spindlePlan(
      size,
      [panel("xy")],
      [896, 1536],
      128,
      fastDrives,
    );
    expect(eight.recommended).toMatchObject({
      grid: [4, 2],
      spindles: 8,
      rounds: 1,
      onTime: true,
      maxBytes: 177648721920,
    });
    expect(eight.packedBytes + 8 * 4096).toBe(1143152750592);
    expect(eight.maxReadBytes).toBe(1376256);
    expect(eight.bestTime.latencyMs).toBeCloseTo(28.72, 2);
    const twelve = spindlePlan(size, three, [1536, 768], 256, fastDrives);
    expect(twelve.recommended).toMatchObject({
      grid: [2, 2],
      spindles: 12,
      rounds: 1,
      onTime: true,
      maxBytes: 338666954752,
    });
    expect(twelve.packedBytes + 12 * 4096).toBe(3428995461120);
    expect(twelve.maxReadBytes).toBe(1179648);
    expect(twelve.bestTime.latencyMs).toBeCloseTo(27.78, 2);
    expect(() =>
      spindlePlan(size, three, [768, 1200], 256, fastDrives),
    ).toThrow(/block side/);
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

  it("reserves equal grids for each plane, headers and both copies", () => {
    const dims: Size = [1, 1, 65];
    const block: BlockSize = ["full", 128];
    // XY occupies 65 pages, XZ and YZ just one each. Each orientation
    // still needs a complete grid. A partial page cannot hold a band.
    const plan = (bytes: number, copies = 1) =>
      spindlePlan(
        dims,
        three,
        block,
        128,
        { ...fastDrives, driveTB: bytes / 1e12 },
        undefined,
        copies,
      );
    expect(plan(1e12).capacityFloor).toBe(3);
    expect(plan(34 * 4096 - 1).capacityFloor).toBe(9);
    expect(plan(34 * 4096).capacityFloor).toBe(6);
    const mirrored = plan(34 * 4096 - 1, 2);
    expect(mirrored.capacityFloor).toBe(18);
    expect(mirrored.recommended?.spindles).toBe(18);
    expect(() => plan(8191)).toThrow(/8192 bytes/);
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
