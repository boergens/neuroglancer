// SPDX-License-Identifier: Apache-2.0

import type { Size } from "#src/sliceview/spindle_plan.js";
import { RefCounted } from "#src/util/disposable.js";
import {
  EventActionMap,
  registerActionListener,
} from "#src/util/event_action_map.js";
import type { Viewer } from "#src/viewer.js";

export function parseJump(text: string, size: Size, currentZoom: number) {
  text = text.trim();
  if (text.startsWith("[") && text.endsWith("]"))
    text = text.slice(1, -1).trim();
  const parts = text.split(/[\s,]+/);
  if (
    ![3, 4].includes(parts.length) ||
    !parts.every((s) => /^\+?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(s))
  )
    throw new Error(
      "Enter X, Y, Z and an optional zoom, separated by spaces or commas.",
    );
  const position = new Float32Array(3);
  for (let i = 0; i < 3; ++i) {
    // Integer voxel indices select centers. A decimal or exponent specifies
    // an exact coordinate, matching the native window.
    const v = Number(parts[i]) + (/^\d+$/.test(parts[i]) ? 0.5 : 0);
    if (v >= size[i])
      throw new Error(
        "Choose " + "XYZ"[i] + " from 0 up to " + (size[i] - 1) + ".",
      );
    position[i] = v;
    // A Float32 cannot represent every voxel center above 2^23.
    if (position[i] >= size[i]) position[i] = size[i] - 1;
  }
  const zoom = parts.length === 4 ? Number(parts[3]) : currentZoom;
  if (!(zoom >= 2 ** -24 && zoom <= 2 ** 24))
    throw new Error("Zoom must be between 2⁻²⁴ and 2²⁴ voxels per pixel.");
  return { position, zoom };
}

export class SectionJump extends RefCounted {
  readonly element = document.createElement("button");
  private dialog = document.createElement("dialog");
  private size: Size | undefined;
  private levels = 0;
  private removeBindings?: () => void;

  constructor(private viewer: Viewer) {
    super();
    const { element, dialog } = this;
    element.className = "neuroglancer-jump";
    element.type = "button";
    element.hidden = true;
    element.title = "Jump to coordinates (J) or jump randomly (Alt+J)";
    element.textContent = "Jump";
    element.setAttribute("aria-haspopup", "dialog");
    element.setAttribute("aria-keyshortcuts", "J");
    dialog.className = "neuroglancer-section-jump";
    dialog.setAttribute("aria-label", "Jump to a section");
    dialog.innerHTML = `
      <form>
        <header><h2>Jump to a section</h2><button type="button" aria-label="Close">×</button></header>
        <label>X, Y, Z and optional zoom<input type="text" autocomplete="off" spellcheck="false" /></label>
        <p>Integers select voxel centers. Decimals specify coordinates. Zoom is in voxels per pixel.</p>
        <p role="alert" hidden></p>
        <footer><button type="button" aria-keyshortcuts="Alt+J">Random jump <kbd>Alt+J</kbd></button><button type="submit">Go</button></footer>
      </form>`;
    const input = dialog.querySelector("input")!;
    const error = dialog.querySelector<HTMLParagraphElement>("[role=alert]")!;
    const show = () => {
      if (!this.size || dialog.open) return;
      const pos = [...viewer.position.value].map((v) =>
        Number.isInteger(v) ? String(v) + ".0" : String(v),
      );
      input.value = [...pos, String(viewer.crossSectionScale.value)].join(" ");
      error.hidden = true;
      document.body.append(dialog);
      dialog.showModal();
      input.focus();
      input.select();
    };
    const move = (position: Float32Array, zoom: number) => {
      if (!this.size || viewer.position.value.length !== 3) return;
      if (dialog.open) dialog.close();
      // One turn, one projection update, one set of disk requests.
      viewer.crossSectionScale.value = zoom;
      viewer.position.value = position;
      viewer.display.scheduleRedraw();
    };
    const random = () => {
      if (!this.size) return;
      const position = Float32Array.from(this.size, (n) => {
        const center = Math.fround(Math.floor(Math.random() * n) + 0.5);
        return center < n ? center : n - 1;
      });
      const zoom = 2 ** (Math.random() * (this.levels + 1) - 2);
      move(position, zoom);
    };
    this.registerEventListener(element, "click", show);
    this.registerEventListener(dialog, "keydown", (event) => {
      if (
        event instanceof KeyboardEvent &&
        event.code === "KeyJ" &&
        event.altKey &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.shiftKey
      ) {
        event.preventDefault();
        random();
      }
    });
    this.registerEventListener(
      dialog.querySelector("header button")!,
      "click",
      () => dialog.close(),
    );
    this.registerEventListener(
      dialog.querySelector("footer button")!,
      "click",
      random,
    );
    this.registerEventListener(dialog.querySelector("form")!, "submit", (e) => {
      e.preventDefault();
      if (!this.size) return;
      try {
        const { position, zoom } = parseJump(
          input.value,
          this.size,
          viewer.crossSectionScale.value,
        );
        move(position, zoom);
      } catch (reason) {
        error.textContent = (reason as Error).message;
        error.hidden = false;
        input.focus();
      }
    });
    this.registerDisposer(
      registerActionListener(viewer.element, "hdd-jump", show),
    );
    this.registerDisposer(
      registerActionListener(viewer.element, "hdd-random", random),
    );
    this.registerDisposer(() => {
      this.removeBindings?.();
      dialog.remove();
    });
  }

  update(size?: Size, levels = 0) {
    this.size = size;
    this.levels = levels;
    this.element.hidden = !size;
    if (!size) {
      this.dialog.close();
      this.removeBindings?.();
      this.removeBindings = undefined;
    } else if (!this.removeBindings) {
      this.removeBindings = this.viewer.inputEventMap.addParent(
        EventActionMap.fromObject(
          {
            keyj: "hdd-jump",
            "alt+keyj": "hdd-random",
          },
          { label: "Local sections" },
        ),
        -1,
      );
    }
  }
}
