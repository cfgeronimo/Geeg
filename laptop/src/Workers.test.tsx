import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import { App } from "./App";
import { type FakeApi, device, fakeApi, task } from "./test/fakeApi";

// Gate 4 on the screen: work for worker phones, and what a worker reports.

beforeEach(() => {
  window.location.hash = "";
});

async function ready() {
  await screen.findByRole("region", { name: "Queued" });
}

const p3 = (overrides = {}) =>
  device({
    name: "P3",
    tier: "worker",
    program: "worker",
    model: "moto g",
    key_storage: "file",
    online: true,
    battery_pct: 64,
    charging: false,
    thermal_level: 1,
    storage_free_mb: 5000,
    free_slots: 1,
    slots: 2,
    capabilities: ["shell", "termux"],
    last_heartbeat_at: 1_800_000_050_000,
    ...overrides,
  });

describe("a new task for a worker phone", () => {
  test("carries a command, the files to bring back, and the owner's leave", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.keyboard("n");
    const dialog = within(screen.getByRole("dialog", { name: "New task" }));
    await user.type(dialog.getByLabelText("Goal"), "report the kernel version");
    await user.type(dialog.getByLabelText("Command"), "uname -a > report.txt");
    await user.type(dialog.getByLabelText("Files to bring back"), "report.txt, logs/out.txt");
    await user.click(dialog.getByRole("checkbox", { name: /A worker phone may run it/ }));
    await user.click(dialog.getByRole("button", { name: "Create task" }));
    await waitFor(() => expect(api.created).toHaveLength(1));
    expect(api.created[0]).toMatchObject({
      goal: "report the kernel version",
      command: "uname -a > report.txt",
      collect: ["report.txt", "logs/out.txt"],
      worker: true,
    });
  });

  test("stays on the laptop's own devices unless the owner allows a worker", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.keyboard("n");
    const dialog = within(screen.getByRole("dialog", { name: "New task" }));
    expect(dialog.getByRole("checkbox", { name: /A worker phone may run it/ })).not.toBeChecked();
    expect(dialog.getByText(/Without it, the task stays on this laptop/)).toBeInTheDocument();
    await user.type(dialog.getByLabelText("Goal"), "look at my notes{Enter}");
    await waitFor(() => expect(api.created).toHaveLength(1));
    expect(api.created[0]!.worker).toBe(false);
    expect(api.created[0]!.command).toBeUndefined();
    expect(api.created[0]!.collect).toEqual([]);
  });
});

describe("a task a worker ran", () => {
  function seeded(api: FakeApi, worker = p3()) {
    api.devices = [worker];
    const ran = task({ goal: "report the kernel version", state: "succeeded", device_id: null, summary: "Linux 6.1", tries: 1, attempt: 1 });
    const running = task({ goal: "count to a thousand", state: "running", device_id: worker.id, tries: 1, attempt: 1 });
    api.artifacts[ran.id] = [
      { task_id: ran.id, attempt: 1, role: "output", name: "report.txt", sha256: "a1b2c3d4".repeat(8), size_bytes: 1432, media_type: "text/plain" },
    ];
    api.ledger[ran.id] = [
      { device_id: worker.id, seq: 7, attempt: 1, action: "task.start", target: "uname -a > report.txt", duration_ms: 0, ok: true, at: 1, received_at: 2 },
      { device_id: worker.id, seq: 8, attempt: 1, action: "task.exit", target: "exit 0", duration_ms: 840, ok: true, at: 3, received_at: 4 },
    ];
    api.progress[running.id] = [
      { task_id: running.id, attempt: 1, device_id: worker.id, note: "Running.", output: "1\n2\n3", at: 1_800_000_060_000 },
      { task_id: running.id, attempt: 1, device_id: worker.id, note: "Running.", output: "1\n2\n3\n4\n5", at: 1_800_000_065_000 },
    ];
    return { worker, ran, running };
  }

  /** An api that holds the task, with what the core keeps about its work. */
  function withTask(pick: "ran" | "running") {
    const scratch = fakeApi();
    const seed = seeded(scratch);
    const api = fakeApi([seed[pick]]);
    api.devices = scratch.devices;
    api.artifacts = scratch.artifacts;
    api.ledger = scratch.ledger;
    api.progress = scratch.progress;
    return api;
  }

  test("shows the files it brought back and every action it reported", async () => {
    const user = userEvent.setup();
    const api = withTask("ran");
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /report the kernel version/ }));
    const panel = within(screen.getByRole("dialog", { name: "Task" }));
    const files = await panel.findByRole("table", { name: "Files" });
    expect(within(files).getByText("report.txt")).toBeInTheDocument();
    expect(within(files).getByText("1.4 KB")).toBeInTheDocument();
    expect(within(files).getByText("a1b2c3d4a1b2")).toBeInTheDocument();
    const ledger = panel.getByRole("table", { name: "Actions on the phone" });
    expect(within(ledger).getByText("task.start")).toBeInTheDocument();
    expect(within(ledger).getByText("uname -a > report.txt")).toBeInTheDocument();
    expect(within(ledger).getByText("840 ms")).toBeInTheDocument();
  });

  test("names the phone that runs it and shows its newest output", async () => {
    const user = userEvent.setup();
    const api = withTask("running");
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /count to a thousand/ }));
    const panel = within(screen.getByRole("dialog", { name: "Task" }));
    expect(await panel.findByText("P3, a worker phone")).toBeInTheDocument();
    const output = await panel.findByLabelText("Output so far");
    expect(output).toHaveTextContent("5");
    expect(panel.getByText("No file has come back yet.")).toBeInTheDocument();
  });
});

describe("a worker phone on the devices page", () => {
  async function workerPanel(api: FakeApi) {
    render(<App api={api} pollMs={15} />);
    await userEvent.click(await screen.findByRole("link", { name: "Devices" }));
    await screen.findByRole("table", { name: "Devices" });
    await userEvent.click(screen.getByRole("button", { name: "P3" }));
    return within(screen.getByRole("dialog", { name: "Device" }));
  }

  test("shows its load in the list", async () => {
    const api = fakeApi();
    api.devices = [p3({ running: ["00000000-0000-4000-8000-000000000999"] }), device({ name: "N30" })];
    render(<App api={api} pollMs={15} />);
    await userEvent.click(await screen.findByRole("link", { name: "Devices" }));
    await screen.findByRole("table", { name: "Devices" });
    expect(screen.getByRole("columnheader", { name: "Tasks" })).toBeInTheDocument();
    const p3row = within(screen.getByRole("button", { name: "P3" }).closest("tr")!);
    expect(p3row.getByText("1 of 2")).toBeInTheDocument();
    const n30row = within(screen.getByRole("button", { name: "N30" }).closest("tr")!);
    expect(n30row.getByText("Takes none")).toBeInTheDocument();
  });

  test("shows its readings, what it can do and what it runs", async () => {
    const api = fakeApi();
    api.devices = [p3({ running: ["00000000-0000-4000-8000-000000000999"] })];
    const panel = await workerPanel(api);
    expect(panel.getByText("Light (1)")).toBeInTheDocument();
    expect(panel.getByText("5,000 MB")).toBeInTheDocument();
    expect(panel.getByText("1 of 2 free")).toBeInTheDocument();
    expect(panel.getByText("shell, termux")).toBeInTheDocument();
    expect(panel.getByText("00000000")).toBeInTheDocument();
    expect(panel.getByText(/In a file on the phone/)).toBeInTheDocument();
  });

  test("its power group is changed where it is shown: Enter keeps it, Escape leaves it", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.devices = [p3()];
    const panel = await workerPanel(api);
    await user.click(panel.getByRole("button", { name: /Power group: none/ }));
    const input = panel.getByRole("textbox", { name: "Power group" });
    expect(input).toHaveFocus();
    await user.type(input, "shelf-a{Enter}");
    await waitFor(() => expect(api.setPowerGroup).toHaveBeenCalledWith(api.devices[0]!.id, "shelf-a"));
    expect(await panel.findByRole("button", { name: /Power group: shelf-a/ })).toBeInTheDocument();

    await user.click(panel.getByRole("button", { name: /Power group: shelf-a/ }));
    await user.type(panel.getByRole("textbox", { name: "Power group" }), "-b{Escape}");
    expect(api.setPowerGroup).toHaveBeenCalledTimes(1);
    expect(panel.getByRole("button", { name: /Power group: shelf-a/ })).toHaveFocus();
  });

  test("leaving the power group field by Tab keeps what was typed, and saves it once", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.devices = [p3()];
    const panel = await workerPanel(api);
    await user.click(panel.getByRole("button", { name: /Power group: none/ }));
    await user.type(panel.getByRole("textbox", { name: "Power group" }), "shelf-c");
    await user.tab();
    await waitFor(() => expect(api.setPowerGroup).toHaveBeenCalledWith(api.devices[0]!.id, "shelf-c"));
    expect(await panel.findByRole("button", { name: /Power group: shelf-c/ })).toBeInTheDocument();
    expect(api.setPowerGroup).toHaveBeenCalledTimes(1);
  });

  test("a phone of the owner's has no power group and no load", async () => {
    const api = fakeApi();
    api.devices = [device({ name: "P3", tier: "personal", program: "bridge", online: true })];
    const panel = await workerPanel(api);
    expect(panel.queryByRole("button", { name: /Power group/ })).not.toBeInTheDocument();
    expect(panel.getByText("Takes no work")).toBeInTheDocument();
  });
});
