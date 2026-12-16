// SPDX-License-Identifier: Apache-2.0
import type { TimedFrame } from "../schedule.js";
import { readSchedule } from "../schedule.js";

export interface Run {
  name: string;
  disk: number[];
  reference: number[];
  comparison: string;
  levels?: [number, number[]][];
  workloads?: [string, number[]][];
  overview?: { disk: number[]; ram: number[] };
  storage: string;
  setup: string;
  method: string;
  simulation: boolean;
  difference?: number;
  slowest?: {
    jump: number;
    ms: number;
    service?: number;
    ram?: number;
    stages: [string, number][];
  };
  targetMs?: number;
  jumpHz?: number;
  refreshHz?: number;
  intervals?: number;
}

interface Summary {
  gpu?: string;
  jump_hz?: number;
  verified_pixels?: number;
  target_ms?: number;
  targetMs?: number;
  refresh_hz?: number;
  refreshHz?: number;
  display_intervals?: number;
  displayIntervals?: number;
  size: number[];
  screen?: number[];
  viewport?: { width: number; height: number };
  simulation?: string;
  stroke_percent?: number;
  direct?: boolean;
  trial_files?: boolean;
  scratch?: { reserved_bytes?: number; written_bytes?: number };
  address_test?: { filled_bytes?: number; volume_bytes?: number };
  copies?: number;
  physical_files?: number;
  stripes?: number;
  views?: string[];
  block?: number | (number | string)[];
  grid?: number[];
  tile?: number;
  count?: number;
  read_errors?: number;
  mapped_requested?: boolean;
  mapped_frames?: number;
  independent_hdds_reported?: boolean;
  storage_io_accounted?: boolean;
  topology?: Topology;
  disk?: { partialFirstFrames?: number };
  io?: {
    simulation?: string;
    readErrors?: number;
    direct?: boolean;
    independentHddsReported?: boolean;
    storageIoAccounted?: boolean;
    topology?: Topology;
    placement?: { files?: number };
  };
  zoom?: string;
  stock?: boolean;
  max_reads?: boolean;
  alternate_ends?: boolean;
  viewer_ms?: { p95: number };
  overview?: { count: number; bytes: number; levels: number[] };
}

interface Topology {
  rotating: number;
  nonRotating: number;
  unknownStripes: number;
  shared: boolean;
}

interface Row extends TimedFrame {
  reads: number;
  workload?: string;
  level?: number;
  fence?: number;
  ram_ms?: number;
  dispatch_ms?: number;
  last_read_ms?: number;
  submit_ms?: number;
  service_ms?: number;
  lastUpload?: number;
  draw?: number;
  service?: number;
  overview_ms?: number;
  overviewTiles?: number;
}

function milestones(
  row: Row,
  index: number,
  ms: number,
  browser: boolean,
): Run["slowest"] {
  // Keep only timings and the original row number. No camera or file data
  // should appear in an exported offline report.
  const stages: [string, number][] = [];
  const add = (label: string, time?: number) => {
    if (
      valid(time) &&
      time > 0 &&
      time >= (stages.at(-1)?.[1] ?? 0) &&
      time <= ms
    )
      stages.push([label, time]);
  };
  if (browser) {
    add("Last texture upload", row.lastUpload);
    add("Draw submitted", row.draw);
  } else {
    add("Frame started", row.start_lag_ms);
    add("Reads dispatched", row.dispatch_ms);
    add("Final read delivered", row.last_read_ms);
    add("Draw submitted", row.submit_ms);
  }
  if (!stages.length) return undefined;
  stages.push(["GPU complete", ms]);
  const service = browser ? row.service : row.service_ms;
  return {
    jump: index + 1,
    ms,
    stages,
    service:
      valid(service) && service > 0 && service <= ms ? service : undefined,
    ram: !browser && valid(row.ram_ms) ? row.ram_ms : undefined,
  };
}

function valid(time: unknown): time is number {
  return (
    typeof time === "number" && time >= 0 && time <= Number.MAX_SAFE_INTEGER
  );
}

export function percentile(sorted: number[], p: number) {
  return sorted[Math.ceil(sorted.length * p) - 1];
}

function sort(array: number[]) {
  return array.sort((a, b) => a - b);
}

function hardware(s: Summary) {
  const sim = s.io?.simulation ?? s.simulation;
  const physical = s.io?.independentHddsReported ?? s.independent_hdds_reported;
  const direct = s.io?.direct ?? s.direct;
  const accounted = s.io?.storageIoAccounted ?? s.storage_io_accounted;
  const files = s.io?.placement?.files ?? s.physical_files ?? s.stripes;
  const t = s.io?.topology ?? s.topology;
  const stored = [
    direct ? "Direct I/O" : "Buffered or unknown I/O",
    s.address_test ? "Sparse address test, only scheduled ranges written" : "",
    s.scratch
      ? "Temporary layout trial, no packed volume. Drive caches may retain recent writes"
      : s.trial_files
        ? "Layout trial on existing files, no packed volume"
        : "",
    files
      ? files +
        (s.trial_files || s.address_test ? " test files" : " pack files")
      : "",
    t
      ? t.rotating +
        " rotating and " +
        t.nonRotating +
        " non-rotating devices reported"
      : "Device type unavailable",
    t?.shared ? "Shared storage" : "",
  ];
  if (t?.unknownStripes)
    stored.push("Unknown placement for " + t.unknownStripes + " stripes");
  if (accounted === false)
    stored.push("Storage counters below requested bytes");
  if (s.io?.readErrors || s.read_errors) stored.push("Read errors reported");
  if (s.disk?.partialFirstFrames)
    stored.push(s.disk.partialFirstFrames + " partial first frames");
  const simulated = !!sim && sim !== "none";
  let status =
    physical && direct && accounted && !simulated && !s.address_test
      ? "Independent HDDs reported by the OS"
      : "Physical HDD timing unverified";
  if (simulated) {
    const rpm = sim.startsWith("15k")
      ? "15,000"
      : sim.startsWith("7200")
        ? "7,200"
        : "";
    status = "Simulated " + (rpm ? rpm + " RPM" : sim);
    if (sim.includes("-worst"))
      status += " at maximum modeled seek and rotation";
    // Older browser files recorded the stroke only in the simulation name.
    const stroke =
      s.stroke_percent ?? Number(sim.match(/\(([\d.]+)% stroke\)$/)?.[1]);
    if (stroke > 0 && stroke <= 100) status += " over " + stroke + "% travel";
  }
  return {
    simulation: simulated,
    storage: [status, ...stored.filter(Boolean)].join(" · "),
  };
}

/** Keep only the timing arrays and a description. Never export jump
 * coordinates, raw file paths, error stacks, or image data.
 */
export function readRun(name: string, input: unknown): Run {
  const { summary: s, results } = input as { summary: Summary; results: Row[] };
  if (
    !s ||
    !Array.isArray(results) ||
    !Array.isArray(s.size) ||
    s.size.length !== 3 ||
    !s.size.every((k) => Number.isInteger(k) && k > 0)
  )
    throw new Error(
      "Expected a Neuroglancer benchmark with individual results.",
    );
  const browser = !!s.viewport;
  const screen = s.screen ?? [s.viewport?.width, s.viewport?.height];
  if (screen.length !== 2 || !screen.every(valid) || (!browser && !s.gpu))
    throw new Error("Choose a GPU benchmark including screen size.");
  if (!browser && s.count !== results.length)
    throw new Error("Incomplete benchmark.");
  const schedule = browser ? undefined : readSchedule(s.jump_hz, results);
  const disk: number[] = [],
    reference: number[] = [],
    deltas: number[] = [];
  // Browser cache hits are a separate timing population. Only group the
  // jumps requiring reads, and omit the breakdown for older partial logs.
  const levels = new Map<number, number[]>();
  const overview = { disk: [] as number[], ram: [] as number[] };
  const workloads = new Map<string, [string, number[]]>([
    ["mixed", ["Mixed zooms", []]],
    ["peak", ["Peak reads", []]],
    ["distant", ["Alternating ends", []]],
    ["sweep", ["Scale changes", []]],
  ]);
  const suite = !browser && s.zoom === "suite";
  let complete = true;
  const overviewHits: number[] = [];
  const browserHits: number[] = [];
  let slowest = -1,
    peak = -1;
  for (const [index, row] of results.entries()) {
    const ms = browser ? row.fence : row.ms;
    if (!valid(ms) || !Number.isSafeInteger(row.reads) || row.reads < 0)
      throw new Error("Invalid GPU completion or read count.");
    if (row.reads === 0) {
      if (browser) {
        reference.push(ms);
        if (valid(row.overviewTiles) && row.overviewTiles > 0)
          overviewHits.push(ms);
        else browserHits.push(ms);
      }
      continue;
    }
    disk.push(ms);
    if (ms > peak) {
      peak = ms;
      slowest = index;
    }
    if (suite) {
      const group = workloads.get(row.workload ?? "");
      if (!group) throw new Error("Invalid suite workload.");
      group[1].push(ms);
    }
    const level = row.level;
    if (
      level === undefined ||
      !Number.isInteger(level) ||
      level < 0 ||
      level > 24
    ) {
      complete = false;
    } else {
      if (!levels.has(level)) levels.set(level, []);
      levels.get(level)!.push(ms);
    }
    if (!browser && valid(row.ram_ms)) {
      reference.push(row.ram_ms);
      deltas.push(ms - row.ram_ms);
    }
    if (!browser && row.overview_ms !== undefined) {
      if (!valid(row.overview_ms)) throw new Error("Invalid overview time.");
      overview.disk.push(ms);
      overview.ram.push(row.overview_ms);
    }
  }
  if (!disk.length) throw new Error("No jumps requiring reads in this file.");
  if (
    suite &&
    [...workloads.values()].some(
      ([, values]) => values.length * workloads.size !== results.length,
    )
  )
    throw new Error("Incomplete benchmark suite.");
  if (!browser && reference.length && reference.length !== disk.length)
    throw new Error("Incomplete CPU RAM comparison.");
  if (overview.disk.length !== (s.overview?.count ?? 0))
    throw new Error("Incomplete overview comparison.");
  const block = Array.isArray(s.block) ? s.block.join(" × ") : s.block;
  const setup = [
    browser ? (s.stock ? "Upstream browser" : "Browser") : "OpenGL",
    schedule ? schedule.hz + " scheduled jumps/s" : "",
    schedule && valid(s.verified_pixels) && s.verified_pixels > 0
      ? "Pixel checks enabled"
      : "",
    screen.join(" × ") + " px",
    s.views?.join(" / ").toUpperCase(),
    s.size.join(" × ") + " voxels",
    s.grid ? s.grid.join(" × ") + " grid per view" : "",
    block ? block + " blocks" : "",
    s.tile ? s.tile + "-wide tiles" : "",
    s.alternate_ends ? "Alternating ends" : s.max_reads ? "Peak reads" : "",
    suite
      ? "Four workloads"
      : s.zoom === "sweep"
        ? "Scale changes"
        : s.zoom === "mixed"
          ? "Mixed zooms"
          : s.zoom
            ? s.zoom + " voxels/px"
            : "",
    complete && levels.size === 1 ? "Level " + levels.keys().next().value : "",
    s.mapped_requested
      ? s.mapped_frames + "/" + s.count + " mapped frames"
      : "",
    s.overview && valid(s.overview.bytes)
      ? "Overview cache " + (s.overview.bytes / 1048576).toFixed(1) + " MiB"
      : "",
    valid(s.viewer_ms?.p95)
      ? "Viewer p95 " + s.viewer_ms.p95.toFixed(2) + " ms"
      : "",
    s.gpu,
  ]
    .filter(Boolean)
    .join(" · ");
  const method = browser
    ? "Browser times include the WebGL readback. Cached frames needed no disk reads and can include revisits." +
      (overviewHits.length
        ? " The server supplied preloaded overview tiles on " +
          overviewHits.length +
          " of those frames."
        : "")
    : "OpenGL times include the readout and GPU synchronization." +
      (schedule
        ? " Each time starts at the scheduled arrival. " +
          schedule.waiting +
          " of " +
          results.length +
          " jumps arrived before the previous frame finished on the GPU. The 95th percentile start delay was " +
          schedule.startLag.toFixed(2) +
          " ms. Post-frame work took " +
          schedule.diagnostics.toFixed(2) +
          " ms at p95. Checks and replays can delay the next jump. Display timing is modeled separately."
        : "") +
      (reference.length
        ? " A CPU RAM replay uses the same bytes, staged before timing, and includes texture upload." +
          (schedule ? " RAM replays run without a schedule." : "")
        : "") +
      (s.mapped_requested
        ? " Mapped frames sample the read buffers directly."
        : "") +
      (overview.ram.length
        ? " The two overview rows compare the same jumps at preloaded levels, first with disk reads and then from the overview cache."
        : "");
  const hz = browser ? s.refreshHz : s.refresh_hz;
  const goal = browser ? s.targetMs : s.target_ms;
  const intervals = browser ? s.displayIntervals : s.display_intervals;
  return {
    name: name.replace(/\.json$/i, ""),
    jumpHz: schedule?.hz,
    slowest: milestones(results[slowest], slowest, peak, browser),
    refreshHz: valid(hz) && hz >= 1 ? hz : undefined,
    targetMs: valid(goal) && goal >= 0.01 && goal <= 1e6 ? goal : undefined,
    intervals: intervals === 2 ? 2 : 1,
    disk: sort(disk),
    reference: sort(reference),
    workloads: suite
      ? [...workloads.values()].map(([label, values]) => [label, sort(values)])
      : overviewHits.length && browserHits.length
        ? [
            ["Browser only", sort(browserHits)],
            ["Server overview", sort(overviewHits)],
          ]
        : undefined,
    overview: overview.ram.length
      ? { disk: sort(overview.disk), ram: sort(overview.ram) }
      : undefined,
    levels:
      complete && levels.size > 1
        ? [...levels]
            .sort(([a], [b]) => a - b)
            .map(([k, values]) => [k, sort(values)])
        : undefined,
    comparison: browser
      ? overviewHits.length
        ? browserHits.length
          ? "All cached"
          : "Server overview"
        : "Browser cache"
      : "CPU RAM",
    difference: deltas.length ? percentile(sort(deltas), 0.5) : undefined,
    setup,
    method,
    ...hardware(s),
  };
}
