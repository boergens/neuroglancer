// SPDX-License-Identifier: Apache-2.0
// Run on the self-contained HTML file with all browser networking disabled.
/* global document, window */
import assert from "node:assert/strict";
import process from "node:process";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";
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
  await check("6", "27.80");
  assert.match(
    await page.locator("#pack-command").textContent(),
    /--grid 1x2 --block fullx768 --tile 128/,
  );
  if (capture)
    await page.screenshot({ path: capture + ".png", fullPage: true });
  await page.locator("#probe summary").click();
  assert.match(
    await page.locator("#probe-command").textContent(),
    /--read-bytes 1183744 --span-bytes \d+ --budget-ms 18\.833 --require-hdd --require-target/,
  );
  await page.locator("#probe summary").click();
  await page.getByRole("button", { name: "Plan for 9 drives" }).click();
  await check("9", "24.99");
  await input("mirror").check();
  await check("12", "27.80");
  assert.match(
    await page.locator("#pack-command").textContent(),
    /--mirror-drives .*07\.\.12/,
  );
  await input("mirror").uncheck();
  await input("layout").selectOption("xy");
  await check("4", "29.05");
  await input("profile").selectOption("capacity");
  await result.waitFor();
  assert.equal(await page.locator("#count").textContent(), "Out of reach");
  assert.match(await page.locator("#assumptions").textContent(), /7,200 RPM/);
  await input("shortStroke").check();
  await check("7", "28.83");
  assert.match(await page.locator("#budget").textContent(), /2\.62 ms/);
  await input("nearSeekMs").fill("20");
  assert.match(await page.locator("#status").textContent(), /Minimum seek/);
  await input("profile").selectOption("fast");
  await check("4", "29.05");
  assert(await input("nearSeekMs").isHidden());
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
  await check("6", "27.80");
  await page.locator("form summary").click();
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
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  );
  if (capture)
    await page.screenshot({ path: capture + "-phone.png", fullPage: true });
  assert.deepEqual(errors, []);
} finally {
  await browser.close();
}
