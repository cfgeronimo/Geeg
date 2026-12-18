// Drives the built app through the five steps of docs/FIRST_SLICE.md, section 1, by keyboard
// alone, and writes what it saw. It talks to the app's own web view over WebView2's debugging
// port on the loopback address, which is opened for this run only.
//
//   node scripts/e2e/slice.mjs <path to geeg-harness.exe> <output folder>
//
// It uses a throwaway data folder (GEEG_HARNESS_DATA_DIR), so no real data is touched. That
// variable is honoured by debug builds only.
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { connect as connectTo, launch as launchApp, sleep } from "./lib.mjs";

const [exe, outDir] = process.argv.slice(2);
if (!exe || !outDir) {
  console.error("usage: node scripts/e2e/slice.mjs <geeg-harness.exe> <output folder>");
  process.exit(2);
}
mkdirSync(outDir, { recursive: true });
const dataDir = mkdtempSync(join(tmpdir(), "geeg-e2e-"));
const port = 9300 + Math.floor(Math.random() * 500);
// The listener for phones is held on the loopback address, on a port of its own, so this run
// neither clashes with a running app nor makes Windows ask about the network.
const launch = () => launchApp(exe, dataDir, port, { GEEG_HARNESS_LOOPBACK_ONLY: "1", GEEG_HARNESS_PORT: String(47700 + Math.floor(Math.random() * 200)) });
const connect = () => connectTo(port, outDir);
const report = { steps: [], dataDir, started: new Date().toISOString() };
const say = (text) => console.log(`[e2e ${new Date().toTimeString().slice(0, 8)}] ${text}`);

const columnOf = (goal) => `(() => {
  const card = [...document.querySelectorAll('[data-card]')].find((c) => c.textContent.includes(${JSON.stringify(goal)}));
  return card ? card.closest('[data-column]').getAttribute('aria-label') + '|' + card.getAttribute('aria-label') : null;
})()`;

/** Creates a task the way the owner would: Ctrl+K, "new", Enter, the goal, Enter. */
async function createByKeyboard(page, goal) {
  await page.key("k", { ctrl: true, code: "KeyK", vk: 75 });
  await page.waitFor("the command palette", `!!document.querySelector('[role=dialog][aria-label="Commands"]')`, 5);
  await page.type("new");
  await page.key("Enter", { vk: 13, text: "\r" });
  await page.waitFor("the new task dialog", `!!document.querySelector('[role=dialog][aria-label="New task"]') && document.activeElement.tagName === 'TEXTAREA'`, 5);
  await page.type(goal);
  await page.key("Enter", { vk: 13, text: "\r" });
  await page.waitFor("the dialog to close", `!document.querySelector('[role=dialog]')`, 5);
  await page.waitFor(`a card for "${goal}"`, `${columnOf(goal)} !== null`, 5);
}

function statesFromEventFile(goalColumnHint) {
  const lines = readFileSync(join(dataDir, "logs", "events.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l));
  return lines.filter((l) => l.name === "task.state_changed");
}

function memoryMb(pid) {
  // The app and every WebView2 process it started.
  const script = `$all = Get-CimInstance Win32_Process; $ids = @(${pid}); do { $more = @($all | Where-Object { $ids -contains $_.ParentProcessId -and $ids -notcontains $_.ProcessId } | ForEach-Object { $_.ProcessId }); $ids += $more } while ($more.Count -gt 0); $rows = $all | Where-Object { $ids -contains $_.ProcessId }; '{0}|{1}' -f [math]::Round((($rows | Measure-Object WorkingSetSize -Sum).Sum / 1MB), 1), (($rows | ForEach-Object { $_.Name + ':' + [math]::Round($_.WorkingSetSize / 1MB) }) -join ',')`;
  const [total, parts] = execFileSync("powershell.exe", ["-NoProfile", "-Command", script], { encoding: "utf8" }).trim().split("|");
  return { total_mb: Number(total), processes: parts };
}

let app = launch();
let failed = null;
try {
  // Step 1: the app starts and shows the task board.
  let page = await connect();
  await page.waitFor("the board", `document.querySelectorAll('[data-column]').length === 10`, 30);
  const title = await page.evaluate(`document.querySelector('h1').textContent`);
  await page.shot("1-board-empty");
  report.steps.push({ step: 1, ok: true, saw: `window with heading "${title}", ten columns, ${await page.evaluate(`document.querySelector('.status-bar').textContent`)}` });
  say("step 1: the board is up");

  // Step 2: from the command palette, the owner creates a task.
  await page.key("k", { ctrl: true, code: "KeyK", vk: 75 });
  await page.waitFor("the command palette", `!!document.querySelector('[role=dialog][aria-label="Commands"]')`, 5);
  await page.shot("2-palette");
  await page.key("Escape", { vk: 27 });
  await createByKeyboard(page, "say hello from the keyboard");
  report.steps.push({ step: 2, ok: true, saw: "Ctrl+K, 'new', Enter, the goal, Enter made a card" });
  say("step 2: a task was created from the palette");

  // Step 3: the task goes through created, queued, assigned, running and succeeded.
  await page.waitFor("the task to succeed", `(${columnOf("say hello from the keyboard")} || '').startsWith('Succeeded')`, 30);
  await page.shot("3-succeeded");
  const first = statesFromEventFile().filter((l) => true).slice(0, 5).map((l) => l.to);
  report.steps.push({ step: 3, ok: JSON.stringify(first) === JSON.stringify(["created", "queued", "assigned", "running", "succeeded"]), saw: first.join(" -> ") });
  say(`step 3: ${first.join(" -> ")}`);

  // Step 4: a task whose fake device stops answering loses its lease and is tried again.
  await createByKeyboard(page, "fake:stall the device goes quiet");
  await page.waitFor("the lease to run out and the second try to succeed", `(${columnOf("the device goes quiet")} || '').startsWith('Succeeded')`, 90);
  const label = await page.evaluate(columnOf("the device goes quiet"));
  const causes = statesFromEventFile().slice(5).map((l) => `${l.to}(${l.cause})`);
  await page.shot("4-tried-again");
  report.steps.push({ step: 4, ok: label.includes("try 2") && causes.includes("queued(lease_expired)"), saw: `${label}; ${causes.join(" -> ")}` });
  say(`step 4: ${label}`);

  // The details of a task, opened by keyboard.
  await page.evaluate(`document.querySelector('[data-card]').focus()`);
  await page.key("Enter", { vk: 13, text: "\r" });
  await page.waitFor("the task panel", `!!document.querySelector('[role=dialog][aria-label="Task"]')`, 5);
  await page.shot("4b-task-panel");
  await page.key("Escape", { vk: 27 });

  report.memory_idle = memoryMb(app.pid);
  say(`idle memory: ${report.memory_idle.total_mb} MB (${report.memory_idle.processes})`);

  // Step 5: the app is stopped in the middle of a task, started again, and the task finishes.
  await createByKeyboard(page, "fake:run=20s survives a stop");
  await page.waitFor("the task to be running", `(${columnOf("survives a stop")} || '').startsWith('Running')`, 15);
  page.socket.close();
  execFileSync("taskkill.exe", ["/PID", String(app.pid), "/T", "/F"]);
  say("step 5: the app was stopped while the task was running");
  await sleep(1500);
  app = launch();
  page = await connect();
  await page.waitFor("the board after the restart", `document.querySelectorAll('[data-column]').length === 10 && document.querySelectorAll('[data-card]').length === 3`, 30);
  const afterRestart = await page.evaluate(columnOf("survives a stop"));
  await page.shot("5-after-restart");
  await page.waitFor("the task to finish after the restart", `(${columnOf("survives a stop")} || '').startsWith('Succeeded')`, 120);
  const finished = await page.evaluate(columnOf("survives a stop"));
  await page.shot("5b-finished");
  report.steps.push({ step: 5, ok: afterRestart.startsWith("Running") && finished.includes("try 2"), saw: `after the restart: ${afterRestart}; then: ${finished}` });
  say(`step 5: ${finished}`);
  page.socket.close();
} catch (error) {
  failed = error;
  report.error = String(error.message ?? error);
} finally {
  try {
    execFileSync("taskkill.exe", ["/PID", String(app.pid), "/T", "/F"], { stdio: "ignore" });
  } catch {
    // Already gone.
  }
}
report.ok = !failed && report.steps.length === 5 && report.steps.every((s) => s.ok);
writeFileSync(join(outDir, "report.json"), JSON.stringify(report, null, 2));
console.log(JSON.stringify(report, null, 2));
process.exit(report.ok ? 0 : 1);
