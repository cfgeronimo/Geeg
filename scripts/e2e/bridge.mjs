// Gate 3, end to end, on the built app: a stand-in for the N30's bridge pairs with the laptop,
// signs in, sends tasks, gets an approval answered and is unpaired, while the laptop's own
// screens are driven by keyboard alone (docs/TEST_PLAN.md, section 5, Gate 3).
//
//   node scripts/e2e/bridge.mjs <path to geeg-harness.exe> <output folder>
//
// The listener is held on the loopback address, on a free port, with a throwaway data folder.
// Nothing here touches a real phone.
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { connect, launch, sleep } from "./lib.mjs";
import { makePhone, openWire, signIn } from "./phone.mjs";

const [exe, outDir] = process.argv.slice(2);
if (!exe || !outDir) {
  console.error("usage: node scripts/e2e/bridge.mjs <geeg-harness.exe> <output folder>");
  process.exit(2);
}
mkdirSync(outDir, { recursive: true });
const dataDir = mkdtempSync(join(tmpdir(), "geeg-e2e-bridge-"));
const debugPort = 9300 + Math.floor(Math.random() * 500);
const report = { steps: [], dataDir, started: new Date().toISOString() };
const say = (text) => console.log(`[e2e ${new Date().toTimeString().slice(0, 8)}] ${text}`);
const step = (number, ok, saw) => {
  report.steps.push({ step: number, ok, saw });
  say(`step ${number}: ${saw}${ok ? "" : "  << NOT as expected"}`);
};

/** A port nothing is listening on, for the app's listener. */
function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

const submission = (key, goal) => ({
  idempotency_key: key,
  kind: "work",
  task_class: "probe.e2e",
  sensitivity: "personal",
  goal,
  inputs: { action: "probe", input_artifacts: [] },
  required_capabilities: [{ name: "shell" }],
});

const columnOf = (goal) => `(() => {
  const card = [...document.querySelectorAll('[data-card]')].find((c) => c.textContent.includes(${JSON.stringify(goal)}));
  return card ? card.closest('[data-column]').getAttribute('aria-label') : null;
})()`;
const rowOf = (name) => `(() => {
  const row = [...document.querySelectorAll('table[aria-label="Devices"] tbody tr')].find((r) => r.textContent.includes(${JSON.stringify(name)}));
  return row ? row.textContent : null;
})()`;
const stepNow = `(document.querySelector('[aria-current="step"]')?.textContent ?? "")`;
const text = (selector) => `(document.querySelector(${JSON.stringify(selector)})?.textContent ?? "")`;

/** Follows one task's states on the wire until it is in `wanted`, acknowledging each. */
async function statesUntil(wire, taskId, wanted, seconds = 30) {
  const seen = [];
  const others = [];
  for (;;) {
    const { frame, others: more } = await wire.until("task.state", seconds);
    others.push(...more);
    wire.ack(frame);
    if (frame.body.task_id !== taskId) continue;
    seen.push(frame.body.state);
    if (frame.body.state === wanted) return { seen, last: frame, others };
  }
}

const listenerPort = await freePort();
const phone = makePhone("N30 stand-in");
const app = launch(exe, dataDir, debugPort, { GEEG_HARNESS_LOOPBACK_ONLY: "1", GEEG_HARNESS_PORT: String(listenerPort) });
let beat = null;
let failed = null;
try {
  const page = await connect(debugPort, outDir);
  await page.waitFor("the board", `document.querySelectorAll('[data-column]').length === 10`, 30);

  // Step 1: the devices page, with nothing paired.
  await page.command("show the devices");
  await page.waitFor("the devices table", `!!document.querySelector('table[aria-label="Devices"]')`, 10);
  await page.waitFor("the empty state", `document.body.textContent.includes('No device is paired yet.')`, 10);
  const reach = await page.evaluate(text(".frame-banner"));
  await page.shot("g3-1-devices-empty");
  step(1, reach.includes("Phones cannot reach it"), `no device is paired; "${reach.trim()}"`);

  // Step 2: pairing. The owner opens it by keyboard and carries the code to the phone.
  await page.command("pair");
  await page.waitFor("the pairing page", `${stepNow}.includes('Choose')`, 10);
  await page.tabTo("Show code");
  await page.enter();
  await page.waitFor("the code", `${text(".code")}.length > 0 && ${stepNow}.includes('Type the code')`, 10);
  const code = (await page.evaluate(text(".code"))).replaceAll(" ", "");
  await page.shot("g3-2-code");

  const pairWire = await openWire(listenerPort, null);
  const pin = pairWire.fingerprint;
  pairWire.send("pair.start", { public_key: phone.spki.toString("base64"), manifest: phone.manifest });
  const ready = (await pairWire.until("pair.ready")).frame.body;
  const onPhone = phone.checkString(pin, code);
  await page.waitFor("the digits", `${stepNow}.includes('Compare')`, 10);
  const onLaptop = (await page.evaluate(text(".code"))).replaceAll(" ", "");
  await page.shot("g3-2b-compare");
  await page.tabTo("They match");
  await page.enter();
  await pairWire.until("pair.laptop_confirmed");
  pairWire.send("pair.confirm", { pairing_id: ready.pairing_id, keyed_hash: phone.keyedHash(pin, code, ready.pairing_id) });
  const done = (await pairWire.until("pair.done")).frame.body;
  const closedAfter = (await pairWire.next()) === null;
  await page.waitFor("the paired message", `document.body.textContent.includes('is paired.')`, 15);
  await page.shot("g3-2c-paired");
  step(
    2,
    code.length === 8 && onPhone === onLaptop && done.device_id === phone.id && done.tier === "personal" && closedAfter,
    `code of ${code.length} characters typed on the phone; both screens showed ${onLaptop}; the laptop stored ${done.display_name} as ${done.tier}`,
  );

  // Step 3: the phone signs in with its key, trusting only the certificate it pinned.
  await page.tabTo("Show devices");
  await page.enter();
  await page.waitFor("the paired device in the list", `(${rowOf(phone.name)} ?? '').includes('Offline')`, 10);
  let { wire, welcome } = await signIn(phone, listenerPort, pin);
  const heartbeat = () => wire.send("heartbeat", { free_slots: 0, leases: [], battery_pct: 83, charging: false, network: "wifi" });
  heartbeat();
  await wire.until("heartbeat.ack");
  beat = setInterval(() => {
    if (!wire.closed) heartbeat();
  }, 5000);
  await page.waitFor("the device to be online", `(${rowOf(phone.name)} ?? '').includes('Online') && (${rowOf(phone.name)} ?? '').includes('83%')`, 15);
  await page.shot("g3-3-online");
  let wrongPin = false;
  try {
    await openWire(listenerPort, Buffer.alloc(32, 7));
  } catch {
    wrongPin = true;
  }
  step(3, welcome.body.tier === "personal" && wrongPin, `signed in as ${welcome.body.tier}; the list shows it online with 83%; a wrong pin ends the connection`);

  // Step 4: the phone sends a task, the laptop receives and runs it, and the phone is told.
  const firstGoal = "sent from the phone fake:run=2s";
  wire.send("task.submit", submission("e2e-1", firstGoal));
  const first = (await wire.until("task.accepted")).frame.body;
  const firstRun = await statesUntil(wire, first.task_id, "succeeded");
  await page.command("show the board");
  await page.waitFor("the phone's task on the board", `${columnOf(firstGoal)} === 'Succeeded'`, 15);
  await page.shot("g3-4-board");
  wire.send("task.submit", submission("e2e-1", firstGoal));
  const again = (await wire.until("task.accepted")).frame.body;
  step(
    4,
    !first.duplicate && firstRun.last.body.summary?.length > 0 && again.task_id === first.task_id && again.duplicate === true,
    `task ${first.task_id.slice(0, 8)} went ${firstRun.seen.join(" -> ")} on the phone, with a summary; the same key again gave the same task`,
  );

  // Step 5: a task that needs the owner's yes. Both screens are shown the request; the laptop answers.
  const askGoal = "needs a yes fake:approve fake:run=2s";
  wire.send("task.submit", submission("e2e-2", askGoal));
  const asking = (await wire.until("task.accepted")).frame.body;
  const request = (await wire.until("approval.request")).frame;
  wire.ack(request);
  await page.waitFor("the task to wait for approval", `${columnOf(askGoal)} === 'Needs approval'`, 15);
  await page.evaluate(`[...document.querySelectorAll('[data-card]')].find((c) => c.textContent.includes(${JSON.stringify(askGoal)})).focus()`);
  await page.enter();
  await page.waitFor("the approval in the task panel", `[...document.querySelectorAll('[role=dialog] button')].some((b) => b.textContent.startsWith('Approve once'))`, 10);
  await page.shot("g3-5-approval");
  await page.tabTo("Approve once");
  await page.enter();
  const resolved = (await wire.until("approval.resolved")).frame;
  wire.ack(resolved);
  const askRun = await statesUntil(wire, asking.task_id, "succeeded");
  await page.key("Escape", { vk: 27 });
  await page.waitFor("the approved task to succeed", `${columnOf(askGoal)} === 'Succeeded'`, 15);
  step(
    5,
    request.body.task_id === asking.task_id && resolved.body.approval_id === request.body.approval_id && resolved.body.decision === "approved" && resolved.body.answered_by === "laptop",
    `the phone was shown the request for "${request.body.tool}"; the laptop answered; the phone was told ${resolved.body.decision} by ${resolved.body.answered_by}; then ${askRun.seen.join(" -> ")}`,
  );

  // Step 6: the phone drops off the network. What happened meanwhile arrives once when it is back.
  const awayGoal = "finishes while the phone is away fake:run=3s";
  wire.send("task.submit", submission("e2e-3", awayGoal));
  const away = (await wire.until("task.accepted")).frame.body;
  clearInterval(beat);
  wire.close();
  await page.waitFor("the task to finish without the phone", `${columnOf(awayGoal)} === 'Succeeded'`, 30);
  ({ wire, welcome } = await signIn(phone, listenerPort, pin));
  // The new session keeps itself alive, as the first one did.
  heartbeat();
  beat = setInterval(() => {
    if (!wire.closed) heartbeat();
  }, 5000);
  const waited = [];
  try {
    for (;;) {
      const frame = await wire.next(3);
      if (!frame) break;
      if (frame.type === "task.state") {
        waited.push(frame);
        wire.ack(frame);
      }
    }
  } catch {
    // Nothing more came for three seconds.
  }
  const forAway = waited.filter((frame) => frame.body.task_id === away.task_id);
  step(
    6,
    forAway.length === 1 && forAway[0].body.state === "succeeded" && forAway[0].age_ms > 0,
    `after reconnecting the phone got ${forAway.length} message about the task: ${forAway[0]?.body.state}, which had waited ${forAway[0]?.age_ms} ms`,
  );

  // Step 7: the owner unpairs the device, after a confirmation that names it.
  await page.command("show the devices");
  await page.waitFor("the device in the list", `${rowOf(phone.name)} !== null`, 10);
  await page.tabTo(phone.name);
  await page.enter();
  await page.waitFor("the device panel", `!!document.querySelector('[role=dialog][aria-label="Device"]')`, 5);
  await page.tabTo("Unpair device");
  await page.enter();
  await page.waitFor("the confirmation", `${text('[role=dialog] h2')}.includes('Unpair device "${phone.name}"?')`, 5);
  const focusOnCancel = await page.evaluate(`(document.activeElement?.textContent ?? '').trim() === 'Cancel'`);
  await page.shot("g3-7-confirm");
  await page.tabTo("Unpair device");
  await page.enter();
  const told = (await wire.until("unpair")).frame;
  const closed = (await wire.next()) === null;
  await page.waitFor("the device to show as unpaired", `(${rowOf(phone.name)} ?? '').includes('Unpaired')`, 10);
  await page.shot("g3-7b-unpaired");
  const { refused } = await signIn(phone, listenerPort, pin);
  step(
    7,
    focusOnCancel && told.type === "unpair" && closed && refused?.type === "error" && refused.body.code === "not_paired",
    `the confirmation named the device with the focus on Cancel; the phone was told and its connection closed; its next hello got ${refused?.body?.code}`,
  );
  page.socket.close();
} catch (error) {
  failed = error;
  report.error = String(error.message ?? error);
  say(`failed: ${report.error}`);
} finally {
  if (beat) clearInterval(beat);
  try {
    execFileSync("taskkill.exe", ["/PID", String(app.pid), "/T", "/F"], { stdio: "ignore" });
  } catch {
    // Already gone.
  }
}
await sleep(200);
report.ok = !failed && report.steps.length === 7 && report.steps.every((s) => s.ok);
writeFileSync(join(outDir, "report.json"), JSON.stringify(report, null, 2));
console.log(JSON.stringify(report, null, 2));
process.exit(report.ok ? 0 : 1);
