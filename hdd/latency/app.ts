// SPDX-License-Identifier: Apache-2.0
import type { Run } from "./results.js";
import { percentile, readRun } from "./results.js";
import {
  deadlineTime,
  displayAdvice,
  displayBudgetMs,
} from "../../src/sliceview/spindle_plan.js";

const id = (name: string) => document.getElementById(name)!;
const pick = id("run") as HTMLSelectElement;
const display = id("display") as HTMLSelectElement;
const hz = id("hz") as HTMLInputElement;
const target = id("target") as HTMLInputElement;
const files = id("files") as HTMLInputElement;
const save = id("save") as HTMLButtonElement;
const original = id("original") as HTMLButtonElement;
const template = document.documentElement.cloneNode(true) as HTMLElement;
type State = {
  runs: Run[];
  selected: number;
  target: number;
  display: string;
  hz: number;
};
const stored: State | [] = JSON.parse(id("measurements").textContent!);
const runs: Run[] = Array.isArray(stored) ? [] : stored.runs;
if (!Array.isArray(stored)) {
  display.value = stored.display;
  hz.value = String(stored.hz);
  target.value = String(stored.target);
}

const n = (value: number) => value.toLocaleString("en-US");
const ms = (value: number) => value.toFixed(2);
const late = (values: number[], cost: number, goal: number) => {
  let lo = 0,
    hi = values.length;
  while (lo < hi) {
    const mid = lo + Math.floor((hi - lo) / 2);
    if (values[mid] + cost < goal) lo = mid + 1;
    else hi = mid;
  }
  return values.length - lo;
};

function showError(message = "") {
  id("error").textContent = message;
  id("error").hidden = !message;
}

function series(run: Run) {
  return [
    { values: run.disk, label: "With reads", color: "var(--accent)" },
    { values: run.reference, label: run.comparison, color: "var(--ram)" },
  ].filter((row) => row.values.length);
}

function plot(run: Run, goal: number, cost: number) {
  const host = id("plot");
  const width = Math.max(200, host.clientWidth);
  const h = 239,
    left = 45,
    right = 12,
    bottom = 203,
    top = 30;
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 " + width + " " + h);
  svg.setAttribute("height", String(h));
  svg.setAttribute("role", "img");
  svg.setAttribute(
    "aria-label",
    "Fraction of jumps complete by elapsed time. Exact percentiles and all misses are in the table.",
  );
  const mark = (
    tag: string,
    attrs: Record<string, string | number>,
    label = "",
  ) => {
    const item = document.createElementNS(svg.namespaceURI, tag);
    for (const [key, v] of Object.entries(attrs))
      item.setAttribute(key, String(v));
    item.textContent = label;
    svg.append(item);
  };
  const data = series(run);
  const limit =
    Math.max(
      goal * 1.12,
      ...data.map((r) => percentile(r.values, 0.99) + cost),
    ) * 1.04;
  const max = Math.ceil(limit / 5) * 5;
  const x = (t: number) => left + ((width - left - right) * t) / max;
  const y = (f: number) => bottom - (bottom - top) * f;
  const text = { "font-size": 12, fill: "var(--muted)" };
  for (const p of [0, 0.25, 0.5, 0.75, 1]) {
    mark("line", {
      x1: left,
      y1: y(p),
      x2: width - right,
      y2: y(p),
      stroke: "var(--line)",
    });
    mark(
      "text",
      { ...text, x: left - 8, y: y(p) + 4, "text-anchor": "end" },
      100 * p + "%",
    );
  }
  const tick =
    5 * Math.ceil(max / (5 * Math.max(2, Math.floor((width - left) / 70))));
  for (let v = 0; v <= max; v += tick) {
    mark(
      "text",
      {
        ...text,
        x: x(v),
        y: bottom + 22,
        "text-anchor": v === max ? "end" : "middle",
      },
      v + " ms",
    );
  }
  const deadline = x(goal);
  mark("rect", {
    x: deadline,
    y: top,
    width: x(max) - deadline,
    height: bottom - top,
    fill: "var(--warn)",
    opacity: 0.055,
  });
  const nearRight = deadline > width - 125;
  mark(
    "text",
    {
      ...text,
      x: deadline + (nearRight ? -5 : 5),
      y: 18,
      fill: "var(--warn)",
      "text-anchor": nearRight ? "end" : "start",
    },
    goal + " ms deadline",
  );
  mark("line", {
    x1: deadline,
    x2: deadline,
    y1: top,
    y2: bottom,
    stroke: "var(--warn)",
    "stroke-dasharray": "3 4",
  });
  const legend = id("legend");
  legend.replaceChildren("Jumps completed over time");
  for (const [i, { values, label, color }] of data.entries()) {
    const span = document.createElement("span");
    span.style.color = color;
    span.textContent = label;
    legend.append(span);
    // Empirical cumulative distribution. Emit only the last jump at a
    // given horizontal pixel to keep large report paths manageable.
    let path = "M" + left + " " + bottom;
    for (let j = 0; j < values.length; ++j) {
      const t = values[j] + cost;
      if (t > max) break;
      if (
        j + 1 < values.length &&
        values[j + 1] + cost <= max &&
        Math.round(x(t)) === Math.round(x(values[j + 1] + cost))
      )
        continue;
      path +=
        "H" + x(t).toFixed(2) + "V" + y((j + 1) / values.length).toFixed(2);
    }
    path += "H" + x(max);
    mark("path", {
      d: path,
      stroke: color,
      fill: "none",
      "stroke-width": 2.5,
      "stroke-dasharray": i ? "6 4" : "none",
    });
    const completed = 1 - late(values, cost, goal) / values.length;
    mark("circle", { cx: deadline, cy: y(completed), r: 4.2, fill: color });
  }
  host.replaceChildren(svg);
}

function row(
  body: HTMLTableSectionElement,
  label: string,
  values: number[],
  goal: number,
  cost: number,
  index?: number,
) {
  const tr = body.insertRow();
  const head = document.createElement("th");
  head.scope = "row";
  tr.append(head);
  if (index === undefined) head.textContent = label;
  else {
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-pressed", String(index === pick.selectedIndex));
    if (index === pick.selectedIndex) tr.dataset.selected = "";
    button.textContent = label;
    button.onclick = () => {
      pick.selectedIndex = index;
      render();
      pick.focus();
    };
    head.append(button);
  }
  tr.insertCell().textContent = n(values.length);
  for (const p of [0.5, 0.95, 0.99, 0.999, 1])
    tr.insertCell().textContent = deadlineTime(
      percentile(values, p) + cost,
      goal,
    );
  const missed = late(values, cost, goal);
  const cell = tr.insertCell();
  cell.textContent = n(missed);
  if (missed) cell.style.color = "var(--warn)";
  else cell.style.color = "var(--accent)";
}

function explainSlowest(run: Run, goal: number, cost: number) {
  const panel = id("slowest");
  const frame = run.slowest;
  panel.hidden = !frame;
  if (!frame) return;
  id("jump-id").textContent =
    "Result " +
    n(frame.jump) +
    " in the original file. Times are cumulative from the jump." +
    (frame.ram !== undefined
      ? " A separate CPU RAM replay took " +
        ms(frame.ram) +
        " ms through GPU completion."
      : "");
  const rows = panel.querySelector("tbody")!;
  rows.replaceChildren();
  const stages = frame.stages.slice();
  if (cost) stages.push(["With display allowance", frame.ms + cost]);
  for (const [label, time] of stages) {
    const tr = rows.insertRow();
    const title = document.createElement("th");
    title.scope = "row";
    title.textContent = label;
    tr.append(title);
    tr.insertCell().textContent = ms(time);
  }
  const budget = id("drive-budget");
  budget.textContent = "";
  if (frame.service === undefined) return;
  const other = frame.ms - frame.service;
  const available = goal - cost - other;
  budget.textContent =
    "The busiest drive took " +
    ms(frame.service) +
    " ms. Another " +
    ms(other) +
    " ms fell outside that service time. " +
    (available > 0
      ? "At that overhead the drive would have to finish in under " +
        Math.floor(available * 1000) / 1000 +
        " ms to meet the selected target."
      : "At that overhead even instant reads would miss the selected target.") +
    " The viewer can work while reads are in progress. Changing the layout can also change this overhead.";
}

function useSettings(run: Run) {
  if (run.targetMs !== undefined) target.value = String(run.targetMs);
  if (run.refreshHz !== undefined) {
    display.value = String(run.intervals);
    hz.value = String(run.refreshHz);
  }
}

function render() {
  const displayIntervals = Number(display.value);
  hz.disabled = displayIntervals === 0;
  id("empty").hidden = runs.length > 0;
  id("results").hidden = !runs.length;
  save.disabled = !runs.length || !target.validity.valid;
  if (!runs.length) return;
  const current = runs[pick.selectedIndex];
  const goal = target.valueAsNumber;
  const { refreshHz, intervals, targetMs } = current;
  const differences = [];
  if (targetMs !== undefined && targetMs !== goal)
    differences.push(targetMs + " ms target");
  if (
    refreshHz !== undefined &&
    (refreshHz !== hz.valueAsNumber || intervals !== displayIntervals)
  )
    differences.push(
      refreshHz +
        " Hz with " +
        (intervals === 2 ? "wait and scanout" : "wait only"),
    );
  original.hidden = !differences.length;
  original.textContent =
    "Apply this run’s settings to all runs · " + differences.join(", ");
  if (!target.validity.valid || goal > 1e6) {
    save.disabled = true;
    showError("Choose a deadline between 0.01 and 1,000,000 ms.");
    return;
  }
  if (!hz.disabled && !hz.validity.valid) {
    save.disabled = true;
    showError("Enter a refresh rate of at least 1 Hz.");
    return;
  }
  showError();
  const cost = displayIntervals
    ? displayBudgetMs({ refreshHz: hz.valueAsNumber, displayIntervals })
    : 0;
  const missed = late(current.disk, cost, goal);
  const total = current.disk.length;
  id("on-time").textContent =
    n(total - missed) + " of " + n(total) + " jumps under " + goal + "\u00a0ms";
  id("missed").textContent =
    n(missed) + " missed · " + ((100 * missed) / total).toFixed(2) + "%";
  id("display-budget").textContent = displayIntervals
    ? current.jumpHz && current.jumpHz > hz.valueAsNumber
      ? "Scheduled jumps exceed display refresh. The screen cannot keep up with every frame."
      : displayAdvice(current.disk[total - 1], goal, displayIntervals)
    : "";
  const storage = document.createElement("b");
  const [type, ...rest] = current.storage.split(" · ");
  storage.textContent = type;
  id("conditions").replaceChildren(storage, " · " + rest.join(" · "));
  id("setup").textContent = current.setup;
  id("method").textContent =
    current.method +
    " " +
    (cost
      ? "The chart and tables add " +
        ms(cost) +
        " ms for " +
        (displayIntervals === 2
          ? "refresh and scanout (two intervals)."
          : "refresh (one interval).")
      : "Timings stop at GPU completion.") +
    " The chart covers at least the 99th percentile. The table includes every outlier.";
  id("difference").textContent =
    current.difference === undefined
      ? ""
      : "Median paired difference from CPU RAM was " +
        (current.difference > 0 ? "+" : "") +
        ms(current.difference) +
        " ms.";
  const body = (id("percentiles") as HTMLTableElement).tBodies[0];
  body.replaceChildren();
  for (const item of series(current))
    row(body, item.label, item.values, goal, cost);
  for (const [label, values] of current.workloads ?? [])
    row(body, label, values, goal, cost);
  if (current.overview) {
    row(body, "Overview · disk", current.overview.disk, goal, cost);
    row(body, "Overview · RAM", current.overview.ram, goal, cost);
  }
  plot(current, goal, cost);
  explainSlowest(current, goal, cost);
  const levels = (id("by-level") as HTMLTableElement).tBodies[0];
  levels.replaceChildren();
  id("scales").hidden = !current.levels;
  for (const [level, values] of current.levels ?? [])
    row(
      levels,
      String(level) + " · " + n(2 ** level) + "× spacing",
      values,
      goal,
      cost,
    );
  const all = (id("all") as HTMLTableElement).tBodies[0];
  all.replaceChildren();
  id("comparison").hidden = runs.length < 2;
  if (runs.length > 1)
    runs.forEach((r, i) => row(all, r.name, r.disk, goal, cost, i));
}

function refresh(index: number) {
  pick.replaceChildren(...runs.map((r, i) => new Option(r.name, String(i))));
  pick.selectedIndex = index;
  render();
}

id("load").onclick = () => files.click();
original.onclick = () => {
  useSettings(runs[pick.selectedIndex]);
  render();
};
files.onchange = async () => {
  const errors: string[] = [];
  const selected = runs.length;
  for (const f of Array.from(files.files ?? [])) {
    try {
      runs.push(readRun(f.name, JSON.parse(await f.text())));
    } catch (e) {
      errors.push(f.name + " — " + (e as Error).message);
    }
  }
  files.value = "";
  // Use the original budget for the first measurement. Keep it fixed when
  // comparing subsequent files so a change of run cannot move the deadline.
  if (!selected && runs.length) useSettings(runs[0]);
  if (runs.length > selected) refresh(selected);
  if (errors.length) showError(errors.join(" "));
};

save.onclick = () => {
  const state: State = {
    runs,
    selected: pick.selectedIndex,
    display: display.value,
    hz: hz.valueAsNumber >= 1 ? hz.valueAsNumber : 240,
    target: target.valueAsNumber,
  };
  const page = template.cloneNode(true) as HTMLElement;
  // A filename containing markup must stay inside the inert JSON script.
  page.querySelector("#measurements")!.textContent = JSON.stringify(
    state,
  ).replaceAll("<", "\\u003c");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(
    new Blob(["<!doctype html>\n" + page.outerHTML], { type: "text/html" }),
  );
  link.download = "neuroglancer-latency.html";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
};

for (const el of [target, display, hz, pick])
  el.addEventListener("input", render);
refresh(Array.isArray(stored) ? 0 : stored.selected);
let width = 0;
new ResizeObserver(([entry]) => {
  if (entry.contentRect.width !== width) {
    width = entry.contentRect.width;
    if (width && runs.length) render();
  }
}).observe(id("plot"));
