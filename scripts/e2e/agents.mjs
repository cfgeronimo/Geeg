// Drives the built app through an agent task by keyboard alone, with the debug build's fake model
// (GEEG_HARNESS_FAKE_MODEL): the owner starts an agent task from the palette, the run asks to
// write a file, the owner approves it once from the Approvals page, the run finishes, and its
// panel shows the steps. No provider is called and no key is used.
//
//   node scripts/e2e/agents.mjs <path to geeg-harness.exe> <output folder>
//
// It uses a throwaway data folder (GEEG_HARNESS_DATA_DIR), honoured by debug builds only.
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { connect, launch } from "./lib.mjs";

const [exe, outDir] = process.argv.slice(2);
if (!exe || !outDir) {
  console.error("usage: node scripts/e2e/agents.mjs <geeg-harness.exe> <output folder>");
  process.exit(2);
}
mkdirSync(outDir, { recursive: true });
const dataDir = mkdtempSync(join(tmpdir(), "geeg-e2e-agents-"));
const port = 9300 + Math.floor(Math.random() * 500);
const say = (text) => console.log(`[e2e ${new Date().toTimeString().slice(0, 8)}] ${text}`);
const report = { steps: [], dataDir, started: new Date().toISOString() };
const goal = "fake:write a note for the owner";

function memoryMb(pid) {
  // The app and every WebView2 process it started.
  const script = `$all = Get-CimInstance Win32_Process; $ids = @(${pid}); do { $more = @($all | Where-Object { $ids -contains $_.ParentProcessId -and $ids -notcontains $_.ProcessId } | ForEach-Object { $_.ProcessId }); $ids += $more } while ($more.Count -gt 0); $rows = $all | Where-Object { $ids -contains $_.ProcessId }; [math]::Round((($rows | Measure-Object WorkingSetSize -Sum).Sum / 1MB), 1)`;
  return Number(execFileSync("powershell.exe", ["-NoProfile", "-Command", script], { encoding: "utf8" }).trim());
}

const cardOf = `(() => {
  const card = [...document.querySelectorAll('[data-card]')].find((c) => c.textContent.includes(${JSON.stringify(goal)}));
  return card ? card.closest('[data-column]').getAttribute('aria-label') + '|' + card.getAttribute('aria-label') : null;
})()`;

const app = launch(exe, dataDir, port, {
  GEEG_HARNESS_FAKE_MODEL: "1",
  GEEG_HARNESS_LOOPBACK_ONLY: "1",
  GEEG_HARNESS_PORT: String(47700 + Math.floor(Math.random() * 200)),
});
let failed = null;
try {
  const page = await connect(port, outDir);
  await page.waitFor("the board", `document.querySelectorAll('[data-column]').length === 10`, 30);
  report.memory_idle_mb = memoryMb(app.pid);

  // 1. An agent task, from the palette: the kind is chosen with the arrow keys.
  await page.key("k", { ctrl: true, code: "KeyK", vk: 75 });
  await page.waitFor("the command palette", `!!document.querySelector('[role=dialog][aria-label="Commands"]')`, 5);
  await page.type("new");
  await page.enter();
  await page.waitFor("the new task dialog", `!!document.querySelector('[role=dialog][aria-label="New task"]') && document.activeElement.tagName === 'TEXTAREA'`, 5);
  await page.key("Tab", { shift: true, code: "Tab", vk: 9 });
  await page.key("ArrowDown", { code: "ArrowDown", vk: 40 });
  await page.waitFor("the agent kind to be chosen", `[...document.querySelectorAll('[aria-label="New task"] input[type=radio]')].findIndex((r) => r.checked) === 1`, 5);
  await page.key("Tab", { code: "Tab", vk: 9 });
  await page.waitFor("the goal to have the focus again", `document.activeElement.tagName === 'TEXTAREA'`, 5);
  await page.shot("a1-agent-dialog");
  await page.type(goal);
  await page.enter();
  await page.waitFor("the dialog to close", `!document.querySelector('[role=dialog]')`, 5);
  await page.waitFor("the run to ask for the owner's approval", `(${cardOf} || '').toLowerCase().startsWith('needs')`, 40);
  report.steps.push({ step: 1, ok: true, saw: await page.evaluate(cardOf) });
  report.memory_one_run_waiting_mb = memoryMb(app.pid);
  say(`step 1: ${await page.evaluate(cardOf)}`);

  // 2. The owner approves it once, from the Approvals page.
  await page.command("approvals");
  await page.waitFor("the approvals page", `location.hash === '#/approvals' && document.body.textContent.includes('fs_write')`, 10);
  await page.shot("a2-approvals");
  await page.tabTo("Approve once");
  await page.enter();
  await page.waitFor("the request to be answered", `!document.querySelector('main')?.textContent.includes('Approve once')`, 10);
  report.steps.push({ step: 2, ok: true, saw: "approved once from the Approvals page by keyboard" });
  say("step 2: approved once");

  // With the run done, the app is back to its idle footprint.
  // 3. The run finishes, and its file is in the task class's workspace.
  await page.command("board");
  await page.waitFor("the task to succeed", `(${cardOf} || '').startsWith('Succeeded')`, 40);
  const note = join(dataDir, "workspaces", "manual", "note.txt");
  const written = existsSync(note) ? readFileSync(note, "utf8") : null;
  report.steps.push({ step: 3, ok: written === "written by the fake model", saw: `${await page.evaluate(cardOf)}; note.txt: ${JSON.stringify(written)}` });
  report.memory_after_runs_mb = memoryMb(app.pid);
  say(`memory: idle ${report.memory_idle_mb} MB, with a run waiting for the owner ${report.memory_one_run_waiting_mb} MB, after it ended ${report.memory_after_runs_mb} MB`);
  say(`step 3: ${await page.evaluate(cardOf)}`);

  // 4. Its panel shows the run: the tool call, approved, and the answer.
  await page.evaluate(`[...document.querySelectorAll('[data-card]')].find((c) => c.textContent.includes(${JSON.stringify(goal)})).focus()`);
  await page.enter();
  await page.waitFor("the run view", `!!document.querySelector('[aria-label="Agent run"]')`, 10);
  await page.waitFor("the run's steps", `document.querySelector('[aria-label="Agent run"]').textContent.includes('fs_write')`, 10);
  const run = await page.evaluate(`document.querySelector('[aria-label="Agent run"]').textContent`);
  await page.shot("a3-run-view");
  report.steps.push({ step: 4, ok: run.includes("fs_write") && run.includes("The fake model is done"), saw: run.slice(0, 300) });
  say("step 4: the run view shows the call and the answer");
  await page.key("Escape", { vk: 27 });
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
report.ok = !failed && report.steps.length === 4 && report.steps.every((s) => s.ok);
writeFileSync(join(outDir, "report.json"), JSON.stringify(report, null, 2));
console.log(JSON.stringify(report, null, 2));
process.exit(report.ok ? 0 : 1);
