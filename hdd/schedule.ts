// SPDX-License-Identifier: Apache-2.0

export interface TimedFrame {
  ms?: number;
  work_ms?: number;
  start_lag_ms?: number;
  diagnostic_ms?: number;
}

function duration(n: unknown): n is number {
  return typeof n === "number" && n >= 0 && n <= Number.MAX_SAFE_INTEGER;
}

function p95(values: number[]) {
  return values.sort((a, b) => a - b)[Math.ceil(values.length * 0.95) - 1];
}

/** Scheduled latency and renderer work have different clocks. Check that
 * they agree before using the totals in a report or estimating viewer time.
 */
export function readSchedule(hz: number | undefined, rows: TimedFrame[]) {
  if (hz === undefined && !rows.some((r) => r?.start_lag_ms !== undefined))
    return undefined;
  if (!duration(hz) || !hz || !rows.length)
    throw new Error("Invalid scheduled jump rate.");
  const delays: number[] = [],
    checks: number[] = [];
  let waiting = 0;
  for (const [i, row] of rows.entries()) {
    const { ms, work_ms, start_lag_ms, diagnostic_ms } = row;
    if (
      !duration(ms) ||
      !duration(work_ms) ||
      !duration(start_lag_ms) ||
      !duration(diagnostic_ms) ||
      Math.abs(ms - (work_ms + start_lag_ms)) > 1e-6
    )
      throw new Error("Missing or inconsistent scheduled jump timings.");
    if (i + 1 < rows.length && ms > 1000 / hz) ++waiting;
    delays.push(start_lag_ms);
    checks.push(diagnostic_ms);
  }
  return { hz, waiting, startLag: p95(delays), diagnostics: p95(checks) };
}
