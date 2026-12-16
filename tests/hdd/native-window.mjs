// SPDX-License-Identifier: Apache-2.0
// End-to-end handoff on a private Xvfb display. Requires xdotool and Playwright.
/* global window, viewer, document */
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import console from "node:console";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import process from "node:process";
import { fileURLToPath, URL } from "node:url";
import { chromium } from "playwright";

if (process.argv[2] !== "--xvfb") {
  execFileSync(
    "xvfb-run",
    [
      "-a",
      "-s",
      "-screen 0 1440x900x24",
      process.execPath,
      fileURLToPath(import.meta.url),
      "--xvfb",
    ],
    { stdio: "inherit", env: { ...process.env, WAYLAND_DISPLAY: "" } },
  );
  process.exit(0);
}
assert.match(process.env.XAUTHORITY || "", /xvfb-run\./);
const x = (...args) =>
  execFileSync("xdotool", args, {
    timeout: 20000,
    encoding: "utf8",
  }).trim();
const python = process.env.PYTHON || "python3";
const mode = process.env.NG_HDD_TEST_FULLSCREEN ? "fullscreen" : "window";
const sweep = !!process.env.NG_HDD_TEST_SWEEP;
const mirrors = !!process.env.NG_HDD_TEST_MIRRORS;
const temp = await mkdtemp(join(tmpdir(), "ng-hdd-test-"));
let server, browser;
try {
  execFileSync(python, [
    "-m",
    "hdd",
    "demo",
    temp,
    "--size",
    "256x192x65",
    "--block",
    mode === "window" ? "128" : "fullx128",
    "--tile",
    "64",
    "--grid",
    mode === "window" ? "2x2" : "1x2",
    ...(mirrors
      ? ["--mirror-drives", ...Array(mode === "window" ? 12 : 6).fill(temp)]
      : []),
  ]);
  server = spawn(
    python,
    [
      "-m",
      "hdd",
      "serve",
      temp,
      "--simulate",
      "15k",
      "--native",
      mode,
      ...(sweep ? ["--overview-mib", "32"] : []),
      ...(process.env.NG_HDD_TEST_DIRECT ? ["--direct"] : []),
      ...(process.env.NG_HDD_TEST_MAPPED ? ["--mapped"] : []),
    ],
    { stdio: ["ignore", "pipe", "inherit"] },
  );
  const [raw] = await Promise.race([
    once(server.stdout, "data"),
    once(server, "exit").then(() => {
      throw new Error("Server exited before startup");
    }),
  ]);
  const url = raw.toString().trim();
  assert.equal(new URL(url).hostname, "127.0.0.1");
  browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader"] });
  const page = await browser.newPage({
    viewport: { width: 1366, height: 900 },
  });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(url);
  await page.waitForFunction(
    () =>
      window.viewer?.isReady() &&
      [...viewer.display.panels].some((p) => p.sliceView?.visibleLayers.size),
  );
  const plan = page.locator(".neuroglancer-spindle-plan");
  await page.locator(".neuroglancer-spindles").click();
  if (sweep)
    assert.match(
      await plan.locator("article").textContent(),
      /into RAM at 2× voxel spacing/,
    );
  await plan.getByLabel("Target (ms)").fill("28");
  await plan.getByLabel("Display Hz").fill("165");
  if (sweep) await plan.getByLabel("Add one interval for scanout").uncheck();
  const launch = page.waitForRequest(
    (req) => req.method() === "POST" && req.url().endsWith("/present"),
  );
  await plan
    .getByRole("button", { name: /Open (fullscreen|local window)/ })
    .click();
  const settings = (await launch).postDataJSON();
  assert.equal(settings.refreshHz, 165);
  assert.equal(settings.displayIntervals, sweep ? 1 : 2);
  const windowId = x(
    "search",
    "--sync",
    "--name",
    "^Neuroglancer.*Local sections$",
  ).split("\n")[0];
  x("windowfocus", windowId);
  x("key", "alt+j");
  if (mode === "window") x("windowsize", "--sync", windowId, "1042", "680");
  // Inspect the actual X11 display after swaps. No instrumentation of
  // the renderer and no fixed time assumption for the presentation.
  const marker = (shade) => {
    const geometry = x("getwindowgeometry", "--shell", windowId);
    execFileSync(python, [
      "-c",
      `
import sys, time
from PIL import ImageGrab
g = dict(line.split("=",1) for line in sys.argv[1].splitlines() if "=" in line)
x, y = int(g["X"]) + int(g["WIDTH"]), int(g["Y"])
h = int(g["HEIGHT"])
start = time.monotonic()
expected = int(sys.argv[2])
while True:
    im = ImageGrab.grab(xdisplay=None, include_layered_windows=False)
    corners = [im.getpixel((x-8,z))[:3] for z in (y+8, y+h-8)]
    if all(c == (expected,)*3 for c in corners): break
    if time.monotonic()-start > 4: raise AssertionError((g, corners, expected))
    time.sleep(.025)
`,
      geometry,
      String(shade),
    ]);
  };
  x("key", "l");
  x("search", "--sync", "--name", "Live markers on");
  marker(0);
  x("key", "alt+j");
  marker(255);
  if (sweep) {
    x("key", "j");
    x("type", "123 105 41 4");
    x("key", "Return");
  } else x("key", "alt+j");
  marker(0);
  x("key", "l");
  x("search", "--sync", "--name", "2 live jumps");
  x("key", "j");
  x("type", mode === "window" ? "231 188 50 0.456" : "[231, 188, 50, 0.456]");
  x("key", "Return");
  if (mode === "fullscreen") {
    x("mousemove", "--window", windowId, "323", "209");
    x("click", "3");
  }
  x("key", "ctrl+c");
  x("key", "alt+j");
  x("key", "ctrl+v");
  // Exercise cancellation, both visible intervals, and score disclosure.
  // Simulated key presses test the interaction only, never perception.
  x("key", "b");
  x("search", "--sync", "--name", "Pair 1/20 - Jump 1 ready");
  x("key", "Escape");
  x("search", "--sync", "--name", "^Neuroglancer.*Local sections$");
  x("key", "b");
  for (let i = 1; i <= 20; ++i) {
    const waitFor = (state) =>
      x("search", "--sync", "--name", `Pair ${i}/20 - ${state}$`);
    waitFor("Jump 1 ready");
    x("key", "space");
    waitFor("Jump 1 shown");
    x("key", "space");
    waitFor("Jump 2 ready");
    x("key", "space");
    waitFor("Choose slower");
    x("key", i % 2 ? "1" : "2");
  }
  x("search", "--sync", "--name", "Blind score [0-9]+/20$");
  x("key", "Escape");
  x("search", "--sync", "--name", "^Neuroglancer.*Local sections$");
  x("key", sweep ? "ctrl+t" : mode === "window" ? "t" : "shift+t");
  x("search", "--sync", "--name", "48 jumps, p95");
  x("key", "Escape");
  x("key", "Escape");
  await page.waitForFunction(
    () =>
      document
        .querySelector(".neuroglancer-spindle-plan [role=status]")
        ?.textContent.includes("Local OpenGL") && window.viewer?.isReady(),
  );
  const camera = await page.evaluate(() => [
    ...viewer.position.value,
    viewer.crossSectionScale.value,
  ]);
  assert.deepEqual(
    camera.slice(0, 3),
    mode === "window" ? [231.5, 188.5, 50.5] : [214.5, 181.5, 50.5],
  );
  assert(Math.abs(camera[3] - 0.456) < 1e-5);
  const report = await plan.locator("[role=status]").textContent();
  console.log(report);
  assert.match(report, mode === "window" ? /1042 × 680/ : /1440 × 900/);
  assert.match(report, /48 jumps with reads/);
  if (mirrors) assert.match(report, /second copy served [1-9]\d* of \d+ reads/);
  assert.match(
    report,
    sweep
      ? /peak reads across scale changes/
      : mode === "window"
        ? /mixed zooms/
        : /peak reads/,
  );
  assert.match(report, /missed 28 ms/);
  assert.match(
    report,
    sweep ? /Adding one 165 Hz interval/ : /Adding two 165 Hz intervals/,
  );
  if (mode === "window") assert.doesNotMatch(report, /Fullscreen mode/);
  assert.match(report, /Replaying the same bytes from RAM/);
  assert.match(report, /Median paired difference/);
  assert.match(report, /For the tested panels .* maximum viewer time/);
  if (process.env.NG_HDD_TEST_MAPPED)
    assert.match(
      report,
      /[1-9]\d?\/48 jumps read directly into OpenGL buffers/,
    );
  assert.match(report, /0 partial first frames/);
  const waitForSearch = () =>
    plan
      .locator('.calibration [aria-busy="true"]')
      .waitFor({ state: "detached" });
  await plan.getByLabel("Target (ms)").fill("1");
  await waitForSearch();
  const tightened = await plan.locator("[role=status]").textContent();
  assert.match(tightened, /48 missed 1 ms/);
  assert.match(tightened, /none of the tested layouts meets the target/);
  await plan.getByLabel("Target (ms)").fill("1000");
  await waitForSearch();
  assert.match(
    await plan.locator(".calibration").textContent(),
    /4690 layouts/,
  );
  assert.match(await plan.locator("[role=status]").textContent(), /--grid/);
  const apply = plan.getByRole("button", { name: /Use .* viewer budget/ });
  const budget = plan.getByLabel("Viewer budget (ms)");
  await apply.click();
  const max = Number(await budget.inputValue());
  assert(max > 0);
  const metric = plan.getByLabel("Measured viewer time");
  await metric.selectOption("p95");
  assert.match(
    await plan.locator("[role=status]").textContent(),
    /ms viewer p95/,
  );
  assert.equal(Number(await budget.inputValue()), max);
  await apply.click();
  assert(
    Number(await budget.inputValue()) > 0 &&
      Number(await budget.inputValue()) <= max,
  );
  await metric.selectOption("max");
  assert.match(
    await plan.locator("[role=status]").textContent(),
    /maximum viewer time/,
  );
  await apply.click();
  assert.equal(Number(await budget.inputValue()), max);
  await page.keyboard.press("Escape");
  assert.equal(await plan.isVisible(), false);
  assert.deepEqual(errors, []);
} finally {
  await browser?.close();
  if (server && server.exitCode === null && !server.signalCode) {
    const exit = once(server, "exit");
    server.kill("SIGINT");
    await exit;
  }
  await rm(temp, { recursive: true, force: true });
}
