// SPDX-License-Identifier: Apache-2.0

import { viewerBudgets } from "../../src/sliceview/spindle_plan.js";
import { readSchedule } from "../schedule.js";

/** A smaller test pack can supply the cost of the intended renderer.
 * Only propose viewer time and read count. Keep the new drive profile and scale.
 */
export async function readTimings(file: File) {
  if (file.size > 64 * 1024 * 1024)
    throw new Error("Choose a benchmark JSON file up to 64 MiB.");
  const data = JSON.parse(await file.text());
  const s = data?.summary;
  const browser = !!s?.viewport;
  const screen = browser ? [s.viewport.width, s.viewport.height] : s?.screen;
  const panels = browser ? s.panels : s?.views;
  if (
    !s?.gpu ||
    s.stock ||
    !Array.isArray(screen) ||
    screen.length !== 2 ||
    !screen.every((n) => Number.isSafeInteger(n) && n > 0) ||
    !Array.isArray(panels) ||
    !panels.length ||
    !Array.isArray(data.results)
  )
    throw new Error("Choose a GPU benchmark from this fork.");
  if (
    browser
      ? s.disk?.partialFirstFrames !== 0 ||
        s.io?.readErrors !== 0 ||
        s.errors?.length !== 0
      : s.read_errors !== 0 || s.count !== data.results.length
  )
    throw new Error("Incomplete trial, partial frames or read errors.");
  const overhead: number[] = [];
  const schedule = browser ? undefined : readSchedule(s.jump_hz, data.results);
  let peak = 0;
  const copies = browser ? s.io?.copies : s.copies;
  for (const row of data.results) {
    if (!Number.isSafeInteger(row?.reads) || row.reads < 0)
      throw new Error("Missing read counts.");
    if (!row.reads) continue;
    peak = Math.max(peak, row.reads);
    // Storage choice can change how much work backs up. Only the viewer
    // cost within each frame belongs in the layout estimate.
    const elapsed = browser ? row.fence : schedule ? row.work_ms : row.ms;
    const service = browser ? row.service : row.service_ms;
    if (
      !Number.isFinite(elapsed) ||
      !Number.isFinite(service) ||
      service < 0 ||
      service > elapsed ||
      elapsed > Number.MAX_SAFE_INTEGER
    )
      throw new Error("Invalid GPU or drive service times.");
    overhead.push(elapsed - service);
  }
  if (browser && s.disk.count !== overhead.length)
    throw new Error("Incomplete browser trial.");
  const budgets = viewerBudgets(overhead);
  if (!budgets)
    throw new Error(
      "Use at least ten jumps with reads and measurable viewer time.",
    );
  return {
    ...budgets,
    // Each read can request two copies. Burst trials can also include
    // reads from superseded cameras, so cannot set a per-jump limit.
    readLimit:
      (copies === 1 || copies === 2) &&
      !s.burst &&
      Number.isSafeInteger(peak * copies)
        ? peak * copies
        : undefined,
    description: [
      browser
        ? "Browser"
        : s.address_test
          ? "OpenGL sparse address test"
          : s.scratch
            ? "OpenGL trial on temporary files"
            : s.trial_files
              ? "OpenGL layout trial"
              : "OpenGL",
      screen.join(" × ") + " px",
      panels.length + (panels.length === 1 ? " panel" : " panels"),
      overhead.length.toLocaleString("en-US") + " jumps with reads",
      schedule
        ? schedule.hz + " jumps/s, start delays excluded from viewer time"
        : "",
    ]
      .filter(Boolean)
      .join(" · "),
  };
}
