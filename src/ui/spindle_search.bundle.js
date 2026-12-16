// SPDX-License-Identifier: Apache-2.0
/* global self */
// Use a browser-compatible .js path for new URL() in multiple bundlers.
import { findLayouts } from "#src/sliceview/spindle_plan.js";

self.onmessage = ({ data }) => {
  try {
    self.postMessage({ result: findLayouts(data) });
  } catch (error) {
    self.postMessage({ error: error.message });
  }
};
