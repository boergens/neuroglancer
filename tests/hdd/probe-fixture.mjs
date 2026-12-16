// SPDX-License-Identifier: Apache-2.0
// Synthetic inputs for UI validation only. No hardware performance data.
import { Buffer } from "node:buffer";

export function driveFixture({
  span = 450e9,
  read = 593920,
  time = 12,
  rotating = true,
} = {}) {
  const count = 16;
  return {
    name: "fictional-drive-test.json",
    mimeType: "application/json",
    buffer: Buffer.from(
      JSON.stringify({
        summary: {
          direct: true,
          count,
          read_bytes: read,
          span_bytes: [Math.floor(span / 4096) * 4096],
          requested_bytes: count * read,
          kernel_read_bytes: count * read,
          storage_io_accounted: true,
          independent_hdds_reported: rotating,
          topology: {
            rotating: +rotating,
            nonRotating: +!rotating,
            shared: false,
            multiDevice: false,
            unknownStripes: 0,
          },
          placement: { unknown: 0, breaks: 0 },
        },
        results: Array.from({ length: count }, (_, i) => ({
          ms: i ? 9 : time,
          drives_ms: [8.5],
        })),
      }),
    ),
  };
}
