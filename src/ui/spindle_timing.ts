// SPDX-License-Identifier: Apache-2.0

import type {
  Hardware,
  PanelSize,
  Plane,
  Size,
} from "#src/sliceview/spindle_plan.js";
import {
  blockOptions,
  compareBlockOptions,
} from "#src/sliceview/spindle_plan.js";
import type { Viewer } from "#src/viewer.js";

export interface Sample {
  elapsed: number;
  service: number;
  reads: number;
  serial: number;
  partial: boolean;
  mirrorWins?: number;
  readErrors?: number;
  ramMs?: number;
  mapped?: boolean | null;
  guardReads?: number;
  splitReads?: number;
}

interface Counters {
  reads: number[];
  service_ms: number[];
  mirror_wins?: number;
  read_errors?: number;
  guard_reads?: number;
  split_reads?: number;
}

export function percentile(samples: number[], fraction: number) {
  const values = samples.slice().sort((a, b) => a - b);
  return values[Math.ceil(fraction * values.length) - 1];
}

/** Recreate the tested OpenGL layout, even if the browser still shows
 * different panels. The last panel gets any odd pixel on either axis.
 */
export function nativePanels(
  [w, h]: [number, number],
  views: Plane[],
): PanelSize[] {
  const panel = (plane: Plane, width: number, height: number) => ({
    plane,
    width,
    height,
    renderScaleTarget: 1,
  });
  if (views.length === 1) return [panel(views[0], w, h)];
  const x = Math.floor(w / 2);
  if (views.length === 2)
    return [panel(views[0], x, h), panel(views[1], w - x, h)];
  const y = Math.floor(h / 2);
  return [panel("xy", x, y), panel("xz", w - x, y), panel("yz", w - x, h - y)];
}

/** Hold the observed viewer cost fixed while varying the disk layout. */
export function measuredBandPlan(
  size: Size,
  panels: PanelSize[],
  hardware: Hardware,
  copies: number,
  softwareMs: number,
) {
  return compareBlockOptions(
    blockOptions(
      size,
      panels,
      { ...hardware, softwareMs },
      copies,
      [256, 128],
      true,
    ),
  )[0];
}

export function compareCounters(before: Counters, after: Counters) {
  if (before.reads.length !== after.reads.length) {
    throw new Error("The disk layout changed during the test.");
  }
  const counts = after.reads.map((n, i) => n - before.reads[i]);
  return {
    reads: counts.reduce((a, b) => a + b, 0),
    serial: Math.max(...counts),
    mirrorWins: (after.mirror_wins ?? 0) - (before.mirror_wins ?? 0),
    readErrors: (after.read_errors ?? 0) - (before.read_errors ?? 0),
    guardReads: (after.guard_reads ?? 0) - (before.guard_reads ?? 0),
    splitReads: (after.split_reads ?? 0) - (before.split_reads ?? 0),
    service: Math.max(
      ...after.service_ms.map((n, i) => n - before.service_ms[i]),
    ),
  };
}

async function timeFrame(
  viewer: Viewer,
  position: Float32Array,
  zoom: number,
  signal: AbortSignal,
) {
  signal.throwIfAborted();
  return await new Promise<{ elapsed: number; partial: boolean }>(
    (resolve, reject) => {
      const { display, gl } = viewer;
      const pixel = new Uint8Array(4);
      let partial = false;
      const abort = () => {
        cleanup();
        reject(signal.reason);
      };
      const timeout = setTimeout(() => {
        cleanup();
        reject(
          new Error("The viewer could not complete a frame within 10 seconds."),
        );
      }, 10000);
      const cleanup = () => {
        signal.removeEventListener("abort", abort);
        clearTimeout(timeout);
        stop();
      };
      const stop = display.updateFinished.add(() => {
        if (!viewer.isReady()) {
          partial = true;
          return;
        }
        cleanup();
        // Synchronize the GPU once per jump. The test is opt-in so ordinary
        // navigation never blocks for a CPU readback.
        gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
        const elapsed = performance.now() - start;
        if (gl.isContextLost()) reject(new Error("Lost the WebGL context."));
        else resolve({ elapsed, partial });
      });
      signal.addEventListener("abort", abort, { once: true });
      const start = performance.now();
      viewer.crossSectionScale.value = zoom;
      viewer.position.value = position;
      display.scheduleRedraw();
    },
  );
}

export async function runJumps(
  viewer: Viewer,
  url: string,
  size: Size,
  levels: number,
  count: number,
  signal: AbortSignal,
  progress: (n: number) => void,
) {
  const counters = async (): Promise<Counters> => {
    const response = await fetch(url, {
      mode: "same-origin",
      cache: "no-store",
      signal,
    });
    if (!response.ok) throw new Error("Disk counters unavailable.");
    return response.json();
  };
  const savedPosition = viewer.position.value.slice();
  const savedZoom = viewer.crossSectionScale.value;
  if (!viewer.isReady() || savedPosition.length !== 3)
    throw new Error("Wait for the volume to finish loading.");
  const samples: Sample[] = [];
  try {
    let before = await counters();
    for (let i = 0; i < count; ++i) {
      // Include full-resolution and fractional zooms across the entire pyramid.
      const level = i % 2 === 0 ? 0 : (i >> 1) % levels;
      const zoom = i % 4 === 0 ? 1 : (0.7 + Math.random() * 0.66) * 2 ** level;
      const position = Float32Array.from(
        size,
        (n) => Math.floor(Math.random() * n) + 0.5,
      );
      const frame = await timeFrame(viewer, position, zoom, signal);
      const after = await counters();
      samples.push({ ...frame, ...compareCounters(before, after) });
      before = after;
      progress(i + 1);
    }
  } finally {
    if (
      !viewer.wasDisposed &&
      viewer.position.value.length === savedPosition.length
    ) {
      viewer.crossSectionScale.value = savedZoom;
      viewer.position.value = savedPosition;
      viewer.display.scheduleRedraw();
    }
  }
  return samples;
}
