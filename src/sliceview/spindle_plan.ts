// SPDX-License-Identifier: Apache-2.0

// The units in this file are decimal MB/s and TB, and milliseconds.
// The viewer and hdd/layout.py both use XYZ coordinates.
export type Size = [number, number, number];
export type Grid = [number, number];
export const panelAxes = {
  xy: [0, 1, 2],
  xz: [0, 2, 1],
  yz: [2, 1, 0],
} as const;
export type Plane = keyof typeof panelAxes;

export interface PanelSize {
  plane: Plane;
  width: number;
  height: number;
  renderScaleTarget: number;
}

export interface Hardware {
  rpm: number;
  seekMs: number;
  rateMB: number;
  driveTB: number;
  controllerGB: number;
  softwareMs: number;
  refreshHz: number;
  targetMs: number;
}

export const fastDrives: Hardware = {
  rpm: 15000,
  seekMs: 7,
  rateMB: 210,
  driveTB: 0.9,
  controllerGB: 8,
  softwareMs: 7,
  refreshHz: 240,
  targetMs: 30,
};

export const capacityDrives: Hardware = {
  ...fastDrives,
  rpm: 7200,
  seekMs: 18,
  rateMB: 108,
  driveTB: 18,
};

function align(n: number) {
  return Math.ceil(n / 4096) * 4096;
}

// The first spindle along either axis always holds the longest stripe,
// including any partial block at the far edge of the volume.
function longestStripe(n: number, side: number, count: number) {
  const period = side * count;
  return Math.floor(n / period) * side + Math.min(side, n % period);
}

/** Exact bytes on the fullest spindle, including clipped blocks and padding. */
export function largestStripeBytes(
  sizes: Size[],
  plane: Plane,
  side: number,
  [nx, ny]: Grid,
) {
  const [u, v, n] = panelAxes[plane];
  let total = 4096;
  for (const size of sizes) {
    const w = longestStripe(size[u], side, nx);
    const h = longestStripe(size[v], side, ny);
    const row = (height: number) =>
      Math.floor(w / side) * align(side * height) + align((w % side) * height);
    total += size[n] * (Math.floor(h / side) * row(side) + row(h % side));
  }
  return total;
}

export function pyramid(size: Size, tile: number) {
  if (
    !Number.isSafeInteger(tile) ||
    tile < 2 ||
    size.length !== 3 ||
    size.some((n) => !Number.isSafeInteger(n) || n <= 0 || n > 2 ** 24)
  ) {
    throw new Error(
      "Use three positive dimensions up to 2²⁴ and an integer tile side of at least 2.",
    );
  }
  const levels = [size];
  while (Math.max(...size) > tile) {
    size = size.map((x) => Math.ceil(x / 2)) as Size;
    levels.push(size);
  }
  return levels;
}

export class BatchLimitError extends Error {}

export function spindlePlan(
  size: Size,
  panels: PanelSize[],
  side: number,
  tile: number,
  hardware: Hardware,
  installed?: Grid,
  copies = 1,
) {
  if (copies !== 1 && copies !== 2)
    throw new Error("Use one or two copies per stripe.");
  if (
    !panels.length ||
    !Object.values(hardware).every((x) => Number.isFinite(x) && x > 0)
  ) {
    throw new Error("Enter positive drive and timing values.");
  }
  if (
    panels.some(
      (p) =>
        !Object.hasOwn(panelAxes, p.plane) ||
        ![p.width, p.height, p.renderScaleTarget].every(
          (x) => Number.isFinite(x) && x > 0,
        ),
    )
  ) {
    throw new Error("Invalid panel dimensions or resolution target.");
  }
  if (
    !Number.isInteger(side) ||
    side <= 0 ||
    side > 2048 ||
    side % 2 ||
    side % tile
  ) {
    throw new Error(
      "Choose an even block side up to 2048 that is a multiple of the tile side.",
    );
  }
  if (
    installed &&
    (installed.length !== 2 ||
      installed.some((x) => !Number.isInteger(x) || x < 1 || x > 64))
  ) {
    throw new Error("Invalid spindle grid.");
  }
  const sizes = pyramid(size, tile);
  const hw = hardware;
  const fixedMs = hw.softwareMs + 1000 / hw.refreshHz;
  const positioningMs = hw.seekMs + 60000 / hw.rpm;
  const views = [...new Set(panels.map((p) => p.plane))];
  if (views.length !== panels.length)
    throw new Error("Use one panel per orthogonal plane.");
  // filterVisibleSources switches from S to 2S at their midpoint with a
  // 1.1 pixel-size margin. The terminal level fits in one physical block.
  // Include a straddling block for an arbitrary viewport origin.
  const loads = panels.map(({ plane, width, height, renderScaleTarget }) => {
    const [u, v] = panelAxes[plane];
    const ratio = 1.5 / (1.1 * renderScaleTarget);
    const count = (n: number, pixels: number, step: number) =>
      Math.min(Math.ceil(n / step), 1 + Math.ceil((pixels * ratio) / step));
    const x = count(size[u], width, side);
    const y = count(size[v], height, side);
    const tileRows = count(size[v], height, tile);
    const tiles = count(size[u], width, tile) * tileRows;
    // A coalesced read lies inside both the physical block and the band
    // of requested tile rows, including all intervening columns. Even at
    // a clipped right edge its first byte rounds back by at most 4095.
    const w = Math.min(side, size[u]);
    const h = Math.min(side, size[v]);
    const bytes = Math.min(align(w * h), align(w * tileRows * tile + 4095));
    return { x, y, bytes, tiles };
  });
  // Mirror Layout.batch_limit in hdd/layout.py. Splitting a block between
  // batches could require a second seek, even with a wide enough grid.
  const tileCount = loads.reduce((s, p) => s + p.tiles, 0);
  const batchLimit = Math.min(2048, Math.floor((128 << 20) / tile ** 2));
  if (tileCount > batchLimit) {
    throw new BatchLimitError(
      "This viewport can exceed the local batch limit of " +
        batchLimit +
        " tiles. Reduce the panel size or use larger tiles.",
    );
  }
  const blockCount = loads.reduce((s, p) => s + p.x * p.y, 0);
  const maxReadBytes = Math.max(...loads.map((p) => p.bytes));
  // Budget the full transfer from each copy. The earlier completion can
  // shorten a wait but cannot improve the worst-case seek bound.
  const readBytes = copies * loads.reduce((s, p) => s + p.x * p.y * p.bytes, 0);
  const controllerMs = readBytes / (hw.controllerGB * 1e6);
  const packedBytes =
    copies *
    views.reduce(
      (s, p) => s + largestStripeBytes(sizes, p, side, [1, 1]) - 4096,
      0,
    );
  const oneRound: Grid = [
    Math.max(...loads.map((p) => p.x)),
    Math.max(...loads.map((p) => p.y)),
  ];
  function evaluate(grid: Grid) {
    const [nx, ny] = grid;
    const spindles = nx * ny * views.length * copies;
    const maxBytes = Math.max(
      ...views.map((p) => largestStripeBytes(sizes, p, side, grid)),
    );
    const rounds = Math.max(
      ...loads.map((p) => Math.ceil(p.x / nx) * Math.ceil(p.y / ny)),
    );
    const transferMs = Math.max(
      controllerMs,
      (rounds * maxReadBytes) / (hw.rateMB * 1000),
    );
    const latencyMs = positioningMs * rounds + transferMs + fixedMs;
    return {
      grid,
      spindles,
      maxBytes,
      rounds,
      transferMs,
      latencyMs,
      fits: maxBytes <= hw.driveTB * 1e12,
      onTime: latencyMs < hw.targetMs,
    };
  }
  // For a fixed number of columns, the maximum bytes and number of seeks
  // per disk are non-increasing in the number of rows. Search the same
  // common rectangular grids that the packer can actually produce.
  const bestTime = evaluate(oneRound);
  let recommended: ReturnType<typeof evaluate> | undefined;
  for (let x = 1; x <= 64; ++x) {
    if (recommended && x * views.length * copies > recommended.spindles) break;
    let lo = 1,
      hi = 65;
    while (lo < hi) {
      const y = Math.floor((lo + hi) / 2);
      const candidate = evaluate([x, y]);
      if (
        candidate.fits &&
        (bestTime.onTime ? candidate.onTime : candidate.rounds === 1)
      ) {
        hi = y;
      } else {
        lo = y + 1;
      }
    }
    if (lo > 64) continue;
    const candidate = evaluate([x, lo]);
    if (
      !recommended ||
      candidate.spindles < recommended.spindles ||
      (candidate.spindles === recommended.spindles &&
        (candidate.latencyMs < recommended.latencyMs ||
          (candidate.latencyMs === recommended.latencyMs &&
            candidate.maxBytes < recommended.maxBytes)))
    ) {
      recommended = candidate;
    }
  }
  return {
    recommended,
    bestTime,
    installed: installed && evaluate(installed),
    levels: sizes.length,
    capacityFloor:
      copies * Math.ceil(packedBytes / copies / (hw.driveTB * 1e12)),
    views,
    copies,
    blockCount,
    maxReadBytes,
    readBytes,
    packedBytes,
    fixedMs,
    positioningMs,
    controllerMs,
    tileCount,
    batchLimit,
  };
}
