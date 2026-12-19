// Shared by the end-to-end runs: starting the built app with a throwaway data folder, and
// driving its web view over WebView2's debugging port on the loopback address.
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Starts the app. `extra` adds environment variables, which debug builds honour. */
export function launch(exe, dataDir, port, extra = {}) {
  const env = { ...process.env, ...extra, GEEG_HARNESS_DATA_DIR: dataDir, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${port}` };
  return spawn(exe, [], { env, stdio: "ignore", detached: false });
}

/** Connects to the app's page over the debugging port. Screenshots go to `outDir`. */
export async function connect(port, outDir) {
  let target;
  for (let i = 0; i < 100 && !target; i++) {
    await sleep(300);
    try {
      const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      target = list.find((t) => t.type === "page" && t.webSocketDebuggerUrl);
    } catch {
      // Not listening yet.
    }
  }
  if (!target) throw new Error("the app's web view did not open a debugging port");
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.onopen = resolve;
    socket.onerror = () => reject(new Error("could not connect to the web view"));
  });
  let next = 1;
  const waiting = new Map();
  const listeners = new Map();
  socket.onmessage = (message) => {
    const data = JSON.parse(message.data);
    if (data.id && waiting.has(data.id)) {
      const { resolve, reject } = waiting.get(data.id);
      waiting.delete(data.id);
      data.error ? reject(new Error(data.error.message)) : resolve(data.result);
    } else if (data.method && listeners.has(data.method)) {
      for (const listen of listeners.get(data.method)) listen(data.params);
    }
  };
  /** Calls `listen` with the params of every event of this method the page sends. */
  const on = (method, listen) => {
    if (!listeners.has(method)) listeners.set(method, []);
    listeners.get(method).push(listen);
  };
  const send = (method, params = {}) =>
    new Promise((resolve, reject) => {
      const id = next++;
      waiting.set(id, { resolve, reject });
      socket.send(JSON.stringify({ id, method, params }));
    });
  const evaluate = async (expression) => {
    const result = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text);
    return result.result.value;
  };
  // A real key press, through the browser's input pipeline.
  const key = async (name, { ctrl = false, shift = false, code = name, vk = 0, text } = {}) => {
    const base = { key: name, code, windowsVirtualKeyCode: vk, modifiers: (ctrl ? 2 : 0) | (shift ? 8 : 0) };
    await send("Input.dispatchKeyEvent", { ...base, type: text ? "keyDown" : "rawKeyDown", ...(text ? { text } : {}) });
    await send("Input.dispatchKeyEvent", { ...base, type: "keyUp" });
    await sleep(120);
  };
  const type = async (words) => {
    for (const ch of words) {
      await send("Input.dispatchKeyEvent", { type: "keyDown", key: ch, text: ch });
      await send("Input.dispatchKeyEvent", { type: "keyUp", key: ch });
    }
    await sleep(120);
  };
  const shot = async (name) => {
    const { data } = await send("Page.captureScreenshot", { format: "png" });
    writeFileSync(join(outDir, `${name}.png`), Buffer.from(data, "base64"));
  };
  const waitFor = async (what, expression, seconds) => {
    for (let i = 0; i < seconds * 4; i++) {
      if (await evaluate(expression)) return;
      await sleep(250);
    }
    throw new Error(`timed out after ${seconds} s waiting for: ${what}`);
  };
  /** Presses Tab until the control that starts with these words has the focus. */
  const tabTo = async (words) => {
    const focused = `(document.activeElement?.textContent ?? "").trim().startsWith(${JSON.stringify(words)})`;
    for (let i = 0; i < 40; i++) {
      if (await evaluate(focused)) return;
      await key("Tab", { code: "Tab", vk: 9 });
    }
    throw new Error(`Tab never reached "${words}"`);
  };
  const enter = () => key("Enter", { vk: 13, text: "\r" });
  /** Runs a command from the palette, as the owner would: Ctrl+K, some words, Enter. */
  const command = async (words) => {
    await key("k", { ctrl: true, code: "KeyK", vk: 75 });
    await waitFor("the command palette", `!!document.querySelector('[role=dialog][aria-label="Commands"]')`, 5);
    await type(words);
    await enter();
    await waitFor("the palette to close", `!document.querySelector('[role=dialog][aria-label="Commands"]')`, 5);
  };
  return { socket, send, on, evaluate, key, type, shot, waitFor, tabTo, enter, command };
}
