// SPDX-License-Identifier: Apache-2.0
// Compare complete section framebuffers with ordinary Precomputed requests.
// Use a small three-view test pack, e.g. 512x512x256 with 64x64 tiles.
/* global window, crypto, WebGL2RenderingContext, fetch */
import assert from "node:assert/strict";
import console from "node:console";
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
const capture = async (stock) => {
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
    for (const [i, z] of zooms.entries()) {
      const coords = size.map((n, j) =>
        Math.max(
          0.25,
          Math.min(
            n - 0.25,
            Math.floor(n * fractions[(i + j * 2) % fractions.length]) + 0.25,
          ),
        ),
      );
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
      const row = await page.evaluate(async () => {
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
          if (gl.getError() !== gl.NO_ERROR) throw Error("GL readback failed");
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
            nonzero: data.some((x, i) => i % 4 === 0 && x !== 0),
          })),
        );
      });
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
  const packed = await capture(false);
  const reference = await capture(true);
  assert.deepEqual(errors, []);
  assert(packed.some((trial) => trial.some((r) => r.nonzero)));
  for (const [i, row] of packed.entries()) {
    assert.deepEqual(row, reference[i], "Mismatch on jump " + i);
    for (const { width, height } of row) total += width * height;
  }
  console.log(
    "Matched",
    total,
    "pixels across",
    packed.length * 3,
    "sections.",
  );
} finally {
  await browser.close();
}
