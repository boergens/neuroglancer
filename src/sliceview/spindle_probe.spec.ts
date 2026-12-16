// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import type { PanelSize, Size } from "#src/sliceview/spindle_plan.js";
import {
  capacityDrives,
  driveTest,
  fastDrives,
  spindlePlan,
} from "#src/sliceview/spindle_plan.js";
import { probeSummary, readDriveProbe } from "#src/sliceview/spindle_probe.js";

// Artificial two-drive fixture. Keep the summary rounded to make sure
// decisions use the actual maximum, including a sub-millisecond tail.
function fixture() {
  const read = 593920;
  return {
    summary: {
      direct: true,
      count: 2,
      read_bytes: read,
      span_bytes: [500e9, 450e9].map((x) => Math.floor(x / 4096) * 4096),
      requested_bytes: read * 4,
      kernel_read_bytes: read * 4,
      independent_hdds_reported: true,
      storage_io_accounted: true,
      topology: {
        rotating: 2,
        nonRotating: 0,
        shared: false,
        multiDevice: false,
        unknownStripes: 0,
      },
      placement: { unknown: 0, breaks: 1 },
      elapsed_ms: { max: 12 },
    },
    results: [
      { ms: 12.0004, drives_ms: [9, 10] },
      { ms: 8, drives_ms: [7, 7] },
    ],
  };
}
const size: Size = [10000, 10000, 10000];
const panels: PanelSize[] = (["xy", "xz", "yz"] as const).map((plane) => ({
  plane,
  width: 960,
  height: 540,
  renderScaleTarget: 1,
}));

describe("measured disk sizing", () => {
  it("identifies tests on newly prepared files", () => {
    const data = fixture();
    const probe = readDriveProbe({
      ...data,
      summary: { ...data.summary, scratch: { windows: 6 } },
    });
    expect(probeSummary(probe)).toContain(
      "Drive caches may retain recent writes.",
    );
    expect(probeSummary(readDriveProbe(data))).not.toContain("Temporary test");
  });
  it("checks raw rounds, shortest span and actual simultaneous drives", () => {
    const report = fixture();
    const probe = readDriveProbe(report);
    expect(probe).toEqual({
      roundMs: 12.0004,
      readBytes: 593920,
      spanBytes: report.summary.span_bytes[1],
      drives: 2,
      count: 2,
      contiguous: false,
    });
    const plan = spindlePlan(
      size,
      panels,
      ["full", 384],
      128,
      { ...capacityDrives, probe },
      [1, 2],
    );
    const best = plan.recommended!;
    expect(best).toMatchObject({
      spindles: 9,
      activeDrives: 9,
      rounds: 1,
      onTime: true,
    });
    expect(best.latencyMs).toBeCloseTo(
      plan.fixedMs + probe.roundMs + (7 * 593920) / 8e6,
      8,
    );
    expect(driveTest(plan)!.description).toContain(
      "9 active drives can match the test on 2",
    );
    expect(plan.installed).toMatchObject({
      fits: false,
      rounds: 2,
      onTime: false,
    });
    const mirrored = spindlePlan(
      size,
      panels,
      ["full", 384],
      128,
      { ...fastDrives, probe },
      undefined,
      2,
    );
    expect(mirrored.recommended).toMatchObject({
      spindles: 18,
      activeDrives: 18,
    });
    expect(mirrored.recommended!.transferMs).toBeCloseTo(
      (16 * 593920) / 8e6,
      8,
    );
  });

  it("does not extend a test to greater offsets, larger reads or faster revolutions", () => {
    const probe = readDriveProbe(fixture());
    const hw = { ...fastDrives, rpm: 100000, nearSeekMs: 0.1, probe };
    expect(() => spindlePlan(size, panels, 1024, 256, hw)).toThrow(
      /test covered/,
    );
    const p = spindlePlan(size, panels, ["full", 384], 128, hw);
    expect(p.recommended?.positioningMs).toBe(probe.roundMs);
    const narrow = spindlePlan(size, panels, ["full", 384], 128, {
      ...hw,
      probe: { ...probe, spanBytes: 120e9 },
    });
    expect(narrow.recommended).toMatchObject({ spindles: 30, activeDrives: 9 });
    const exact = spindlePlan(size, panels, ["full", 384], 128, {
      ...hw,
      targetMs: p.recommended!.latencyMs,
    });
    expect(exact.recommended?.onTime).toBe(false);
  });

  it("rejects incomplete results, simulated, shared, unconfirmed or solid-state I/O", () => {
    const v = fixture();
    const s = v.summary;
    for (const change of [
      { count: 1 },
      { storage_io_accounted: false },
      { kernel_read_bytes: 4 },
      { requested_bytes: 0 },
      { direct: false },
      { simulation: "15k" },
      { independent_hdds_reported: false },
      { span_bytes: [4096] },
      { read_bytes: 13 },
      { topology: { ...s.topology, shared: true } },
      { topology: { ...s.topology, nonRotating: 1 } },
    ])
      expect(() =>
        readDriveProbe({ ...v, summary: { ...s, ...change } }),
      ).toThrow(/drive test|rotating drive|Direct storage/);
    for (const results of [
      [],
      [null, null],
      v.results.map((r) => ({ ...r, ms: NaN })),
      v.results.map((r) => ({ ...r, drives_ms: [1] })),
    ]) {
      expect(() => readDriveProbe({ ...v, results })).toThrow(/drive test/);
    }
    expect(() => readDriveProbe(null)).toThrow(/probe/);
  });
});
