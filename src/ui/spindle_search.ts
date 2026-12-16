// SPDX-License-Identifier: Apache-2.0
import type { findLayouts } from "#src/sliceview/spindle_plan.js";

type Result = ReturnType<typeof findLayouts>;

/** A search can take hundreds of milliseconds for a large volume. Never
 * queue old searches behind a new display size, timing or drive limit.
 */
export class SpindleSearch {
  private stop?: () => void;

  cancel() {
    this.stop?.();
    this.stop = undefined;
  }

  async run(input: Parameters<typeof findLayouts>[0]) {
    this.cancel();
    const worker = new Worker(
      /* webpackChunkName: "neuroglancer_spindle_search" */
      new URL("./spindle_search.bundle.js", import.meta.url),
      { type: "module" },
    );
    let cancel: (() => void) | undefined;
    try {
      return await new Promise<Result | undefined>((resolve, reject) => {
        cancel = () => resolve(undefined);
        this.stop = cancel;
        worker.onerror = (e) =>
          reject(new Error(e.message || "Unable to start the layout search."));
        worker.onmessage = ({
          data,
        }: MessageEvent<{ result?: Result; error?: string }>) => {
          if (data.result) resolve(data.result);
          else reject(new Error(data.error || "Unable to size the array."));
        };
        worker.postMessage(input);
      });
    } finally {
      worker.terminate();
      if (this.stop === cancel) this.stop = undefined;
    }
  }
}
