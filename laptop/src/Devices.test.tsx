import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import { App } from "./App";
import { type FakeApi, approval, device, fakeApi, task } from "./test/fakeApi";

beforeEach(() => {
  window.location.hash = "";
});

/** The app on its Devices page, asking the core again every few milliseconds. */
async function devicesPage(api: FakeApi) {
  render(<App api={api} pollMs={15} />);
  await userEvent.click(await screen.findByRole("link", { name: "Devices" }));
  await screen.findByRole("heading", { name: "Devices", level: 2 });
  await screen.findByRole("table", { name: "Devices" });
}

function row(name: string) {
  const cell = screen.getByRole("button", { name });
  return within(cell.closest("tr")!);
}

const n30 = () => device({ name: "N30", online: true, battery_pct: 71, charging: true, network: "wifi", last_seen_at: 1_800_000_050_000 });

describe("the header", () => {
  test("moves between the tasks and the devices, and says which page is shown", async () => {
    render(<App api={fakeApi()} pollMs={15} />);
    const tasks = await screen.findByRole("link", { name: "Tasks" });
    expect(tasks).toHaveAttribute("aria-current", "page");
    await userEvent.click(screen.getByRole("link", { name: "Devices" }));
    expect(await screen.findByRole("heading", { name: "Devices", level: 2 })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Devices" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Tasks" })).not.toHaveAttribute("aria-current");
    await userEvent.click(screen.getByRole("link", { name: "Tasks" }));
    expect(await screen.findByRole("heading", { name: "Tasks", level: 2 })).toBeInTheDocument();
  });

  test("the palette goes to the devices and starts a pairing", async () => {
    render(<App api={fakeApi()} pollMs={15} />);
    await screen.findByRole("region", { name: "Queued" });
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.keyboard("show the devices{Enter}");
    expect(await screen.findByRole("heading", { name: "Devices", level: 2 })).toBeInTheDocument();
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.keyboard("pair{Enter}");
    expect(await screen.findByRole("heading", { name: "Pair a device", level: 2 })).toBeInTheDocument();
  });
});

describe("the devices page", () => {
  test("with no device keeps the table and says how to pair the first one", async () => {
    await devicesPage(fakeApi());
    for (const name of ["Name", "Status", "Kind", "Model", "Battery", "Last seen"]) {
      expect(screen.getByRole("columnheader", { name })).toBeInTheDocument();
    }
    expect(screen.getByText("No device is paired yet.")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Pair a device" }).length).toBeGreaterThan(0);
    expect(screen.getByText("0 devices")).toBeInTheDocument();
  });

  test("lists each device with its status, its kind and what its last heartbeat said", async () => {
    const api = fakeApi();
    api.devices = [n30(), device({ name: "P3", tier: "worker", program: "worker", model: "Pixel 2 XL" }), device({ name: "Old phone", unpaired: true, tier: "untrusted" })];
    await devicesPage(api);
    expect(row("N30").getByText("Online")).toBeInTheDocument();
    expect(row("N30").getByText("Your phone")).toBeInTheDocument();
    expect(row("N30").getByText("71%, charging")).toBeInTheDocument();
    expect(row("P3").getByText("Offline")).toBeInTheDocument();
    expect(row("P3").getByText("Worker")).toBeInTheDocument();
    expect(row("P3").getByText("Pixel 2 XL")).toBeInTheDocument();
    expect(row("Old phone").getByText("Unpaired")).toBeInTheDocument();
    expect(screen.getByText("1–3 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
  });

  test("the search narrows the list by name or model, and / goes to it", async () => {
    const api = fakeApi();
    api.devices = [n30(), device({ name: "P3", model: "Pixel 2 XL" })];
    await devicesPage(api);
    await userEvent.keyboard("/");
    const search = screen.getByRole("searchbox", { name: "Search devices" });
    expect(search).toHaveFocus();
    await userEvent.keyboard("pixel");
    expect(screen.queryByRole("button", { name: "N30" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "P3" })).toBeInTheDocument();
    await userEvent.clear(search);
    await userEvent.type(search, "nothing like it");
    expect(screen.getByText(/No device matches/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByRole("button", { name: "N30" })).toBeInTheDocument();
  });

  test("says where phones can reach the laptop", async () => {
    await devicesPage(fakeApi());
    expect(screen.getByText(/192\.168\.1\.5:47611/)).toBeInTheDocument();
  });

  test("says that only this laptop can connect before the first pairing", async () => {
    const api = fakeApi();
    api.listener = { ...api.listener, on_network: false, addresses: ["127.0.0.1"] };
    await devicesPage(api);
    expect(screen.getByText(/Phones cannot reach this laptop yet/)).toBeInTheDocument();
  });

  test("says so when a setting holds the listener on the laptop's own address", async () => {
    const api = fakeApi();
    api.listener = { ...api.listener, on_network: false, held: true, addresses: ["127.0.0.1"] };
    await devicesPage(api);
    expect(screen.getByText(/held on its own address/)).toBeInTheDocument();
    expect(screen.queryByText(/opens to the network/)).not.toBeInTheDocument();
  });

  test("says why phones cannot connect when the listener is not running", async () => {
    const api = fakeApi();
    api.listener = { running: false, on_network: false, held: false, port: 47611, addresses: [], fingerprint: null, problem: "Port 47611 is in use by another program. Phones cannot connect until it is free." };
    await devicesPage(api);
    expect(screen.getByRole("alert")).toHaveTextContent("Port 47611 is in use by another program.");
  });

  test("shows a device that comes online without being asked", async () => {
    const api = fakeApi();
    api.devices = [device({ name: "N30" })];
    await devicesPage(api);
    expect(row("N30").getByText("Offline")).toBeInTheDocument();
    api.devices = [{ ...api.devices[0]!, online: true, battery_pct: 40, charging: false }];
    await waitFor(() => expect(row("N30").getByText("Online")).toBeInTheDocument());
    expect(row("N30").getByText("40%")).toBeInTheDocument();
  });

  test("opens a device to show what it reported", async () => {
    const api = fakeApi();
    api.devices = [n30()];
    await devicesPage(api);
    await userEvent.click(screen.getByRole("button", { name: "N30" }));
    const panel = within(screen.getByRole("dialog", { name: "Device" }));
    expect(panel.getByText("CPH2513")).toBeInTheDocument();
    expect(panel.getByText("Android 14")).toBeInTheDocument();
    expect(panel.getByText(/In the phone's keystore/)).toBeInTheDocument();
    expect(panel.getByText(api.devices[0]!.id)).toBeInTheDocument();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("unpairs a device only after a confirmation that names it", async () => {
    const api = fakeApi();
    api.devices = [n30()];
    await devicesPage(api);
    await userEvent.click(screen.getByRole("button", { name: "N30" }));
    await userEvent.click(within(screen.getByRole("dialog", { name: "Device" })).getByRole("button", { name: "Unpair device" }));

    const dialogs = screen.getAllByRole("dialog");
    expect(dialogs).toHaveLength(1);
    const confirm = within(dialogs[0]!);
    expect(confirm.getByRole("heading", { name: 'Unpair device "N30"?' })).toBeInTheDocument();
    expect(confirm.getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(api.unpairDevice).not.toHaveBeenCalled();

    await userEvent.click(confirm.getByRole("button", { name: "Unpair device" }));
    expect(api.unpairDevice).toHaveBeenCalledWith(api.devices[0]!.id);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(row("N30").getByText("Unpaired")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("N30 is unpaired.");
  });

  test("Escape in the confirmation unpairs nothing", async () => {
    const api = fakeApi();
    api.devices = [n30()];
    await devicesPage(api);
    await userEvent.click(screen.getByRole("button", { name: "N30" }));
    await userEvent.click(screen.getByRole("button", { name: "Unpair device" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.unpairDevice).not.toHaveBeenCalled();
    expect(row("N30").getByText("Online")).toBeInTheDocument();
  });

  test("a device that is already unpaired offers no unpairing", async () => {
    const api = fakeApi();
    api.devices = [device({ name: "Old phone", unpaired: true, tier: "untrusted" })];
    await devicesPage(api);
    await userEvent.click(screen.getByRole("button", { name: "Old phone" }));
    const panel = within(screen.getByRole("dialog", { name: "Device" }));
    expect(panel.queryByRole("button", { name: "Unpair device" })).not.toBeInTheDocument();
    expect(panel.getByText(/Pair it again with a new code/)).toBeInTheDocument();
  });

  test("offers to go on with a pairing that is open", async () => {
    const api = fakeApi();
    await api.openPairing("personal");
    await devicesPage(api);
    await userEvent.click(await screen.findByRole("button", { name: "Continue pairing" }));
    expect(await screen.findByRole("heading", { name: "Pair a device", level: 2 })).toBeInTheDocument();
    expect(screen.getByText("K7M2 QX9D")).toBeInTheDocument();
  });

  test("says so when the devices cannot be read", async () => {
    const api = fakeApi();
    api.listDevices = async () => {
      throw { code: "stopped", message: "Geeg Harness stopped taking work after an error." };
    };
    render(<App api={api} pollMs={15} />);
    await userEvent.click(await screen.findByRole("link", { name: "Devices" }));
    expect(await screen.findByText("The devices cannot be shown.")).toBeInTheDocument();
    expect(screen.getByText(/stopped taking work/)).toBeInTheDocument();
  });
});

describe("pairing a device", () => {
  async function pairPage(api: FakeApi) {
    await devicesPage(api);
    await userEvent.click(screen.getAllByRole("button", { name: "Pair a device" })[0]!);
    await screen.findByRole("heading", { name: "Pair a device", level: 2 });
  }

  function currentStep() {
    return screen.getByRole("list", { name: "Steps" }).querySelector('[aria-current="step"]')?.textContent ?? "";
  }

  test("starts with what the device is, and then shows a code and where to connect", async () => {
    const api = fakeApi();
    await pairPage(api);
    expect(currentStep()).toMatch(/Choose/);
    expect(screen.getByRole("radio", { name: /My own phone/ })).toBeChecked();
    expect(api.openPairing).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    expect(api.openPairing).toHaveBeenCalledWith("personal");
    expect(await screen.findByText("K7M2 QX9D")).toBeInTheDocument();
    expect(screen.getByText("192.168.1.5:47611")).toBeInTheDocument();
    expect(screen.getByText(/Valid for/)).toBeInTheDocument();
    expect(currentStep()).toMatch(/Type the code/);
  });

  test("a worker phone is paired as a worker", async () => {
    const api = fakeApi();
    await pairPage(api);
    await userEvent.click(screen.getByRole("radio", { name: /A worker phone/ }));
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    expect(api.openPairing).toHaveBeenCalledWith("worker");
  });

  test("shows the six digits to compare once the phone has answered, and confirms them", async () => {
    const api = fakeApi();
    await pairPage(api);
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    api.pairing = { ...api.pairing!, stage: "compare", check_string: "022314", device_id: "5a".repeat(16), device_name: "N30", device_model: "CPH2513" };

    expect(await screen.findByText("022 314")).toBeInTheDocument();
    expect(screen.getByText(/N30 \(CPH2513\)/)).toBeInTheDocument();
    expect(currentStep()).toMatch(/Compare/);
    expect(screen.queryByText("K7M2 QX9D")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "They match" }));
    expect(api.confirmPairing).toHaveBeenCalled();
    expect(await screen.findByText(/Now confirm on the phone/)).toBeInTheDocument();
    expect(currentStep()).toMatch(/Confirm on the phone/);
  });

  test("says when the device is paired", async () => {
    const api = fakeApi();
    await pairPage(api);
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    const id = "5a".repeat(16);
    api.pairing = { ...api.pairing!, stage: "compare", check_string: "022314", device_id: id, device_name: "N30", device_model: "CPH2513" };
    await userEvent.click(await screen.findByRole("button", { name: "They match" }));
    // The phone confirmed too: the pairing is finished and the device is stored.
    api.devices = [device({ id, name: "N30", paired_at: Date.now() })];
    api.pairing = null;

    expect(await screen.findByText("N30 is paired.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Show devices" }));
    expect(await screen.findByRole("table", { name: "Devices" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "N30" })).toBeInTheDocument();
  });

  test("numbers that do not match end the pairing", async () => {
    const api = fakeApi();
    await pairPage(api);
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    api.pairing = { ...api.pairing!, stage: "compare", check_string: "022314", device_id: "5a".repeat(16), device_name: "N30", device_model: "CPH2513" };
    await userEvent.click(await screen.findByRole("button", { name: "They do not match" }));
    expect(api.cancelPairing).toHaveBeenCalled();
    expect(await screen.findByText(/The pairing ended and no device was paired/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start again" }));
    expect(currentStep()).toMatch(/Choose/);
  });

  test("says when the pairing ended by itself", async () => {
    const api = fakeApi();
    await pairPage(api);
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    // The five minutes ran out, or the phone said no.
    api.pairing = null;
    expect(await screen.findByText(/The pairing ended and no device was paired/)).toBeInTheDocument();
  });

  test("canceling before a phone answered goes back to the devices", async () => {
    const api = fakeApi();
    await pairPage(api);
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    await userEvent.click(screen.getByRole("button", { name: "Cancel pairing" }));
    expect(api.cancelPairing).toHaveBeenCalled();
    expect(await screen.findByRole("table", { name: "Devices" })).toBeInTheDocument();
  });

  test("shows why phones cannot connect, beside the code", async () => {
    const api = fakeApi();
    api.listener = { running: false, on_network: false, held: false, port: 47611, addresses: [], fingerprint: null, problem: "Port 47611 is in use by another program." };
    await pairPage(api);
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    expect(screen.getByRole("alert")).toHaveTextContent("Port 47611 is in use by another program.");
  });

  test("a refused pairing says why and stays on the first step", async () => {
    const api = fakeApi();
    await pairPage(api);
    api.openPairing = async () => {
      throw { code: "stopped", message: "Geeg Harness stopped taking work after an error." };
    };
    await userEvent.click(screen.getByRole("button", { name: "Show code" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/stopped taking work/);
    expect(currentStep()).toMatch(/Choose/);
  });
});

describe("what the review found", () => {
  test("a phone that was paired before is not called paired when a new pairing of it fails", async () => {
    const api = fakeApi();
    const id = "5a".repeat(16);
    // The phone is already paired, from last week.
    api.devices = [device({ id, name: "N30", paired_at: 1_000 })];
    await devicesPage(api);
    await userEvent.click(screen.getAllByRole("button", { name: "Pair a device" })[0]!);
    await userEvent.click(await screen.findByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    api.pairing = { ...api.pairing!, stage: "compare", check_string: "022314", device_id: id, device_name: "N30", device_model: "CPH2513" };
    await screen.findByText("022 314");
    // The owner typed a wrong code on the phone: the pairing ends, and the old pairing stays.
    api.pairing = null;
    expect(await screen.findByText(/The pairing ended and no device was paired/)).toBeInTheDocument();
    expect(screen.queryByText("N30 is paired.")).not.toBeInTheDocument();
  });

  test("the palette's search command reaches the search field from another page", async () => {
    await devicesPage(fakeApi());
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.keyboard("search tasks{Enter}");
    expect(await screen.findByRole("heading", { name: "Tasks", level: 2 })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("searchbox", { name: "Search tasks" })).toHaveFocus());
  });

  test("an answer that came too late says what was decided instead", async () => {
    const waiting = task({ goal: "tidy the logs", state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.approvals = [approval(waiting.id)];
    render(<App api={api} pollMs={15} />);
    await userEvent.click(await screen.findByRole("button", { name: /tidy the logs/ }));
    const panel = within(screen.getByRole("dialog", { name: "Task" }));
    await panel.findByRole("button", { name: "Approve once" });
    // The owner's phone denies it a moment before the click on the laptop.
    api.approvals = [{ ...api.approvals[0]!, state: "denied", scope: "once", answered_by: "n30", resolved_at: 5 }];
    await userEvent.click(panel.getByRole("button", { name: "Approve once" }));
    expect(await panel.findByText("This request was already denied on the phone. Your answer changed nothing.")).toBeInTheDocument();
  });

  test("what a phone says about its own key is shown as its word", async () => {
    const api = fakeApi();
    api.devices = [n30()];
    await devicesPage(api);
    await userEvent.click(screen.getByRole("button", { name: "N30" }));
    const panel = within(screen.getByRole("dialog", { name: "Device" }));
    expect(panel.getByText("The phone says its key is kept")).toBeInTheDocument();
  });

  test("the steps say which are done, and a new step is announced", async () => {
    const api = fakeApi();
    await devicesPage(api);
    await userEvent.click(screen.getAllByRole("button", { name: "Pair a device" })[0]!);
    await userEvent.click(await screen.findByRole("button", { name: "Show code" }));
    await screen.findByText("K7M2 QX9D");
    const steps = within(screen.getByRole("list", { name: "Steps" })).getAllByRole("listitem");
    expect(steps[0]).toHaveTextContent(/Choose what the device is.*done/);
    expect(steps[1]).not.toHaveTextContent(/done/);
    expect(screen.getByText("K7M2 QX9D").closest("[aria-live]")).toHaveAttribute("aria-live", "polite");
  });
});

describe("an approval in the task panel", () => {
  async function panelOf(api: FakeApi, goal: string) {
    render(<App api={api} pollMs={15} />);
    await userEvent.click(await screen.findByRole("button", { name: new RegExp(goal) }));
    return within(screen.getByRole("dialog", { name: "Task" }));
  }

  test("shows what wants to run and lets the owner approve it", async () => {
    const waiting = task({ goal: "tidy the logs", state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.approvals = [approval(waiting.id)];
    const panel = await panelOf(api, "tidy the logs");
    expect(await panel.findByText("This task asks to run a tool that changes things.")).toBeInTheDocument();
    expect(panel.getByText("shell")).toBeInTheDocument();
    expect(panel.getByText(/git status/)).toBeInTheDocument();
    expect(panel.getByText("The command names a path outside the workspace.")).toBeInTheDocument();

    await userEvent.click(panel.getByRole("button", { name: "Approve once" }));
    expect(api.answerApproval).toHaveBeenCalledWith(api.approvals[0]!.id, "approve");
    await waitFor(() => expect(panel.getByText("Running")).toBeInTheDocument());
    expect(panel.queryByRole("button", { name: "Approve once" })).not.toBeInTheDocument();
  });

  test("lets the owner deny it", async () => {
    const waiting = task({ goal: "tidy the logs", state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.approvals = [approval(waiting.id)];
    const panel = await panelOf(api, "tidy the logs");
    await userEvent.click(await panel.findByRole("button", { name: "Deny" }));
    expect(api.answerApproval).toHaveBeenCalledWith(api.approvals[0]!.id, "deny");
    await waitFor(() => expect(panel.getByText("Failed")).toBeInTheDocument());
  });

  test("says so when the answer could not be given", async () => {
    const waiting = task({ goal: "tidy the logs", state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.approvals = [approval(waiting.id)];
    const panel = await panelOf(api, "tidy the logs");
    api.answerApproval = async () => {
      throw { code: "stopped", message: "Geeg Harness stopped taking work after an error." };
    };
    await userEvent.click(await panel.findByRole("button", { name: "Approve once" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(/stopped taking work/);
  });

  test("a task says where it came from", async () => {
    const fromPhone = task({ goal: "sent from the phone", origin: "n30", origin_device_id: "5a".repeat(16) });
    const api = fakeApi([fromPhone, task({ goal: "typed here" })]);
    api.devices = [device({ id: "5a".repeat(16), name: "N30" })];
    const panel = await panelOf(api, "sent from the phone");
    expect(await panel.findByText("N30, the owner's phone")).toBeInTheDocument();
  });
});
