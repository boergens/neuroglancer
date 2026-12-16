// SPDX-License-Identifier: Apache-2.0
// Run on the self-contained HTML file with all browser networking disabled.
/* global document, window */
import assert from "node:assert/strict";
import { Buffer } from "node:buffer";
import process from "node:process";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";
import { driveFixture } from "./probe-fixture.mjs";
const [file, capture] = process.argv.slice(2);
const browser = await chromium.launch();
try {
  const page = await browser.newPage({
    viewport: { width: 1360, height: 1180 },
    offline: true,
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  page.on("request", (request) => {
    if (!request.url().startsWith("file:")) errors.push(request.url());
  });
  await page.goto(pathToFileURL(file).href);
  const result = page.locator("#results");
  const input = (key) => page.locator('[name="' + key + '"]');
  const check = async (count, time) => {
    await result.waitFor({ timeout: 5000 });
    assert.equal(await page.locator("#count").textContent(), count);
    assert.equal(await page.locator("#time").textContent(), time);
  };
  await check("9", "28.85");
  assert.match(
    await page.locator("#assembly").textContent(),
    /Storage requires at least 6 drives/,
  );
  assert(await input("scanout").isChecked());
  const arrayTest = page.locator("#array-command");
  const preflight = page.locator("#mount-command");
  assert.match(
    await preflight.textContent(),
    /hdd plan --size 10000x10000x10000 --panel 960x540/,
  );
  assert.match(
    await preflight.textContent(),
    /--grid 1x3 --block fullx370 --tile 74/,
  );
  assert.match(
    await preflight.textContent(),
    /--drives .*01\.\.09.* --require-hdd/,
  );
  const command = await arrayTest.textContent();
  assert.match(command, /hdd trial \/mnt\/disk\{01\.\.09\}\/existing\.bin/);
  assert.match(
    command,
    /--size 10000x10000x10000 --voxel-nm 20 --views xy,xz,yz/,
  );
  assert.match(command, /--grid 1x3 --block fullx370 --tile 74/);
  assert.match(
    command,
    /--screen 1920x1080 --target-ms 30 --refresh-hz 240 --include-scanout/,
  );
  assert.match(command, /--require-hdd --require-target --output trial.json/);
  const deadlines = page.locator(".spindle-deadlines");
  const compare = deadlines.locator("summary");
  const buttons = deadlines.locator("button");
  await compare.click();
  await deadlines.locator("button:enabled").nth(3).waitFor();
  assert.deepEqual(await buttons.locator("strong").allTextContents(), [
    "9 drives",
    "6 drives",
    "6 drives",
    "6 drives",
  ]);
  if (capture) await deadlines.screenshot({ path: capture + "-deadlines.png" });
  await buttons.nth(1).click();
  await check("6", "31.27");
  assert.match(await arrayTest.textContent(), /--target-ms 35 /);
  assert.equal(await input("driveLimit").inputValue(), "");
  // A changed input cancels stale comparison work. With a bay limit,
  // distinguish a possible larger array from an available one.
  await compare.click();
  await input("targetMs").fill("30");
  await page.locator("#disk-settings summary").click();
  await input("driveLimit").fill("8");
  await result.waitFor();
  assert(!(await deadlines.evaluate((el) => el.open)));
  await compare.click();
  await buttons.first().getByText("Over bay limit").waitFor();
  assert(await buttons.first().isDisabled());
  await deadlines.locator("button:enabled").first().click();
  await check("6", "31.27");
  assert.equal(await input("driveLimit").inputValue(), "6");
  assert.equal(await input("targetMs").inputValue(), "35");
  await input("driveLimit").fill("");
  await page.locator("#disk-settings summary").click();
  await input("targetMs").fill("30");
  await check("9", "28.85");
  assert.equal(await arrayTest.textContent(), command);
  const trial = page.locator("#array-trial");
  await trial.locator("summary").click();
  const scratch = trial.getByRole("button", { name: "Use temporary files" });
  await scratch.click();
  assert.match(
    await arrayTest.textContent(),
    /hdd trial --allocate-scratch \/mnt\/disk\{01\.\.09\}/,
  );
  assert.doesNotMatch(await arrayTest.textContent(), /existing\.bin/);
  assert.match(
    await trial.locator(".trial-help").textContent(),
    /reserves up to .* bytes per drive/,
  );
  await trial.getByRole("button", { name: "Use existing files" }).click();
  assert.equal(await arrayTest.textContent(), command);
  await scratch.click();
  await trial.locator("summary").click();
  await input("scanout").uncheck();
  await check("6", "27.10");
  assert.doesNotMatch(await arrayTest.textContent(), /--allocate-scratch/);
  assert.doesNotMatch(await arrayTest.textContent(), /--include-scanout/);
  const drive = page.locator(".drive-probe");
  await drive.locator("summary").click();
  const loadProbe = async (options, pattern) => {
    await drive.locator("input").setInputFiles(driveFixture(options));
    await drive.locator("p").filter({ hasText: pattern }).waitFor();
  };
  await loadProbe({}, /12\.000 ms/);
  await check("9", "23.69");
  assert.match(
    await arrayTest.textContent(),
    /--require-contiguous --max-span-bytes \d+/,
  );
  assert(await input("profile").isDisabled());
  assert.match(await page.locator("#budget").textContent(), /9 active drives/);
  await loadProbe({ span: 120e9 }, /120000000000/);
  await check("30", "23.54");
  await loadProbe({ time: 20 }, /20\.000 ms/);
  await check("Out of reach", "31.54");
  await loadProbe({ read: 12288 }, /12288 bytes/);
  await page
    .locator("#status")
    .filter({ hasText: "No layout fits the measured read size" })
    .waitFor();
  await loadProbe({ rotating: false }, /independent rotating/);
  await check("6", "27.10");
  await loadProbe({}, /12\.000 ms/);
  await drive.getByRole("button", { name: "Use drive profile" }).click();
  assert(await input("rpm").isEnabled());
  await check("6", "27.10");
  await drive.locator("summary").click();
  await input("scanout").check();
  await check("9", "28.85");
  assert.match(
    await page.locator("#parts").textContent(),
    /Refresh \+ scanout 8\.33 ms/,
  );
  assert.match(
    await page.locator("#probe").textContent(),
    /--budget-ms 14\.666 /,
  );
  await input("scanout").uncheck();
  await check("6", "27.10");
  assert.match(
    await page.locator("#pack-command").textContent(),
    /--grid 1x2 --block fullx738 --tile 82/,
  );
  const load = async (name, data, expected) => {
    await page.locator("#metadata").setInputFiles({
      name,
      mimeType: "application/octet-stream",
      buffer: Buffer.isBuffer(data) ? data : Buffer.from(JSON.stringify(data)),
    });
    await page
      .locator("#source")
      .filter({ hasText: expected })
      .waitFor({ timeout: 5000 });
    await result.waitFor({ timeout: 5000 });
    return Promise.all(
      ["x", "y", "z", "voxelNm"].map(async (key) =>
        Number(await input(key).inputValue()),
      ),
    );
  };
  function npy(version, dtype = "|u1") {
    const buffer = Buffer.alloc(128 + 2 * 3 * 4);
    const start = version === 1 ? 10 : 12;
    buffer.set([0x93, ...Buffer.from("NUMPY"), version, 0, 128 - start]);
    buffer.write(
      (
        "{'descr': '" +
        dtype +
        "', 'fortran_order': False, 'shape': (2, 3, 4), }"
      ).padEnd(127 - start) + "\n",
      start,
    );
    return buffer;
  }
  for (const version of [1, 2, 3]) {
    assert.deepEqual(
      await load("local.npy", npy(version), "NumPy"),
      [4, 3, 2, 20],
    );
  }
  assert.deepEqual(
    await load("bad.npy", npy(1, "<i2"), "3D uint8"),
    [4, 3, 2, 20],
  );
  assert.deepEqual(
    await load("short.npy", npy(2).subarray(0, 130), "shorter"),
    [4, 3, 2, 20],
  );
  const precomputed = {
    type: "image",
    data_type: "uint8",
    num_channels: 1,
    scales: [{ size: [6000, 5000, 4000], resolution: [16, 16, 16] }],
  };
  assert.deepEqual(
    await load("info", precomputed, "scale 0"),
    [6000, 5000, 4000, 16],
  );
  assert.match(await page.locator("#volume").textContent(), /96 × 80 × 64 µm/);
  assert.match(
    await page.locator("#pack-command").textContent(),
    /pack precomputed volume-hdd --voxel-nm 16/,
  );
  precomputed.scales[0].resolution[2] = 40;
  assert.deepEqual(
    await load("info", precomputed, "isotropic resolution"),
    [6000, 5000, 4000, 16],
  );
  await input("voxelNm").fill("20");
  assert(await page.locator("#source").isHidden());
  await result.waitFor();
  assert.match(
    await page.locator("#pack-command").textContent(),
    /pack precomputed volume-hdd --voxel-nm 20/,
  );
  const shape = [850, 1100, 1640];
  assert.deepEqual(
    await load(".zarray", { zarr_format: 2, dtype: "|u1", shape }, "Zarr 2"),
    [1640, 1100, 850, 20],
  );
  const zarr = {
    zarr_format: 3,
    node_type: "array",
    data_type: "uint8",
    shape: [100, 200, 300],
    dimension_names: ["z", "y", "x"],
  };
  assert.deepEqual(
    await load("zarr.json", zarr, "Zarr 3"),
    [300, 200, 100, 20],
  );
  zarr.dimension_names.reverse();
  assert.deepEqual(
    await load("zarr.json", zarr, "ZYX order"),
    [300, 200, 100, 20],
  );
  const pack = {
    format: "neuroglancer-hdd-v1",
    layout: { size: [10000, 10000, 10000], voxel_nm: 20 },
  };
  assert.deepEqual(
    await load("manifest.json", pack, "HDD pack"),
    [10000, 10000, 10000, 20],
  );
  assert.deepEqual(
    await load("info", { ...precomputed, num_channels: 3 }, "single-channel"),
    [10000, 10000, 10000, 20],
  );
  await page.getByRole("button", { name: "Reset example" }).click();
  await page.locator("#source").waitFor({ state: "hidden" });
  await check("9", "28.85");
  if (capture)
    await page.screenshot({ path: capture + ".png", fullPage: true });
  await input("scanout").uncheck();
  await check("6", "27.10");
  await page.locator("#timings summary").click();
  const timings = async (data, text) => {
    await page.locator("#trial").setInputFiles({
      name: "jumps.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(data)),
    });
    await page.locator("#trial-status").filter({ hasText: text }).waitFor();
  };
  const summary = {
    gpu: "GPU",
    screen: [1920, 1080],
    views: ["xy", "xz", "yz"],
    count: 20,
    read_errors: 0,
  };
  const results = Array.from({ length: 20 }, (_, i) => ({
    reads: 3,
    ms: i ? 18 : 21.01,
    service_ms: i ? 11 : 1,
  }));
  await timings({ summary, results }, "OpenGL");
  const paced = {
    summary: { ...summary, jump_hz: 60 },
    results: results.map((r) => ({
      ...r,
      ms: r.ms + 8,
      start_lag_ms: 8,
      work_ms: r.ms,
      diagnostic_ms: 0.3,
    })),
  };
  await timings(paced, "60 jumps/s, start delays excluded");
  assert(
    await page.getByRole("button", { name: "Use max 20.1 ms" }).isVisible(),
  );
  assert(
    await page.getByRole("button", { name: "Use p95 7.0 ms" }).isVisible(),
  );
  paced.results[0].start_lag_ms = 1;
  await timings(paced, "inconsistent scheduled jump timings");
  assert(await page.locator("#budgets").isHidden());
  await timings(
    { summary: { ...summary, copies: 2, address_test: {} }, results },
    "OpenGL sparse address test",
  );
  await page.getByRole("button", { name: "Limit to 6 reads per jump" }).click();
  await check("6", "27.10");
  assert.equal(await input("readLimit").inputValue(), "6");
  await input("readLimit").fill("");
  await page.locator("#disk-settings summary").click();
  await timings(
    { summary: { ...summary, trial_files: true }, results },
    "OpenGL layout trial",
  );
  assert(await page.locator("#use-limit").isHidden());
  await check("6", "27.10");
  await page.getByRole("button", { name: "Use max 20.1 ms" }).click();
  await result.waitFor();
  assert.equal(await page.locator("#count").textContent(), "Out of reach");
  await page.getByRole("button", { name: "Use p95 7.0 ms" }).click();
  await check("6", "27.10");
  await timings({ summary: { ...summary, count: 30 }, results }, "Incomplete");
  assert(await page.locator("#budgets").isHidden());
  const browserTrial = {
    summary: {
      gpu: "WebGL",
      viewport: { width: 1280, height: 720 },
      panels: [[1200, 680]],
      disk: { count: 20, partialFirstFrames: 0 },
      io: { readErrors: 0 },
      errors: [],
    },
    results: [
      { reads: 0, fence: 42, service: 0 },
      ...results.map((r) => ({
        reads: r.reads,
        fence: r.ms,
        service: r.service_ms,
      })),
    ],
  };
  await timings(browserTrial, "Browser");
  assert.equal(await page.locator("#max").textContent(), "Use max 20.1 ms");
  assert.equal(await input("width").inputValue(), "1920");
  assert.equal(await input("layout").inputValue(), "three");
  browserTrial.summary.disk.partialFirstFrames = 2;
  await timings(browserTrial, "partial frames");
  assert(await page.locator("#budgets").isHidden());
  await timings(
    { summary, results: results.map((r) => ({ ...r, service_ms: -1 })) },
    "Invalid GPU",
  );
  await check("6", "27.10");
  await page.getByRole("button", { name: "Reset example" }).click();
  assert(await page.locator("#trial-status").isHidden());
  await check("9", "28.85");
  await input("scanout").uncheck();
  await check("6", "27.10");
  await page.locator("#probe summary").click();
  assert.match(
    await page.locator("#probe-command").textContent(),
    /--read-bytes 1036288 --span-bytes \d+ --budget-ms 18\.833 --require-hdd --require-target/,
  );
  await page.locator("#probe summary").click();
  await page.getByRole("button", { name: "Plan for 9 drives" }).click();
  await check("9", "24.68");
  await input("mirror").check();
  await check("12", "27.10");
  assert.match(
    await page.locator("#pack-command").textContent(),
    /--mirror-drives .*07\.\.12/,
  );
  assert.match(await arrayTest.textContent(), /--mirror-files .*07\.\.12/);
  assert.match(
    await preflight.textContent(),
    /--mirror-drives .*07\.\.12.* --require-hdd/,
  );
  await input("mirror").uncheck();
  await input("layout").selectOption("full");
  await result.waitFor();
  assert(await page.locator("#array-trial").isHidden());
  await input("layout").selectOption("xy");
  await check("4", "28.54");
  await input("profile").selectOption("capacity");
  await result.waitFor();
  assert.equal(await page.locator("#count").textContent(), "Out of reach");
  assert.match(await page.locator("#assumptions").textContent(), /7,200 RPM/);
  await input("shortStroke").check();
  await check("6", "29.80");
  assert.match(await page.locator("#budget").textContent(), /2\.952 ms/);
  await input("scanout").check();
  await check("11", "29.75");
  assert.match(
    await arrayTest.textContent(),
    /--require-contiguous --max-span-bytes \d+/,
  );
  assert.match(
    await page.locator("#pack-command").textContent(),
    /--grid 1x11 --block fullx148 --tile 74/,
  );
  await input("layout").selectOption("three");
  await check("15", "29.09");
  await input("layout").selectOption("xy");
  await input("scanout").uncheck();
  await input("nearSeekMs").fill("20");
  assert.match(await page.locator("#status").textContent(), /Minimum seek/);
  await input("profile").selectOption("fast");
  await check("4", "28.54");
  assert(await input("nearSeekMs").isHidden());
  await input("scanout").check();
  await check("7", "29.53");
  await input("scanout").uncheck();
  await input("refreshHz").fill("60");
  await result.waitFor();
  assert.equal(await page.locator("#count").textContent(), "Out of reach");
  await input("refreshHz").fill("30");
  await result.waitFor();
  assert(await page.locator("#probe").isHidden());
  assert.match(await page.locator("#budget").textContent(), /no time/);
  await input("z").fill("");
  assert(await result.isHidden());
  await page.getByRole("button", { name: "Reset example" }).click();
  await check("9", "28.85");
  await page.locator("#disk-settings summary").click();
  await input("driveLimit").fill("14");
  await check("12", "27.99");
  assert.match(
    await page.locator("#comparison").textContent(),
    /within 14 bays/,
  );
  assert.match(
    await arrayTest.textContent(),
    /--grid 1x4 --block fullx246 --tile 82/,
  );
  await input("driveLimit").fill("6");
  await check("Out of reach", "31.27");
  assert.match(
    await arrayTest.textContent(),
    /--grid 1x2 --block fullx738 --tile 82/,
  );
  await input("driveLimit").fill("3");
  await page
    .locator("#status")
    .filter({ hasText: "fits the available drives" })
    .waitFor();
  assert(await result.isHidden());
  await input("driveLimit").fill("");
  await check("9", "28.85");
  for (const axis of ["x", "y", "z"]) await input(axis).fill("50000");
  await check("477", "26.79");
  assert.match(await page.locator("#assembly").textContent(), /39 of the 477/);
  await input("readLimit").fill("15");
  await check("477", "27.62");
  assert.match(await page.locator("#assembly").textContent(), /15 of the 477/);
  assert.match(
    await arrayTest.textContent(),
    /--grid 1x159 --block fullx188 --tile 94/,
  );
  await input("readLimit").fill("3");
  await page
    .locator("#status")
    .filter({ hasText: "fits the read limit" })
    .waitFor();
  await page.getByRole("button", { name: "Reset example" }).click();
  await check("9", "28.85");
  assert.equal(await input("readLimit").inputValue(), "");
  assert.equal(await input("driveLimit").inputValue(), "");
  await page.locator("#disk-settings summary").click();
  await input("scanout").uncheck();
  await check("6", "27.10");
  await page.locator("#disk-settings summary").click();
  await input("tile").selectOption("256");
  await check("6", "28.74");
  await input("driveTB").fill("0.000001");
  await page
    .locator("#status")
    .filter({ hasText: "No tested layout fits" })
    .waitFor();
  await input("driveTB").fill("0.9");
  await check("6", "28.74");
  await input("targetMs").fill("25");
  await check("12", "24.37");
  await page.setViewportSize({ width: 382, height: 782 });
  await compare.click();
  await deadlines.locator("button:enabled").nth(3).waitFor();
  assert.equal(
    await buttons.first().locator("strong").textContent(),
    "12 drives",
  );
  for (const option of await buttons.all())
    assert.match(await option.getAttribute("title"), /tile 256,/);
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  );
  await compare.click();
  if (capture)
    await page.screenshot({ path: capture + "-phone.png", fullPage: true });
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
