// SPDX-License-Identifier: Apache-2.0
// Drive Chromium without collecting DevTools network events. CDP's Network
// domain can base64-encode and copy the entire WebSocket stream per jump.
import { spawn } from "node:child_process";
import console from "node:console";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { performance } from "node:perf_hooks";
import process from "node:process";
import { clearTimeout, setTimeout } from "node:timers";
import { setTimeout as delay } from "node:timers/promises";

export async function minimalBrowser(exe, args, viewport, errors) {
  const folder = await mkdtemp(path.join(os.tmpdir(), "ng-hdd-"));
  const proc = spawn(
    exe,
    [
      "--headless",
      "--remote-debugging-pipe",
      "--user-data-dir=" + folder,
      "--no-first-run",
      "--no-default-browser-check",
      "--disable-background-networking",
      "--disable-component-update",
      "--disable-sync",
      "--disable-search-engine-choice-screen",
      "--password-store=basic",
      "--no-proxy-server",
      "--disable-features=OptimizationHints,MediaRouter",
      "--disable-extensions",
      "--disable-dev-shm-usage",
      "--no-startup-window",
      ...args,
    ],
    { stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"] },
  );
  let diagnostic = "";
  proc.stderr.on("data", (x) => {
    diagnostic = (diagnostic + x.toString()).slice(-2000);
  });
  const exited = once(proc, "exit");
  const pending = new Map();
  const input = proc.stdio[3];
  const output = proc.stdio[4];
  let tail = "";
  let nextId = 0;
  let sessionId;
  const workerTargets = new Set();
  output.setEncoding("utf8");
  output.on("data", (data) => {
    const lines = (tail + data).split("\0");
    tail = lines.pop();
    for (const line of lines) {
      const msg = JSON.parse(line);
      if (
        msg.method === "Target.attachedToTarget" &&
        msg.params.targetInfo.type === "worker"
      )
        workerTargets.add(msg.params.sessionId);
      if (msg.method === "Target.detachedFromTarget")
        workerTargets.delete(msg.params.sessionId);
      if (msg.method === "Runtime.exceptionThrown") {
        const d = msg.params.exceptionDetails;
        errors.push(d.exception?.description ?? d.text);
      }
      const promise = pending.get(msg.id);
      if (promise) {
        clearTimeout(promise.timeout);
        pending.delete(msg.id);
        if (msg.error) promise.reject(new Error(msg.error.message));
        else promise.resolve(msg.result);
      }
    }
  });
  proc.once("exit", () => {
    for (const p of pending.values())
      p.reject(new Error("Chromium exited. " + diagnostic));
  });
  input.on("error", () => {});
  function send(method, params = {}, target = sessionId) {
    const id = ++nextId;
    const p = Promise.withResolvers();
    if (process.env.NG_HDD_DEBUG)
      console.error(new Date().toISOString(), id, method, target?.slice(0, 5));
    p.timeout = setTimeout(() => {
      pending.delete(id);
      p.reject(
        new Error("Timed out waiting for " + method + ". " + diagnostic),
      );
    }, 35000).unref();
    pending.set(id, p);
    input.write(
      JSON.stringify({ method, params, sessionId: target || undefined, id }) +
        "\0",
    );
    return p.promise;
  }
  async function evaluate(fn, param, target = sessionId) {
    const response = await send(
      "Runtime.evaluate",
      {
        expression: "(" + fn.toString() + ")(" + JSON.stringify(param) + ")",
        awaitPromise: true,
        returnByValue: true,
      },
      target,
    );
    if (response.exceptionDetails) {
      const { exception, text } = response.exceptionDetails;
      throw new Error(exception?.description ?? text);
    }
    return response.result.value;
  }
  return {
    async newPage() {
      const { targetId } = await send("Target.createTarget", {
        url: "about:blank",
      });
      sessionId = (
        await send("Target.attachToTarget", { targetId, flatten: true })
      ).sessionId;
      await send("Runtime.enable");
      await send("Page.enable");
      await send("Emulation.setDeviceMetricsOverride", {
        ...viewport,
        deviceScaleFactor: 1,
        mobile: false,
      });
      return {
        on() {},
        async addInitScript(fn) {
          await send("Target.setAutoAttach", {
            autoAttach: true,
            flatten: true,
            waitForDebuggerOnStart: false,
          });
          await send("Page.addScriptToEvaluateOnNewDocument", {
            source: "(" + fn.toString() + ")()",
          });
        },
        async workers() {
          return Array.from(workerTargets, (target) => ({
            evaluate: (fn, param) => evaluate(fn, param, target),
          }));
        },
        evaluate,
        goto: (url) => send("Page.navigate", { url }),
        async waitForFunction(fn) {
          const end = performance.now() + 30000;
          while (performance.now() < end) {
            try {
              if (await evaluate(fn)) return;
            } catch (e) {
              if (!String(e).includes("context")) throw e;
            }
            await delay(100);
          }
          throw new Error(
            "Could not start viewer. " + errors.join("; ") + diagnostic,
          );
        },
      };
    },
    async close() {
      if (proc.exitCode === null && proc.signalCode === null) {
        sessionId = undefined;
        await send("Browser.close").catch(() => {});
        await exited;
      }
      await rm(folder, { force: true, recursive: true, maxRetries: 3 });
    },
  };
}
