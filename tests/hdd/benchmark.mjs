// SPDX-License-Identifier: Apache-2.0
// Run against the production viewer served by python -m hdd serve.
/* global window, self, URL, WebSocket, fetch, performance, setTimeout, clearTimeout, WebGL2RenderingContext */
import console from "node:console";
import { writeFile } from "node:fs/promises";
import process from "node:process";
import { parseArgs } from "node:util";
import { chromium } from "playwright";
import { minimalBrowser } from "./browser.mjs";

const { values: args } = parseArgs({
  options: {
    url: { type: "string" },
    count: { type: "string", default: "40" },
    width: { type: "string", default: "1920" },
    height: { type: "string", default: "1080" },
    layout: { type: "string", default: "4panel" },
    zoom: { type: "string", default: "mixed" },
    seed: { type: "string", default: "42" },
    output: { type: "string" },
    screenshot: { type: "string" },
    verify: { type: "boolean" },
    warm: { type: "boolean" },
    stock: { type: "boolean" },
    hardware: { type: "boolean" },
    vulkan: { type: "boolean" },
    minimal: { type: "boolean" },
    mesa: { type: "boolean" },
    trace: { type: "boolean" },
    strict: { type: "boolean" },
    "mixed-edges": { type: "boolean" },
    "gpu-mib": { type: "string" },
    "memory-mib": { type: "string" },
    "target-ms": { type: "string", default: "30" },
    "refresh-hz": { type: "string" },
    "include-scanout": { type: "boolean" },
    "require-target": { type: "boolean" },
    "require-hdd": { type: "boolean" },
    burst: { type: "string", default: "0" },
    "no-overlays": { type: "boolean" },
    "legacy-composite": { type: "boolean" },
    "no-prefetch": { type: "boolean" },
  },
});
if (!args.url || new URL(args.url).hostname !== "127.0.0.1") {
  throw new Error("Pass --url http://127.0.0.1:PORT/ from python -m hdd serve");
}
const viewport = { width: +args.width, height: +args.height };
function cacheLimit(name) {
  if (args[name] === undefined) return undefined;
  const bytes = Number(args[name]) * 2 ** 20;
  if (!Number.isSafeInteger(bytes) || bytes <= 0) {
    throw new Error("Choose a positive cache size for --" + name);
  }
  return bytes;
}
const gpuMemoryLimit = cacheLimit("gpu-mib");
const systemMemoryLimit = cacheLimit("memory-mib");
const targetMs = Number(args["target-ms"]);
const refreshHz =
  args["refresh-hz"] === undefined ? undefined : Number(args["refresh-hz"]);
if (args["include-scanout"] && refreshHz === undefined)
  throw new Error("--include-scanout needs --refresh-hz");
const displayIntervals = args["include-scanout"] ? 2 : 1;
const burst = Number(args.burst);
if (
  !Number.isFinite(targetMs) ||
  targetMs <= 0 ||
  (refreshHz !== undefined &&
    (!Number.isFinite(refreshHz) || refreshHz <= 0)) ||
  !Number.isSafeInteger(burst) ||
  burst < 0 ||
  burst > 1000 ||
  !Number.isSafeInteger(+args.count) ||
  +args.count < 1 ||
  (!["mixed", "sweep"].includes(args.zoom) &&
    (!Number.isFinite(+args.zoom) || +args.zoom <= 0))
) {
  throw new Error(
    "Enter positive count, zoom, refresh and target values and a burst length from 0 to 1000.",
  );
}
const launchArgs = args.vulkan
  ? [
      "--enable-gpu",
      "--ignore-gpu-blocklist",
      "--use-gl=angle",
      "--use-angle=vulkan",
    ]
  : args.hardware
    ? ["--enable-gpu"]
    : args.mesa
      ? [
          "--use-gl=angle",
          "--use-angle=gl",
          "--ignore-gpu-blocklist",
          "--enable-webgl",
        ]
      : ["--enable-unsafe-swiftshader"];
const errors = [];
if (args.minimal && args.screenshot)
  throw new Error("Omit --minimal for screenshots");
const browser = args.minimal
  ? await minimalBrowser(
      chromium.executablePath(),
      launchArgs,
      viewport,
      errors,
    )
  : await chromium.launch({
      args: launchArgs,
      channel: args.vulkan ? "chromium" : undefined,
    });

// Executed inside the viewer, so the timing excludes Playwright round trips.
function navigate({ position, zoom, verify, expectedLevel }) {
  const { viewer } = window;
  const { display, gl } = viewer;
  const panels = [...display.panels].filter((p) => p.sliceView && p.shouldDraw);
  const read = (width, height) => {
    const bytes = new Uint8Array(width * height * 4);
    gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, bytes);
    return bytes;
  };
  // Sample actual rendered pixels, including both sides of tile boundaries,
  // against CPU voxel values at the inverse-projected positions.
  function checkPixels(panel, source, level) {
    const slice = panel.sliceView;
    const {
      width,
      height,
      invViewProjectionMat: m,
      invViewMatrix: orientation,
      sectionZoom,
    } = slice.projectionParameters.value;
    const before = gl.getParameter(gl.READ_FRAMEBUFFER_BINDING);
    gl.bindFramebuffer(
      gl.READ_FRAMEBUFFER,
      slice.offscreenFramebuffer.framebuffer.framebuffer,
    );
    const pixels = read(width, height);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, before);
    const presented = new Uint8Array(width * height * 4);
    gl.readPixels(
      panel.canvasRelativeClippedLeft,
      display.canvas.height - panel.canvasRelativeClippedTop - height,
      width,
      height,
      gl.RGBA,
      gl.UNSIGNED_BYTE,
      presented,
    );
    const scale = 2 ** level;
    const shape = source.spec.chunkDataSize;
    const size = [...slice.visibleLayers.values()][0].visibleSources[0]
      .upperClipBound;
    // All benchmark cameras are in Neuroglancer's default orthogonal
    // planes. In the local renderer verify exact ties, too, without using
    // its selection logic, tile spans or GPU address tables.
    const axis = (column) =>
      [0, 1, 2].find((i) => Math.abs(orientation[column * 4 + i]) > 0.5 * zoom);
    const u = axis(0),
      v = axis(1);
    const exact =
      source.spec.singleScale &&
      sectionZoom === zoom &&
      u !== undefined &&
      v !== undefined &&
      shape[3 - u - v] === 1;
    const sample = (dim, delta) => {
      const center = position[dim];
      if (
        delta === 0.5 &&
        center - zoom / 2 < 0 &&
        center + zoom / 2 >= size[dim] * scale
      )
        return center / scale;
      return (center + zoom * delta) / scale;
    };
    let checked = 0;
    function check(x, y) {
      let point;
      if (exact) {
        point = position.map((value) => value / scale);
        point[u] = sample(u, (x + 0.5 - width / 2) * Math.sign(orientation[u]));
        point[v] = sample(
          v,
          (height / 2 - y - 0.5) * Math.sign(orientation[4 + v]),
        );
      } else {
        const a = (2 * x + 1) / width - 1;
        const b = (2 * y + 1) / height - 1;
        point = [0, 1, 2].map(
          (i) => (m[i] * a + m[i + 4] * b + m[i + 12]) / scale,
        );
        // The ordinary rasterizer can round either way at a texel boundary.
        if (
          point.some(
            (value, i) =>
              shape[i] > 1 && Math.abs(value - Math.round(value)) < 0.04,
          )
        )
          return;
      }
      if (point.some((value, i) => value < 0 || value >= size[i])) {
        if (exact && pixels[(y * width + x) * 4 + 3] !== 0)
          throw new Error(
            "Unexpected data outside the volume at " + point.join(),
          );
        return;
      }
      const key = point.map((v, i) => Math.floor(v / shape[i])).join();
      const chunk = source.chunks.get(key);
      const local = Uint32Array.from(point, (v, i) => Math.floor(v) % shape[i]);
      const expected = chunk?.getValueAt(local);
      const offset = (y * width + x) * 4;
      const axes =
        viewer.showAxisLines.value &&
        (Math.abs(x - width / 2) < 3 || Math.abs(y - height / 2) < 3);
      const bar = viewer.showScaleBar.value && y < 120;
      if (
        pixels[offset] !== expected ||
        pixels[offset + 3] !== 255 ||
        (!axes &&
          !bar &&
          (presented[offset] !== expected ||
            presented[offset + 1] !== expected ||
            presented[offset + 2] !== expected ||
            presented[offset + 3] !== 255))
      ) {
        throw new Error(
          JSON.stringify({
            position,
            zoom,
            level,
            x,
            y,
            point,
            key,
            expected,
            actual: Array.from(pixels.subarray(offset, offset + 4)),
            screen: Array.from(presented.subarray(offset, offset + 4)),
            blit: panel.blitted,
          }),
        );
      }
      ++checked;
    }
    for (let y = 3; y < height; y += 13) {
      for (let x = 3; x < width; x += 13) check(x, y);
    }
    // At coarse levels the visible volume may fit between grid samples.
    // Inspect a dense patch around the jump position in that case.
    if (!checked) {
      const cx = Math.floor(width / 2);
      const cy = Math.floor(height / 2);
      for (let y = Math.max(0, cy - 48); y < Math.min(height, cy + 48); ++y) {
        for (let x = Math.max(0, cx - 48); x < Math.min(width, cx + 48); ++x) {
          check(x, y);
          if (checked >= 100) return checked;
        }
      }
    }
    return checked;
  }
  return new Promise((resolve, reject) => {
    let first,
      lastUpload = 0,
      frames = 0;
    const stopUpload = viewer.chunkQueueManager.visibleChunksChanged.add(() => {
      lastUpload = performance.now() - start;
    });
    const timeout = setTimeout(() => {
      stopUpload();
      stopFrame();
      reject(
        new Error(
          "No complete image for " + JSON.stringify({ position, zoom, frames }),
        ),
      );
    }, 15000);
    const stopFrame = display.updateFinished.add(() => {
      const draw = performance.now() - start;
      ++frames;
      let needed = 0,
        available = 0;
      const targets = [];
      for (const panel of panels) {
        const slice = panel.sliceView;
        for (const layer of slice.visibleLayers.values()) {
          const t = layer.visibleSources[0];
          if (!t) continue;
          const source = t.source;
          slice.forEachVisibleChunk(t, t.chunkLayout, (key) => {
            ++needed;
            if (source.chunks.get(key)?.state === 0) ++available;
          });
          const level = Number(
            new URL(source.parameters.url).pathname.split("/").at(-2),
          );
          targets.push({ panel, source, level });
        }
      }
      first ??= { draw, needed, available };
      if (
        needed === 0 ||
        needed !== available ||
        targets.length !== panels.length
      )
        return;
      clearTimeout(timeout);
      stopFrame();
      stopUpload();
      try {
        // A synchronous pixel read fences the actual GL work. This is more
        // stringent than timing draw submission and excludes monitor scanout.
        read(1, 1);
        const fence = performance.now() - start;
        let checked = 0;
        for (const { panel, source, level } of targets) {
          const slice = panel.sliceView;
          if (expectedLevel !== undefined && level !== expectedLevel)
            throw new Error(
              "Expected pyramid level " +
                expectedLevel +
                " at " +
                zoom +
                " voxels/px, got " +
                level,
            );
          const view = slice.projectionParameters.value;
          const center = view.sectionCenter ?? view.globalPosition;
          if (!position.every((v, i) => v === center[i])) {
            throw new Error("Stale camera transform");
          }
          if (verify) checked += checkPixels(panel, source, level);
        }
        if (gl.getError() !== gl.NO_ERROR) throw new Error("WebGL error");
        resolve({
          position,
          zoom,
          first,
          draw,
          fence,
          frames,
          lastUpload,
          needed,
          checked,
          level: targets[0].level,
          blitted: targets.every((t) => t.panel.blitted),
        });
      } catch (e) {
        reject(e);
      }
    });
    const start = performance.now();
    window.jumpTime = performance.timeOrigin + start;
    window.events = [];
    viewer.crossSectionScale.value = zoom;
    if ("preciseValue" in viewer.position)
      viewer.position.preciseValue = Float64Array.from(position);
    else viewer.position.value = Float32Array.from(position);
    display.scheduleRedraw();
  });
}

function percentiles(values) {
  values.sort((a, b) => a - b);
  const at = (p) => +values[Math.ceil(p * values.length) - 1].toFixed(2);
  return {
    p50: at(0.5),
    p95: at(0.95),
    p99: at(0.99),
    p999: at(0.999),
    max: at(1),
  };
}

function summarize(rows) {
  if (!rows.length) return;
  return {
    count: rows.length,
    misses: rows.filter((r) => r.fence >= targetMs).length,
    modeledMissesWithRefresh:
      refreshHz === undefined
        ? undefined
        : rows.filter(
            (r) => r.fence + (1000 * displayIntervals) / refreshHz >= targetMs,
          ).length,
    mirrorWins: rows.reduce((n, r) => n + r.mirrorWins, 0),
    readErrors: rows.reduce((n, r) => n + r.readErrors, 0),
    blitted: rows.filter((r) => r.blitted).length,
    partialFirstFrames: rows.filter((r) => r.first.available !== r.first.needed)
      .length,
    uncheckedFrames: rows.filter((r) => !r.checked).length,
    verifiedPixels: rows.reduce((n, r) => n + r.checked, 0),
    levels: [...new Set(rows.map((r) => r.level))],
    lastUploadMs: percentiles(rows.map((r) => r.lastUpload)),
    longestDriveMs: percentiles(rows.map((r) => r.service)),
    backingMs: percentiles(rows.map((r) => r.backing)),
    modeledMs: percentiles(rows.map((r) => r.modeled)),
    submitAfterUploadMs: percentiles(rows.map((r) => r.draw - r.lastUpload)),
    drawMs: percentiles(rows.map((r) => r.draw)),
    fenceMs: percentiles(rows.map((r) => r.fence)),
    reads: percentiles(rows.map((r) => r.reads)),
    maxSerialReads: Math.max(...rows.map((r) => r.serial)),
    diskMiB: percentiles(rows.map((r) => r.bytes / 2 ** 20)),
  };
}

try {
  const page = await browser.newPage({ viewport });
  if (args.trace) {
    await page.addInitScript(() => {
      window.record = (...args) =>
        window.events?.push([
          (
            performance.timeOrigin +
            performance.now() -
            window.jumpTime
          ).toFixed(2),
          ...args,
        ]);
      const worker = window.Worker;
      window.Worker = class extends worker {
        constructor(...args) {
          super(...args);
          this.addEventListener("message", (e) =>
            window.record("in", e.data.functionName, e.data.id),
          );
        }
        postMessage(...args) {
          window.record("out", args[0].functionName, args[0].id);
          return super.postMessage(...args);
        }
      };
      const gl = WebGL2RenderingContext.prototype;
      const upload = gl.texImage2D;
      gl.texImage2D = function (...args) {
        const t = performance.now();
        const value = upload.apply(this, args);
        window.record("texture", args[3], args[4], performance.now() - t);
        return value;
      };
    });
  }
  let workers = [];
  page.on("pageerror", (e) => {
    errors.push(String(e));
    console.error(e);
  });
  page.on("console", (m) => {
    if (m.type() === "error" || /Error retrieving/.test(m.text()))
      console.error(m.text());
  });
  const response = await fetch(args.url, { redirect: "manual" });
  const start = new URL(response.headers.get("location"), args.url);
  const state = JSON.parse(decodeURIComponent(start.hash.slice(2)));
  state.layers[0].opacity = 1;
  state.crossSectionBackgroundColor = args["legacy-composite"]
    ? "#808080"
    : "#000000";
  if (args["no-overlays"]) state.showAxisLines = state.showScaleBar = false;
  const volume = state.layers[0].source.slice("precomputed://".length);
  const metadata = await (await fetch(volume + "/info")).json();
  const pack = metadata["neuroglancer-hdd-v1"];
  const tileShape = metadata.scales[0].chunk_sizes[0];
  const stats = async () => (await fetch(volume + "/stats")).json();
  const size = metadata.scales[0].size;
  if (args.stock)
    state.layers[0].source = state.layers[0].source.replace(
      "/volume/",
      "/stock/",
    );
  if (args["no-prefetch"]) state.prefetch = false;
  if (gpuMemoryLimit) state.gpuMemoryLimit = gpuMemoryLimit;
  if (systemMemoryLimit) state.systemMemoryLimit = systemMemoryLimit;
  state.layout = args.layout;
  start.hash = "#!" + encodeURIComponent(JSON.stringify(state));
  await page.goto(start.href);
  await page.waitForFunction(() => {
    const v = window.viewer;
    return (
      v &&
      v.isReady() &&
      [...v.display.panels].some((p) => p.sliceView?.visibleLayers.size)
    );
  });
  if (args.trace) {
    workers = await page.workers();
    for (const worker of workers) {
      await worker.evaluate(() => {
        self.trace = [];
        const log = (...args) =>
          self.trace.push([
            performance.timeOrigin + performance.now(),
            ...args,
          ]);
        const post = self.postMessage.bind(self);
        self.postMessage = function (msg, ...args) {
          log("worker out", msg.functionName, msg.updates?.length);
          post(msg, ...args);
        };
        const sent = new WeakSet();
        const send = WebSocket.prototype.send;
        WebSocket.prototype.send = function (data) {
          if (!sent.has(this)) {
            sent.add(this);
            this.addEventListener("message", (e) =>
              log("ws result", e.data.byteLength),
            );
          }
          log("ws read", data.length);
          send.call(this, data);
        };
        self.addEventListener("message", (e) =>
          log("worker", e.data.functionName),
        );
      });
    }
  }
  const environment = await page.evaluate(() => {
    const { gl, display } = window.viewer;
    const ext = gl.getExtension("WEBGL_debug_renderer_info");
    return {
      gpu: ext && gl.getParameter(ext.UNMASKED_RENDERER_WEBGL),
      panels: [...display.panels]
        .filter((p) => p.sliceView && p.shouldDraw)
        .map((p) => [p.renderViewport.width, p.renderViewport.height]),
    };
  });
  if (args.screenshot) {
    const widget = page.locator(".neuroglancer-spindles");
    if (await widget.isVisible()) {
      await widget.click();
      await page.screenshot({
        path: args.screenshot.replace(".png", "-plan.png"),
      });
      await page.keyboard.press("Escape");
    }
    await page.screenshot({ path: args.screenshot });
  }
  let seed = +args.seed;
  const random = () =>
    (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 2 ** 32;
  const anchor = { position: state.position, zoom: 1 };
  const results = [];
  const run = async (target, repeat) => {
    if (burst && !repeat) {
      // Let some old seeks actually start before the user changes direction.
      // The timing starts at the final jump and includes residual queueing.
      const sequence = Array.from({ length: burst }, () =>
        size.map((s) => Math.floor(random() * s) + 0.25),
      );
      await page.evaluate(async (positions) => {
        for (const position of positions) {
          const target = window.viewer.position;
          if ("preciseValue" in target)
            target.preciseValue = Float64Array.from(position);
          else target.value = Float32Array.from(position);
          await new Promise((resolve) => setTimeout(resolve, 2));
        }
      }, sequence);
    }
    const before = await stats();
    const row = await page.evaluate(navigate, {
      ...target,
      verify: args.verify,
    });
    if (args.trace) {
      const { t, events } = await page.evaluate(() => ({
        t: window.jumpTime,
        events: window.events,
      }));
      const workerEvents = (
        await Promise.all(
          workers.map((w) => w.evaluate(() => self.trace.splice(0))),
        )
      )
        .flat()
        .filter(([x]) => x >= t);
      const trace = [
        ...workerEvents.map(([v, ...a]) => [(v - t).toFixed(2), ...a]),
        ...events,
      ].sort((a, b) => a[0] - b[0]);
      console.log(trace.map((a) => a.join(" ")).join("\n"), row);
    }
    const after = await stats();
    const delta = (key) => after[key].map((v, i) => v - before[key][i]);
    const add = (sum, x) => sum + x;
    results.push({
      ...row,
      repeat,
      reads: delta("reads").reduce(add, 0),
      bytes: delta("bytes").reduce(add, 0),
      serial: Math.max(...delta("reads")),
      mirrorWins: (after.mirror_wins ?? 0) - (before.mirror_wins ?? 0),
      overviewTiles: (after.overview_tiles ?? 0) - (before.overview_tiles ?? 0),
      readErrors: (after.read_errors ?? 0) - (before.read_errors ?? 0),
      service: Math.max(...delta("service_ms")),
      modeled: after.modeled_ms && Math.max(...delta("modeled_ms")),
      backing: after.backing_ms && Math.max(...delta("backing_ms")),
    });
  };
  // Keep the initial shader compilation and layout out of per-jump timings.
  await page.evaluate(navigate, anchor);
  const initial = await stats();
  for (let i = 0; i < +args.count; ++i) {
    const sweep = args.zoom === "sweep";
    const level =
      (sweep || args["mixed-edges"] ? Math.floor(i / 2) : i) %
      metadata.scales.length;
    let zoom =
      args.zoom === "mixed" ? (0.75 + random() * 0.6) * 2 ** level : +args.zoom;
    const position = size.map((s) => Math.floor(random() * s) + 0.25);
    if (args["mixed-edges"] && i % 2 === 0) {
      const k = Math.floor(i / 2);
      zoom = [0.15, 0.68, 1.3635, 1.3638, 2.727, 2.728, 4, 8, 64][k % 9];
      for (let axis = 0; axis < 3; ++axis) {
        const s = size[axis];
        position[axis] = [
          0.25,
          s - 0.25,
          Math.min(s - 0.25, 1024.25),
          Math.min(s - 0.25, 255.75),
          Math.floor(s / 2) + 0.25,
        ][(k + axis) % 5];
      }
    }
    if (sweep) {
      // Match hdd.benchmark.sweep_zoom on both sides of 1.5 / 1.1.
      zoom =
        i % 2 ? 1.3635 * 2 ** level : level ? 1.3638 * 2 ** (level - 1) : 1;
    }
    const target = { position, zoom, expectedLevel: sweep ? level : undefined };
    await run(target, false);
    if (args.warm) {
      await page.evaluate(navigate, anchor);
      await run(target, true);
    }
  }
  const io = await stats();
  // Count all server reads during navigation, including returns to the anchor
  // and superseded views. A direct flag alone can be misleading on a RAM disk.
  const requestedBytes = io.bytes.reduce(
    (sum, bytes, i) => sum + bytes - initial.bytes[i],
    0,
  );
  const kernelReadBytes =
    initial.kernel_read_bytes == null || io.kernel_read_bytes == null
      ? null
      : io.kernel_read_bytes - initial.kernel_read_bytes;
  const storageIoAccounted =
    kernelReadBytes === null
      ? null
      : requestedBytes > 0 && kernelReadBytes >= requestedBytes;
  const physical = !!(
    io.direct &&
    io.simulation === "none" &&
    io.topology &&
    !io.topology.unknownStripes &&
    !io.topology.multiDevice &&
    !io.topology.shared &&
    !io.topology.nonRotating &&
    io.topology.rotating === io.reads.length * (io.copies ?? 1)
  );
  const summary = {
    viewport,
    gpuMemoryLimit,
    systemMemoryLimit,
    targetMs,
    refreshHz,
    displayIntervals: refreshHz === undefined ? undefined : displayIntervals,
    burst,
    seed: +args.seed,
    zoom: args.zoom,
    ...environment,
    size,
    // Record the layout without the local URL or any of the pack paths.
    grid: pack?.grid,
    block: pack?.blockSize,
    tile: pack ? Math.min(...tileShape.filter((n) => n > 1)) : undefined,
    views:
      args.layout === "4panel"
        ? ["xy", "xz", "yz"]
        : ["xy", "xz", "yz"].includes(args.layout)
          ? [args.layout]
          : undefined,
    packedViews: pack?.views,
    physical_files: io.reads.length * (io.copies ?? 1),
    stroke_percent: pack?.strokePercent,
    stock: !!args.stock,
    io: {
      simulation: io.simulation,
      direct: io.direct,
      devices: io.devices,
      copies: io.copies ?? 1,
      readErrors: io.read_errors,
      placement: io.placement,
      guardReads: (io.guard_reads ?? 0) - (initial.guard_reads ?? 0),
      splitReads: (io.split_reads ?? 0) - (initial.split_reads ?? 0),
      overviewTiles: (io.overview_tiles ?? 0) - (initial.overview_tiles ?? 0),
      requestedBytes,
      kernelReadBytes,
      storageIoAccounted,
      topology: io.topology,
      independentHddsReported: physical,
    },
    disk: summarize(results.filter((r) => r.reads)),
    cached: summarize(results.filter((r) => !r.reads)),
    cachedOverview: summarize(
      results.filter((r) => !r.reads && r.overviewTiles),
    ),
    errors,
  };
  console.log(JSON.stringify(summary, null, 2));
  if (args.output)
    await writeFile(args.output, JSON.stringify({ summary, results }, null, 2));
  if (
    errors.length ||
    (args["require-target"] &&
      (!summary.disk ||
        [summary.disk, summary.cached].some(
          (r) => r?.modeledMissesWithRefresh ?? r?.misses,
        ))) ||
    (args["require-hdd"] &&
      (!physical || !storageIoAccounted || !summary.disk || io.read_errors)) ||
    (args.strict &&
      (!summary.disk ||
        summary.disk.partialFirstFrames ||
        summary.cached?.partialFirstFrames ||
        (args.verify &&
          (summary.disk.uncheckedFrames || summary.cached?.uncheckedFrames))))
  ) {
    process.exitCode = 1;
  }
} finally {
  await browser.close();
}
