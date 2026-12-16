// SPDX-License-Identifier: Apache-2.0
/**
 * Pixel-center sampling for an axis-aligned section of a local HDD pyramid.
 * The worker scheduling I/O and the frontend issuing draws must agree even
 * when a pixel lies exactly on a tile or plane boundary. Inverting a float32
 * view-projection matrix independently can select an adjacent (cold) plane.
 */
import type { ProjectionParameters } from "#src/projection_parameters.js";
import type { TransformedSource } from "#src/sliceview/base.js";

type SectionSource = Pick<
  TransformedSource,
  | "source"
  | "chunkLayout"
  | "chunkDisplayDimensionIndices"
  | "lowerClipDisplayBound"
  | "upperClipDisplayBound"
>;

interface Span {
  begin: number;
  end: number;
}
interface Axis {
  dimension: number;
  spans: Map<number, Span>;
  coordinate(pixel: number): number;
}
export interface SectionGrid {
  x: Axis;
  y: Axis;
  normal: number;
  plane: number;
  depth: number;
  scale: number;
  axes: Float32Array;
  positions: Float32Array;
}

// One entry per transformed source. Both the projection and its matrices are
// mutable and reused between frames. Only reuse results for identical inputs.
const grids = new WeakMap<SectionSource, { key: string; grid: SectionGrid }>();

// Rounding a sample up to the next integer would change the voxel index.
function preserveFloor(value: number) {
  const next = Math.floor(value) + 1;
  return next > 0 && Math.fround(value) === next
    ? next * (1 - 2 ** -24)
    : value;
}

/** Resolve the same framebuffer sample for the mouse as for the shader. */
export function sectionPick(
  grid: SectionGrid,
  x: number,
  y: number,
  out: Float32Array,
) {
  out[grid.x.dimension] = preserveFloor(grid.x.coordinate(x) * grid.scale);
  out[grid.y.dimension] = preserveFloor(grid.y.coordinate(y) * grid.scale);
  out[grid.normal] = grid.depth * grid.scale;
}

function axisIndex(view: ProjectionParameters, column: number, zoom: number) {
  let axis = -1;
  // The quarter-turn quaternions of the YZ and XZ panels have a small
  // residual (~3.4e-8) when converted to single precision.
  for (let i = 0; i < 3; ++i) {
    const step = view.invViewMatrix[column * 4 + i] / zoom;
    if (Math.abs(step) < 1e-7) continue;
    if (axis !== -1 || !(Math.abs(Math.abs(step) - 1) < 1e-6)) return -1;
    axis = i;
  }
  return axis;
}

function sampleAxis(
  dimension: number,
  pixels: number,
  center: number,
  step: number,
  limit: number,
  side: number,
  addresses: Float32Array,
): Axis {
  const spans = new Map<number, Span>();
  let previous = -1;
  let span: Span;
  const record = (i: number, position: number) => {
    const tile = Math.floor(position / side);
    if (tile !== previous) {
      span = { begin: (2 * i) / pixels - 1, end: 0 };
      spans.set(tile, span);
      previous = tile;
    }
    span.end = (2 * (i + 1)) / pixels - 1;
    const local = position - tile * side;
    addresses[i] = preserveFloor(local);
  };
  for (let i = 0; i < pixels; ++i) {
    const position = center + (i - (pixels - 1) / 2) * step;
    if (position >= 0 && position < limit) record(i, position);
  }
  // Even-sized panels have no central sample. When the entire volume
  // lies between two samples, match the native viewer's one-pixel fallback.
  let fallback = -1;
  if (!spans.size && center >= 0 && center < limit && pixels > 0) {
    fallback = step > 0 ? pixels / 2 : pixels / 2 - 1;
    record(fallback, center);
  }
  return {
    dimension,
    spans,
    coordinate: (pixel) =>
      pixel === fallback ? center : center + (pixel - (pixels - 1) / 2) * step,
  };
}

function sectionBasis(view: ProjectionParameters, t: SectionSource) {
  const { spec } = t.source;
  if (!spec.singleScale || spec.rank !== 3 || !("sectionZoom" in view)) return;
  const { width, height, sectionZoom: zoom } = view;
  if (
    typeof zoom !== "number" ||
    !(zoom > 0) ||
    width <= 0 ||
    height <= 0 ||
    width !== view.logicalWidth ||
    height !== view.logicalHeight
  )
    return;
  const { transform, size, finiteRank } = t.chunkLayout;
  const scale = transform[0];
  if (
    finiteRank !== 3 ||
    !(scale > 0) ||
    !transform.every(
      (v, i) => v === (i === 15 ? 1 : i % 5 === 0 ? scale : 0),
    ) ||
    !t.chunkDisplayDimensionIndices.every((d, i) => d === i) ||
    t.lowerClipDisplayBound.some((v) => v !== 0) ||
    spec.lowerVoxelBound.some((v) => v !== 0)
  )
    return;
  const u = axisIndex(view, 0, zoom),
    v = axisIndex(view, 1, zoom);
  if (u < 0 || v < 0 || u === v) return;
  const normal = 3 - u - v;
  if (size[normal] !== 1 || axisIndex(view, 2, zoom) !== normal) return;
  return { u, v, normal, scale, zoom };
}

// For an untransformed isotropic pyramid compare the actual camera zoom
// to the exact scale midpoints. At a transition the float32 lengths of two
// rotated axes can fall on opposite sides of the same midpoint.
export function sectionLevel(
  view: ProjectionParameters,
  sources: readonly SectionSource[],
  target: number,
) {
  const basis = sectionBasis(view, sources[0]);
  if (
    !basis ||
    sources.some(
      (source, level) => source.chunkLayout.transform[0] !== 2 ** level,
    )
  )
    return;
  const desired = basis.zoom * 1.1 * target;
  let level = 0;
  while (level + 1 < sources.length && desired >= 1.5 * 2 ** level) ++level;
  return level;
}

export function getSectionGrid(
  view: ProjectionParameters,
  t: SectionSource,
): SectionGrid | undefined {
  const basis = sectionBasis(view, t);
  if (!basis) return;
  const { u, v, normal, scale, zoom } = basis;
  const { width, height, invViewMatrix: m } = view;
  const {
    chunkLayout: { size },
    source: { spec },
  } = t;
  const du = (Math.sign(m[u]) * zoom) / scale,
    dv = (-Math.sign(m[4 + v]) * zoom) / scale;
  const limits = [0, 1, 2].map((i) =>
    Math.min(t.upperClipDisplayBound[i], spec.upperVoxelBound[i]),
  );
  const key = [
    width,
    height,
    u,
    v,
    du,
    dv,
    scale,
    m[12],
    m[13],
    m[14],
    size[u],
    size[v],
    ...limits,
  ].join();
  const previous = grids.get(t);
  if (previous?.key === key) return previous.grid;
  const depth = m[12 + normal] / scale;
  const plane = Math.floor(depth);
  const stride = Math.max(width, height);
  const positions = new Float32Array(2 * stride);
  const x = sampleAxis(
    u,
    width,
    m[12 + u] / scale,
    du,
    limits[u],
    size[u],
    positions,
  );
  const y = sampleAxis(
    v,
    height,
    m[12 + v] / scale,
    dv,
    limits[v],
    size[v],
    positions.subarray(stride),
  );
  if (!(depth >= 0 && depth < limits[normal])) x.spans.clear();
  const axes = new Float32Array(9);
  axes[u] = axes[3 + v] = 1;
  axes[6 + normal] = depth - plane;
  const grid = { x, y, normal, plane, depth, scale, axes, positions };
  grids.set(t, { key, grid });
  return grid;
}
