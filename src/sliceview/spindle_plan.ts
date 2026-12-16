// SPDX-License-Identifier: Apache-2.0

import type { DriveProbe } from "#src/sliceview/spindle_probe.js";

// The units in this file are decimal MB/s and TB, and milliseconds.
// The viewer and hdd/layout.py both use XYZ coordinates.
export type Size = [number, number, number];
export type Grid = [number, number];
export type BlockSize = number | [number | "full", number];

export function isBand(block: BlockSize) {
  return Array.isArray(block) && block[0] === "full";
}

export function blockShape(block: BlockSize): [number, number] {
  if (!Array.isArray(block)) return [block, block];
  return [block[0] === "full" ? 2 ** 24 : block[0], block[1]];
}

export function blockArgument(block: BlockSize) {
  return Array.isArray(block) ? block.join("x") : String(block);
}

export function blockLabel(block: BlockSize) {
  if (isBand(block)) return "Band " + blockShape(block)[1];
  return Array.isArray(block) ? block.join("×") : block + "²";
}

export function tileLabel(block: BlockSize, tile: number) {
  const height = blockShape(block)[1];
  return isBand(block) && tile !== height ? tile + "×" + height : tile + "²";
}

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
  probe?: DriveProbe;
  /** When set, minimize latency across grids within this many physical drives. */
  driveLimit?: number;
  rpm: number;
  seekMs: number;
  // Optional. Limit travel to the space occupied by a single contiguous
  // stripe on an otherwise idle, dedicated drive. See driveTest below.
  nearSeekMs?: number;
  rateMB: number;
  driveTB: number;
  controllerGB: number;
  softwareMs: number;
  refreshHz: number;
  // One interval to wait for refresh, optionally a second for scanout.
  displayIntervals?: number;
  targetMs: number;
}

export type HardwareField = Exclude<keyof Hardware, "probe">;

export function displayBudgetMs({
  refreshHz,
  displayIntervals = 1,
}: Pick<Hardware, "refreshHz" | "displayIntervals">) {
  if (displayIntervals !== 1 && displayIntervals !== 2)
    throw new Error("Choose one or two display intervals.");
  return (1000 * displayIntervals) / refreshHz;
}

/** Never let the displayed rounding turn an on-time result into a miss. */
export function deadlineTime(ms: number, goal: number, digits = 2) {
  const text = ms.toFixed(digits);
  if (ms < goal && Number(text) >= goal) return "<" + goal;
  if (ms > goal && Number(text) <= goal) return ">" + goal;
  if (ms === goal && Number(text) !== goal) return String(goal);
  return text;
}

export function deadlineGap(ms: number, goal: number) {
  const gap = Math.abs(ms - goal);
  const rounded = gap.toFixed(2);
  return gap > 0 && rounded === "0.00" ? "<0.01" : rounded;
}

/** A display change can only help when GPU completion already fits.
 * Check whole Hz with the same strict comparison used for counting misses.
 */
export function displayAdvice(
  peakMs: number,
  targetMs: number,
  intervals: number,
) {
  if (peakMs >= targetMs)
    return "Changing refresh rate alone cannot bring every recorded jump with reads under the deadline.";
  const fits = (hz: number) => peakMs + (1000 * intervals) / hz < targetMs;
  let lo = 1,
    hi = 1_000_000;
  if (!fits(hi))
    return "The slowest jump leaves less than 0.003 ms for the display.";
  while (lo < hi) {
    const middle = Math.floor((lo + hi) / 2);
    if (fits(middle)) hi = middle;
    else lo = middle + 1;
  }
  return (
    "To keep all recorded jumps with reads below " +
    targetMs +
    " ms, the model needs at least " +
    lo +
    " Hz (rounded up to whole Hz, " +
    (intervals === 2 ? "two display intervals" : "one display interval") +
    ")."
  );
}

/** Use the same conservative rounding for live timings and saved trials.
 * Subtract service time per frame before taking the order statistics.
 */
export function viewerBudgets(overheads: number[]) {
  if (
    overheads.length < 10 ||
    !overheads.every((x) => Number.isFinite(x) && x >= 0)
  )
    return undefined;
  const times = overheads.slice().sort((a, b) => a - b);
  const round = (value: number) => Math.ceil(value * 10) / 10;
  const p95 = round(times[Math.ceil(0.95 * times.length) - 1]);
  return p95 > 0 ? { max: round(times[times.length - 1]), p95 } : undefined;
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

/** Match a fixed simulated travel limit in hdd/reader.py. The entire
 * reserved span is charged even when a smaller pack is used for testing.
 * The layout-dependent nearSeekMs model is a separate alternative.
 */
export function simulatedSpan(simulation: string, percent: number) {
  if (!(percent > 0 && percent <= 100))
    throw new Error("Choose simulated travel above 0 and up to 100 percent.");
  const capacity = simulation.startsWith("7200");
  const hw = capacity ? capacityDrives : fastDrives;
  // Work in microseconds so e.g. a 25% span at 15k RPM rounds to 3800.
  const near = capacity ? 1000 : 600;
  const share = percent / 100;
  const seek = near + (hw.seekMs * 1000 - near) * Math.sqrt(share);
  return {
    ...hw,
    driveTB: Number((hw.driveTB * share).toPrecision(12)),
    seekMs: Math.ceil(seek) / 1000,
  };
}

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
  block: BlockSize,
  [nx, ny]: Grid,
) {
  const [u, v, n] = panelAxes[plane];
  const [bw, bh] = blockShape(block);
  let total = 4096;
  for (const size of sizes) {
    if (isBand(block)) {
      // For row j of plane k use drive (k - j) mod ny. Complete
      // cycles are balanced. Drive zero gets the largest overlap
      // of the remaining rows with the remaining planes, including
      // the shorter final row if there are more planes than rows.
      const rows = Math.floor(size[v] / bh);
      const q = Math.floor(size[n] / ny);
      const r = size[n] % ny;
      const full =
        rows * q + Math.floor(rows / ny) * r + Math.min(rows % ny, r);
      const partial = q + Number(rows % ny < r);
      total +=
        full * align(size[u] * bh) + partial * align(size[u] * (size[v] % bh));
      continue;
    }
    const w = longestStripe(size[u], bw, nx);
    const h = longestStripe(size[v], bh, ny);
    const row = (height: number) =>
      Math.floor(w / bw) * align(bw * height) + align((w % bw) * height);
    total += size[n] * (Math.floor(h / bh) * row(bh) + row(h % bh));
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
export class ProbeLimitError extends BatchLimitError {}

export function spindlePlan(
  size: Size,
  panels: PanelSize[],
  block: BlockSize,
  tile: number,
  hardware: Hardware,
  installed?: Grid,
  copies = 1,
) {
  if (copies !== 1 && copies !== 2)
    throw new Error("Use one or two copies per stripe.");
  const { probe, driveLimit, ...settings } = hardware;
  if (
    driveLimit !== undefined &&
    (!Number.isSafeInteger(driveLimit) || driveLimit < 1)
  )
    throw new Error("Use a positive integer for the drive limit.");
  if (
    !panels.length ||
    !Object.values(settings).every((x) => Number.isFinite(x) && x > 0)
  ) {
    throw new Error("Enter positive drive and timing values.");
  }
  if (
    !probe &&
    hardware.nearSeekMs !== undefined &&
    hardware.nearSeekMs > hardware.seekMs
  )
    throw new Error("Short seek time must be at most the full seek time.");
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
  const shape = blockShape(block);
  const bands = isBand(block);
  if (
    shape.length !== 2 ||
    shape
      .slice(bands ? 1 : 0)
      .some(
        (side) =>
          !Number.isInteger(side) ||
          side <= 0 ||
          side > 2048 ||
          side % 2 ||
          side % tile,
      )
  ) {
    throw new Error(
      "Each block side must be even, at most 2048 and a multiple of the tile side.",
    );
  }
  const [bw, bh] = shape;
  if (
    installed &&
    (installed.length !== 2 ||
      installed.some(
        (x) => !Number.isInteger(x) || x < 1 || x > (bands ? 4096 : 64),
      ) ||
      (bands && installed[0] !== 1))
  ) {
    throw new Error("Invalid spindle grid.");
  }
  const sizes = pyramid(size, tile);
  const hw = hardware;
  const fixedMs = hw.softwareMs + displayBudgetMs(hw);
  const near = probe ? undefined : hw.nearSeekMs;
  const capacity = probe?.spanBytes ?? hw.driveTB * 1e12;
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
    const x = count(size[u], width, bw);
    const y = count(size[v], height, bh);
    const tileRows = bands ? y : count(size[v], height, tile);
    const tileColumns = count(size[u], width, tile);
    const tiles = tileColumns * tileRows;
    // A coalesced read lies inside both the physical block and the band
    // of requested tile rows, including all intervening columns. Even at
    // a clipped right edge its first byte rounds back by at most 4095.
    const w = Math.min(bw, size[u]);
    const h = Math.min(bh, size[v]);
    const span = bands ? tileColumns * tile * h : w * tileRows * tile;
    const bytes = Math.min(align(w * h), align(span + 4095));
    if (bands && bytes > 64 * 1024 ** 2)
      throw new BatchLimitError(
        "This window exceeds the 64 MiB band read limit.",
      );
    return { x, y, bytes, tiles };
  });
  // Mirror Layout.batch_limit in hdd/layout.py. Splitting a block between
  // batches could require a second seek, even with a wide enough grid.
  const tileCount = loads.reduce((s, p) => s + p.tiles, 0);
  const batchLimit = Math.min(
    2048,
    Math.floor((128 << 20) / (tile * (bands ? bh : tile))),
  );
  if (tileCount > batchLimit) {
    throw new BatchLimitError(
      "This viewport can exceed the local batch limit of " +
        batchLimit +
        " tiles. Reduce the panel size or use larger tiles.",
    );
  }
  const blockCount = loads.reduce((s, p) => s + p.x * p.y, 0);
  const maxReadBytes = Math.max(...loads.map((p) => p.bytes));
  if (probe && maxReadBytes > probe.readBytes)
    throw new ProbeLimitError(
      "This layout needs reads up to " +
        maxReadBytes +
        " bytes. The drive test covered " +
        probe.readBytes +
        " bytes. Test larger reads or search for smaller blocks.",
    );
  // Budget the full transfer from each copy. The earlier completion can
  // shorten a wait but cannot improve the worst-case seek bound.
  const readBytes = copies * loads.reduce((s, p) => s + p.x * p.y * p.bytes, 0);
  const controllerMs = readBytes / (hw.controllerGB * 1e6);
  const viewBytes = views.map(
    (p) => largestStripeBytes(sizes, p, block, [1, 1]) - 4096,
  );
  const packedBytes = copies * viewBytes.reduce((s, bytes) => s + bytes, 0);
  // Each view has its own copy of the same drive grid. Each file needs
  // a 4 KiB header and whole 4 KiB pages. Even perfectly balanced files
  // must fit the largest orientation, including any padding.
  const payload = (Math.floor(capacity / 4096) - 1) * 4096;
  if (payload < 4096)
    throw new Error(
      "Allow at least 8192 bytes per drive for a header and data.",
    );
  const capacityFloor =
    copies * views.length * Math.ceil(Math.max(...viewBytes) / payload);
  const oneRound: Grid = [
    Math.max(...loads.map((p) => p.x)),
    Math.max(...loads.map((p) => p.y)),
  ];
  function evaluate(grid: Grid) {
    const [nx, ny] = grid;
    const spindles = nx * ny * views.length * copies;
    const maxBytes = Math.max(
      ...views.map((p) => largestStripeBytes(sizes, p, block, grid)),
    );
    // The linear byte fraction is only a proxy for radial arm distance.
    // A square-root curve is illustrative. Do not assume that the unused
    // tracks help if other I/O can take the head outside the chosen range.
    const fraction = maxBytes / capacity;
    const seekMs = probe
      ? 0
      : near === undefined
        ? hw.seekMs
        : near + (hw.seekMs - near) * Math.sqrt(Math.min(1, fraction));
    const positioningMs = probe?.roundMs ?? seekMs + 60000 / hw.rpm;
    const rounds = Math.max(
      ...loads.map((p) => Math.ceil(p.x / nx) * Math.ceil(p.y / ny)),
    );
    // A measured round already includes dispatch, seek, rotation, and
    // transfer. Charge the shared controller for all bytes in excess of
    // one such round. Apply the observed duration even to smaller reads.
    const transferMs = probe
      ? Math.max(
          0,
          (readBytes - probe.drives * probe.readBytes) /
            (hw.controllerGB * 1e6),
        )
      : Math.max(controllerMs, (rounds * maxReadBytes) / (hw.rateMB * 1000));
    const latencyMs = positioningMs * rounds + transferMs + fixedMs;
    const readBudgetMs =
      (hw.targetMs - fixedMs - (probe ? transferMs : 0)) / rounds;
    const seekBudgetMs = probe
      ? 0
      : readBudgetMs - transferMs / rounds - 60000 / hw.rpm;
    return {
      grid,
      spindles,
      activeDrives:
        copies *
        loads.reduce((s, p) => s + Math.min(p.x, nx) * Math.min(p.y, ny), 0),
      maxBytes,
      fraction,
      seekMs,
      positioningMs,
      rounds,
      transferMs,
      latencyMs,
      readBudgetMs,
      seekBudgetMs,
      fits: maxBytes <= capacity,
      onTime: latencyMs < hw.targetMs,
    };
  }
  // For a fixed number of columns, the maximum bytes and number of seeks
  // per disk are non-increasing in the number of rows. For bands, drive
  // zero contains the pairs (band j, plane k) where k - j = m * ny.
  // For each integer m >= 0, increasing ny can only remove pairs. For
  // m < 0, hold k fixed and j increases, so a band can only shrink or
  // disappear. This remains true across clipped rows and pyramid levels.
  // With short stroking, even drives beyond the single-round count can
  // improve seek time by shortening the span on each drive.
  const bestTime = evaluate(
    near === undefined ? oneRound : bands ? [1, 4096] : [64, 64],
  );
  let recommended: ReturnType<typeof evaluate> | undefined;
  const maxRows = bands ? 4096 : 64;
  for (let x = 1; x <= (bands ? 1 : 64); ++x) {
    const perRow = x * views.length * copies;
    let rows = maxRows;
    let fastest: number | undefined;
    if (driveLimit !== undefined) {
      // For this column count, the largest allowed grid has the lowest
      // latency. It may still need multiple rounds or miss the target.
      // Find the smallest grid attaining that latency, including ties
      // where assigning extra drives does not shorten the longest stripe.
      rows = Math.min(rows, Math.floor(driveLimit / perRow));
      if (rows === 0) break;
      const last = evaluate([x, rows]);
      if (!last.fits || (recommended && last.latencyMs > recommended.latencyMs))
        continue;
      fastest = last.latencyMs;
    } else if (recommended && perRow > recommended.spindles) break;
    let lo = 1,
      hi = rows + 1;
    while (lo < hi) {
      const y = Math.floor((lo + hi) / 2);
      const candidate = evaluate([x, y]);
      const meetsGoal =
        fastest !== undefined
          ? candidate.latencyMs <= fastest
          : bestTime.onTime
            ? candidate.onTime
            : candidate.rounds === 1;
      if (candidate.fits && meetsGoal) {
        hi = y;
      } else {
        lo = y + 1;
      }
    }
    if (lo > rows) continue;
    const candidate = evaluate([x, lo]);
    if (
      !recommended ||
      (fastest !== undefined && candidate.latencyMs < recommended.latencyMs) ||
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
    capacityFloor,
    views,
    copies,
    blockCount,
    readCount: copies * blockCount,
    maxReadBytes,
    readBytes,
    packedBytes,
    fixedMs,
    positioningMs: (recommended ?? bestTime).positioningMs,
    shortStroke: near !== undefined,
    probe,
    controllerMs,
    tileCount,
    batchLimit,
  };
}

export function diskPaths(first: number, count: number) {
  const num = (n: number) => String(n).padStart(2, "0");
  return (
    "/mnt/disk" +
    (count === 1
      ? num(first)
      : "{" + num(first) + ".." + num(first + count - 1) + "}")
  );
}

export function driveArguments(spindles: number, copies: number) {
  const drives = spindles / copies;
  return (
    "--drives " +
    diskPaths(1, drives) +
    (copies === 2 ? " --mirror-drives " + diskPaths(drives + 1, drives) : "")
  );
}

/** Test the planned file sizes and devices without allocating pack data. */
export function mountCheckCommand(
  size: Size,
  panel: [number, number],
  spindles: number,
  copies: number,
  layoutArguments: string,
) {
  return [
    "python -m hdd plan --size " +
      size.join("x") +
      " --panel " +
      panel.join("x"),
    layoutArguments,
    driveArguments(spindles, copies) + " --require-hdd",
  ].join(" \\\n  ");
}

/** Match the selected renderer, layout and deadline using existing files.
 * All paths are placeholders. No local filenames or server URLs enter the shell command.
 */
export function arrayTrialCommand(
  size: Size,
  screen: [number, number],
  hardware: Hardware,
  copies: number,
  { spindles, maxBytes }: Pick<BlockOption, "spindles" | "maxBytes">,
  layoutArguments: string,
  temporary = false,
) {
  const continuation = " \\\n  ";
  const { probe, nearSeekMs, targetMs, refreshHz, displayIntervals } = hardware;
  const drives = spindles / copies;
  const files = (first: number) =>
    diskPaths(first, drives) + (temporary ? "" : "/existing.bin");
  return [
    "python -m hdd trial " +
      (temporary ? "--allocate-scratch " : "") +
      files(1),
    ...(copies === 2 ? ["--mirror-files " + files(drives + 1)] : []),
    "--size " + size.join("x") + " " + layoutArguments,
    ...(probe || nearSeekMs !== undefined
      ? [
          "--require-contiguous --max-span-bytes " +
            (probe?.spanBytes ?? maxBytes),
        ]
      : []),
    "--screen " +
      screen.join("x") +
      " --target-ms " +
      targetMs +
      " --refresh-hz " +
      refreshHz +
      (displayIntervals === 2 ? " --include-scanout" : ""),
    "--suite --count 250 --verify --compare-ram",
    "--require-hdd --require-target --output trial.json",
  ].join(continuation);
}

/** Translate the timing model into a read-only test on a candidate drive. */
export function driveTest(
  plan: ReturnType<typeof spindlePlan>,
  fixedSpanBytes = 0,
) {
  const grid = plan.recommended;
  if (!grid) return;
  const budget = Math.floor(grid.readBudgetMs * 1000) / 1000;
  if (plan.probe) {
    return {
      description:
        "Using the slowest tested read for each round, including transfer. " +
        (grid.activeDrives > plan.probe.drives
          ? "This assumes " +
            grid.activeDrives +
            " active drives can match the test on " +
            plan.probe.drives +
            ". "
          : "") +
        (budget > 0
          ? "Each round has " + budget + " ms. "
          : "The remaining budget cannot cover a disk read. ") +
        "Test the full array to check the estimate.",
    };
  }
  if (budget <= 0) {
    return { description: "Viewer and refresh leave no time for disk reads." };
  }
  const seek = Math.floor(grid.seekBudgetMs * 1000) / 1000;
  const description =
    (plan.shortStroke
      ? "Short-stroke estimate assumes an idle head stays within " +
        (grid.fraction * 100).toPrecision(3) +
        "% of each drive. Estimated seek " +
        grid.seekMs.toFixed(2) +
        " ms. Verify contiguous placement and measure this span. "
      : "") +
    "Each round of parallel reads must finish in under " +
    budget +
    " ms." +
    (seek > 0
      ? " After transfer and one revolution, each seek has under " +
        seek +
        " ms."
      : " The modeled transfer and rotation leave no time for a seek.");
  const span = Math.max(grid.maxBytes, 20 * plan.maxReadBytes, fixedSpanBytes);
  const command =
    "python -m hdd probe /path/to/existing-file --read-bytes " +
    plan.maxReadBytes +
    " --span-bytes " +
    span +
    " --budget-ms " +
    budget +
    " --require-hdd --require-target" +
    (plan.shortStroke ? " --require-contiguous" : "") +
    " --output drive-test.json";
  return { description, command };
}

export type BlockOption = {
  block: BlockSize;
  tile: number;
  grid: Grid;
  spindles: number;
  latencyMs: number;
  onTime: boolean;
  maxBytes: number;
  tileCount: number;
  readCount: number;
};

/** Yield after each shape so a large search can share time with the UI. */
export function* blockOptions(
  size: Size,
  panels: PanelSize[],
  hardware: Hardware,
  copies = 1,
  tiles = [256, 128],
  bandsOnly = false,
): Generator<BlockOption | undefined> {
  for (const tile of tiles) {
    if (!Number.isInteger(tile) || tile < 64 || tile > 2048)
      throw new Error("Use a tile size from 64 to 2048 for the layout search.");
    const step = tile % 2 ? tile * 2 : tile;
    for (let w = 0; w <= (bandsOnly ? 0 : 2048); w += step) {
      for (let h = step; h <= 2048; h += step) {
        const block: BlockSize = w === h ? w : [w || "full", h];
        let result: BlockOption | undefined;
        try {
          const plan = spindlePlan(
            size,
            panels,
            block,
            tile,
            hardware,
            undefined,
            copies,
          );
          if (plan.recommended) {
            const { grid, spindles, latencyMs, onTime, maxBytes } =
              plan.recommended;
            result = {
              block,
              tile,
              grid,
              spindles,
              latencyMs,
              onTime,
              maxBytes,
              tileCount: plan.tileCount,
              readCount: plan.readCount,
            };
          }
        } catch (error) {
          if (!(error instanceof BatchLimitError)) throw error;
        }
        yield result;
      }
    }
  }
}

/** Include every supported band height and tile width of 64 or more.
 * Retain the standard 128 and 256 widths for the costlier rectangular
 * search. A specified width restricts both searches to that width.
 */
export function* optimizedLayouts(
  size: Size,
  panels: PanelSize[],
  hardware: Hardware,
  copies = 1,
  tile?: number,
) {
  yield* blockOptions(
    size,
    panels,
    hardware,
    copies,
    tile === undefined ? undefined : [tile],
  );
  if (tile !== undefined) return;
  const extra = [];
  for (let t = 64; t <= 2048; ++t) {
    if (t !== 128 && t !== 256) extra.push(t);
  }
  yield* blockOptions(size, panels, hardware, copies, extra, true);
}

export interface LayoutSearch {
  size: Size;
  panels: PanelSize[];
  hardware: Hardware;
  copies: number;
  readLimit?: number;
  tile?: number;
}

/** Each deadline needs its own grid search. At a longer deadline it can
 * become possible to serve two or more reads from the same spindle.
 * A drive limit changes the usual search to fastest in the enclosure.
 * For this comparison always minimize the count, then flag any overage.
 */
export function deadlineSearches(input: LayoutSearch): LayoutSearch[] {
  const { targetMs } = input.hardware;
  return [0, 5, 10, 15].map((delta) => ({
    ...input,
    hardware: {
      ...input.hardware,
      driveLimit: undefined,
      targetMs: delta ? Number((targetMs + delta).toPrecision(15)) : targetMs,
    },
  }));
}

/** Full layout comparison for the browser, with and without a measured
 * viewer budget. Distinguish a read limit from a capacity or probe limit.
 */
export function findLayouts({
  size,
  panels,
  hardware,
  copies,
  readLimit,
  tile,
}: LayoutSearch) {
  let tried = 0;
  const candidates: BlockOption[] = [];
  for (const option of optimizedLayouts(size, panels, hardware, copies, tile)) {
    ++tried;
    if (option) candidates.push(option);
  }
  return {
    tried,
    available: candidates.length,
    options: compareBlockOptions(candidates, readLimit, hardware.driveLimit),
  };
}

/** Fast initial estimate for a volume with no existing pack. The user
 * can run the wider search separately without slowing ordinary navigation.
 */
export function initialLayout(
  size: Size,
  panels: PanelSize[],
  hardware: Hardware,
) {
  const choices = compareBlockOptions(
    blockOptions(size, panels, hardware, 1, [256, 128], true),
    undefined,
    hardware.driveLimit,
  );
  const first = choices[0];
  if (first?.onTime) return first;
  // At high display resolutions a full band can take too long to transfer.
  // Retain a conventional block candidate even if the band search failed.
  const tile = 256;
  const block = 768;
  let fallback;
  try {
    fallback = spindlePlan(size, panels, block, tile, hardware).recommended;
  } catch (error) {
    if (!(error instanceof BatchLimitError)) throw error;
  }
  return first && (!fallback || first.latencyMs < fallback.latencyMs)
    ? first
    : { block, tile };
}

/** Fewest on-time drives first, then only configurations that reduce latency.
 * With a drive limit, start with the fastest configuration that fits.
 * If the target is unreachable return the fastest example to explain the gap.
 */
export function compareBlockOptions(
  options: Iterable<BlockOption | undefined>,
  readLimit?: number,
  driveLimit?: number,
) {
  // Capacity may dictate hundreds of drives. Limit the number of I/O
  // requests issued per jump separately, including both mirrored reads.
  if (
    readLimit !== undefined &&
    (!Number.isSafeInteger(readLimit) || readLimit < 1)
  ) {
    throw new Error("Use a positive integer for the read limit.");
  }
  const candidates = [...options].filter(
    (x): x is BlockOption =>
      x !== undefined &&
      (readLimit === undefined || x.readCount <= readLimit) &&
      (driveLimit === undefined || x.spindles <= driveLimit),
  );
  const byTime = (a: BlockOption, b: BlockOption) =>
    a.latencyMs - b.latencyMs ||
    a.tileCount - b.tileCount ||
    a.maxBytes - b.maxBytes;
  candidates.sort((a, b) => a.spindles - b.spindles || byTime(a, b));
  const choices: BlockOption[] = [];
  let best = Infinity;
  for (const candidate of candidates) {
    if (candidate.onTime && candidate.latencyMs < best) {
      best = candidate.latencyMs;
      choices.push(candidate);
    }
  }
  if (!choices.length && candidates.length) {
    choices.push(
      candidates.reduce((a, b) => (b.latencyMs < a.latencyMs ? b : a)),
    );
  }
  return driveLimit === undefined ? choices : choices.reverse();
}
