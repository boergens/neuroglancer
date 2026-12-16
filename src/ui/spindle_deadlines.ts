// SPDX-License-Identifier: Apache-2.0
import type { BlockOption, LayoutSearch } from "#src/sliceview/spindle_plan.js";
import {
  blockLabel,
  deadlineSearches,
  deadlineTime,
} from "#src/sliceview/spindle_plan.js";

/** Optional comparison shared by the HDD dialog and the offline calculator.
 * A stale search cannot change an estimate or apply a different target.
 */
export class DeadlineComparison {
  readonly element = document.createElement("details");
  private choices = document.createElement("div");
  private note = document.createElement("p");
  private generation = 0;

  constructor(
    private search: (
      input: LayoutSearch,
      stale: () => boolean,
    ) => Promise<BlockOption | undefined>,
    private apply: (ms: number, bays?: number) => void,
    private cancel?: () => void,
  ) {
    const summary = document.createElement("summary");
    summary.textContent = "Compare deadlines";
    this.element.className = "spindle-deadlines";
    this.choices.setAttribute("aria-live", "polite");
    this.element.append(summary, this.note, this.choices);
  }

  reset(input?: LayoutSearch) {
    ++this.generation;
    this.cancel?.();
    this.element.hidden = !input;
    this.element.open = false;
    this.choices.replaceChildren();
    this.element.ontoggle = () => {
      const current = ++this.generation;
      this.cancel?.();
      this.choices.replaceChildren();
      if (input && this.element.open)
        void this.compare(input, () => current !== this.generation);
    };
  }

  private async compare(input: LayoutSearch, stale: () => boolean) {
    const limit = input.hardware.driveLimit;
    this.note.textContent =
      "Fewest drives found for each deadline. " +
      (limit
        ? "Choose a result to set the target and bay limit to the values shown."
        : "Choose a result to apply that target and layout.");
    const buttons = deadlineSearches(input).map((request) => {
      const button = document.createElement("button");
      button.type = "button";
      button.disabled = true;
      button.textContent = request.hardware.targetMs + " ms";
      const count = document.createElement("strong");
      count.textContent = "Checking…";
      const detail = document.createElement("span");
      button.append(count, detail);
      this.choices.append(button);
      return { request, button, count, detail };
    });
    for (const { request, button, count, detail } of buttons) {
      try {
        const plan = await this.search(request, stale);
        if (stale()) return;
        if (!plan?.onTime) {
          count.textContent = "No match";
          continue;
        }
        const { spindles, latencyMs, block, tile, grid } = plan;
        const over = limit !== undefined && spindles > limit;
        count.textContent = spindles + (spindles === 1 ? " drive" : " drives");
        detail.textContent = over
          ? "Over bay limit"
          : deadlineTime(latencyMs, request.hardware.targetMs) + " ms modeled";
        button.title =
          blockLabel(block) +
          ", tile " +
          tile +
          ", " +
          grid.join(" × ") +
          " per view";
        button.disabled = over;
        button.onclick = () => {
          if (!stale() && !over)
            this.apply(request.hardware.targetMs, limit ? spindles : undefined);
        };
      } catch (error) {
        if (stale()) return;
        this.choices.replaceChildren();
        this.note.textContent =
          error instanceof Error
            ? error.message
            : "Could not compare deadlines.";
        return;
      }
    }
  }
}
