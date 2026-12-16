// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import {
  makeSliceViewChunkSpecification,
  SliceViewProjectionParameters,
} from "#src/sliceview/base.js";
import { ChunkLayout } from "#src/sliceview/chunk_layout.js";
import {
  getSectionGrid,
  sectionLevel,
  sectionPick,
} from "#src/sliceview/section_grid.js";
import { mat4, vec3 } from "#src/util/geom.js";

function fixture(width = 5, height = 4, zoom = 1, level = 0) {
  const view = new SliceViewProjectionParameters();
  view.width = view.logicalWidth = width;
  view.height = view.logicalHeight = height;
  view.sectionZoom = zoom;
  const m = view.invViewMatrix;
  m[0] = m[5] = m[10] = zoom;
  m[12] = m[13] = 16;
  m[14] = 0;
  const size = vec3.fromValues(16, 16, 1);
  const spec = makeSliceViewChunkSpecification({
    rank: 3,
    chunkDataSize: size,
    upperVoxelBound: vec3.fromValues(1024, 512, 256),
  });
  spec.singleScale = true;
  const t = mat4.create();
  t[0] = t[5] = t[10] = 2 ** level;
  const source = {
    source: { spec, dispose: () => {} },
    chunkLayout: new ChunkLayout(size, t, 3),
    chunkDisplayDimensionIndices: [0, 1, 2],
    lowerClipDisplayBound: vec3.create(),
    upperClipDisplayBound: spec.upperVoxelBound as vec3,
  };
  return { view, source, m };
}

describe("local section grid", () => {
  it("distinguishes fractional jumps with identical float32 matrices", () => {
    const { view, source, m } = fixture(5, 5, 0.25);
    source.upperClipDisplayBound.fill(2 ** 24);
    m[12] = 8388609;
    m[14] = 16777215;
    view.sectionCenter = Float64Array.of(8388609.5, 16, 16777215.5);
    const before = getSectionGrid(view, source)!;
    expect(before.plane).toBe(16777215);
    const picked = new Float32Array(3);
    sectionPick(before, 2, 2, picked);
    expect(Math.floor(picked[2])).toBe(16777215);
    expect(before.x.coordinate(0)).toBe(8388609);
    view.sectionCenter = Float64Array.of(8388609.25, 16, 16777215.5);
    const after = getSectionGrid(view, source)!;
    expect(after.x.coordinate(0)).toBe(8388608.75);
    expect(after).not.toBe(before);
    view.sectionCenter = undefined;
    expect(getSectionGrid(view, source)!.x.coordinate(0)).toBe(8388608.5);
  });
  it("splits exact tile crossings at the first pixel of the next tile", () => {
    const { view, source } = fixture();
    const grid = getSectionGrid(view, source)!;
    expect([...grid.x.spans.keys()]).toEqual([0, 1]);
    expect([...grid.y.spans.keys()]).toEqual([1, 0]);
    expect(Array.from(grid.positions)).toEqual([
      14, 15, 0, 1, 2, 1.5, 0.5, 15.5, 14.5, 0,
    ]);
    expect(grid.x.spans.get(0)!.end).toBeCloseTo(-0.2);
    expect(grid.x.spans.get(0)!.end).toBe(grid.x.spans.get(1)!.begin);
    expect(grid.y.spans.get(1)!.end).toBe(grid.y.spans.get(0)!.begin);
    expect(grid.plane).toBe(0);
  });
  it("keeps floor() correct when the float32 upload could round up", () => {
    const { view, source, m } = fixture(3, 1, 2 ** -24);
    m[12] = 15;
    const grid = getSectionGrid(view, source)!;
    const { positions } = grid;
    expect(Math.floor(positions[0])).toBe(14);
    expect(positions[1]).toBe(15);
    expect(Math.floor(positions[2])).toBe(15);
    const picked = vec3.create();
    sectionPick(grid, 0, 0, picked);
    expect(Math.floor(picked[0])).toBe(14);
  });
  it("only requests the pixels on screen even when a level spans less than one pixel", () => {
    const { view, source, m } = fixture(4, 4, 2 ** 24, 2);
    m[12] = 60;
    m[13] = 26;
    m[14] = 9;
    const grid = getSectionGrid(view, source)!;
    expect(grid.x.spans.get(0)).toEqual({ begin: 0, end: 0.5 });
    expect(grid.y.spans.get(0)).toEqual({ begin: -0.5, end: 0 });
    expect(grid.positions[2]).toBe(15);
    expect(grid.positions[5]).toBe(6.5);
    expect(grid.plane).toBe(2);
    expect(grid.axes[8]).toBe(0.25);
    const picked = vec3.create();
    sectionPick(grid, 2, 1, picked);
    expect(picked).toEqual(vec3.fromValues(60, 26, 9));
  });
  it("resolves all the YZ pixels of the first X plane despite quaternion rounding", () => {
    const { view, source, m } = fixture();
    source.chunkLayout.size.set([1, 16, 16]);
    m[12] = 0;
    m[14] = 16;
    m[0] = m[10] = 3.42e-8;
    m[8] = 1;
    m[2] = -1;
    const grid = getSectionGrid(view, source)!;
    expect(grid.normal).toBe(0);
    expect(grid.plane).toBe(0);
    expect([...grid.x.spans.keys()]).toEqual([1, 0]);
    expect(Array.from(grid.positions.subarray(0, 5))).toEqual([
      2, 1, 0, 15, 14,
    ]);
    const picked = vec3.create();
    sectionPick(grid, 0, 0, picked);
    expect(picked).toEqual(vec3.fromValues(0, 17.5, 18));
    m[12] = -0.125;
    expect(getSectionGrid(view, source)!.x.spans.size).toBe(0);
    m[12] = 1024;
    expect(getSectionGrid(view, source)!.x.spans.size).toBe(0);
  });
  it("invalidates span and address caches for changed projections and clipping", () => {
    const { view, source, m } = fixture();
    const grid = getSectionGrid(view, source);
    expect(getSectionGrid(view, source)).toBe(grid);
    m[12] = 1;
    const moved = getSectionGrid(view, source)!;
    expect(moved.x.spans.get(0)!.begin).toBeCloseTo(-0.6);
    source.upperClipDisplayBound = vec3.fromValues(2.5, 32, 32);
    expect(getSectionGrid(view, source)!.x.spans.get(0)!.end).toBeCloseTo(0.6);
  });
  it("chooses a common exact pyramid level at the zoom midpoint", () => {
    const { view, source } = fixture(32, 64, 1.5 / 1.1);
    const sources = [source, fixture(32, 64, 1, 1).source];
    const before = view.sectionZoom;
    expect(sectionLevel(view, sources, 1)).toBe(1);
    view.sectionZoom = before * (1 - 2e-8);
    expect(sectionLevel(view, sources, 1)).toBe(0);
    expect(sectionLevel(view, sources, 2)).toBe(1);
  });
  it("leaves ordinary, cropped, oblique, and translated layers on the general path", () => {
    const { view, source, m } = fixture();
    source.source.spec.singleScale = false;
    expect(getSectionGrid(view, source)).toBeUndefined();
    source.source.spec.singleScale = true;
    ++view.logicalWidth;
    expect(getSectionGrid(view, source)).toBeUndefined();
    --view.logicalWidth;
    m[1] = 1e-5;
    expect(getSectionGrid(view, source)).toBeUndefined();
    m[1] = 0;
    source.chunkLayout.transform[12] = 1;
    expect(getSectionGrid(view, source)).toBeUndefined();
  });
});
