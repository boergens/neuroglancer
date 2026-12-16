// SPDX-License-Identifier: Apache-2.0

import type { DriveProbe } from "#src/sliceview/spindle_probe.js";
import { probeSummary, readDriveProbe } from "#src/sliceview/spindle_probe.js";

/** Load explicitly selected local files only. Neither page uploads the report. */
export class DriveProbeInput {
  element = document.createElement("details");
  private summary = document.createElement("summary");
  private reset = document.createElement("button");
  private status = document.createElement("p");
  private generation = 0;
  value?: DriveProbe;

  constructor(changed: () => void) {
    const { element, summary, reset, status } = this;
    element.className = "drive-probe";
    const file = document.createElement("input");
    file.type = "file";
    file.hidden = true;
    file.accept = ".json,application/json";
    const open = document.createElement("button");
    open.type = reset.type = "button";
    open.textContent = "Open drive test";
    open.onclick = () => file.click();
    reset.textContent = "Use drive profile";
    reset.onclick = () => {
      this.clear();
      changed();
    };
    status.setAttribute("aria-live", "polite");
    element.append(summary, file, status, open, reset);
    this.clear();
    file.oninput = (event) => event.stopPropagation();
    file.onchange = async () => {
      const report = file.files?.[0];
      if (!report) return;
      file.value = "";
      const current = ++this.generation;
      status.textContent = "Reading drive test…";
      try {
        if (report.size > 64 * 1024 ** 2)
          throw new Error("Choose a drive report up to 64 MiB.");
        const data = await report.text();
        if (current !== this.generation) return;
        this.value = readDriveProbe(JSON.parse(data));
        summary.textContent = "Measured drive time in use";
        status.textContent = probeSummary(this.value);
        reset.hidden = false;
      } catch (error) {
        this.clear();
        status.textContent =
          (error instanceof Error && !(error instanceof SyntaxError)
            ? error.message
            : "Expected drive-test.json.") + " Using drive profile.";
        status.className = "warning error";
        changed();
        return;
      }
      status.className = "";
      changed();
    };
  }

  clear() {
    ++this.generation;
    this.value = undefined;
    this.summary.textContent = "Use a measured HDD read time";
    this.reset.hidden = true;
    this.status.className = "";
    this.status.textContent =
      "Choose drive-test.json from python -m hdd probe. This replaces the drive speed and space assumptions. The file stays on this computer.";
  }
}
