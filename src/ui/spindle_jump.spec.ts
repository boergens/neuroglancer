// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { makeCoordinateSpace } from "#src/coordinate_transform.js";
import { Position } from "#src/navigation_state.js";
import { WatchableValue } from "#src/trackable_value.js";
import { parseJump } from "#src/ui/spindle_jump.js";

describe("jump to a local section", () => {
  it("selects integer voxel centers and preserves the current zoom", () => {
    expect(parseJump("0 9 25", [3, 10, 26], 0.25)).toEqual({
      position: new Float64Array([0.5, 9.5, 25.5]),
      zoom: 0.25,
    });
  });
  it("accepts pasted lists and decimal coordinates", () => {
    expect(parseJump(" [0.0, 3.25, 7, 1.25e-1] ", [20, 20, 20], 1)).toEqual({
      position: new Float64Array([0, 3.25, 7.5]),
      zoom: 0.125,
    });
    const big = 2 ** 24;
    expect(parseJump("0 0 16777215", [1, 1, big], 1).position[2]).toBe(
      big - 0.5,
    );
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
  it("preserves the requested voxel and exact center in linked sections", () => {
    const space = new WatchableValue(
      makeCoordinateSpace({
        valid: true,
        names: ["x", "y", "z"],
        scales: Float64Array.of(20, 20, 20),
        units: ["m", "m", "m"],
      }),
    );
    const position = new Position(space);
    const linked = new Position(space);
    const restored = new Position(space);
    const size: [number, number, number] = [2 ** 24, 2 ** 24, 2 ** 24];
    position.restoreState([1, 1, 1]);
    const remove = position.changed.add(() => linked.assign(position));
    for (const text of [
      "8388607 8388608 8388609",
      "8388610 16777213 16777215",
      "8388609.25 123.9999999 16777215.999",
      "8388609.75 123.99999995 16777215.9999",
    ]) {
      const { position: input } = parseJump(text, size, 1);
      position.preciseValue = input;
      // Linking the panels dispatches another change with the same coordinates.
      linked.changed.dispatch();
      restored.restoreState(position.toJSON());
      for (const target of [position, linked, restored]) {
        expect([...target.preciseValue]).toEqual([...input]);
        expect([...target.value].map(Math.floor)).toEqual(
          [...input].map(Math.floor),
        );
      }
      restored.snapToVoxel();
      expect(Array.from(restored.preciseValue)).toEqual(
        Array.from(input, (v) => Math.floor(v) + 0.5),
      );
    }
    position.value[2] = 12;
    position.changed.dispatch();
    expect(linked.preciseValue).toBe(linked.value);
    expect(linked.value[2]).toBe(12);
    position.preciseValue = Float64Array.of(1.25, 2.25, 3.25);
    expect(position.preciseValue).toBe(position.value);
    remove();
    for (const p of [position, linked, restored]) p.dispose();
  });
});
