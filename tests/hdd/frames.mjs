// SPDX-License-Identifier: Apache-2.0
// Compare complete section framebuffers with ordinary Precomputed requests.
// Use a small three-view test pack, e.g. 512x512x256 with 64x64 tiles.
/* global window, crypto, WebGL2RenderingContext, fetch */
import assert from "node:assert/strict";
import console from "node:console";
import { createHash } from "node:crypto";
import { writeFile } from "node:fs/promises";
import process from "node:process";
import { URL } from "node:url";
import { chromium } from "playwright";
const url = process.argv[2];
if (new URL(url).hostname !== "127.0.0.1")
  throw Error("Provide the local pack URL");
const start = new URL(
  (await fetch(url, { redirect: "manual" })).headers.get("location"),
  url,
);
const state = JSON.parse(decodeURIComponent(start.hash.slice(2)));
const volume = state.layers[0].source.slice("precomputed://".length);
const info = await (await fetch(volume + "/info")).json();
const size = info.scales[0].size;
assert.equal(state.layout, "4panel", "Choose a three-view pack");
const hardware = process.env.NG_HDD_VULKAN;
const browser = await chromium.launch({
  channel: hardware ? "chromium" : undefined,
  args: hardware
    ? [
        "--enable-gpu",
        "--ignore-gpu-blocklist",
        "--use-gl=angle",
        "--use-angle=vulkan",
      ]
    : ["--enable-unsafe-swiftshader"],
});
let total = 0;
const errors = [];
// Coordinates in voxel units include cropped edges, subpixels and both
// sides of the transition from the finest to the next coarser level.
const zooms = [0.891, 0.273, 1.3635, 1.364, 2.1, 0.48, 4.33, 1, 0.078, 0.671];
const fractions = [0.5, 0.8, 0.1, 0.35, 0.6, 0, 0.4, 1, 0.33, 0.7];
const preciseZoom = 2 ** -21;
// Build independent RGBA frames from ordinary HTTP reads of raw tiles. The
// default 4-panel layout has XY, XZ and YZ slices, in that order. Do not use
// renderer matrices, chunk selection, or GPU addresses as the reference.
async function section({ width, height }, position, zoom, panel) {
  const [u, v, n] = [
    [0, 1, 2],
    [0, 2, 1],
    [2, 1, 0],
  ][panel];
  let level = 0;
  while (level + 1 < info.scales.length && zoom * 1.1 >= 1.5 * 2 ** level)
    ++level;
  const s = info.scales[level],
    scale = 2 ** level;
  const shape = s.chunk_sizes.find((x) => x[n] === 1);
  const sampled = (dimension, count, direction) => {
    const a = Array.from({ length: count }, (_, i) => {
      const p = position[dimension] + (i - (count - 1) / 2) * direction * zoom;
      return p < 0 || p >= size[dimension] ? -1 : Math.floor(p / scale);
    });
    if (a.every((x) => x < 0))
      a[direction > 0 ? count / 2 : count / 2 - 1] = Math.floor(
        position[dimension] / scale,
      );
    return a;
  };
  const x = sampled(u, width, panel === 2 ? -1 : 1),
    y = sampled(v, height, -1);
  const starts = (a, side) =>
    new Set(a.filter((i) => i >= 0).map((i) => i - (i % side)));
  const tasks = [];
  for (const i of starts(x, shape[u]))
    for (const j of starts(y, shape[v])) {
      const lo = [];
      lo[u] = i;
      lo[v] = j;
      lo[n] = Math.floor(position[n] / scale);
      const hi = lo.map((a, i) => Math.min(a + shape[i], s.size[i]));
      const key = lo.map((a, i) => a + "-" + hi[i]).join("_");
      const b = hi.map((t, i) => t - lo[i]);
      tasks.push({
        lo,
        hi,
        key,
        stride: [1, b[0], b[0] * b[1]],
        length: b[0] * b[1] * b[2],
      });
    }
  const data = new Uint8Array(width * height * 4);
  const read = async () => {
    for (let t; (t = tasks.pop()); ) {
      const response = await fetch(
        volume.replace("/volume/", "/stock/") + "/" + s.key + "/" + t.key,
      );
      assert(response.ok, "Failed to read " + t.key);
      const pixels = new Uint8Array(await response.arrayBuffer());
      assert.equal(pixels.length, t.length);
      for (let j = 0; j < height; ++j) {
        if (y[j] < t.lo[v] || y[j] >= t.hi[v]) continue;
        for (let i = 0; i < width; ++i) {
          if (x[i] < t.lo[u] || x[i] >= t.hi[u]) continue;
          const p = 4 * (j * width + i);
          const a =
            (x[i] - t.lo[u]) * t.stride[u] + (y[j] - t.lo[v]) * t.stride[v];
          data[p] = data[p + 1] = data[p + 2] = pixels[a];
          data[p + 3] = 255;
        }
      }
    }
  };
  await Promise.all(Array.from({ length: 8 }, read));
  return Array.from(createHash("sha256").update(data).digest());
}

function camera(zoom, i, mode) {
  // At high magnification two nearby jumps can round to an identical
  // float32 matrix while showing different pixels and normal planes.
  if (zoom === preciseZoom) {
    return size.map((n, j) =>
      n < 2 ? 0.5 : Math.floor(n / 2) + ((i + j) % 2 ? 1 : -1) * 2 ** -23,
    );
  }
  if (mode === "oblique") return size.map((n) => Math.floor(n / 2) + 0.25);
  if (mode === "aligned") {
    const s = zoom < 1.36 ? 1 : zoom < 2.72 ? 2 : 4;
    return size.map((n, j) =>
      Math.min(
        n - s / 16,
        Math.floor(n * fractions[(i + 2 * j) % fractions.length]) + s / 16,
      ),
    );
  }
  if (i >= zooms.length)
    return size.map(
      (n, j) =>
        [0, n - 1, n - 0.5, 16 % n, 64 % n, Math.floor(n / 2) + 0.25][
          (i - zooms.length + j) % 6
        ],
    );
  return size.map((n, j) =>
    Math.max(
      0.25,
      Math.min(
        n - 0.25,
        Math.floor(n * fractions[(i + 2 * j) % fractions.length]) + 0.25,
      ),
    ),
  );
}

const capture = async (stock, mode, scales) => {
  const page = await browser.newPage({ viewport: { width: 970, height: 740 } });
  try {
    await page.addInitScript(() => {
      window.batches = [];
      const p = WebGL2RenderingContext.prototype;
      const draw = p.drawArraysInstanced;
      p.drawArraysInstanced = function (mode, first, n, count) {
        if (mode === this.TRIANGLE_FAN && n === 6) window.batches.push(count);
        return draw.call(this, mode, first, n, count);
      };
    });
    page.on("pageerror", (e) => errors.push(String(e)));
    const local = {
      ...state,
      showAxisLines: false,
      showScaleBar: false,
      prefetch: false,
    };
    if (mode === "oblique")
      local.crossSectionOrientation = [
        0.002,
        0.006,
        0.003,
        Math.sqrt(1 - 0.007 ** 2),
      ];
    if (stock)
      local.layers = [
        {
          ...state.layers[0],
          source: state.layers[0].source.replace("/volume/", "/stock/"),
        },
      ];
    start.hash = "#!" + encodeURIComponent(JSON.stringify(local));
    await page.goto(start.href);
    await page.waitForFunction(
      () =>
        window.viewer?.isReady() &&
        [...window.viewer.display.panels].filter(
          (p) => p.sliceView?.visibleLayers.size,
        ).length === 3,
    );
    const trials = [];
    for (const [i, z] of scales.entries()) {
      const coords = camera(z, i, mode);
      if (z === preciseZoom) {
        await page.locator(".neuroglancer-jump").click();
        const dialog = page.getByRole("dialog", { name: "Jump to a section" });
        const field = dialog.locator("input");
        await field.fill([...coords, z].join(" "));
        await field.press("Enter");
        await dialog.waitFor({ state: "hidden" });
        assert.deepEqual(
          await page.evaluate(() => window.viewer.position.toJSON()),
          coords,
        );
      } else
        await page.evaluate(
          ({ z, coords }) => {
            const { viewer } = window;
            viewer.crossSectionScale.value = z;
            viewer.position.value = Float32Array.from(coords);
            viewer.display.scheduleRedraw();
          },
          { z, coords },
        );
      // isReady can become true after upload but before stock redraws its
      // coarse fallback. Compare the final images from both pipelines.
      await page.waitForFunction(() => window.viewer.isReady());
      await page.evaluate(() => {
        const { display } = window.viewer;
        window.drawn = false;
        const remove = display.updateFinished.add(() => {
          if (!window.viewer.isReady()) return;
          remove();
          window.drawn = true;
        });
        display.scheduleRedraw();
      });
      await page.waitForFunction(() => window.drawn);
      const row = await page.evaluate(
        async (save) => {
          const { gl, display } = window.viewer;
          const frames = [];
          const before = gl.getParameter(gl.READ_FRAMEBUFFER_BINDING);
          for (const p of display.panels) {
            const s = p.sliceView;
            if (!s) continue;
            const { width, height } = s.projectionParameters.value;
            const data = new Uint8Array(width * height * 4);
            gl.bindFramebuffer(
              gl.READ_FRAMEBUFFER,
              s.offscreenFramebuffer.framebuffer.framebuffer,
            );
            gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, data);
            if (gl.getError() !== gl.NO_ERROR)
              throw Error("GL readback failed");
            frames.push({ width, height, data });
          }
          gl.bindFramebuffer(gl.READ_FRAMEBUFFER, before);
          return Promise.all(
            frames.map(async ({ width, height, data }) => ({
              width,
              height,
              digest: Array.from(
                new Uint8Array(await crypto.subtle.digest("SHA-256", data)),
              ),
              grayscale: save
                ? Array.from(
                    new Uint8Array(
                      await crypto.subtle.digest(
                        "SHA-256",
                        data.filter((_, i) => i % 4 === 0),
                      ),
                    ),
                  )
                : undefined,
              nonzero: data.some((x, i) => i % 4 === 0 && x !== 0),
            })),
          );
        },
        mode === "exact" && !!process.argv[3],
      );
      assert.equal(row.length, 3);
      trials.push(row);
    }
    const groups = await page.evaluate(() => window.batches);

    if (!stock)
      assert(
        groups.some((n) => n > 1),
        "Use tiles small enough to share a texture",
      );
    return trials;
  } finally {
    await page.close();
  }
};
try {
  const scales = [
    ...zooms,
    1,
    0.5,
    2.5,
    1.36,
    0.1,
    4,
    2 ** -24,
    2 ** 24,
    ...[1, 2, 4].flatMap((scale) =>
      [1 - 2e-8, 1, 1 + 2e-8].map((k) => (1.5 / 1.1) * scale * k),
    ),
    preciseZoom,
    preciseZoom,
  ];
  const actual = await capture(false, "exact", scales);
  for (const [i, row] of actual.entries()) {
    const z = scales[i];
    const position = camera(z, i, "exact");
    for (const [panel, frame] of row.entries()) {
      const expected = await section(frame, position, z, panel);
      assert.deepEqual(
        frame.digest,
        expected,
        "Raw pixel mismatch on jump " + i + ", panel " + panel,
      );
      total += frame.width * frame.height;
    }
  }
  console.log("Matched exact voxel samples at", total, "pixels.");
  for (const [mode, scales] of [
    // The ordinary rasterizer can quantize positions at tile edges. Keep its
    // orthogonal samples away from voxel boundaries for this comparison.
    ["aligned", [1, 0.5, 1.25, 1.5, 2, 2.5, 3, 4, 5, 0.25]],
    // Keep all three oblique sections inside this small volume, avoiding
    // coarser fallback pixels at the silhouette in an ordinary viewer.
    ["oblique", [0.25, 0.401, 0.075, 0.37, 0.273, 0.1]],
  ]) {
    const packed = await capture(false, mode, scales);
    const reference = await capture(true, mode, scales);
    assert(packed.some((trial) => trial.some((r) => r.nonzero)));
    for (const [i, row] of packed.entries()) {
      assert.deepEqual(row, reference[i], mode + " mismatch on jump " + i);
      for (const { width, height } of row) total += width * height;
    }
    console.log(
      "Matched",
      packed.length * 3,
      mode,
      "sections with ordinary Precomputed rendering.",
    );
  }
  assert.deepEqual(errors, []);
  if (process.argv[3]) {
    const frames = actual.map((panels, i) => ({
      position: camera(scales[i], i, "exact"),
      zoom: scales[i],
      panels,
    }));
    await writeFile(process.argv[3], JSON.stringify({ size, frames }), {
      flag: "wx",
    });
  }
  console.log("Matched", total, "pixels in total.");
} finally {
  await browser.close();
}
