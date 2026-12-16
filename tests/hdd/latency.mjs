// SPDX-License-Identifier: Apache-2.0
/* global document */
// Exercise local JSON import and a saved self-contained report, including
// inputs with markup and private fields that must not reach the output.
import assert from "node:assert/strict";
import { Buffer } from "node:buffer";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import process from "node:process";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";

const [file] = process.argv.slice(2);
const temp = await mkdtemp(join(tmpdir(), "latency-"));
const browser = await chromium.launch({ args: ["--disable-gpu"] });
try {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(m.text());
  });
  page.on("request", (req) => {
    if (req.url().startsWith("http")) errors.push(req.url());
  });
  const input = (name, summary, results) => ({
    name: name + ".json",
    mimeType: "application/json",
    buffer: Buffer.from(
      JSON.stringify({
        summary: { size: [128, 512, 11], ...summary },
        results,
      }),
    ),
  });
  await page.goto(pathToFileURL(file).href);
  assert(await page.locator("#empty").isVisible());
  await page.locator("#files").setInputFiles([
    input(
      "Trial <b>1",
      {
        screen: [1920, 1080],
        simulation: "15k",
        address_test: { filled_bytes: 1e9, volume_bytes: 1e12 },
        direct: true,
        count: 4,
        zoom: "suite",
        gpu: "Test GPU",
        stripes: 7,
        views: ["xy"],
        block: ["full", 256],
        grid: [1, 7],
        tile: 128,
        overview: { count: 2, bytes: 1048576, levels: [1, 2] },
      },
      [16, 25, 26, 30].map((ms, i) => ({
        reads: 7,
        workload: ["mixed", "peak", "distant", "sweep"][i],
        level: [1, 0, 0, 2][i],
        ms,
        service_ms: 10,
        dispatch_ms: 0.4,
        last_read_ms: 11.25,
        submit_ms: 13,
        overview_ms: i === 0 ? 1 : i === 3 ? 3.5 : undefined,
        ram_ms: i + 2,
        position: [987654321, 1, 0],
      })),
    ),
    input(
      "Browser",
      {
        viewport: { width: 1152, height: 720 },
        grid: [1, 5],
        block: ["full", 188],
        tile: 94,
        views: ["xy", "xz", "yz"],
        io: { simulation: "none", direct: true },
      },
      [
        { reads: 2, fence: 21 },
        { reads: 0, fence: 6 },
        { reads: 1, fence: 44, service: 7, lastUpload: 21.75, draw: 22 },
      ],
    ),
  ]);
  await page.locator("#results").waitFor();
  assert.match(
    await page.locator("#conditions").textContent(),
    /Simulated 15,000 RPM/,
  );
  assert.match(
    await page.locator("#conditions").textContent(),
    /Sparse address test, only scheduled ranges written .* 7 test files/,
  );
  assert.match(await page.locator("#on-time").textContent(), /3 of 4/);
  assert.match(await page.locator("#difference").textContent(), /\+22.00 ms/);
  await page.locator("#slowest summary").click();
  const stages = page.locator("#slowest tbody td");
  assert.deepEqual(await stages.allTextContents(), [
    "0.40",
    "11.25",
    "13.00",
    "30.00",
  ]);
  assert.match(
    await page.locator("#jump-id").textContent(),
    /Result 4 .* RAM replay took 5.00/,
  );
  assert.match(
    await page.locator("#drive-budget").textContent(),
    /under 10 ms/,
  );
  const timingRows = page.locator("#percentiles tbody tr");
  assert.equal(await timingRows.count(), 8);
  assert.match(await timingRows.nth(3).textContent(), /Peak reads/);
  assert.match(await timingRows.nth(4).textContent(), /Alternating ends/);
  assert.match(await timingRows.nth(5).textContent(), /Scale changes/);
  assert.deepEqual(await timingRows.last().locator("th,td").allTextContents(), [
    "Overview · RAM",
    "2",
    "1.00",
    "3.50",
    "3.50",
    "3.50",
    "3.50",
    "0",
  ]);
  assert.equal(await timingRows.nth(6).locator("td").last().textContent(), "1");
  assert.equal(await page.locator("#plot path").count(), 2);
  await page.locator("#scales summary").click();
  const levels = page.locator("#by-level tbody tr");
  assert.equal(await levels.count(), 3);
  assert.deepEqual(await levels.first().locator("th,td").allTextContents(), [
    "0 · 1× spacing",
    "2",
    "25.00",
    "26.00",
    "26.00",
    "26.00",
    "26.00",
    "0",
  ]);
  assert.equal(await levels.last().locator("td").last().textContent(), "1");
  const hz = page.locator("#hz");
  assert(await hz.isDisabled());
  await page.locator("#display").selectOption("1");
  assert.match(
    await page.locator("#display-budget").textContent(),
    /Changing refresh rate alone/,
  );
  assert.equal(await levels.first().locator("td").last().textContent(), "1");
  assert.match(await page.locator("#on-time").textContent(), /2 of 4/);
  await page.locator("#display").selectOption("2");
  assert.match(
    await page.locator("#drive-budget").textContent(),
    /under 1\.666 ms/,
  );
  assert.equal(await stages.last().textContent(), "38.33");
  assert.equal(await levels.first().locator("td").last().textContent(), "2");
  assert.match(await page.locator("#on-time").textContent(), /1 of 4/);
  assert.match(
    await page.locator("#method").textContent(),
    /8\.33 ms for refresh and scanout/,
  );
  await hz.fill("0");
  assert(await page.locator("#save").isDisabled());
  assert.match(await page.locator("#error").textContent(), /refresh rate/);
  await hz.fill("480");
  assert.match(await page.locator("#on-time").textContent(), /2 of 4/);
  await page.locator("#target").fill("40");
  assert.match(await page.locator("#display-budget").textContent(), /201 Hz/);
  assert.match(await page.locator("#on-time").textContent(), /4 of 4/);
  await page.getByRole("button", { name: "Browser", exact: true }).click();
  assert.match(await page.locator("#jump-id").textContent(), /Result 3 /);
  assert.match(
    await page.locator("#drive-budget").textContent(),
    /instant reads would miss/,
  );
  assert.deepEqual(await stages.allTextContents(), [
    "21.75",
    "22.00",
    "44.00",
    "48.17",
  ]);
  assert.equal(await timingRows.count(), 2);
  assert(await page.locator("#scales").isHidden());
  assert.match(await page.locator("#on-time").textContent(), /1 of 2/);
  assert.match(await page.locator("#legend").textContent(), /Browser cache/);
  assert.match(await page.locator("#conditions").textContent(), /unverified/);
  assert.match(
    await page.locator("#setup").textContent(),
    /XY \/ XZ \/ YZ.*1 × 5 grid per view.*full × 188 blocks.*94-wide tiles/,
  );
  assert(await page.locator("#difference").isHidden());
  const downloading = page.waitForEvent("download");
  await page.locator("#save").click();
  const saved = join(temp, "timings.html");
  await (await downloading).saveAs(saved);
  const text = await readFile(saved, "utf8");
  assert(!text.includes("987654321"));
  assert(!text.includes("Trial <b>1"));
  await page.goto(pathToFileURL(saved).href);
  assert.equal(await page.locator("#run").inputValue(), "1");
  assert.equal(await page.locator("#target").inputValue(), "40");
  assert.equal(await page.locator("#display").inputValue(), "2");
  assert.equal(await hz.inputValue(), "480");
  assert.match(await page.locator("#on-time").textContent(), /1 of 2/);
  await page.locator("#run").selectOption("0");
  assert.equal(await timingRows.count(), 8);
  assert.equal(await stages.last().textContent(), "34.17");
  assert.equal(await levels.count(), 3);
  assert.equal(await levels.last().locator("td").last().textContent(), "0");
  assert.equal(
    await page.locator("#run option").first().textContent(),
    "Trial <b>1",
  );
  assert.equal(await page.locator("#all b").count(), 0);
  await page.setViewportSize({ width: 320, height: 800 });
  assert(
    await page.evaluate(() => document.documentElement.scrollWidth <= 320),
  );
  await page
    .locator("#files")
    .setInputFiles(input("bad", { screen: [640, 480] }, []));
  await page.getByRole("alert").waitFor();
  assert.match(await page.getByRole("alert").textContent(), /GPU benchmark/);
  assert.equal(await page.locator("#run option").count(), 2);
  for (const browserRun of [false, true]) {
    await page.goto(pathToFileURL(file).href);
    const native = input(
      "Local",
      {
        screen: [1920, 1080],
        gpu: "Test GPU",
        count: 1,
        target_ms: 20,
        refresh_hz: 240,
        display_intervals: 2,
        trial_files: true,
        physical_files: 7,
      },
      [{ reads: 1, ms: 13 }],
    );
    const web = input(
      "Web",
      {
        viewport: { width: 1920, height: 1080 },
        targetMs: 25,
        refreshHz: 120,
      },
      [
        { reads: 1, fence: 13 },
        { reads: 0, fence: 9, overviewTiles: 6 },
        { reads: 0, fence: 4, overviewTiles: 0 },
      ],
    );
    await page
      .locator("#files")
      .setInputFiles(browserRun ? [web, native] : [native, web]);
    await page.locator("#results").waitFor();
    assert(await page.locator("#slowest").isHidden());
    await page.locator("#run").selectOption("1");
    if (browserRun) {
      assert.match(
        await page.locator("#conditions").textContent(),
        /Layout trial on existing files, no packed volume .* 7 test files/,
      );
    } else {
      assert.equal(await timingRows.count(), 4);
      assert.match(await page.locator("#legend").textContent(), /All cached/);
      assert.match(await timingRows.nth(2).textContent(), /Browser only/);
      assert.match(await timingRows.nth(3).textContent(), /Server overview/);
    }
    assert.equal(
      await page.locator("#target").inputValue(),
      browserRun ? "25" : "20",
    );
    assert.equal(
      await page.locator("#display").inputValue(),
      browserRun ? "1" : "2",
    );
    assert.equal(await hz.inputValue(), browserRun ? "120" : "240");
    assert.match(
      await page.locator("#on-time").textContent(),
      browserRun ? /1 of 1/ : /0 of 1/,
    );
    const original = page.getByRole("button", { name: /Apply this run/ });
    assert.match(
      await original.textContent(),
      browserRun
        ? /20 ms target, 240 Hz with wait and scanout/
        : /25 ms target, 120 Hz with wait only/,
    );
    await original.click();
    assert(await original.isHidden());
    assert.equal(await hz.inputValue(), browserRun ? "240" : "120");
    assert.equal(
      await page.locator("#display").inputValue(),
      browserRun ? "2" : "1",
    );
    assert.equal(
      await page.locator("#target").inputValue(),
      browserRun ? "20" : "25",
    );
    assert.match(
      await page.locator("#on-time").textContent(),
      browserRun ? /0 of 1/ : /1 of 1/,
    );
  }
  await page.goto(pathToFileURL(file).href);
  const scheduled = {
    screen: [1920, 1080],
    gpu: "Test GPU",
    count: 3,
    jump_hz: 60,
    verified_pixels: 405,
  };
  const frames = [19, 21, 24].map((ms, i) => ({
    reads: 7,
    ms,
    work_ms: ms - i * 3,
    start_lag_ms: i * 3,
    diagnostic_ms: 0.1 + i,
    dispatch_ms: i * 3 + 0.5,
  }));
  await page.locator("#files").setInputFiles(input("paced", scheduled, frames));
  await page.locator("#results").waitFor();
  assert.match(
    await page.locator("#setup").textContent(),
    /60 scheduled jumps\/s .* Pixel checks enabled/,
  );
  assert.match(
    await page.locator("#method").textContent(),
    /2 of 3 jumps arrived .* start delay was 6.00 ms.*2.10 ms at p95/,
  );
  assert.match(
    await page.locator("#slowest").textContent(),
    /Frame started\s*6.00/,
  );
  await page.locator("#display").selectOption("2");
  await hz.fill("50");
  assert.match(
    await page.locator("#display-budget").textContent(),
    /exceed display refresh/,
  );
  await hz.fill("240");
  assert.doesNotMatch(
    await page.locator("#display-budget").textContent(),
    /exceed display refresh/,
  );
  frames[1].work_ms = -1;
  await page
    .locator("#files")
    .setInputFiles(input("broken", scheduled, frames));
  await page.getByRole("alert").waitFor();
  assert.match(
    await page.getByRole("alert").textContent(),
    /inconsistent scheduled jump timings/,
  );
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
  await rm(temp, { recursive: true, force: true });
}
