// SPDX-License-Identifier: Apache-2.0

import type { BlockSize } from "#src/sliceview/spindle_plan.js";
import { RefCounted } from "#src/util/disposable.js";

export interface DiskSource {
  url: string;
  level: number;
  view: number;
}

export interface DiskLayout {
  grid: [number, number];
  blockSize: BlockSize;
  views: string[];
  diskBytes: number[];
  statsUrl: string;
  native?: string;
  overview?: {
    budgetMiB: number;
    first: number;
    bytes: number;
    browser?: boolean;
  };
  simulation: string;
  strokePercent?: number;
  io: string;
  devices: number;
  copies: number;
  placement?: {
    unknown: number;
    fragmented: number;
    breaks: number;
    uncovered: number;
    maxSpanBytes: number;
    readBytes: number;
    guardBytes: number;
  };
  topology?: {
    rotating: number;
    nonRotating: number;
    unknownStripes: number;
    shared: boolean;
    multiDevice: boolean;
  };
}

// The transport is opt-in and only for the pack served beside this viewer.
// In particular, metadata from an arbitrary remote volume must never cause
// the browser to connect to a user-local service.
export function localDiskUrl(base: string, origin: string) {
  if (!base.startsWith("http://127.0.0.1:") || !URL.canParse(base)) return;
  const url = new URL(base);
  if (
    url.hostname !== "127.0.0.1" ||
    url.origin !== origin ||
    url.username ||
    url.password ||
    !/^\/volume\/[0-9a-f]{24}\/$/.test(url.pathname) ||
    url.search ||
    url.hash
  )
    return;
  url.protocol = "ws:";
  return url.href + "tiles";
}

// Each frame holds the results of one coalesced disk read. Each GPU upload
// needs its own transferable buffer so it can be evicted independently.
export function parseTiles(
  data: ArrayBuffer,
  accept: (id: number, tile: ArrayBuffer) => void,
) {
  const header = new DataView(data);
  if (!data.byteLength) throw new Error("Empty disk tile frame");
  let offset = 0;
  while (offset < data.byteLength) {
    if (data.byteLength - offset < 8)
      throw new Error("Truncated disk tile header");
    const id = header.getUint32(offset, true);
    const length = header.getUint32(offset + 4, true);
    offset += 8;
    if (length === 0 || length > data.byteLength - offset) {
      throw new Error("Invalid disk tile length");
    }
    accept(id, data.slice(offset, offset + length));
    offset += length;
  }
}

interface Request {
  coordinates: number[];
  resolve: (result: ArrayBuffer) => void;
  reject: (error: unknown) => void;
  sent: boolean;
}

// A little-endian cancel count and IDs followed by 18-byte read records.
// The pack has up to 24 scale steps and three orthogonal views. The
// remaining four fields need the full uint32 range. See hdd/server.py.
function requestFrame(read: number[][], cancel: number[]) {
  let i = 4;
  const frame = new DataView(
    new ArrayBuffer(i + cancel.length * 4 + read.length * 18),
  );
  frame.setUint32(0, cancel.length, true);
  for (const id of cancel) {
    frame.setUint32(i, id, true);
    i += 4;
  }
  for (const [id, level, view, x, y, z] of read) {
    frame.setUint32(i, id, true);
    frame.setUint8(i + 4, level);
    frame.setUint8(i + 5, view);
    frame.setUint32(i + 6, x, true);
    frame.setUint32(i + 10, y, true);
    frame.setUint32(i + 14, z, true);
    i += 18;
  }
  return frame.buffer;
}

/** One shared connection for the scales and panels of a local volume. */
export class DiskConnection extends RefCounted {
  private socket: WebSocket | undefined;
  private nextId = 0;
  private pending = new Map<number, Request>();
  private cancel: number[] = [];
  private scheduled = false;
  private timeout: ReturnType<typeof setTimeout> | undefined;

  constructor(private url: string) {
    super();
  }

  private accept = (id: number, tile: ArrayBuffer) => {
    const request = this.pending.get(id);
    if (request === undefined) return;
    this.pending.delete(id);
    request.resolve(tile);
  };

  private resetTimer() {
    clearTimeout(this.timeout);
    this.timeout =
      this.pending.size === 0
        ? undefined
        : setTimeout(
            () => this.fail(new Error("Disk request timed out")),
            15000,
          );
  }

  read(source: DiskSource, position: Float32Array, signal: AbortSignal) {
    signal.throwIfAborted();
    const id = (this.nextId = (this.nextId + 1) >>> 0);
    const { promise, resolve, reject } = Promise.withResolvers<ArrayBuffer>();
    const request: Request = {
      coordinates: [id, source.level, source.view, ...position],
      resolve,
      reject,
      sent: false,
    };
    const abort = () => {
      if (!this.pending.delete(id)) return;
      if (request.sent) this.cancel.push(id);
      reject(signal.reason);
      this.schedule();
    };
    this.pending.set(id, request);
    signal.addEventListener("abort", abort, { once: true });
    this.schedule();
    return promise.finally(() => signal.removeEventListener("abort", abort));
  }

  private schedule() {
    if (this.scheduled) return;
    this.scheduled = true;
    // All reads promoted by this pass of the chunk queue travel together.
    queueMicrotask(() => {
      this.scheduled = false;
      try {
        this.flush();
      } catch (error) {
        this.fail(error);
      }
    });
  }

  private flush() {
    if (this.pending.size === 0) {
      this.resetTimer();
      if (this.cancel.length === 0) return;
    } else if (this.timeout === undefined) {
      this.resetTimer();
    }
    if (this.socket === undefined) {
      const socket = (this.socket = new WebSocket(this.url));
      socket.binaryType = "arraybuffer";
      socket.onopen = () => this.schedule();
      socket.onmessage = (event) => {
        if (this.socket !== socket) return;
        try {
          parseTiles(event.data, this.accept);
          this.resetTimer();
        } catch (error) {
          this.fail(error);
        }
      };
      socket.onclose = (event) => {
        if (this.socket === socket) {
          this.fail(new Error(event.reason || "Disk server disconnected"));
        }
      };
    }
    if (this.socket.readyState !== WebSocket.OPEN) return;
    const read = [];
    for (const request of this.pending.values()) {
      if (request.sent) continue;
      read.push(request.coordinates);
      request.sent = true;
    }
    if (!read.length && !this.cancel.length) return;
    this.socket.send(requestFrame(read, this.cancel));
    this.cancel.length = 0;
  }

  private fail(error: unknown) {
    clearTimeout(this.timeout);
    this.timeout = undefined;
    this.socket?.close();
    this.socket = undefined;
    for (const request of this.pending.values()) request.reject(error);
    this.pending.clear();
    this.cancel.length = 0;
  }

  disposed() {
    this.fail(new Error("Disk source removed"));
    super.disposed();
  }
}
