// SPDX-License-Identifier: Apache-2.0
import type {
  BlockOption,
  Hardware,
  Size,
} from "#src/sliceview/spindle_plan.js";
import { arrayTrialCommand } from "#src/sliceview/spindle_plan.js";

/** Show a command for the user to run on Linux. The viewer never starts it. */
export function configureTrial(
  panel: HTMLElement,
  size: Size,
  screen: [number, number],
  hardware: Hardware,
  copies: number,
  grid: Pick<BlockOption, "spindles" | "maxBytes">,
  layout: string,
) {
  const toggle = panel.querySelector("button")!;
  const note = panel.querySelector<HTMLElement>(".trial-help")!;
  const recipe = panel.querySelector<HTMLElement>(".trial-command")!;
  function draw(temporary: boolean) {
    toggle.textContent = temporary
      ? "Use existing files"
      : "Use temporary files";
    toggle.onclick = () => draw(!temporary);
    const bytes = grid.maxBytes.toLocaleString("en-US");
    note.textContent = temporary
      ? "Supply one mounted directory per drive. This reserves up to " +
        bytes +
        " bytes per drive, writes the test ranges and removes the temporary files on exit. Drive caches may retain writes."
      : "Use one fully written file per drive, at least " +
        bytes +
        " bytes each. This command only reads those files.";
    recipe.textContent = arrayTrialCommand(
      size,
      screen,
      hardware,
      copies,
      grid,
      layout,
      temporary,
    );
  }
  // Every selection starts with a read-only command, even if the user
  // previously chose to allocate scratch files for a different layout.
  draw(false);
}
