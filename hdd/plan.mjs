// SPDX-License-Identifier: Apache-2.0
// This CLI runs exactly the same planner as the toolbar. It needs only Node.
import console from "node:console";
import { readFileSync, statSync } from "node:fs";
import process from "node:process";
import { parseArgs } from "node:util";
import {
  blockArgument,
  deadlineTime,
  deadlineGap,
  deadlineSearches,
  findLayouts,
  driveTest,
  fastDrives,
  capacityDrives,
  mountCheckCommand,
  spindlePlan,
} from "../src/sliceview/spindle_plan.ts";
import {
  probeSummary,
  readDriveProbe,
} from "../src/sliceview/spindle_probe.ts";

const help = `Estimate independent spindles for an 8-bit isotropic volume.
  node hdd/plan.mjs --size 10000x10000x10000 --panel 960x540 --views xy,xz,yz

  --size XxYxZ             volume in voxels (required)
  --panel WxH              pixels in each panel (default 1920x1080)
  --views xy,xz,yz         simultaneous orthogonal panels (default xy)
  --block 1024 --tile 256  block side (or WxH, e.g. 1536x768) and tile width
  --block fullx512          full-width bands with --grid 1xN for N drives per view
  --optimize               search bands with 64–2048 pixel tile widths
                           and rectangles with 128 or 256 pixel tiles.
                           Use --tile to set one width for both searches.
  --deadlines              optimize for the target and compare the fewest
                           drives at that target and 5, 10 and 15 ms longer
  --read-limit N           restrict --optimize to at most N physical reads
                           per jump, counting all panels and both copies
  --drive-limit N          minimize latency using at most N physical drives
                           across all panels and copies, even if over target
  --grid 4x3               also evaluate this grid per view
  --mirrored               race two copies on separate drives
  --profile 15k|7200       select a starting profile (default 15k)
  --probe FILE             use the slowest round and tested span from an
                           HDD probe JSON in place of speed and capacity
  --target-ms 30           strict latency target
  --refresh-hz 240         display refresh
  --include-scanout        reserve two intervals for refresh and scanout (default)
  --refresh-only           reserve one display interval for the wait only
  --software-ms 7          time outside drive service and refresh
  --drive-tb 0.9           usable space on each drive
  --rpm 15000              drive speed
  --seek-ms 7              full-stroke seek assumption
  --near-seek-ms 1         opt in to short stroking. Set the minimum seek time
                           and dedicate each drive to a contiguous pack file
  --rate-mb 210            sustained MB/s per drive at the slowest track
  --controller-gb 8        shared sustained GB/s
  --json                   emit all model inputs and outputs as JSON
All capacities and transfer rates are decimal. Estimates assume one idle
independent drive per stripe. Benchmark on the target machine before sizing.`;

const overrides = {
  "drive-limit": "driveLimit",
  "target-ms": "targetMs",
  "refresh-hz": "refreshHz",
  "software-ms": "softwareMs",
  "drive-tb": "driveTB",
  rpm: "rpm",
  "seek-ms": "seekMs",
  "near-seek-ms": "nearSeekMs",
  "rate-mb": "rateMB",
  "controller-gb": "controllerGB",
};

function dimensions(value, count) {
  const dims = value?.toLowerCase().split("x").map(Number);
  if (
    dims?.length !== count ||
    dims.some((n) => !Number.isSafeInteger(n) || n <= 0)
  ) {
    throw new Error("Expected " + count + " positive integers separated by x");
  }
  return dims;
}

function main() {
  const { values: a } = parseArgs({
    options: {
      size: { type: "string" },
      panel: { type: "string", default: "1920x1080" },
      views: { type: "string", default: "xy" },
      grid: { type: "string" },
      mirrored: { type: "boolean" },
      "include-scanout": { type: "boolean" },
      "refresh-only": { type: "boolean" },
      block: { type: "string" },
      tile: { type: "string" },
      optimize: { type: "boolean" },
      deadlines: { type: "boolean" },
      "read-limit": { type: "string" },
      profile: { type: "string", default: "15k" },
      probe: { type: "string" },
      help: { type: "boolean", short: "h" },
      json: { type: "boolean" },
      ...Object.fromEntries(
        Object.keys(overrides).map((k) => [k, { type: "string" }]),
      ),
    },
  });
  if (a.help) return console.log(help);
  if (!a.size) throw new Error("Pass --size XxYxZ in voxels or see --help");
  const size = dimensions(a.size, 3);
  const [width, height] = dimensions(a.panel, 2);
  const panels = a.views
    .split(",")
    .map((plane) => ({ plane, width, height, renderScaleTarget: 1 }));
  if (!["15k", "7200"].includes(a.profile))
    throw new Error("Use --profile 15k or 7200");
  const hardware = { ...(a.profile === "15k" ? fastDrives : capacityDrives) };
  if (a["include-scanout"] && a["refresh-only"])
    throw new Error("Choose either --include-scanout or --refresh-only.");
  hardware.displayIntervals = a["refresh-only"] ? 1 : 2;
  for (const [arg, key] of Object.entries(overrides))
    if (a[arg] !== undefined) hardware[key] = Number(a[arg]);
  if (a.probe !== undefined) {
    const file = statSync(a.probe);
    if (!file.isFile() || file.size > 64 * 1024 ** 2)
      throw new Error("Choose a drive report up to 64 MiB.");
    hardware.probe = readDriveProbe(JSON.parse(readFileSync(a.probe, "utf8")));
  }
  const copies = a.mirrored ? 2 : 1;
  const { driveLimit } = hardware;
  const readLimit =
    a["read-limit"] === undefined ? undefined : Number(a["read-limit"]);
  const optimize = a.optimize || a.deadlines;
  if (readLimit !== undefined && !optimize)
    throw new Error("--read-limit requires --optimize.");
  let alternatives, deadlines;
  if (optimize) {
    if (a.grid !== undefined || a.block !== undefined)
      throw new Error(
        "--optimize selects both block and grid. Omit --block and --grid.",
      );
    const input = {
      size,
      panels,
      hardware,
      copies,
      readLimit,
      tile: a.tile === undefined ? undefined : Number(a.tile),
    };
    alternatives = findLayouts(input).options;
    if (!alternatives.length)
      throw new Error(
        driveLimit !== undefined
          ? "No layout fits these constraints. Increase --drive-limit or check the volume, views, capacity and read limit."
          : readLimit !== undefined
            ? "No supported layout fits these constraints. Try raising --read-limit."
            : hardware.probe
              ? "No layout fits the measured span, read size and viewport."
              : "No layout in the search fits the pack files and viewport.",
      );
    if (a.deadlines) {
      deadlines = deadlineSearches(input).map((search, i) => {
        const { targetMs } = search.hardware;
        const first = (
          i === 0 && driveLimit === undefined
            ? alternatives
            : findLayouts(search).options
        )[0];
        if (!first?.onTime) return { targetMs, minimum: null };
        return {
          targetMs,
          minimum: first,
          overLimit: driveLimit !== undefined && first.spindles > driveLimit,
        };
      });
    }
  }
  const block =
    alternatives?.[0].block ??
    (a.block?.toLowerCase().startsWith("fullx")
      ? ["full", dimensions(a.block.slice(5), 1)[0]]
      : a.block?.toLowerCase().includes("x")
        ? dimensions(a.block, 2)
        : Number(a.block ?? 1024));
  const tile = alternatives?.[0].tile ?? Number(a.tile ?? 256);
  const plan = spindlePlan(
    size,
    panels,
    block,
    tile,
    hardware,
    a.grid === undefined ? undefined : dimensions(a.grid, 2),
    copies,
  );
  const { recommended: rec, installed } = plan;
  const probe = driveTest(plan);
  const parameters = rec && [
    "--views",
    a.views,
    "--grid",
    rec.grid.join("x"),
    "--block",
    Array.isArray(block) ? blockArgument(block) : block,
    "--tile",
    tile,
  ];
  if (a.json)
    return console.log(
      JSON.stringify(
        {
          size,
          panels,
          block,
          tile,
          hardware,
          ...plan,
          parameters,
          alternatives,
          deadlines,
          readLimit,
          probe,
        },
        null,
        2,
      ),
    );
  console.log(
    size.join(" × ") +
      " voxels, " +
      a.views +
      " at " +
      a.panel +
      " per view, " +
      plan.levels +
      " levels",
  );
  if (rec) {
    if (driveLimit !== undefined)
      console.log(
        "Fastest estimate in the search with up to " +
          driveLimit +
          " physical drives.",
      );
    if (hardware.probe) console.log(probeSummary(hardware.probe));
    if (plan.shortStroke)
      console.log(
        "Experimental short-stroke model. Seek time varies with the square root of the fullest drive's occupied fraction.",
      );
    console.log(
      rec.spindles +
        " spindles (" +
        rec.grid.join(" × ") +
        (a.mirrored ? " pairs per view), " : " per view), ") +
        rec.rounds +
        " read(s) per drive at peak, up to " +
        rec.activeDrives +
        " drives active per jump",
    );
    console.log(
      deadlineTime(rec.latencyMs, hardware.targetMs) +
        " ms modeled for a " +
        hardware.targetMs +
        " ms target",
    );
    console.log(
      "Up to " +
        plan.readCount +
        " physical reads per jump, " +
        (plan.maxReadBytes / 1e6).toFixed(3) +
        " MB per read. Capacity alone needs at least " +
        plan.capacityFloor +
        " drive(s).",
    );
    if (!rec.onTime)
      console.log(
        driveLimit !== undefined
          ? "Target out of reach with the selected limits."
          : "Target out of reach. This grid fits the data and allows all seeks in parallel.",
      );
    console.log(
      ((plan.packedBytes + 4096 * rec.spindles) / 1e12).toPrecision(5) +
        " TB packed, " +
        (rec.maxBytes / 1e12).toPrecision(5) +
        " TB on the fullest drive",
    );
    console.log("Packer options  " + parameters.join(" "));
    console.log("Check mounts on Linux after adjusting the paths");
    console.log(
      mountCheckCommand(
        size,
        [width, height],
        rec.spindles,
        copies,
        parameters.join(" "),
      ),
    );
    console.log(probe.description);
    if (probe.command)
      console.log("Test one candidate drive on Linux  " + probe.command);
    if (alternatives && rec.onTime) {
      console.log(
        (driveLimit === undefined ? "Fewest drives in the search. " : "") +
          deadlineGap(rec.latencyMs, hardware.targetMs) +
          " ms of modeled margin.",
      );
      for (const item of alternatives.slice(1)) {
        console.log(
          "  " +
            item.spindles +
            " drives, " +
            deadlineTime(item.latencyMs, hardware.targetMs) +
            " ms    --grid " +
            item.grid.join("x") +
            " --block " +
            blockArgument(item.block) +
            " --tile " +
            item.tile,
        );
      }
    }
    if (a.mirrored)
      console.log(
        "Use --drives and --mirror-drives with " +
          rec.spindles / 2 +
          " independent directories each.",
      );
  } else {
    console.log(
      driveLimit !== undefined
        ? "No supported grid fits the data within the drive limit."
        : "No supported grid meets the capacity and parallelism constraints.",
    );
  }
  if (installed)
    console.log(
      "Specified grid " +
        a.grid +
        " uses " +
        installed.spindles +
        " drives, " +
        installed.rounds +
        " read(s) per drive, " +
        deadlineTime(installed.latencyMs, hardware.targetMs) +
        " ms modeled, " +
        (installed.fits ? "fits" : "over capacity"),
    );
  if (deadlines) {
    console.log("Fewest drives found per deadline");
    for (const { targetMs, minimum, overLimit } of deadlines) {
      console.log(
        "  " +
          targetMs +
          " ms   " +
          (minimum
            ? minimum.spindles +
              (minimum.spindles === 1 ? " drive" : " drives") +
              (overLimit ? " (over bay limit)" : "") +
              "   " +
              deadlineTime(minimum.latencyMs, targetMs) +
              " ms modeled   --grid " +
              minimum.grid.join("x") +
              " --block " +
              blockArgument(minimum.block) +
              " --tile " +
              minimum.tile
            : "No tested layout meets this deadline"),
      );
    }
  }
  console.log(
    "Includes " +
      hardware.softwareMs +
      " ms for software and " +
      (hardware.displayIntervals === 2
        ? "two intervals for refresh and scanout at "
        : "one refresh at ") +
      hardware.refreshHz +
      " Hz. Test on the actual hardware.",
  );
}
try {
  main();
} catch (e) {
  console.error(e.message);
  process.exitCode = 1;
}
