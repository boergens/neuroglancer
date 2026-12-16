// SPDX-License-Identifier: Apache-2.0

import { readVolumeHeader } from "./metadata.js";
import { readTimings } from "./timing.js";
import type {
  BlockOption,
  Hardware,
  HardwareField,
  LayoutSearch,
  Plane,
  Size,
} from "../../src/sliceview/spindle_plan.js";
import {
  blockArgument,
  deadlineTime,
  deadlineGap,
  driveArguments,
  mountCheckCommand,
  blockLabel,
  capacityDrives,
  compareBlockOptions,
  displayBudgetMs,
  driveTest,
  fastDrives,
  isBand,
  optimizedLayouts,
  spindlePlan,
  tileLabel,
} from "../../src/sliceview/spindle_plan.js";
import { probeSummary } from "../../src/sliceview/spindle_probe.js";
import { DeadlineComparison } from "../../src/ui/spindle_deadlines.js";
import { DriveProbeInput } from "../../src/ui/spindle_probe_input.js";
import { configureTrial } from "../../src/ui/spindle_trial.js";

const form = document.querySelector("form")!;
const id = (key: string) => document.getElementById(key)!;
const field = (name: string) =>
  form.elements.namedItem(name) as HTMLInputElement;
const value = (name: string) => Number(field(name).value);
const results = id("results");
const status = id("status");
const code = id("pack-command");
const copy = id("copy");
const picker = id("metadata") as HTMLInputElement;
const source = id("source");
const axes = ["x", "y", "z"];
let input = "input.npy";
let selection = 0;
const diskFields = [
  "driveTB",
  "rpm",
  "seekMs",
  "rateMB",
  "controllerGB",
] as const;

function capacity(bytes: number) {
  const k = Math.min(6, Math.floor(Math.log10(bytes) / 3));
  const label = ["B", "KB", "MB", "GB", "TB", "PB", "EB"][k];
  return Number((bytes / 1000 ** k).toPrecision(4)) + " " + label;
}

let generation = 0;
const drive = new DriveProbeInput(() => void update());
id("disk-settings").before(drive.element);
const deadlines = new DeadlineComparison(
  async (input, stale) => (await search(input, stale))?.choices[0],
  (ms, bays) => {
    field("targetMs").value = String(ms);
    if (bays !== undefined) field("driveLimit").value = String(bays);
    void update();
  },
);
id("comparison").after(deadlines.element);

// A file:// page cannot rely on a separate worker script. Time-slice the same
// candidates that the Neuroglancer worker evaluates and stop on any change.
async function search(
  { size, panels, hardware, copies, tile, readLimit }: LayoutSearch,
  stale: () => boolean,
) {
  const candidates: BlockOption[] = [];
  let tried = 0;
  let start = performance.now();
  for (const item of optimizedLayouts(size, panels, hardware, copies, tile)) {
    ++tried;
    if (item) candidates.push(item);
    if (performance.now() - start > 15) {
      await new Promise<number>((resolve) => requestAnimationFrame(resolve));
      if (stale()) return;
      start = performance.now();
    }
  }
  return {
    tried,
    available: candidates.length,
    choices: compareBlockOptions(candidates, readLimit, hardware.driveLimit),
  };
}

async function update() {
  const current = ++generation;
  deadlines.reset();
  results.hidden = true;
  status.hidden = false;
  const measured = drive.value;
  for (const key of [
    "profile",
    "driveTB",
    "rpm",
    "rateMB",
    "seekMs",
    "shortStroke",
  ])
    field(key).disabled = !!measured;
  const stroke = !measured && field("shortStroke").checked;
  id("stroke").hidden = field("nearSeekMs").disabled = !stroke;
  if (!form.checkValidity()) {
    status.textContent =
      "Check the highlighted values. Volume dimensions must be integers between 1 and 16,777,216.";
    id("volume").textContent = "";
    return;
  }
  status.textContent = "Calculating layouts…";
  const size: Size = [value("x"), value("y"), value("z")];
  const voxelNm = value("voxelNm");
  id("volume").textContent =
    capacity(size[0] * size[1] * size[2]) +
    " raw · " +
    size.map((v) => Number(((v * voxelNm) / 1000).toPrecision(7))).join(" × ") +
    " µm";
  const layout = field("layout").value;
  const views: Plane[] =
    layout === "three" || layout === "full"
      ? ["xy", "xz", "yz"]
      : [layout as Plane];
  const divisor = layout === "three" ? 2 : 1;
  const width = Math.ceil(value("width") / divisor);
  const height = Math.ceil(value("height") / divisor);
  const panels = views.map((plane) => ({
    plane,
    width,
    height,
    renderScaleTarget: 1,
  }));
  const hardware: Hardware = { ...fastDrives };
  for (const key of Object.keys(hardware) as HardwareField[])
    if (!field(key).disabled) hardware[key] = value(key);
  if (measured) hardware.probe = measured;
  const scanout = field("scanout").checked;
  if (scanout) hardware.displayIntervals = 2;
  const displayMs = displayBudgetMs(hardware);
  if (stroke) {
    hardware.nearSeekMs = value("nearSeekMs");
    if (hardware.nearSeekMs > hardware.seekMs) {
      status.textContent = "Minimum seek must be at most the full seek time.";
      return;
    }
  }
  const copies = field("mirror").checked ? 2 : 1;
  const driveLimit = value("driveLimit") || undefined;
  if (driveLimit !== undefined) hardware.driveLimit = driveLimit;
  const tile = value("tile") || undefined;
  const readLimit = value("readLimit") || undefined;
  const request = { size, panels, hardware, copies, tile, readLimit };
  const result = await search(request, () => current !== generation);
  if (!result || current !== generation) return;
  const { choices, tried, available } = result;
  const { seekMs, rateMB, controllerGB, driveTB, rpm, targetMs, softwareMs } =
    hardware;
  id("assumptions").textContent =
    (measured
      ? probeSummary(measured) + " "
      : rpm.toLocaleString("en-US") +
        " RPM, " +
        driveTB +
        " usable TB, " +
        seekMs +
        " ms full seek, " +
        rateMB +
        " MB/s per drive. ") +
    controllerGB +
    " GB/s shared. " +
    (scanout
      ? "Two display intervals cover refresh and scanout."
      : "One display interval covers the wait for refresh.");
  if (!choices.length) {
    status.textContent =
      available && readLimit
        ? "No layout fits the read limit. Raise or clear Limit reads per jump in Disk and controller settings."
        : driveLimit
          ? "No tested layout fits the available drives. Raise or clear Available drives to size the array."
          : measured
            ? "No layout fits the measured read size, span and viewport. Test a larger read size or span."
            : "No tested layout fits the available capacity and viewport. Check the volume, tile size and space per drive.";
    return;
  }
  const first = choices[0];
  deadlines.reset(request);
  const floor =
    (measured?.roundMs ?? (hardware.nearSeekMs ?? seekMs) + 60000 / rpm) +
    softwareMs +
    displayMs;
  id("comparison").textContent = driveLimit
    ? "The fastest layout found within " +
      driveLimit +
      (driveLimit === 1 ? " bay" : " bays") +
      (first.onTime ? " meets" : " misses") +
      " the target. Clear Available drives to find the smallest array."
    : first.onTime
      ? "Of " +
        tried +
        " layouts, the smallest array meeting the target uses " +
        first.spindles +
        " " +
        (first.spindles === 1 ? "drive." : "drives.") +
        (choices.length > 1
          ? " Select another row to trade more drives for time."
          : "")
      : "None of the " +
        tried +
        " layouts meets the target. " +
        (stroke
          ? "The example grid fits the volume and permits parallel reads."
          : "The fastest that fits is shown.") +
        (floor >= targetMs
          ? (measured
              ? " One tested round, viewer and display use "
              : " Even before transfer, one seek, rotation, viewer and display use ") +
            floor.toFixed(2) +
            " ms."
          : "");
  const rows = document.querySelector("tbody")!;
  rows.replaceChildren();
  const continuation = " \\\n  ";
  function choose(item: BlockOption, tr: HTMLTableRowElement) {
    const { block, tile, spindles, grid, latencyMs, maxBytes, onTime } = item;
    const plan = spindlePlan(
      size,
      panels,
      block,
      tile,
      hardware,
      undefined,
      copies,
    );
    const rec = plan.recommended!;
    const probe = driveTest(plan)!;
    id("budget").textContent = probe.description;
    id("probe").hidden = !probe.command;
    id("probe-command").textContent = probe.command ?? "";
    for (const row of rows.rows)
      row.setAttribute("aria-selected", String(row === tr));
    id("count").textContent = onTime ? String(spindles) : "Out of reach";
    id("unit").textContent = onTime
      ? spindles === 1
        ? "spindle"
        : "spindles"
      : "";
    id("time").textContent = deadlineTime(latencyMs, targetMs);
    results.classList.toggle("over", !onTime);
    const delta = deadlineGap(latencyMs, targetMs);
    id("margin").textContent = onTime
      ? delta + " ms of margin to the " + targetMs + " ms target."
      : targetMs === latencyMs
        ? "The model reaches exactly " +
          targetMs +
          " ms. To pass, every jump must finish sooner."
        : "Even " +
          spindles +
          " drives miss the " +
          targetMs +
          " ms target by " +
          delta +
          " ms.";
    id("assembly").textContent =
      views.join(", ").toUpperCase() +
      " at " +
      width +
      " × " +
      height +
      " px per panel. Use a " +
      grid.join(" × ") +
      " grid of " +
      (copies === 2 ? "drive pairs" : "independent drives") +
      " per view. Storage requires at least " +
      plan.capacityFloor +
      (plan.capacityFloor === 1 ? " drive." : " drives.") +
      (rec.rounds > 1
        ? " A drive may need " + rec.rounds + " reads for one jump."
        : "") +
      (rec.activeDrives < spindles
        ? " Up to " +
          rec.activeDrives +
          " of the " +
          spindles +
          " drives read on a single jump."
        : "") +
      (isBand(block)
        ? " Each band spans the dataset width. The viewer reads just the visible columns."
        : "");
    const costs: [string, number, string][] = [
      [
        measured ? "Drive test" : "Seek + rotation",
        plan.positioningMs * rec.rounds,
        "#68d9c3",
      ],
      [measured ? "Extra traffic" : "Transfer", rec.transferMs, "#88a7fb"],
      ["Viewer", softwareMs, "#d1a9ff"],
      [scanout ? "Refresh + scanout" : "Refresh", displayMs, "#e5c481"],
    ];
    const bar = id("bar"),
      parts = id("parts");
    bar.replaceChildren();
    parts.replaceChildren();
    for (const [label, duration, color] of costs) {
      const segment = document.createElement("i");
      const line = document.createElement("li");
      segment.style.flexGrow = String(duration);
      segment.style.setProperty("--color", color);
      line.style.setProperty("--color", color);
      line.textContent = label + " " + duration.toFixed(2) + " ms";
      bar.append(segment);
      parts.append(line);
    }
    const storage = [
      capacity(plan.packedBytes + 4096 * spindles),
      capacity(maxBytes),
      String(rec.rounds),
    ];
    id("storage")
      .querySelectorAll("b")
      .forEach((b, i) => (b.textContent = storage[i]));
    const packOptions =
      "--voxel-nm " +
      voxelNm +
      " --views " +
      views.join(",") +
      continuation +
      "--grid " +
      grid.join("x") +
      " --block " +
      blockArgument(block) +
      " --tile " +
      tile;
    code.textContent =
      "python -m hdd pack " +
      input +
      " volume-hdd " +
      packOptions +
      continuation +
      driveArguments(spindles, copies);
    id("mount-command").textContent = mountCheckCommand(
      size,
      [width, height],
      spindles,
      copies,
      packOptions,
    );
    // The native renderer targets one display. A three-monitor layout
    // cannot be reproduced by dividing one test window into quadrants.
    id("array-trial").hidden = layout === "full";
    configureTrial(
      id("array-trial"),
      size,
      [value("width"), value("height")],
      hardware,
      copies,
      item,
      packOptions,
    );
    copy.textContent = "Copy command";
  }
  for (const item of choices) {
    const tr = rows.insertRow();
    tr.onclick = () => choose(item, tr);
    const button = document.createElement("button");
    button.textContent = String(item.spindles);
    button.setAttribute("aria-label", "Plan for " + item.spindles + " drives");
    tr.insertCell().append(button);
    tr.insertCell().textContent = item.grid.join(" × ");
    tr.insertCell().textContent = blockLabel(item.block);
    tr.insertCell().textContent = tileLabel(item.block, item.tile);
    tr.insertCell().textContent = String(item.readCount);
    tr.insertCell().textContent =
      deadlineTime(item.latencyMs, targetMs) + " ms";
  }
  choose(first, rows.rows[0]);
  results.hidden = false;
  status.hidden = true;
}

function clearSource(keepInput = false) {
  ++selection;
  source.hidden = true;
  if (!keepInput) input = "input.npy";
}
id("load").onclick = () => picker.click();
picker.onchange = async () => {
  const file = picker.files?.[0];
  if (!file) return;
  picker.value = "";
  const current = ++selection;
  source.hidden = false;
  source.classList.remove("error");
  source.textContent = "Reading header…";
  try {
    const { size, voxelNm, format, input: path } = await readVolumeHeader(file);
    if (selection !== current) return;
    for (const [i, axis] of axes.entries()) field(axis).value = String(size[i]);
    if (voxelNm !== undefined) field("voxelNm").value = String(voxelNm);
    input = path ?? "input.npy";
    source.textContent =
      file.name +
      " · " +
      format +
      (voxelNm === undefined
        ? ". Check the voxel size below."
        : ". Dimensions and spacing imported.");
    void update();
  } catch (error) {
    if (selection !== current) return;
    source.classList.add("error");
    source.textContent =
      (error instanceof Error ? error.message : "Could not read this file.") +
      " Settings unchanged.";
  }
};
const trial = id("trial") as HTMLInputElement;
const trialStatus = id("trial-status");
const budgets = id("budgets");
let trialGeneration = 0;
id("choose-trial").onclick = () => trial.click();
trial.onchange = async () => {
  const file = trial.files?.[0];
  if (!file) return;
  trial.value = "";
  const current = ++trialGeneration;
  budgets.hidden = true;
  trialStatus.hidden = false;
  trialStatus.classList.remove("error");
  trialStatus.textContent = "Reading timings…";
  try {
    const timing = await readTimings(file);
    if (current !== trialGeneration) return;
    trialStatus.textContent = file.name + " · " + timing.description;
    const limitButton = id("use-limit");
    const limit = timing.readLimit;
    limitButton.hidden = limit === undefined;
    if (limit !== undefined) {
      limitButton.textContent =
        "Limit to " +
        limit +
        (limit === 1 ? " read per jump" : " reads per jump");
      limitButton.onclick = () => {
        field("readLimit").value = String(limit);
        (id("disk-settings") as HTMLDetailsElement).open = true;
        void update();
      };
    }
    for (const metric of ["max", "p95"] as const) {
      const button = id(metric);
      const ms = timing[metric].toFixed(1);
      button.textContent =
        (metric === "max" ? "Use max " : "Use p95 ") + ms + " ms";
      button.onclick = () => {
        field("softwareMs").value = ms;
        void update();
      };
    }
    budgets.hidden = false;
  } catch (error) {
    if (current !== trialGeneration) return;
    trialStatus.classList.add("error");
    trialStatus.textContent =
      (error instanceof SyntaxError || !(error instanceof Error)
        ? "Expected a benchmark JSON file."
        : error.message) + " Settings unchanged.";
  }
};
form.onsubmit = (event) => event.preventDefault();
form.oninput = (event) => {
  if (event.target === picker || event.target === trial) return;
  const name = (event.target as HTMLInputElement).name;
  if (axes.includes(name) || name === "voxelNm")
    clearSource(name === "voxelNm");
  if (name === "profile") {
    const profile = field("profile").value;
    if (profile !== "custom") {
      const settings = profile === "fast" ? fastDrives : capacityDrives;
      for (const key of diskFields) field(key).value = String(settings[key]);
      field("nearSeekMs").value = settings === fastDrives ? "0.6" : "1";
      field("shortStroke").checked = false;
    } else (id("disk-settings") as HTMLDetailsElement).open = true;
  } else if (diskFields.some((k) => k === name)) {
    field("profile").value = "custom";
  }
  void update();
};
// The browser restores default input values after dispatching the reset event.
form.onreset = () => {
  // Invalidate any unfinished search and hide the old layout immediately.
  ++generation;
  deadlines.reset();
  results.hidden = true;
  clearSource();
  drive.clear();
  drive.element.open = false;
  ++trialGeneration;
  trialStatus.hidden = budgets.hidden = true;
  (id("timings") as HTMLDetailsElement).open = false;
  requestAnimationFrame(() => void update());
};
copy.onclick = async () => {
  try {
    await navigator.clipboard.writeText(code.textContent!);
    copy.textContent = "Copied";
  } catch {
    window.getSelection()?.selectAllChildren(code);
    copy.textContent = "Selected for copying";
  }
};
void update();
