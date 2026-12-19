// The Windows UI check of Gate 7 (docs/TEST_PLAN.md, "Windows UI"; ADR 0018), scripted over
// WebView2's debugging port as the keyboard runs are:
//
//   - each of the nine screens is reached by keyboard, through the command palette;
//   - each is captured at 100 percent (1280 x 800, one device pixel per CSS pixel) and at 150
//     percent (the same window on a 1920 x 1080 screen: 1280 x 680 CSS pixels, 1.5 device pixels
//     each);
//   - a Tab pass checks that every stop shows where the focus is, and that the focus never falls
//     back to the page itself;
//   - the look rules of handoff section 12 are checked on every element's computed style: no
//     gradient, glow or glass, no emoji, system fonts, small radii, nothing wider than the window;
//   - the empty states come from a fresh data folder, the loading states from holding the app's
//     answers back for a moment, and the error state from a data folder whose key cannot be read.
//
//   node scripts/e2e/uicheck.mjs <path to geeg-harness.exe> <output folder>
//
// It uses throwaway data folders (GEEG_HARNESS_DATA_DIR), honoured by debug builds only, and the
// debug build's fake device and fake model. Windows' own scaling setting is not changed.
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { connect, launch, sleep } from "./lib.mjs";

const [exe, outDir] = process.argv.slice(2);
if (!exe || !outDir) {
  console.error("usage: node scripts/e2e/uicheck.mjs <geeg-harness.exe> <output folder>");
  process.exit(2);
}
mkdirSync(outDir, { recursive: true });
const say = (text) => console.log(`[e2e ${new Date().toTimeString().slice(0, 8)}] ${text}`);
const report = { started: new Date().toISOString(), scales: {}, states: {}, problems: [] };
const problem = (where, what) => {
  report.problems.push(`${where}: ${what}`);
  say(`PROBLEM ${where}: ${what}`);
};

const SCALES = [
  { name: "100", width: 1280, height: 800, factor: 1 },
  { name: "150", width: 1280, height: 680, factor: 1.5 },
];

// Each screen: how to reach it by keyboard, and what shows it is there.
const SCREENS = [
  { name: "1-board", words: "board", ready: `document.querySelectorAll('[data-column]').length === 10` },
  { name: "2-palette", palette: true, ready: `!!document.querySelector('[role=dialog][aria-label="Commands"]')` },
  { name: "3-run-view", run: true, ready: `!!document.querySelector('[aria-label="Agent run"]')` },
  { name: "4-devices", words: "show the devices", ready: `location.hash === '#/devices'` },
  { name: "5-tools", words: "show the tools", ready: `location.hash === '#/tools'` },
  { name: "6-approvals", words: "show the approvals", ready: `location.hash === '#/approvals'` },
  { name: "7-audit", words: "show the audit", ready: `location.hash === '#/audit'` },
  { name: "8-settings", words: "show the settings", ready: `location.hash === '#/settings'` },
  { name: "9-tester", words: "show the tester", ready: `location.hash === '#/tester'`, optional: true },
];

// Read in the page: every visible element against the look rules.
const LOOK = `(() => {
  const found = [];
  const emoji = /[\\u{1F300}-\\u{1FAFF}\\u{2600}-\\u{27BF}\\u{1F000}-\\u{1F2FF}]/u;
  const text = document.body.innerText;
  if (emoji.test(text)) found.push('an emoji in the text: ' + text.match(emoji)[0]);
  const fonts = new Set();
  for (const el of document.querySelectorAll('body *')) {
    const box = el.getBoundingClientRect();
    if (box.width === 0 || box.height === 0) continue;
    const s = getComputedStyle(el);
    const name = el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.split(' ')[0] : '');
    if (s.backgroundImage.includes('gradient')) found.push('a gradient on ' + name);
    if (s.backdropFilter && s.backdropFilter !== 'none') found.push('a glass effect on ' + name);
    if (s.filter && s.filter.includes('blur')) found.push('a blur on ' + name);
    if (s.boxShadow && s.boxShadow !== 'none') {
      // A shadow with a blur radius is a glow; an inset line or a 1 px edge is not.
      for (const part of s.boxShadow.split(/,(?![^(]*\\))/)) {
        const lengths = (part.match(/-?[\\d.]+px/g) || []).map(parseFloat);
        if (!part.includes('inset') && lengths.length >= 3 && lengths[2] > 2) found.push('a soft shadow on ' + name + ' (' + part.trim() + ')');
      }
    }
    const radius = parseFloat(s.borderTopLeftRadius) || 0;
    if (radius > 8 && box.width > 160 && box.height > 80) found.push('a large rounded box ' + name + ' (radius ' + radius + 'px)');
    if (el.childNodes.length && [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) fonts.add(s.fontFamily);
  }
  const system = /segoe ui|system-ui|-apple-system|consolas|cascadia|ui-monospace|monospace|sans-serif/i;
  for (const family of fonts) if (!system.test(family)) found.push('a font that is not the system\\'s: ' + family);
  const doc = document.documentElement;
  if (doc.scrollWidth > doc.clientWidth + 1) found.push('the page is wider than the window by ' + (doc.scrollWidth - doc.clientWidth) + ' px');
  return { found: [...new Set(found)], fonts: [...fonts] };
})()`;

// Read in the page: whether the element with the focus shows it.
const FOCUS = `(() => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) return { ok: false, what: 'the page itself' };
  const s = getComputedStyle(el);
  const ring = (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0) || (s.boxShadow && s.boxShadow !== 'none');
  const label = (el.getAttribute('aria-label') || el.textContent || el.tagName).trim().slice(0, 40);
  return { ok: ring, what: el.tagName.toLowerCase() + ' "' + label + '"' };
})()`;

async function setScale(page, scale) {
  await page.send("Emulation.setDeviceMetricsOverride", { width: scale.width, height: scale.height, deviceScaleFactor: scale.factor, mobile: false });
  await sleep(300);
}

/** Goes to a screen as the owner would, by keyboard. False when the screen does not exist. */
async function reach(page, screen, runGoal) {
  await page.key("Escape", { vk: 27 });
  if (screen.palette) {
    await page.key("k", { ctrl: true, code: "KeyK", vk: 75 });
  } else if (screen.run) {
    await page.command("board");
    await page.evaluate(`[...document.querySelectorAll('[data-card]')].find((c) => c.textContent.includes(${JSON.stringify(runGoal)})).focus()`);
    await page.enter();
  } else {
    await page.key("k", { ctrl: true, code: "KeyK", vk: 75 });
    await page.waitFor("the command palette", `!!document.querySelector('[role=dialog][aria-label="Commands"]')`, 5);
    await page.type(screen.words);
    const listed = await page.evaluate(`[...document.querySelectorAll('[role=option]')].length`);
    if (listed === 0 && screen.optional) {
      await page.key("Escape", { vk: 27 });
      return false;
    }
    await page.enter();
  }
  await page.waitFor(screen.name, screen.ready, 15);
  await sleep(400);
  return true;
}

async function tabPass(page, where) {
  // Past the last control the focus leaves the page and comes back to the first: that stop is the
  // page itself, and it is where the cycle starts again, not a lost focus.
  const seen = [];
  for (let i = 0; i < 30; i++) {
    await page.key("Tab", { code: "Tab", vk: 9 });
    const focus = await page.evaluate(FOCUS);
    if (focus.what === "the page itself") {
      if (seen.length > 0) break;
      continue;
    }
    seen.push(focus.what);
    if (!focus.ok) problem(where, `Tab stop ${seen.length} shows no focus: ${focus.what}`);
  }
  return seen;
}

// The app's answers are held back at the network: Tauri's calls go to http://ipc.localhost, which
// the DevTools protocol can pause. The page's own objects are not touched.
const held = new WeakMap();
async function holdAnswers(page, ms) {
  if (!held.has(page)) {
    held.set(page, { ms });
    page.on("Fetch.requestPaused", ({ requestId }) => {
      setTimeout(() => page.send("Fetch.continueRequest", { requestId }).catch(() => {}), held.get(page).ms);
    });
  }
  held.get(page).ms = ms;
  await page.send("Fetch.enable", { patterns: [{ urlPattern: "*ipc.localhost*" }] });
}

async function releaseAnswers(page) {
  await page.send("Fetch.disable");
}

const port = () => 9300 + Math.floor(Math.random() * 500);
const quiet = () => ({ GEEG_HARNESS_FAKE_MODEL: "1", GEEG_HARNESS_LOOPBACK_ONLY: "1", GEEG_HARNESS_PORT: String(47700 + Math.floor(Math.random() * 200)) });
const stop = (app) => {
  try {
    execFileSync("taskkill.exe", ["/PID", String(app.pid), "/T", "/F"], { stdio: "ignore" });
  } catch {
    // Already gone.
  }
};

let failed = null;
const runGoal = "fake:write a note for the check";
// 1. The empty states, on a fresh folder.
{
  const dataDir = mkdtempSync(join(tmpdir(), "geeg-uicheck-empty-"));
  const p = port();
  const app = launch(exe, dataDir, p, quiet());
  try {
    const page = await connect(p, join(outDir, "empty"));
    mkdirSync(join(outDir, "empty"), { recursive: true });
    await page.waitFor("the board", SCREENS[0].ready, 30);
    for (const screen of SCREENS.filter((s) => !s.run && !s.palette)) {
      if (!(await reach(page, screen, runGoal))) continue;
      await page.shot(screen.name);
    }
    report.states.empty = "captured";
    // 2. The loading states: each answer of the core held back for two seconds.
    mkdirSync(join(outDir, "loading"), { recursive: true });
    const loading = await connect(p, join(outDir, "loading"));
    for (const screen of SCREENS.filter((s) => !s.run && !s.palette && s.name !== "1-board")) {
      await loading.command("board");
      await holdAnswers(loading, 2500);
      await loading.key("k", { ctrl: true, code: "KeyK", vk: 75 });
      await loading.waitFor("the command palette", `!!document.querySelector('[role=dialog][aria-label="Commands"]')`, 5);
      await loading.type(screen.words);
      if ((await loading.evaluate(`[...document.querySelectorAll('[role=option]')].length`)) === 0) {
        await loading.key("Escape", { vk: 27 });
        await releaseAnswers(loading);
        continue;
      }
      await loading.enter();
      await sleep(600);
      const text = await loading.evaluate(`document.querySelector('main')?.innerText ?? ''`);
      await loading.shot(screen.name);
      if (!/loading|reading|starting|…/i.test(text)) problem(`loading ${screen.name}`, "no loading state was shown while the answer was held back");
      await releaseAnswers(loading);
      await sleep(2600);
    }
    report.states.loading = "captured";
    loading.socket.close();
    page.socket.close();
  } catch (error) {
    failed = error;
    problem("empty and loading states", String(error.message ?? error));
  } finally {
    stop(app);
  }
}

// 3. Every screen with something in it, at both scales, with a Tab pass and the look rules.
if (!failed) {
  const dataDir = mkdtempSync(join(tmpdir(), "geeg-uicheck-"));
  const p = port();
  const app = launch(exe, dataDir, p, quiet());
  try {
    const page = await connect(p, outDir);
    await page.waitFor("the board", SCREENS[0].ready, 30);
    // Something in every column the fake device can reach, and an agent run waiting for the owner.
    for (const goal of ["fake:run=600s a long one", "fake:fail a failure", "fake:approve one that asks", "fake:run=1s a quick one"]) {
      await page.command("new");
      await page.waitFor("the new task dialog", `document.activeElement.tagName === 'TEXTAREA'`, 5);
      await page.type(goal);
      await page.enter();
      await page.waitFor("the dialog to close", `!document.querySelector('[role=dialog]')`, 5);
    }
    await page.command("new");
    await page.waitFor("the new task dialog", `document.activeElement.tagName === 'TEXTAREA'`, 5);
    await page.key("Tab", { shift: true, code: "Tab", vk: 9 });
    await page.key("ArrowDown", { code: "ArrowDown", vk: 40 });
    await page.key("Tab", { code: "Tab", vk: 9 });
    await page.type(runGoal);
    await page.enter();
    await page.waitFor("the dialog to close", `!document.querySelector('[role=dialog]')`, 5);
    await sleep(6000);
    for (const scale of SCALES) {
      const folder = join(outDir, scale.name);
      mkdirSync(folder, { recursive: true });
      const at = await connect(p, folder);
      await setScale(at, scale);
      const seen = {};
      for (const screen of SCREENS) {
        if (!(await reach(at, screen, runGoal))) {
          seen[screen.name] = "not built";
          continue;
        }
        await at.shot(screen.name);
        const look = await at.evaluate(LOOK);
        for (const found of look.found) problem(`${scale.name}% ${screen.name}`, found);
        const stops = screen.palette ? [] : await tabPass(at, `${scale.name}% ${screen.name}`);
        seen[screen.name] = { look: look.found.length === 0 ? "pass" : look.found, tab_stops: stops.length, fonts: look.fonts };
      }
      await at.send("Emulation.clearDeviceMetricsOverride");
      report.scales[scale.name] = seen;
      at.socket.close();
    }
    page.socket.close();
  } catch (error) {
    failed = error;
    problem("screens", String(error.message ?? error));
  } finally {
    stop(app);
  }
}

// 4. The error state: a data folder whose database key cannot be read.
{
  const dataDir = mkdtempSync(join(tmpdir(), "geeg-uicheck-broken-"));
  writeFileSync(join(dataDir, "geeg-harness.key"), Buffer.from("this is not a key wrapped by DPAPI"));
  const p = port();
  const app = launch(exe, dataDir, p, quiet());
  try {
    mkdirSync(join(outDir, "error"), { recursive: true });
    const page = await connect(p, join(outDir, "error"));
    await page.waitFor("the app to say it is not running", `document.querySelector('.status-bar')?.textContent.includes('Not running')`, 30);
    await sleep(500);
    await page.shot("1-board");
    const said = await page.evaluate(`document.querySelector('main')?.innerText ?? ''`);
    report.states.error = said.slice(0, 300);
    if (!said.trim()) problem("error state", "the board says nothing about why the core is not running");
    await page.command("show the settings");
    await sleep(800);
    await page.shot("8-settings");
    page.socket.close();
  } catch (error) {
    problem("error state", String(error.message ?? error));
  } finally {
    stop(app);
  }
}

report.ok = !failed && report.problems.length === 0;
writeFileSync(join(outDir, "report.json"), JSON.stringify(report, null, 2));
const lines = ["# Windows UI check", "", `Run ${report.started}. ${report.ok ? "No problem found." : `${report.problems.length} problem(s).`}`, ""];
for (const [scale, screens] of Object.entries(report.scales)) {
  lines.push(`## ${scale} percent`, "", "| Screen | Look rules | Tab stops |", "|---|---|---|");
  for (const [name, seen] of Object.entries(screens)) {
    lines.push(typeof seen === "string" ? `| ${name} | ${seen} | |` : `| ${name} | ${seen.look === "pass" ? "pass" : seen.look.join("; ")} | ${seen.tab_stops} |`);
  }
  lines.push("");
}
lines.push("## States", "", `- Empty: ${report.states.empty ?? "not captured"}`, `- Loading: ${report.states.loading ?? "not captured"}`, `- Error: ${report.states.error ? "shown: " + JSON.stringify(report.states.error) : "not captured"}`, "");
if (report.problems.length) lines.push("## Problems", "", ...report.problems.map((p) => `- ${p}`), "");
writeFileSync(join(outDir, "CHECKLIST.md"), lines.join("\n"));
console.log(lines.join("\n"));
process.exit(report.ok ? 0 : 1);
