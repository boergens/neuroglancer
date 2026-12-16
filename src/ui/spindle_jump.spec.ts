// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { parseJump } from "#src/ui/spindle_jump.js";

describe("jump to a local section", () => {
  it("selects integer voxel centers and preserves the current zoom", () => {
    expect(parseJump("0 9 25", [3, 10, 26], 0.25)).toEqual({
      position: new Float32Array([0.5, 9.5, 25.5]),
      zoom: 0.25,
    });
  });
  it("accepts pasted lists and decimal coordinates", () => {
    expect(parseJump(" [0.0, 3.25, 7, 1.25e-1] ", [20, 20, 20], 1)).toEqual({
      position: new Float32Array([0, 3.25, 7.5]),
      zoom: 0.125,
    });
    const big = 2 ** 24;
    expect(parseJump("0 0 16777215", [1, 1, big], 1).position[2]).toBe(big - 1);
  });
  it("rejects incomplete coordinates and invalid magnifications", () => {
    for (const text of [
      "",
      "1 2",
      "1 2 3 4 5",
      "nan 1 2",
      "1 2 3 -2",
      "1 2 -1",
      "1 2 0 0",
      "1 1 1 1e40",
      "1 40 1",
      "1 2 3.1",
    ]) {
      expect(() => parseJump(text, [4, 4, 3], 1)).toThrow(/Enter|Choose|Zoom/);
    }
  });
});
