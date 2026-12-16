// SPDX-License-Identifier: Apache-2.0
// Exercise the actual spindle planner and opt-in local timing controls.
/* global window, viewer, document */
import assert from "node:assert/strict";
import console from "node:console";
import process from "node:process";
import { URL } from "node:url";
import { chromium } from "playwright";
import { driveFixture } from "./probe-fixture.mjs";

const [url, screenshot] = process.argv.slice(2);
if (new URL(url).hostname !== "127.0.0.1")
  throw new Error("Pass the loopback server URL");
const gpu = process.env.NG_HDD_VULKAN;
const browser = await chromium.launch({
  channel: gpu ? "chromium" : undefined,
  args: gpu
    ? [
        "--enable-gpu",
        "--ignore-gpu-blocklist",
        "--use-gl=angle",
        "--use-angle=vulkan",
      ]
    : ["--enable-unsafe-swiftshader"],
});
try {
  const page = await browser.newPage({
    viewport: { width: 1366, height: 900 },
  });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("response", (r) => {
    if (!r.ok() && r.status() >= 400) console.log("HTTP", r.status(), r.url());
  });
  await page.goto(url);
  await page.waitForFunction(
    () =>
      window.viewer?.isReady() &&
      [...viewer.display.panels].some((p) => p.sliceView?.visibleLayers.size),
  );
  const widget = page.locator(".neuroglancer-spindles");
  const plan = page.locator(".neuroglancer-spindle-plan");
  const camera = () =>
    page.evaluate(() => [
      ...viewer.position.value,
      viewer.crossSectionScale.value,
    ]);
  const ready = async () => page.waitForFunction(() => viewer.isReady());
  const initial = await camera();
  const jumpButton = page.locator(".neuroglancer-jump");
  const jump = page.getByRole("dialog", { name: "Jump to a section" });
  const entry = jump.locator("input");
  await jumpButton.click();
  await entry.fill("0 0 0 0");
  await entry.press("Enter");
  await jump.getByRole("alert").waitFor();
  assert.deepEqual(await camera(), initial);
  await entry.fill("0 0.25 0 1.25");
  await entry.press("Enter");
  await jump.waitFor({ state: "hidden" });
  await ready();
  assert.deepEqual(await camera(), [0.5, 0.25, 0.5, 1.25]);
  await page.evaluate(() => viewer.element.focus());
  await page.keyboard.press("j");
  await entry.waitFor({ timeout: 5000 });
  assert.equal(await entry.inputValue(), "0.5 0.25 0.5 1.25");
  await jump.getByRole("button", { name: /Random jump/ }).click();
  await ready();
  const beforeRandom = await camera();
  assert.notEqual(beforeRandom[3], 1.25);
  await page.evaluate(() => viewer.element.focus());
  await page.keyboard.press("Alt+j");
  await ready();
  assert.notDeepEqual(await camera(), beforeRandom);
  await jumpButton.click();
  await entry.fill(initial.join(", "));
  await entry.press("Enter");
  await ready();
  assert.deepEqual(await camera(), initial);
  await widget.click();
  assert(await plan.isVisible());
  console.log(await plan.locator("article").textContent());
  const probe = plan
    .locator("article details")
    .filter({ hasText: "Test a candidate drive" });
  await probe.locator("summary").click();
  const placement = plan
    .locator("article details")
    .filter({ hasText: "Check file placement" });
  await placement.locator("summary").click();
  assert.match(
    await placement.locator("code").first().textContent(),
    /audit PACK --read-bytes \d+ --require-contiguous/,
  );
  await placement.locator("summary").click();
  assert.match(
    await probe.locator("code").textContent(),
    /python -m hdd probe .*--read-bytes \d+ --span-bytes \d+ --budget-ms 14\.666 --require-hdd --require-target/,
  );
  const scanout = plan.getByLabel("Add one interval for scanout");
  const profile = plan.getByLabel("Drive profile");
  const initialProfile = await profile.inputValue();
  if (process.env.NG_HDD_TEST_STROKE) {
    const travel = Number(process.env.NG_HDD_TEST_STROKE);
    assert.equal(initialProfile, "simulated");
    const rpm = Number(await plan.getByLabel("RPM").inputValue());
    const expected = rpm === 7200 ? 18 : 0.9;
    const near = rpm === 7200 ? 1 : 0.6;
    const seek =
      near + ((rpm === 7200 ? 18 : 7) - near) * Math.sqrt(travel / 100);
    const limit = Number(await plan.getByLabel("Usable TB").inputValue());
    assert(Math.abs(limit - (expected * travel) / 100) < 1e-10);
    assert.equal(
      Number(await plan.getByLabel("Full seek").inputValue()),
      Math.ceil(Number((seek * 1000).toPrecision(12))) / 1000,
    );
    assert(await plan.getByLabel("Estimate short stroking").isDisabled());
    const bytes = Math.round(limit * 1e12);
    assert(
      (await probe.locator("code").textContent()).includes(
        "--span-bytes " + bytes,
      ),
    );
    assert(
      (await placement.locator("code").first().textContent()).includes(
        "--max-span-bytes " + bytes,
      ),
    );
    assert(
      await plan.getByText("Simulation uses", { exact: false }).isVisible(),
    );
  }
  assert(await scanout.isChecked());
  assert.equal(await profile.inputValue(), initialProfile);
  assert.match(
    await plan.locator("article").textContent(),
    /--budget-ms 14\.666 /,
  );
  await scanout.uncheck();
  assert.match(
    await plan.locator("article").textContent(),
    /--budget-ms 18\.833 /,
  );
  await probe.locator("summary").click();
  const drive = plan.locator(".drive-probe");
  await drive.locator("summary").click();
  await drive
    .locator("input")
    .setInputFiles(driveFixture({ read: 4 * 1024 * 1024 }));
  await drive.locator("p").filter({ hasText: "12.000 ms" }).waitFor();
  assert(await profile.isDisabled());
  assert.match(
    await plan.locator("article").textContent(),
    /slowest tested read/,
  );
  await drive
    .locator("input")
    .setInputFiles(driveFixture({ read: 4 * 1024 * 1024, span: 120e9 }));
  await drive.locator("p").filter({ hasText: "120000000000 bytes" }).waitFor();
  assert.match(
    await placement.locator("code").first().textContent(),
    /--max-span-bytes 120000000000/,
  );
  await drive.getByRole("button", { name: "Use drive profile" }).click();
  assert(await profile.isEnabled());
  await drive.locator("summary").click();
  const inputs = plan.locator("input");
  await plan.getByRole("button", { name: "Measure browser Hz" }).click();
  await page.waitForFunction(
    () =>
      !document.querySelector(".neuroglancer-spindle-plan .refresh").disabled,
  );
  assert.equal(await profile.inputValue(), initialProfile);
  const hz = await plan.getByLabel("Display Hz").inputValue();
  assert(Number(hz) > 0);
  await profile.selectOption("capacity");
  assert.equal(await plan.getByLabel("Display Hz").inputValue(), hz);
  await plan.getByLabel("Display Hz").fill("240");
  assert.match(await plan.locator("h3").textContent(), /Target out of reach/);
  await plan.getByLabel("Estimate short stroking").check();
  assert.match(
    await plan.locator("article").textContent(),
    /Short-stroke estimate/,
  );
  await plan.getByLabel("Minimum seek").fill("30");
  assert.match(await plan.locator("article").textContent(), /full seek time/);
  await profile.selectOption("fast");
  assert(await plan.getByLabel("Minimum seek").isHidden());
  assert.match(await plan.locator("h3").textContent(), /spindle/);
  await inputs.nth(0).fill("0");
  assert.match(await plan.locator("article").textContent(), /positive/i);
  await inputs.nth(0).fill("30");
  const comparison = plan.locator(".comparison");
  const summary = comparison.locator(":scope > summary");
  await summary.click();
  await comparison.locator("input").nth(0).fill("1920");
  await comparison.locator("input").nth(1).fill("1080");
  await comparison.getByRole("button", { name: "1408²" }).click();
  assert.match(
    await comparison.locator("code").textContent(),
    /--block 1408 --tile 128/,
  );
  await comparison.getByRole("button", { name: "768²" }).click();
  assert.match(await comparison.locator("code").textContent(), /--block 768 /);
  await comparison.getByRole("button", { name: "1536×768" }).click();
  assert.match(
    await comparison.locator("code").textContent(),
    /--block 1536x768 /,
  );
  await comparison.getByRole("button", { name: "Band 384" }).click();
  assert.match(
    await comparison.locator("code").textContent(),
    /--block fullx384 --tile /,
  );
  const copies = comparison.getByLabel("Copies per stripe");
  await copies.selectOption("1");
  const trial = comparison.locator(".trial");
  await trial.locator("summary").click();
  const recipe = () => trial.locator("pre").textContent();
  const mounts = () => comparison.locator(".mounts pre").textContent();
  assert.match(await mounts(), /hdd plan --size .* --panel 960x540/);
  assert.match(await mounts(), /--drives .* --require-hdd/);
  assert.doesNotMatch(await mounts(), /--mirror-drives/);
  assert.match(await recipe(), /python -m hdd trial .*existing\.bin/);
  assert.match(await recipe(), /--screen 1920x1080/);
  assert.doesNotMatch(await recipe(), /--mirror-files/);
  const drives = () => comparison.locator("tr.chosen td").nth(3).textContent();
  const reads = () => comparison.locator("tr.chosen td").nth(4).textContent();
  const single = Number(await drives());
  const oneCopyReads = Number(await reads());
  assert(oneCopyReads > 0);
  await copies.selectOption("2");
  assert.match(await recipe(), /--mirror-files/);
  assert.match(await mounts(), /--mirror-drives .* --require-hdd/);
  await trial.getByRole("button", { name: "Use temporary files" }).click();
  assert.match(await recipe(), /hdd trial --allocate-scratch \/mnt\/disk/);
  assert.match(await recipe(), /--mirror-files \/mnt\/disk/);
  assert.doesNotMatch(await recipe(), /existing\.bin/);
  assert.match(
    await trial.locator(".trial-help").textContent(),
    /removes the temporary files/,
  );
  await trial.getByRole("button", { name: "Use existing files" }).click();
  assert.match(await recipe(), /existing\.bin/);
  assert.equal(Number(await drives()), single * 2);
  assert.equal(Number(await reads()), oneCopyReads * 2);
  assert.match(
    await comparison.locator("code").textContent(),
    /--mirror-drives/,
  );
  await copies.selectOption("0");
  await comparison.getByRole("button", { name: "Find fewest drives" }).click();
  await comparison.locator("tr.chosen").waitFor();
  assert.match(await comparison.locator("small").textContent(), /4690 layouts/);
  assert(Number(await drives()) > 0);
  await comparison.getByRole("button", { name: "Show examples" }).click();
  const limit = comparison.getByLabel("Limit reads per jump");
  await limit.fill("1");
  assert(await trial.isHidden());
  assert(await comparison.locator(".mounts").isHidden());
  await comparison.getByRole("button", { name: "Find fewest drives" }).click();
  await comparison
    .locator("small")
    .filter({ hasText: "fits the read limit" })
    .waitFor();
  await limit.fill("");
  assert(Number(await reads()) > 0);
  const bays = comparison.getByLabel("Available drives");
  await bays.fill("1");
  assert(await trial.isHidden());
  const findFastest = comparison.getByRole("button", {
    name: "Find fastest layout",
  });
  await findFastest.click();
  await comparison
    .locator("small")
    .filter({ hasText: "fits the available drives" })
    .waitFor();
  await bays.fill("13");
  await findFastest.click();
  await comparison.locator("tr.chosen").waitFor();
  assert(Number(await drives()) <= 13);
  assert.match(
    await comparison.locator("small").textContent(),
    /fastest of the tested layouts/,
  );
  const deadlines = comparison.locator(".spindle-deadlines");
  await deadlines.locator("summary").click();
  const longer = deadlines.locator("button").nth(1);
  await longer
    .locator("strong")
    .filter({ hasText: /drives?/ })
    .waitFor();
  const count = Number.parseInt(
    await longer.locator("strong").textContent(),
    10,
  );
  assert(count > 0 && count <= 13);
  await longer.click();
  await comparison.locator("tr.chosen").waitFor();
  assert.equal(await plan.getByLabel("Target (ms)").inputValue(), "35");
  assert.equal(await bays.inputValue(), String(count));
  assert.equal(Number(await drives()), count);
  assert.match(await recipe(), /--target-ms 35 /);
  await plan.getByLabel("Target (ms)").fill("30");
  await bays.fill("");
  assert(
    await comparison
      .getByRole("button", { name: "Find fewest drives" })
      .isVisible(),
  );
  await comparison.locator("input").nth(1).fill("-1");
  assert.match(await comparison.locator("small").textContent(), /dimensions/);
  await comparison.getByRole("button", { name: "Use this screen" }).click();
  assert(await comparison.locator("table").isVisible());
  await summary.click();
  const original = await camera();
  const test = plan.locator(".measure button").first();
  await test.click();
  await page.waitForFunction(() =>
    document.querySelector(".measure button").textContent.includes("Stop"),
  );
  await test.click();
  await page.waitForFunction(
    () =>
      !document
        .querySelector(".neuroglancer-spindle-plan")
        .hasAttribute("aria-busy"),
  );
  assert.deepEqual(await camera(), original);
  await page.waitForFunction(() => window.viewer.isReady());
  await test.click();
  await page.waitForFunction(
    () =>
      !document
        .querySelector(".neuroglancer-spindle-plan")
        .hasAttribute("aria-busy"),
    null,
    { timeout: 60000 },
  );
  const searching = plan.locator('.calibration [aria-busy="true"]');
  const waitForSearch = () => searching.waitFor({ state: "detached" });
  await waitForSearch();
  const report = await plan.locator('[role="status"]').textContent();
  console.log(report);
  assert.match(report, /jumps with reads/);
  assert.match(report, /0 partial first frames/);
  assert.match(report, /240 Hz interval/);
  await scanout.check();
  assert.match(
    await plan.locator('[role="status"]').textContent(),
    /two 240 Hz intervals for refresh and scanout/,
  );
  await scanout.uncheck();
  await waitForSearch();
  assert.equal(await plan.locator('[role="status"]').textContent(), report);
  if (
    (await plan.locator("article").textContent()).includes("mirrored stripes")
  )
    assert.match(report, /The second copy served \d+ of \d+ reads/);
  assert.deepEqual(await camera(), original);
  if (screenshot) await page.screenshot({ path: screenshot });
  const use = plan.locator(".calibration-actions button");
  if (await use.isVisible()) {
    assert.match(report, /For the tested panels .* maximum viewer time/);
    const metric = plan.getByLabel("Measured viewer time");
    const max = Number((await use.textContent()).split(" ")[1]);
    await metric.selectOption("p95");
    assert.match(
      await plan.locator('[role="status"]').textContent(),
      /ms viewer p95/,
    );
    await plan.getByLabel("Display Hz").fill("60");
    assert.match(
      await plan.locator('[role="status"]').textContent(),
      /60 Hz interval/,
    );
    await plan.getByLabel("Display Hz").fill("240");
    const ms = Number((await use.textContent()).split(" ")[1]);
    assert(ms > 0 && ms <= max);
    await use.click();
    assert.equal(Number(await inputs.nth(6).inputValue()), ms);
    await metric.selectOption("max");
    await use.click();
    assert.equal(Number(await inputs.nth(6).inputValue()), max);
    // Replacing the search while it is running must leave only the result for
    // the latest inputs. Constraints also apply to the tested panel geometry.
    const target = plan.getByLabel("Target (ms)");
    const saved = await target.inputValue();
    await target.fill("1000");
    await summary.click();
    await bays.fill("1");
    await waitForSearch();
    const estimate = plan.locator(".calibration");
    assert.match(await estimate.textContent(), /no tested layout fits/);
    await bays.fill("24");
    await limit.fill("1");
    await waitForSearch();
    assert.match(await estimate.textContent(), /no tested layout fits/);
    await limit.fill("");
    await target.fill("1");
    await target.fill("1000");
    await waitForSearch();
    assert.match(
      await estimate.textContent(),
      /fastest layout found among 4690 layouts/,
    );
    assert.match(await estimate.textContent(), /--grid/);
    await bays.fill("");
    await waitForSearch();
    assert.match(
      await estimate.textContent(),
      /smallest array found among 4690 layouts/,
    );
    await summary.click();
    await target.fill(saved);
    await waitForSearch();
    assert.equal(await plan.locator('[role="status"]').textContent(), report);
  }
  await page.keyboard.press("Escape");
  assert.equal(await plan.isVisible(), false);
  await page.waitForFunction(() => window.viewer.isReady());
  const start = new URL(
    (await page.request.get(url, { maxRedirects: 0 })).headers().location,
    url,
  );
  const state = JSON.parse(decodeURIComponent(start.hash.slice(2)));
  // Opening a link initializes and links several copies of Position. Their
  // initial change notifications must not erase a precise jump.
  const position = [0.99999999, 0.25, 0.99999999];
  start.hash =
    "#!" + encodeURIComponent(JSON.stringify({ ...state, position }));
  await page.goto("about:blank");
  await page.goto(start.href);
  await page.waitForFunction(
    () =>
      window.viewer?.isReady() &&
      [...viewer.display.panels].some((p) => p.sliceView?.visibleLayers.size),
  );
  assert.deepEqual(
    await page.evaluate(() => viewer.position.toJSON()),
    position,
  );
  const centers = await page.evaluate(() =>
    [...viewer.display.panels]
      .filter((p) => p.sliceView?.visibleLayers.size)
      .map((p) =>
        Array.from(p.sliceView.projectionParameters.value.sectionCenter),
      ),
  );
  for (const center of centers) assert.deepEqual(center, position);
  // The same data without opt-in metadata should get a conversion estimate
  // and ordinary Precomputed reading, with no local timing or launch controls.
  state.layers[0].source = state.layers[0].source.replace(
    "/volume/",
    "/stock/",
  );
  start.hash = "#!" + encodeURIComponent(JSON.stringify(state));
  await page.goto("about:blank");
  await page.goto(start.href);
  await page.waitForFunction(
    () =>
      window.viewer?.isReady() &&
      [...viewer.display.panels].some((p) => p.sliceView?.visibleLayers.size),
  );
  await widget.click();
  assert(await jumpButton.isHidden());
  assert.match(
    await plan.locator("article").textContent(),
    /assumes repacking/,
  );
  assert(await test.isHidden());
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
