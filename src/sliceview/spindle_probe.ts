// SPDX-License-Identifier: Apache-2.0

/** One direct read per drive, measured concurrently, including dispatch.
 * Use the slowest observed round and the shortest tested span. No fitted
 * seek curve, extrapolation to larger requests or subtraction of transfer.
 */
export interface DriveProbe {
  spanBytes: number;
  readBytes: number;
  roundMs: number;
  drives: number;
  count: number;
  contiguous: boolean;
  temporary?: boolean;
}

export function readDriveProbe(report: unknown): DriveProbe {
  const { summary: s, results } = (report ?? {}) as {
    summary?: {
      count: number;
      direct: boolean;
      simulation?: string;
      scratch?: unknown;
      span_bytes: number[];
      read_bytes: number;
      requested_bytes: number;
      kernel_read_bytes: number;
      independent_hdds_reported: boolean;
      storage_io_accounted: boolean;
      topology?: {
        rotating: number;
        nonRotating: number;
        shared: boolean;
        multiDevice: boolean;
        unknownStripes: number;
      };
      placement?: { unknown: number; breaks: number };
    };
    results?: { ms: number; drives_ms: number[] }[];
  };
  if (!s || !Array.isArray(s.span_bytes) || !Array.isArray(results)) {
    throw new Error("Choose the JSON saved by python -m hdd probe --output.");
  }
  const { count, read_bytes: readBytes, span_bytes: spans } = s;
  const drives = spans.length;
  if (
    !drives ||
    !count ||
    results.length !== count ||
    !Number.isSafeInteger(readBytes) ||
    readBytes < 4096 ||
    readBytes > 64 * 1024 ** 2 ||
    readBytes % 4096 ||
    spans.some(
      (v) => !Number.isSafeInteger(v) || v < 20 * readBytes || v % 4096,
    )
  )
    throw new Error("Incomplete or invalid drive test.");
  const t = s.topology;
  if (
    s.independent_hdds_reported !== true ||
    t?.rotating !== drives ||
    t.nonRotating !== 0 ||
    t.shared !== false ||
    t.multiDevice !== false ||
    t.unknownStripes !== 0
  )
    throw new Error(
      "The test did not identify one independent rotating drive per file. Check the reported storage before sizing an HDD array.",
    );
  if (
    s.direct !== true ||
    (s.simulation !== undefined && s.simulation !== "none") ||
    s.storage_io_accounted !== true ||
    !Number.isSafeInteger(s.requested_bytes) ||
    s.requested_bytes !== count * drives * readBytes ||
    !Number.isSafeInteger(s.kernel_read_bytes) ||
    s.kernel_read_bytes < s.requested_bytes
  )
    throw new Error("Direct storage reads could not be confirmed.");
  let roundMs = 0;
  for (const row of results) {
    if (
      !Number.isFinite(row?.ms) ||
      row.ms <= 0 ||
      !Array.isArray(row.drives_ms) ||
      row.drives_ms.length !== drives ||
      row.drives_ms.some((ms) => !Number.isFinite(ms) || ms <= 0 || ms > row.ms)
    )
      throw new Error("Invalid or missing timing samples in drive test.");
    roundMs = Math.max(roundMs, row.ms);
  }
  return {
    drives,
    count,
    roundMs,
    readBytes,
    spanBytes: spans.reduce((a, b) => Math.min(a, b)),
    contiguous: s.placement?.unknown === 0 && s.placement.breaks === 0,
    ...(s.scratch ? { temporary: true } : {}),
  };
}

export function probeSummary(probe: DriveProbe) {
  const { drives, count, roundMs, readBytes, spanBytes } = probe;
  return (
    "Slowest of " +
    count +
    " rounds on " +
    drives +
    (drives === 1 ? " HDD" : " HDDs") +
    " took " +
    roundMs.toFixed(3) +
    " ms. Using this time for reads up to " +
    readBytes +
    " bytes within " +
    spanBytes +
    " bytes per drive. Match the tested placement." +
    (probe.contiguous ? "" : " The test did not confirm a contiguous span.") +
    (probe.temporary
      ? " Temporary test files were used. Drive caches may retain recent writes."
      : "")
  );
}
