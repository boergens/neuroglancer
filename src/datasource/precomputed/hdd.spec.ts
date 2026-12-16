// SPDX-License-Identifier: Apache-2.0
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DiskConnection,
  localDiskUrl,
  parseTiles,
} from "#src/datasource/precomputed/hdd.js";

const origin = "http://127.0.0.1:1234";
const path = "/volume/" + "0a".repeat(12) + "/";
const url = "ws://127.0.0.1:1234" + path + "tiles";
function frame(id: number, bytes: number[]) {
  const result = new Uint8Array(8 + bytes.length);
  const view = new DataView(result.buffer);
  view.setUint32(0, id, true);
  view.setUint32(4, bytes.length, true);
  result.set(bytes, 8);
  return result;
}

describe("local disk transport", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });
  it("only accepts the current local volume endpoint", () => {
    expect(localDiskUrl(origin + path, origin)).toBe(url);
    expect(
      localDiskUrl(origin + path, "http://127.0.0.1:8080"),
    ).toBeUndefined();
    for (const base of [
      origin + path + "?q=1",
      origin + path + "x",
      origin + "/stock/" + path,
      "http://127.0.0.1:nan" + path,
      "https://example.test" + path,
      "http://127.0.0.1:1234@example.test" + path,
    ]) {
      expect(localDiskUrl(base, origin)).toBeUndefined();
    }
  });
  it("separates transferable tiles, including unaligned headers", () => {
    const response = new Uint8Array([
      ...frame(17, [42]),
      ...frame(5, [1, 2, 3]),
    ]);
    const tiles = new Map<number, ArrayBuffer>();
    parseTiles(response.buffer, (id, bytes) => tiles.set(id, bytes));
    response.fill(0);
    expect(new Uint8Array(tiles.get(17)!)).toEqual(Uint8Array.of(42));
    expect(new Uint8Array(tiles.get(5)!)).toEqual(Uint8Array.of(1, 2, 3));
    for (const data of [
      new ArrayBuffer(0),
      new ArrayBuffer(5),
      frame(1, []).buffer,
      frame(7, [3]).buffer.slice(0, -1),
    ]) {
      expect(() => parseTiles(data, () => {})).toThrow(/disk tile/i);
    }
  });
  it("batches one pass, cancels stale reads and ignores late results", async () => {
    const send = vi.fn<(message: ArrayBuffer) => void>();
    class MockWebSocket {
      static OPEN = 1;
      readyState = 1;
      onmessage!: (event: { data: ArrayBuffer }) => void;
      send = send;
      close = vi.fn<() => void>();
      constructor() {
        socket = this;
      }
    }
    let socket!: MockWebSocket;
    vi.stubGlobal("WebSocket", MockWebSocket);
    const disk = new DiskConnection(url);
    try {
      const src = { url, level: 1, view: 0 };
      const c1 = new AbortController(),
        c2 = new AbortController();
      const a = disk.read(src, Float32Array.of(0, 1, 7), c1.signal);
      const b = disk.read(src, Float32Array.of(1, 1, 7), c2.signal);
      await Promise.resolve();
      expect(send).toHaveBeenCalledTimes(1);
      const first = new DataView(send.mock.calls[0][0]);
      expect(first.byteLength).toBe(4 + 2 * 18);
      expect(first.getUint32(0, true)).toBe(0);
      for (let i = 0; i < 2; ++i) {
        const at = 4 + i * 18;
        expect(first.getUint32(at, true)).toBe(i + 1);
        expect(first.getUint8(at + 4)).toBe(1);
        expect(first.getUint8(at + 5)).toBe(0);
        expect(first.getUint32(at + 6, true)).toBe(i);
        expect(first.getUint32(at + 10, true)).toBe(1);
        expect(first.getUint32(at + 14, true)).toBe(7);
      }
      c1.abort();
      await expect(a).rejects.toMatchObject({ name: "AbortError" });
      expect(new Uint8Array(send.mock.calls[1][0])).toEqual(
        Uint8Array.of(1, 0, 0, 0, 1, 0, 0, 0),
      );
      socket.onmessage({ data: frame(1, [3]).buffer });
      socket.onmessage({ data: frame(2, [4]).buffer });
      expect(new Uint8Array(await b)).toEqual(Uint8Array.of(4));
    } finally {
      disk.dispose();
    }
    expect(socket.close).toHaveBeenCalledOnce();
  });
});
