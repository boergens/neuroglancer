// SPDX-License-Identifier: Apache-2.0

import "#src/ui/spindle_widget.css";
import type { DiskLayout } from "#src/datasource/precomputed/hdd.js";
import { SliceViewPanel } from "#src/sliceview/panel.js";
import type {
  Hardware,
  HardwareField,
  PanelSize,
  Plane,
  Size,
} from "#src/sliceview/spindle_plan.js";
import {
  blockArgument,
  blockShape,
  capacityDrives,
  deadlineTime,
  displayAdvice,
  displayBudgetMs,
  driveTest,
  fastDrives,
  initialLayout,
  isBand,
  panelAxes,
  pyramid,
  simulatedSpan,
  spindlePlan,
  viewerBudgets,
} from "#src/sliceview/spindle_plan.js";
import { SliceViewVolumeRenderLayer } from "#src/sliceview/volume/renderlayer.js";
import { SpindleComparison } from "#src/ui/spindle_comparison.js";
import { SectionJump } from "#src/ui/spindle_jump.js";
import { DriveProbeInput } from "#src/ui/spindle_probe_input.js";
import { SpindleSearch } from "#src/ui/spindle_search.js";
import type { Sample } from "#src/ui/spindle_timing.js";
import { nativePanels, percentile, runJumps } from "#src/ui/spindle_timing.js";
import { DataType } from "#src/util/data_type.js";
import { RefCounted } from "#src/util/disposable.js";
import { mat4 } from "#src/util/geom.js";
import type { Viewer } from "#src/viewer.js";

interface Volume {
  name: string;
  size: Size;
  disk?: DiskLayout;
  tile: number;
  panels: PanelSize[];
  unsupported: boolean;
  anisotropic: boolean;
}

function volumes(viewer: Viewer) {
  const result = new Map<object, Volume>();
  for (const panel of viewer.display.panels) {
    if (!(panel instanceof SliceViewPanel) || !panel.visible) continue;
    const { width, height } = panel.renderViewport;
    if (!width || !height) continue;
    const slice = panel.sliceView;
    for (const [layer, { allSources }] of slice.visibleLayers) {
      const t = allSources[0]?.[0];
      if (
        !t ||
        !(layer instanceof SliceViewVolumeRenderLayer) ||
        layer.dataType !== DataType.UINT8 ||
        t.source.spec.rank !== 3
      )
        continue;
      const managed =
        viewer.layerManager.renderLayerToManagedLayerMap.get(layer);
      if (!managed) continue;
      const source = layer.multiscaleSource;
      let volume = result.get(source);
      if (!volume) {
        const {
          upperVoxelBound: upper,
          lowerVoxelBound: lower,
          chunkDataSize,
        } = t.source.spec;
        const disk = (source as { diskLayout?: DiskLayout }).diskLayout;
        volume = {
          name: managed.name,
          size: [upper[0] - lower[0], upper[1] - lower[1], upper[2] - lower[2]],
          disk,
          tile: disk ? Math.min(...chunkDataSize.filter((n) => n > 1)) : 256,
          panels: [],
          unsupported: false,
          anisotropic:
            Math.max(...t.effectiveVoxelSize) >
            1.0001 * Math.min(...t.effectiveVoxelSize),
        };
        result.set(source, volume);
      }
      const m = mat4.multiply(
        mat4.create(),
        t.chunkLayout.invTransform,
        slice.projectionParameters.value.invViewMatrix,
      );
      const axis = (column: number) => {
        const stride = Math.hypot(m[column], m[column + 1], m[column + 2]);
        for (let i = 0; i < 3; ++i) {
          if (stride > 0 && Math.abs(m[column + i]) >= stride * (1 - 1e-13))
            return t.chunkDisplayDimensionIndices[i];
        }
        return -1;
      };
      const horizontal = axis(0);
      const vertical = axis(4);
      const plane = (Object.keys(panelAxes) as Plane[]).find((name) => {
        const [u, v] = panelAxes[name];
        return (
          (horizontal === u && vertical === v) ||
          (horizontal === v && vertical === u)
        );
      });
      if (!plane || volume.panels.some((p) => p.plane === plane)) {
        volume.unsupported = true;
        continue;
      }
      const swap = horizontal !== panelAxes[plane][0];
      volume.panels.push({
        plane,
        width: swap ? height : width,
        height: swap ? width : height,
        renderScaleTarget: layer.renderScaleTarget.value,
      });
    }
  }
  return Array.from(result.values());
}

function bytes(n: number) {
  const unit = Math.min(5, Math.floor(Math.log10(Math.max(n, 1)) / 3));
  return (
    (n / 1000 ** unit).toFixed(2) +
    " " +
    ["B", "KB", "MB", "GB", "TB", "PB"][unit]
  );
}

function showPlacement(
  article: HTMLElement,
  disk: DiskLayout,
  plan: ReturnType<typeof spindlePlan>,
  fixedSpanBytes?: number,
) {
  const p = disk.placement;
  if (!p) return false;
  const { maxReadBytes, installed } = plan;
  const unknown = p.unknown > 0;
  const span =
    plan.probe?.spanBytes ??
    (plan.shortStroke ? installed!.maxBytes : fixedSpanBytes);
  const wide = span !== undefined && p.maxSpanBytes > span;
  const larger = p.breaks > 0 && p.guardBytes && maxReadBytes > p.readBytes;
  const risk = !!(unknown || wide || larger || p.uncovered);
  const note = document.createElement("p");
  if (risk) note.className = "warning";
  note.textContent = unknown
    ? "The OS could not verify placement of every file. A read could require extra seeks."
    : wide
      ? plan.probe
        ? "The files extend beyond the tested disk span. Check placement or probe a larger span."
        : "Files span more disk space than the short-stroke model allows. Check placement before relying on this estimate."
      : larger
        ? "This view can exceed the guarded read size. Check placement for this display."
        : p.uncovered
          ? "File fragmentation can add seeks. Check placement before relying on the estimate."
          : p.guardBytes
            ? "Guard files cover all mapped breaks for this read size."
            : "The filesystem reports contiguous image data.";
  const details = document.createElement("details");
  const title = document.createElement("summary");
  title.textContent = "Check file placement";
  const text = document.createElement("p");
  text.textContent =
    "The filesystem reports " +
    p.fragmented +
    " fragmented file(s) and " +
    p.breaks +
    " breaks. " +
    p.uncovered +
    " uncovered at " +
    bytes(p.readBytes) +
    " per read. " +
    (p.guardBytes ? "Guards use " + bytes(p.guardBytes) + ". " : "") +
    (p.maxSpanBytes
      ? "Largest mapped span " + bytes(p.maxSpanBytes) + ". "
      : "") +
    "The drive can remap blocks internally.";
  const command = document.createElement("code");
  command.textContent =
    "python -m hdd audit PACK --read-bytes " +
    maxReadBytes +
    " --require-contiguous" +
    (span === undefined ? "" : " --max-span-bytes " + span);
  details.append(title, text, command);
  if (p.uncovered && !p.guardBytes && !unknown) {
    const tip = document.createElement("p");
    tip.textContent =
      "For a fragmented pack, copy the affected ranges to extra files beside each stripe. Check free space first. Restart the server and check the span again.";
    const copy = document.createElement("code");
    copy.textContent =
      "python -m hdd guard PACK --read-bytes " + maxReadBytes + " --verify";
    details.append(tip, copy);
  }
  article.append(note, details);
  return risk;
}

const controls: [HardwareField, string][] = [
  ["targetMs", "Target (ms)"],
  ["driveTB", "Usable TB / drive"],
  ["rpm", "RPM"],
  ["seekMs", "Full seek (ms)"],
  ["rateMB", "Min. MB/s / drive"],
  ["controllerGB", "Controller GB/s"],
  ["softwareMs", "Viewer budget (ms)"],
  ["refreshHz", "Display Hz"],
];

const driveFields = new Set<HardwareField>([
  "driveTB",
  "rpm",
  "seekMs",
  "rateMB",
]);

/** A per-volume estimate that is recomputed on layout or layer changes. */
export class SpindleWidget extends RefCounted {
  readonly jump: SectionJump;
  element = document.createElement("button");
  private dialog = document.createElement("dialog");
  private output = document.createElement("div");
  private inputs = new Map<HardwareField, HTMLInputElement>();
  private drive = new DriveProbeInput(() => this.render());
  private profile = document.createElement("select");
  private shortStroke = document.createElement("input");
  private simulationNote = document.createElement("small");
  private scanout = document.createElement("input");
  private near = document.createElement("input");
  private data: Volume[] = [];
  private signature = "";
  private controller?: AbortController;
  private benchmark = document.createElement("section");
  private test = document.createElement("button");
  private present = document.createElement("button");
  private report = document.createElement("div");
  private calibration = document.createElement("div");
  private statistic = document.createElement("select");
  private apply = document.createElement("button");
  private budget = 0;
  private measurement?: {
    samples: Sample[];
    prefix: string;
    panels: PanelSize[];
  };
  private levels = 0;
  private comparison = new SpindleComparison((ms) => {
    const target = this.inputs.get("targetMs")!;
    target.value = String(ms);
    target.dispatchEvent(new Event("input"));
  });
  private measuredSearch = new SpindleSearch();
  private userProfile = false;

  constructor(private viewer: Viewer) {
    super();
    this.jump = this.registerDisposer(new SectionJump(viewer));
    const { element, dialog, output, profile } = this;
    element.className = "neuroglancer-spindles";
    element.type = "button";
    element.hidden = true;
    element.title = "Estimate independent hard drives for arbitrary jumps";
    element.setAttribute("aria-haspopup", "dialog");
    dialog.className = "neuroglancer-spindle-plan";
    dialog.setAttribute("aria-label", "Spindle estimate");
    dialog.innerHTML = `
      <header><h2>Spindle estimate</h2><button type="button" aria-label="Close">×</button></header>
      <section></section>
      <div class="profile"><strong>Drive assumptions</strong>
        <button type="button" title="Estimate the browser's refresh interval from animation frames. A compositor or power-saving mode can cap this rate." class="refresh">Measure browser Hz</button>
      </div>
      <div class="settings"></div>
      <div class="stroke"></div>
      <footer>Estimates cover all zooms for isotropic 8-bit images in the current orthogonal panels. Each drive starts idle. The default allows one interval to wait for refresh and one to scan to the bottom of the screen. Input delay, queueing, retries and pixel response can add time.</footer>`;
    dialog.querySelector("section")!.append(output);
    dialog.querySelector("footer")!.before(this.comparison.element);
    this.registerEventListener(this.comparison.element, "input", (e) => {
      if (
        e.target instanceof HTMLInputElement &&
        e.target.closest(".read-limit")
      ) {
        this.refreshMeasurement();
      }
    });
    output.setAttribute("aria-live", "polite");
    const { benchmark, test, report, apply, present, calibration, statistic } =
      this;
    benchmark.className = "measure";
    test.type = apply.type = present.type = "button";
    present.hidden = true;
    present.title =
      "Open raw grayscale sections with default axes. Press B for a blind comparison with RAM, T to time jumps or Esc to return the position and zoom.";
    test.textContent = "Time 48 jumps";
    test.title =
      "Temporarily visit random positions and zooms, then restore this view";
    calibration.className = "calibration-actions";
    calibration.hidden = true;
    statistic.add(new Option("Slowest measured", "max"));
    statistic.add(new Option("95th percentile", "p95"));
    statistic.setAttribute("aria-label", "Measured viewer time");
    calibration.append(statistic, apply);
    this.registerEventListener(statistic, "change", () => this.render());
    benchmark.hidden = true;
    report.setAttribute("role", "status");
    benchmark.append(test, present, calibration, report);
    this.registerEventListener(
      present,
      "click",
      () => void this.presentSections(),
    );
    dialog.querySelector(".profile")!.before(benchmark);
    this.registerEventListener(test, "click", () => {
      if (this.controller) this.controller.abort();
      else void this.measure();
    });
    this.registerEventListener(apply, "click", () => {
      const input = this.inputs.get("softwareMs")!;
      input.value = this.budget.toFixed(1);
      input.dispatchEvent(new Event("input"));
    });
    this.registerEventListener(dialog, "close", () => this.controller?.abort());
    profile.setAttribute("aria-label", "Drive profile");
    profile.add(new Option("15,000 RPM SAS", "fast"));
    profile.add(new Option("7,200 RPM HDD", "capacity"));
    profile.add(new Option("Custom", "custom"));
    const simulated = new Option("Simulated span", "simulated");
    dialog.querySelector(".profile")!.append(profile);
    for (const [key, label] of controls) {
      const l = document.createElement("label");
      l.textContent = label;
      const input = document.createElement("input");
      input.type = "number";
      input.step = "any";
      input.min = "0";
      input.value = String(fastDrives[key]);
      l.append(input);
      this.inputs.set(key, input);
      dialog.querySelector(".settings")!.append(l);
      this.registerEventListener(input, "input", () => {
        if (driveFields.has(key)) {
          this.userProfile = true;
          profile.value = "custom";
        }
        this.render();
      });
    }
    const stroke = dialog.querySelector(".stroke")!;
    const { shortStroke, near } = this;
    shortStroke.type = "checkbox";
    near.type = "number";
    near.step = "any";
    near.min = "0.01";
    near.value = "0.6";
    const toggle = document.createElement("label");
    toggle.append(shortStroke, " Estimate short stroking");
    const seek = document.createElement("label");
    seek.append("Minimum seek (ms)", near);
    seek.hidden = true;
    const explanation = document.createElement("small");
    explanation.textContent =
      "Experimental. Dedicate the entire drive to one contiguous file. Seek time varies with the square root of the fraction used.";
    explanation.hidden = true;
    const scan = document.createElement("label");
    this.scanout.type = "checkbox";
    this.scanout.checked = true;
    scan.append(this.scanout, " Add one interval for scanout");
    stroke.append(scan, toggle, seek, explanation, this.simulationNote);
    stroke.after(this.drive.element);
    this.registerEventListener(stroke, "input", (event) => {
      if (event.target !== this.scanout) {
        this.userProfile = true;
        profile.value = "custom";
      }
      seek.hidden = explanation.hidden = !shortStroke.checked;
      this.render();
    });
    const setDrives = (hw: Hardware) => {
      near.value = hw.rpm === fastDrives.rpm ? "0.6" : "1";
      shortStroke.checked = false;
      seek.hidden = explanation.hidden = true;
      for (const key of driveFields)
        this.inputs.get(key)!.value = String(hw[key]);
    };
    let span: Hardware | undefined;
    this.registerEventListener(profile, "change", () => {
      this.userProfile = profile.value !== "simulated";
      if (profile.value === "simulated" && span) setDrives(span);
      else if (profile.value === "fast") setDrives(fastDrives);
      else if (profile.value === "capacity") setDrives(capacityDrives);
      this.render();
    });
    const refresh = dialog.querySelector<HTMLButtonElement>(".refresh")!;
    let frame = 0;
    const stopRefresh = () => {
      cancelAnimationFrame(frame);
      refresh.disabled = false;
      refresh.textContent = "Measure browser Hz";
    };
    this.registerDisposer(stopRefresh);
    this.registerEventListener(dialog, "close", stopRefresh);
    this.registerEventListener(refresh, "click", () => {
      const intervals: number[] = [];
      let before: number | undefined;
      refresh.disabled = true;
      refresh.textContent = "Sampling…";
      const sample = (now: number) => {
        if (before !== undefined && now > before) intervals.push(now - before);
        before = now;
        if (intervals.length < 32) {
          frame = requestAnimationFrame(sample);
          return;
        }
        const input = this.inputs.get("refreshHz")!;
        input.value = String(Math.round(1000 / percentile(intervals, 0.5)));
        input.dispatchEvent(new Event("input"));
        stopRefresh();
      };
      frame = requestAnimationFrame(sample);
    });
    this.registerEventListener(dialog.querySelector("button")!, "click", () =>
      dialog.close(),
    );
    this.registerEventListener(element, "click", () => {
      document.body.append(dialog);
      dialog.showModal();
    });
    this.registerDisposer(() => {
      this.controller?.abort();
      this.measuredSearch.cancel();
      this.comparison.update();
      dialog.remove();
    });
    this.registerDisposer(
      viewer.display.updateFinished.add(() => {
        const data = volumes(viewer);
        // A pack is immutable. Avoid serializing its per-drive sizes on every frame.
        const signature = JSON.stringify(
          data.map(({ disk, ...volume }) => ({
            ...volume,
            disk: disk?.statsUrl,
          })),
        );
        if (signature === this.signature) return;
        this.signature = signature;
        this.controller?.abort();
        this.measuredSearch.cancel();
        this.measurement = undefined;
        this.calibration.hidden = true;
        this.report.textContent = "";
        this.data = data;
        const volume = data.length === 1 ? data[0] : undefined;
        if (volume?.disk && viewer.position.value.length === 3) {
          this.jump.update(
            volume.size,
            pyramid(volume.size, volume.tile).length,
          );
        } else {
          this.jump.update();
        }
        const disk = volume?.disk;
        simulated.remove();
        span = undefined;
        if (disk?.strokePercent !== undefined) {
          span = simulatedSpan(disk.simulation, disk.strokePercent);
          profile.add(simulated, 0);
          this.simulationNote.textContent =
            "Simulation uses " +
            disk.strokePercent +
            "% of each drive. Capacity and full seek apply to this fixed span. Choose a full drive profile to model a different span.";
        }
        if (!this.userProfile) {
          const capacity = data.some((v) =>
            v.disk?.simulation.startsWith("7200"),
          );
          profile.value = span ? "simulated" : capacity ? "capacity" : "fast";
          setDrives(span ?? (capacity ? capacityDrives : fastDrives));
        }
        this.render();
      }),
    );
  }

  private async presentSections() {
    const { viewer, test, present, dialog, report } = this;
    const volume = this.data[0];
    if (!volume?.disk?.native || this.controller) return;
    const { disk } = volume;
    this.measuredSearch.cancel();
    this.measurement = undefined;
    this.calibration.hidden = true;
    const position = Array.from(viewer.position.preciseValue);
    if (
      position.length !== 3 ||
      position.some((x, i) => !(x >= 0 && x < volume.size[i]))
    ) {
      report.textContent = "Choose a position in the packed volume.";
      return;
    }
    const controller = (this.controller = new AbortController());
    present.disabled = test.disabled = true;
    report.textContent =
      "Opening raw grayscale sections. Use J to jump, B for a blind comparison with RAM, T to test 48 jumps, L to time your own jumps, H for help and Esc to return.";
    try {
      const response = await fetch(new URL("present", disk.statsUrl), {
        method: "POST",
        mode: "same-origin",
        signal: controller.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          position,
          zoom: viewer.crossSectionScale.value,
          views: volume.panels.map((p) => p.plane),
          targetMs: this.inputs.get("targetMs")!.valueAsNumber,
          refreshHz: this.inputs.get("refreshHz")!.valueAsNumber,
          displayIntervals: this.scanout.checked ? 2 : 1,
        }),
      });
      if (!response.ok)
        throw new Error(
          response.statusText ||
            "Could not open local sections. Check the server terminal.",
        );
      const result = await response.json();
      if (
        !Array.isArray(result.position) ||
        result.position.length !== 3 ||
        result.position.some(
          (n: number, i: number) =>
            !Number.isFinite(n) || n < 0 || n >= volume.size[i],
        ) ||
        !Number.isFinite(result.zoom) ||
        result.zoom <= 0
      ) {
        throw new Error("Invalid camera returned by the local viewer.");
      }
      controller.signal.throwIfAborted();
      viewer.position.preciseValue = Float64Array.from(result.position);
      viewer.crossSectionScale.value = result.zoom;
      viewer.display.scheduleRedraw();
      if (result.timing) {
        const { screen, views, samples, maxReads, sweep, monitorHz } =
          result.timing;
        this.reportSamples(
          samples,
          "Local OpenGL at " +
            screen.join(" × ") +
            ", " +
            views.join(", ").toUpperCase() +
            (sweep
              ? ", peak reads across scale changes. "
              : maxReads
                ? ", peak reads at 1.3635 voxels/px. "
                : ", mixed zooms. ") +
            (monitorHz
              ? "Fullscreen mode reported " + monitorHz + " Hz. "
              : ""),
          nativePanels(screen, views),
        );
      } else {
        report.textContent = "";
        dialog.close();
      }
    } catch (e) {
      report.textContent = controller.signal.aborted
        ? "Local view closed."
        : (e as Error).message;
    } finally {
      present.disabled = test.disabled = false;
      this.controller = undefined;
    }
  }

  private async measure() {
    const { viewer, data, test, dialog, report } = this;
    const volume = data[0];
    if (!volume?.disk) return;
    const controller = (this.controller = new AbortController());
    const { signal } = controller;
    dialog.setAttribute("aria-busy", "true");
    this.present.disabled = true;
    const progress = (n: number) =>
      (test.textContent = "Stop · " + n + " / 48");
    progress(0);
    this.measuredSearch.cancel();
    this.measurement = undefined;
    this.calibration.hidden = true;
    report.textContent =
      "Measuring GPU completion. The original view will be restored.";
    try {
      const samples = await runJumps(
        viewer,
        volume.disk.statsUrl,
        volume.size,
        this.levels,
        48,
        signal,
        progress,
      );
      this.reportSamples(samples);
    } catch (e) {
      report.textContent = signal.aborted
        ? "Test stopped."
        : (e as Error).message;
    } finally {
      test.textContent = "Time 48 jumps";
      this.present.disabled = false;
      dialog.removeAttribute("aria-busy");
      this.controller = undefined;
    }
  }

  private reportSamples(
    samples: Sample[],
    prefix = "Browser. ",
    panels = this.data[0].panels,
  ) {
    this.measuredSearch.cancel();
    this.measurement = { samples, prefix, panels };
    const { report, apply, calibration, statistic } = this;
    calibration.hidden = true;
    const cold = samples.filter((s) => s.reads > 0);
    const overview = samples.filter((s) => !s.reads && s.overviewTiles);
    const hits = overview.length
      ? " The server supplied preloaded overview tiles on " +
        overview.length +
        (overview.length === 1 ? " jump" : " jumps") +
        " without disk reads (median " +
        percentile(
          overview.map((s) => s.elapsed),
          0.5,
        ).toFixed(1) +
        " ms through GPU completion)."
      : "";
    if (!cold.length) {
      report.textContent =
        "All jumps were cached. No disk timings were collected." + hits;
      return;
    }
    const latency = cold.map((s) => s.elapsed);
    const target = this.inputs.get("targetMs")!.valueAsNumber;
    const hz = this.inputs.get("refreshHz")!.valueAsNumber;
    if (!(target > 0 && hz > 0)) {
      report.textContent =
        "Enter a positive target and refresh rate to evaluate the recorded jumps.";
      return;
    }
    const partial = samples.filter((s) => s.partial).length;
    const peak = Math.max(...cold.map((s) => s.serial));
    const misses = cold.filter((s) => s.elapsed >= target).length;
    const summary =
      cold.length +
      " jumps with reads, " +
      (samples.length - cold.length) +
      " cached." +
      hits +
      " GPU completion for jumps with reads had a median of " +
      percentile(latency, 0.5).toFixed(1) +
      " ms, p95 of " +
      percentile(latency, 0.95).toFixed(1) +
      " ms and max of " +
      Math.max(...latency).toFixed(1) +
      " ms. " +
      misses +
      " missed " +
      target +
      " ms. Peak " +
      peak +
      " read" +
      (peak === 1 ? "" : "s") +
      " per stripe. " +
      partial +
      " partial first frames. Excludes display refresh and scanout.";
    const errors = samples.reduce((n, s) => n + (s.readErrors ?? 0), 0);
    const second = samples.reduce((n, s) => n + (s.mirrorWins ?? 0), 0);
    const reads = samples.reduce((n, s) => n + s.reads, 0);
    const displayMs = displayBudgetMs(this.hardware());
    const late = cold.filter((s) => s.elapsed + displayMs >= target).length;
    report.textContent =
      prefix +
      summary +
      (this.scanout.checked
        ? " Adding two " + hz + " Hz intervals for refresh and scanout gives "
        : " Adding one " + hz + " Hz interval gives ") +
      late +
      (late === 1 ? " modeled miss." : " modeled misses.") +
      (late
        ? " " +
          displayAdvice(
            Math.max(...latency),
            target,
            this.scanout.checked ? 2 : 1,
          )
        : "") +
      (this.data[0]?.disk?.copies === 2
        ? " The second copy served " + second + " of " + reads + " reads."
        : "");
    if (cold.every((s) => Number.isFinite(s.ramMs))) {
      const replay = cold.map((s) => s.ramMs!);
      const delta = cold.map((s) => s.elapsed - s.ramMs!);
      report.textContent +=
        " Replaying the same bytes from RAM took " +
        percentile(replay, 0.5).toFixed(1) +
        " ms median and " +
        percentile(replay, 0.95).toFixed(1) +
        " ms p95. Median paired difference (disk minus RAM) " +
        percentile(delta, 0.5).toFixed(1) +
        " ms.";
    }
    const guarded = samples.reduce((n, s) => n + (s.guardReads ?? 0), 0);
    if (samples.some((s) => s.mapped != null)) {
      report.textContent +=
        " " +
        samples.filter((s) => s.mapped).length +
        "/" +
        samples.length +
        " jumps read directly into OpenGL buffers.";
    }
    const split = samples.reduce((n, s) => n + (s.splitReads ?? 0), 0);
    if (guarded || split) {
      report.textContent +=
        " " +
        guarded +
        (guarded === 1
          ? " read used a guard file. "
          : " reads used guard files. ") +
        split +
        (split === 1
          ? " crossed a known filesystem break."
          : " crossed known filesystem breaks.");
    }
    if (errors) {
      const warning = document.createElement("strong");
      warning.className = "warning";
      warning.textContent =
        " " +
        errors +
        (errors === 1 ? " failed disk read." : " failed disk reads.") +
        " Check the server log.";
      report.append(warning);
    }
    const budgets = viewerBudgets(cold.map((s) => s.elapsed - s.service));
    if (!errors && !partial && budgets) {
      const slowest = statistic.value === "max";
      this.budget = slowest ? budgets.max : budgets.p95;
      calibration.hidden = false;
      apply.textContent = "Use " + this.budget.toFixed(1) + " ms viewer budget";
      apply.title =
        "Use the measured " +
        (slowest ? "maximum" : "95th percentile") +
        " of GPU completion time minus the busiest drive's service time";
      const note = document.createElement("p");
      note.className = "calibration";
      const result = document.createElement("span");
      note.append(result);
      if (late > 0) {
        const warning = document.createElement("strong");
        warning.className = "warning";
        warning.textContent =
          " At least one jump missed the target with a modeled refresh. Recheck after any hardware or layout change.";
        note.append(warning);
      }
      report.append(note);
      void this.sizeTestedPanels(result, panels, slowest);
    }
  }

  private refreshMeasurement() {
    if (this.measurement) {
      const { samples, prefix, panels } = this.measurement;
      this.reportSamples(samples, prefix, panels);
    }
  }

  private async sizeTestedPanels(
    result: HTMLElement,
    panels: PanelSize[],
    slowest: boolean,
  ) {
    const { size, disk } = this.data[0];
    const { readLimit, driveLimit, error } = this.comparison.limits;
    const prefix =
      "For the tested panels at " +
      this.budget.toFixed(1) +
      (slowest ? " ms maximum viewer time, " : " ms viewer p95, ") +
      (readLimit
        ? "up to " +
          readLimit +
          (readLimit === 1 ? " read per jump, " : " reads per jump, ")
        : "") +
      (driveLimit
        ? "up to " + driveLimit + (driveLimit === 1 ? " drive, " : " drives, ")
        : "");
    result.setAttribute("aria-busy", "true");
    result.textContent = prefix + "checking layouts…";
    try {
      if (error) throw new Error(error);
      const hardware = {
        ...this.hardware(),
        softwareMs: this.budget,
        driveLimit,
      };
      const answer = await this.measuredSearch.run({
        size,
        panels,
        copies: disk?.copies ?? 1,
        readLimit,
        hardware,
      });
      if (!answer) return;
      const option = answer.options[0];
      if (!option) {
        result.className = "warning";
        result.textContent =
          prefix + "no tested layout fits the current limits.";
        return;
      }
      if (!option.onTime) {
        result.className = "warning";
        result.textContent =
          prefix +
          "none of the tested layouts meets the target. Fastest estimate " +
          deadlineTime(option.latencyMs, hardware.targetMs, 1) +
          " ms.";
        return;
      }
      result.textContent =
        prefix +
        (driveLimit ? "the fastest layout" : "the smallest array") +
        " found among " +
        answer.tried +
        " layouts uses " +
        option.spindles +
        (option.spindles === 1 ? " spindle" : " spindles") +
        " (" +
        deadlineTime(option.latencyMs, hardware.targetMs, 1) +
        " ms modeled, up to " +
        option.readCount +
        (option.readCount === 1 ? " read)." : " reads).");
      const code = document.createElement("code");
      code.textContent =
        "--grid " +
        option.grid.join("x") +
        " --block " +
        blockArgument(option.block) +
        " --tile " +
        option.tile +
        " --views " +
        panels.map((p) => p.plane).join(",") +
        (disk?.copies === 2 ? "  (add --drives and --mirror-drives)" : "");
      result.append(code);
    } catch (e) {
      result.className = "warning";
      result.textContent = (e as Error).message;
    } finally {
      result.removeAttribute("aria-busy");
    }
  }

  private hardware() {
    const hw: Hardware = { ...fastDrives };
    for (const [key, input] of this.inputs)
      if (!input.disabled) hw[key] = input.valueAsNumber;
    if (this.drive.value) hw.probe = this.drive.value;
    else if (this.shortStroke.checked) hw.nearSeekMs = this.near.valueAsNumber;
    if (this.scanout.checked) hw.displayIntervals = 2;
    return hw;
  }

  private render() {
    const { element, data, output } = this;
    const measured = !!this.drive.value;
    const fixedSpan = this.profile.value === "simulated";
    this.simulationNote.hidden = measured || !fixedSpan;
    this.profile.disabled = measured;
    this.shortStroke.disabled = this.near.disabled = measured || fixedSpan;
    for (const [key, input] of this.inputs)
      input.disabled = measured && driveFields.has(key);
    this.benchmark.hidden = true;
    this.comparison.update();
    this.present.hidden = true;
    element.hidden = !data.length;
    if (!data.length) {
      if (this.dialog.open) this.dialog.close();
      return;
    }
    const hw = this.hardware();
    this.refreshMeasurement();
    output.replaceChildren();
    let count = 0;
    let warning = false;
    let advisory = false;
    for (const volume of data) {
      const { size, name, disk, panels } = volume;
      const article = document.createElement("article");
      output.append(article);
      const line = (tag: string, value: string) => {
        const item = document.createElement(tag);
        item.textContent = value;
        article.append(item);
        return item;
      };
      line("strong", name + "  ·  " + size.join(" × ") + " voxels");
      if (volume.anisotropic) {
        line("p", "The spindle model requires equal spacing along X, Y and Z.");
        warning = true;
        continue;
      }
      if (volume.unsupported || !panels.length) {
        line(
          "p",
          "Select orthogonal sections for a drive count. Oblique cuts can require many more seeks.",
        );
        warning = true;
        continue;
      }
      let block, tile;
      const copies = disk?.copies ?? 1;
      let plan: ReturnType<typeof spindlePlan>;
      try {
        ({ block, tile } = disk
          ? { block: disk.blockSize, tile: volume.tile }
          : initialLayout(size, panels, hw));
        if (data.length === 1)
          this.comparison.update({
            size,
            panels,
            tile,
            block,
            hardware: hw,
            copies,
          });
        if (
          disk &&
          data.length === 1 &&
          panels.every((p) => disk.views.includes(p.plane))
        ) {
          this.benchmark.hidden = false;
          this.present.hidden = !disk.native;
          this.present.textContent =
            disk.native === "fullscreen"
              ? "Open fullscreen"
              : "Open local window";
          this.levels = pyramid(size, tile).length;
        }
        plan = spindlePlan(size, panels, block, tile, hw, disk?.grid, copies);
      } catch (e) {
        line("p", (e as Error).message);
        warning = true;
        continue;
      }
      const { recommended: rec, bestTime } = plan;
      if (!rec) {
        line(
          "p",
          measured
            ? "No grid fits within the tested span. Try a larger test file or another block size."
            : "No supported grid fits this volume and viewport. Increase the usable drive capacity or reduce the panel size.",
        );
        warning = true;
        continue;
      }
      const drives = rec.spindles;
      const driveLabel = drives + (drives === 1 ? " spindle" : " spindles");
      const result = rec.onTime ? driveLabel : "Target out of reach";
      const summary = line(
        "h3",
        result +
          "  ·  " +
          deadlineTime(rec.latencyMs, hw.targetMs, 1) +
          " ms modeled",
      );
      if (!rec.onTime) {
        summary.className = "warning";
        line(
          "p",
          driveLabel +
            " for parallel reads. " +
            (measured
              ? "The measured read and remaining costs exceed the target."
              : plan.shortStroke
                ? "Even the largest supported grid models " +
                  deadlineTime(bestTime.latencyMs, hw.targetMs, 1) +
                  " ms."
                : "Even one round takes " +
                  deadlineTime(bestTime.latencyMs, hw.targetMs, 1) +
                  " ms with these assumptions. Extra drives cannot shorten a full seek."),
        );
        for (const smaller of measured ? [] : [1024, 768, 512, 256]) {
          if (smaller >= Math.max(...blockShape(block)) || smaller % tile !== 0)
            continue;
          const alt = spindlePlan(
            size,
            panels,
            smaller,
            tile,
            hw,
            undefined,
            copies,
          ).recommended;
          if (!alt?.onTime) continue;
          line(
            "p",
            "Repacking with " +
              smaller +
              "² blocks and " +
              alt.spindles +
              " spindles (" +
              alt.grid.join(" × ") +
              " per view) models " +
              deadlineTime(alt.latencyMs, hw.targetMs, 1) +
              " ms.",
          );
          break;
        }
        warning = true;
      }
      count += drives;
      line(
        "p",
        panels
          .map((p) => p.plane.toUpperCase() + " " + p.width + "×" + p.height)
          .join("  ·  "),
      );
      line(
        "p",
        rec.grid.join(" × ") +
          (copies === 2
            ? " drive pairs per view, up to "
            : " drives per view, up to ") +
          rec.rounds +
          " read" +
          (rec.rounds === 1 ? "" : "s") +
          " per drive. " +
          (rec.activeDrives < drives
            ? "Up to " +
              rec.activeDrives +
              " of the " +
              drives +
              " drives read on a single jump. "
            : "") +
          bytes(plan.packedBytes + 4096 * drives) +
          " packed, " +
          bytes(rec.maxBytes) +
          " on the fullest drive.",
      );
      if (isBand(block)) {
        line(
          "small",
          "Full-width bands are " +
            blockShape(block)[1] +
            " voxels high. One read fetches the visible columns of each band.",
        );
      }
      line(
        "small",
        "Up to " +
          plan.blockCount * copies +
          " physical reads per jump, " +
          bytes(plan.maxReadBytes) +
          " per read. Space alone requires at least " +
          plan.capacityFloor +
          (plan.capacityFloor === 1 ? " drive." : " drives."),
      );
      const costs = [
        [
          measured ? "Drive test" : "Seek + rotation",
          plan.positioningMs * rec.rounds,
        ],
        [measured ? "Extra traffic" : "Transfer", rec.transferMs],
        [
          this.scanout.checked
            ? "Viewer + refresh + scanout"
            : "Viewer + refresh",
          plan.fixedMs,
        ],
      ] as const;
      const bar = line("div", "");
      bar.className = "cost";
      for (const [label, duration] of costs) {
        const part = document.createElement("span");
        part.style.flexGrow = String(duration);
        part.title = label;
        bar.append(part);
      }
      line(
        "small",
        costs.map(([l, t]) => l + " " + t.toFixed(1) + " ms").join("   ·   "),
      );
      const spanBytes =
        fixedSpan && !measured ? Math.round(hw.driveTB * 1e12) : undefined;
      const probe = driveTest(plan, spanBytes)!;
      line("p", probe.description);
      if (probe.command) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = "Test a candidate drive before packing";
        const command = document.createElement("code");
        command.textContent = probe.command;
        const help = document.createElement("small");
        help.textContent =
          "Use a fully written regular file on Linux. To test an empty drive, replace /path/to/existing-file with --allocate-scratch /mnt/disk01. This reserves the full span in a temporary file and writes the test ranges. Check the final pack separately.";
        details.append(summary, command, help);
        article.append(details);
      }
      line(
        "code",
        "--grid " +
          rec.grid.join("x") +
          " --block " +
          blockArgument(block) +
          " --tile " +
          tile +
          " --views " +
          plan.views.join(",") +
          (copies === 2 ? "  (add --drives and --mirror-drives)" : ""),
      );
      if (disk) {
        const missing = panels.some((p) => !disk.views.includes(p.plane));
        const topology = disk.topology;
        const shared =
          disk.devices < disk.diskBytes.length * copies || topology?.shared;
        const backing = topology
          ? " The OS reports " +
            topology.rotating +
            " rotating and " +
            topology.nonRotating +
            " non-rotating devices." +
            (topology.unknownStripes
              ? " Unknown storage for " + topology.unknownStripes + " stripes."
              : "") +
            (topology.multiDevice ? " A stripe spans multiple drives." : "")
          : "";
        const installed = plan.installed!;
        const tooLarge =
          Math.max(...disk.diskBytes) >
          (hw.probe?.spanBytes ?? hw.driveTB * 1e12);
        const details =
          "Open pack uses " +
          disk.grid.join(" × ") +
          " per view, " +
          disk.diskBytes.length +
          (copies === 2 ? " mirrored stripes on " : " stripes on ") +
          disk.devices +
          " filesystem device" +
          (disk.devices === 1 ? "" : "s") +
          " with " +
          disk.io +
          " I/O." +
          (copies === 2
            ? " Both copies are read. The first successful read wins."
            : "") +
          backing +
          (disk.simulation !== "none"
            ? " Simulating " + disk.simulation + " drives."
            : "") +
          (shared ? " Shared devices can serialize reads." : "") +
          (missing ? " Repack to include the missing views." : "") +
          (tooLarge
            ? measured
              ? " At least one stripe exceeds the tested span."
              : " At least one stripe exceeds the chosen drive capacity."
            : "") +
          (!missing && (installed.rounds > 1 || plan.shortStroke)
            ? " Up to " +
              installed.rounds +
              (installed.rounds === 1 ? " read" : " reads") +
              " per stripe (" +
              deadlineTime(installed.latencyMs, hw.targetMs, 1) +
              " ms modeled on independent drives)."
            : "");
        const problem = !!(
          shared ||
          missing ||
          tooLarge ||
          !installed.onTime ||
          topology?.multiDevice ||
          topology?.unknownStripes ||
          topology?.nonRotating
        );
        line("p", details).className = problem ? "warning" : "";
        const cache = disk.overview;
        if (cache) {
          line(
            "p",
            cache.bytes
              ? (cache.browser
                  ? disk.native
                    ? "Browser and local window share "
                    : "The server preloaded "
                  : "The local window preloads ") +
                  bytes(cache.bytes) +
                  " of overview data into RAM at " +
                  (2 ** cache.first).toLocaleString("en-US") +
                  "× voxel spacing and coarser. Only jumps with reads count toward the measured drive estimate."
              : "No complete overview level fits the " +
                  cache.budgetMiB +
                  " MiB RAM budget.",
          );
        }
        const placementRisk = showPlacement(article, disk, plan, spanBytes);
        advisory ||= problem || placementRisk;
      } else {
        line(
          "p",
          "This estimate assumes repacking the source with the local HDD tools.",
        );
      }
    }
    element.textContent = warning
      ? "HDD · Check plan"
      : "HDD · " + count + (count === 1 ? " spindle" : " spindles");
    element.classList.toggle("warning", warning || advisory);
  }
}
