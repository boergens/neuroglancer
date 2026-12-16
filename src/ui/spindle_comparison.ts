// SPDX-License-Identifier: Apache-2.0

import type {
  BlockSize,
  Hardware,
  PanelSize,
  Size,
} from "#src/sliceview/spindle_plan.js";
import {
  BatchLimitError,
  ProbeLimitError,
  blockArgument,
  deadlineTime,
  deadlineGap,
  blockLabel,
  mountCheckCommand,
  spindlePlan,
  tileLabel,
} from "#src/sliceview/spindle_plan.js";
import { DeadlineComparison } from "#src/ui/spindle_deadlines.js";
import { SpindleSearch } from "#src/ui/spindle_search.js";
import { configureTrial } from "#src/ui/spindle_trial.js";

interface Scenario {
  size: Size;
  panels: PanelSize[];
  tile: number;
  copies: number;
  block: BlockSize;
  hardware: Hardware;
}

/** Compare repacking choices without changing the open volume or the main estimate. */
export class SpindleComparison {
  element = document.createElement("details");
  private width: HTMLInputElement;
  private height: HTMLInputElement;
  private readLimit: HTMLInputElement;
  private driveLimit: HTMLInputElement;
  private scenario?: Scenario;
  private search = new SpindleSearch();
  private deadlines: DeadlineComparison;

  constructor(applyDeadline: (ms: number) => void) {
    const el = this.element;
    el.className = "comparison";
    el.innerHTML = `
      <summary>Compare block sizes for a display</summary>
      <div class="dimensions">
        <label>Width (px)<input type="number" min="1" step="1"></label>
        <label>Height (px)<input type="number" min="1" step="1"></label>
        <button type="button">Use this screen</button>
      </div>
      <label>Copies per stripe
        <select>
          <option value="0">Same as current plan</option>
          <option value="1">Single drive</option>
          <option value="2">Two drives, read both</option>
        </select>
      </label>
      <label class="read-limit">Limit reads per jump
        <input type="number" min="1" step="1" placeholder="No limit">
      </label>
      <label class="read-limit">Available drives
        <input type="number" min="1" step="1" placeholder="No limit">
      </label>
      <button class="optimize" type="button">Find fewest drives</button>
      <small></small>
      <table>
        <thead><tr><th>Block</th><th>Tile</th><th>Grid/view</th><th>Spindles</th><th>Peak reads</th><th>Modeled time</th></tr></thead>
        <tbody></tbody>
      </table>
      <code></code>
      <details class="mounts" hidden>
        <summary>Check space and drive assignments</summary>
        <p>Adjust the mount paths for Bash on Linux. This checks for separate rotating devices, free space and file offset limits. It seeks in empty temporary files without reserving the pack.</p>
        <pre></pre>
      </details>
      <details class="trial" hidden>
        <summary>Test this layout before packing</summary>
        <p>Time direct reads and offscreen rendering on Linux with EGL.</p>
        <button type="button"></button>
        <p class="trial-help"></p>
        <pre class="trial-command"></pre>
        <p>Use Bash and adjust the paths. Add --mapped if used in the local window. Check trial.json in latency.html and test the final pack separately.</p>
      </details>`;
    [this.width, this.height, this.readLimit, this.driveLimit] = Array.from(
      el.querySelectorAll("input"),
    );
    const worker = new SpindleSearch();
    this.deadlines = new DeadlineComparison(
      async (input) => (await worker.run(input))?.options[0],
      (ms, bays) => {
        if (bays !== undefined) this.driveLimit.value = String(bays);
        applyDeadline(ms);
        void this.draw(true);
      },
      () => worker.cancel(),
    );
    el.querySelector("small")!.after(this.deadlines.element);
    const useScreen = () => {
      this.width.value = String(Math.round(screen.width * devicePixelRatio));
      this.height.value = String(Math.round(screen.height * devicePixelRatio));
      void this.draw();
    };
    el.querySelector("button")!.onclick = useScreen;
    el.ontoggle = el.oninput = () => void this.draw();
    useScreen();
  }

  update(scenario?: Scenario) {
    this.scenario = scenario;
    this.element.hidden = !scenario;
    void this.draw();
  }

  get limits() {
    const readLimit = this.readLimit.value
      ? this.readLimit.valueAsNumber
      : undefined;
    const driveLimit = this.driveLimit.value
      ? this.driveLimit.valueAsNumber
      : undefined;
    let error: string | undefined;
    if (
      !this.readLimit.validity.valid ||
      (readLimit !== undefined && !Number.isSafeInteger(readLimit))
    ) {
      error =
        "Enter a whole number of reads above zero or leave the limit blank.";
    } else if (
      !this.driveLimit.validity.valid ||
      (driveLimit !== undefined && !Number.isSafeInteger(driveLimit))
    ) {
      error =
        "Enter a whole number of drives above zero or leave the limit blank.";
    }
    return { readLimit, driveLimit, error };
  }

  private async draw(optimize = false) {
    this.search.cancel();
    this.deadlines.reset();
    const { scenario, element } = this;
    if (!element.open || !scenario) return;
    const { size, panels, tile, block: current } = scenario;
    const hardware = { ...scenario.hardware };
    const { readLimit: limit, driveLimit, error } = this.limits;
    if (driveLimit !== undefined) hardware.driveLimit = driveLimit;
    const copies =
      Number(element.querySelector("select")!.value) || scenario.copies;
    const message = element.querySelector("small")!;
    const search = element.querySelector<HTMLButtonElement>(".optimize")!;
    search.disabled = false;
    search.textContent = optimize
      ? "Show examples"
      : driveLimit
        ? "Find fastest layout"
        : "Find fewest drives";
    search.onclick = () => void this.draw(!optimize);
    const table = element.querySelector("table")!;
    const body = element.querySelector("tbody")!;
    const code = element.querySelector("code")!;
    const trial = element.querySelector<HTMLDetailsElement>(".trial")!;
    const mounts = element.querySelector<HTMLDetailsElement>(".mounts")!;
    mounts.hidden = true;
    trial.hidden = true;
    const width = this.width.valueAsNumber;
    const height = this.height.valueAsNumber;
    body.replaceChildren();
    code.textContent = "";
    table.hidden = true;
    if (![width, height].every((v) => Number.isSafeInteger(v) && v >= 2)) {
      search.disabled = true;
      message.textContent = "Enter the display dimensions in pixels.";
      return;
    }
    if (error) {
      search.disabled = true;
      message.textContent = error;
      return;
    }
    const w = panels.length > 1 ? Math.ceil(width / 2) : width;
    const h = panels.length > 2 ? Math.ceil(height / 2) : height;
    const targets = panels.map((p) => ({
      ...p,
      width: w,
      height: h,
      renderScaleTarget: 1,
    }));
    const planes = panels.map((p) => p.plane).join(",");
    const request = {
      size,
      panels: targets,
      hardware,
      copies,
      readLimit: limit,
    };
    this.deadlines.reset(request);
    message.textContent =
      planes.toUpperCase() +
      " at " +
      w +
      " × " +
      h +
      " px per panel, default resolution. " +
      (copies === 2 ? "Each grid slot has two drives. " : "") +
      (driveLimit
        ? "Showing the fastest grid per layout with up to " +
          driveLimit +
          (driveLimit === 1 ? " drive. " : " drives. ")
        : "") +
      "Peak reads include all panels and copies. Select a block for its packer options.";
    try {
      // Each option is an independent repacking plan. A rectangular block
      // can save a row or column of drives on a wide display.
      let choices: [BlockSize, number][] = [
        [["full", 768], 128],
        [["full", 512], 128],
        [["full", 384], 128],
        [["full", 256], 128],
        [["full", 128], 128],
        [1536, 256],
        [1408, 128],
        [1344, 64],
        [[896, 1536], 128],
        [[1536, 768], 256],
        [1024, 256],
        [768, 256],
        [[512, 768], 256],
        [512, 256],
        [256, 256],
      ];
      const active = optimize ? "" : blockArgument(current);
      if (optimize) {
        const description = message.textContent;
        message.textContent = "Checking bands, blocks and tile sizes…";
        const result = await this.search.run(request);
        if (!result) return;
        const { tried, available, options } = result;
        if (!options.length) {
          message.textContent =
            available && limit
              ? "No supported layout fits the read limit. Raise or clear the limit and try again."
              : driveLimit
                ? "No layout fits the available drives. Raise or clear the drive limit."
                : hardware.probe
                  ? "No layout fits the measured span, read size and viewport."
                  : "No supported layout in the search fits this volume and display.";
          return;
        }
        const first = options[0];
        const margin = deadlineGap(first.latencyMs, hardware.targetMs);
        message.textContent =
          description +
          (driveLimit
            ? " The fastest of the tested layouts " +
              (first.onTime ? "meets" : "misses") +
              " the target. Clear Available drives to size the array."
            : first.onTime
              ? " Among " +
                tried +
                " layouts, the smallest array uses " +
                first.spindles +
                " drives with " +
                margin +
                " ms to spare."
              : " All " +
                tried +
                " layouts miss the target or exceed capacity. Showing an example that fits.");
        choices = options.map(({ block, tile }) => [block, tile]);
      } else {
        const existing = choices.find(([b]) => blockArgument(b) === active);
        if (existing) existing[1] = tile;
        else choices.unshift([current, tile]);
      }
      for (const [block, browserTile] of choices) {
        const label = blockLabel(block);
        let grid, reads;
        let reason = "No supported grid fits";
        try {
          const plan = spindlePlan(
            size,
            targets,
            block,
            browserTile,
            hardware,
            undefined,
            copies,
          );
          reads = plan.readCount;
          if (limit !== undefined && reads > limit)
            reason = reads + " reads exceed limit";
          else grid = plan.recommended;
        } catch (error) {
          // A small tile may exceed the batch limit on a high-DPI screen.
          if (!(error instanceof BatchLimitError)) throw error;
          reason =
            error instanceof ProbeLimitError
              ? "Read exceeds drive test"
              : "Too many tiles per jump";
        }
        const tr = body.insertRow();
        if (!grid) {
          tr.insertCell().textContent = label;
          tr.insertCell().textContent = tileLabel(block, browserTile);
          const msg = tr.insertCell();
          msg.colSpan = 4;
          msg.textContent = reason;
          continue;
        }
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        const choose = () => {
          for (const row of body.rows)
            row.classList.toggle("chosen", row === tr);
          const layoutArguments =
            "--views " +
            planes +
            " --grid " +
            grid.grid.join("x") +
            " --block " +
            blockArgument(block) +
            " --tile " +
            browserTile;
          code.textContent =
            layoutArguments +
            (copies === 2 ? "  (add --drives and --mirror-drives)" : "");
          mounts.hidden = false;
          mounts.querySelector("pre")!.textContent = mountCheckCommand(
            size,
            [w, h],
            grid.spindles,
            copies,
            layoutArguments,
          );
          trial.hidden = width > 16384 || height > 16384;
          configureTrial(
            trial,
            size,
            [width, height],
            hardware,
            copies,
            grid,
            layoutArguments,
          );
        };
        button.onclick = choose;
        tr.insertCell().append(button);
        tr.insertCell().textContent = tileLabel(block, browserTile);
        tr.insertCell().textContent =
          grid.grid.join(" × ") +
          (grid.rounds > 1 ? " · " + grid.rounds + " rounds" : "");
        tr.insertCell().textContent = String(grid.spindles);
        tr.insertCell().textContent = String(reads);
        const latency = tr.insertCell();
        latency.textContent =
          deadlineTime(grid.latencyMs, hardware.targetMs, 1) + " ms";
        if (!grid.onTime) {
          latency.className = "warning";
          latency.textContent += " · over";
        }
        if (blockArgument(block) === active || !code.textContent) choose();
      }
      table.hidden = false;
    } catch (error) {
      message.textContent = (error as Error).message;
    }
  }
}
