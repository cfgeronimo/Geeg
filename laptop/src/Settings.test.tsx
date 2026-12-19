import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { App } from "./App";
import { type FakeApi, auditEntry, fakeApi, providerKeys } from "./test/fakeApi";

// Gate 5 on the screen: the settings of agent runs, and the audit log.

beforeEach(() => {
  window.location.hash = "";
});

/** The app on its Settings page. */
async function settingsPage(api: FakeApi) {
  render(<App api={api} pollMs={15} />);
  await userEvent.click(await screen.findByRole("link", { name: "Settings" }));
  await screen.findByRole("heading", { name: "Settings", level: 2 });
  await screen.findByRole("table", { name: "Providers" });
}

/** The row of a table that holds a text. */
function row(table: string, text: string) {
  const cell = within(screen.getByRole("table", { name: table })).getByText(text);
  return within(cell.closest("tr")!);
}

describe("providers and their keys", () => {
  test("no field anywhere takes a key, and the clipboard button asks the core to take it", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await settingsPage(api);
    expect(document.querySelector('input[type="password"]')).toBeNull();
    for (const box of screen.queryAllByRole("textbox")) expect(box).not.toHaveAccessibleName(/key/i);
    const providers = screen.getByRole("table", { name: "Providers" });
    expect(within(providers).queryAllByRole("textbox")).toHaveLength(0);

    const anthropic = row("Providers", "Anthropic");
    expect(anthropic.getByText("api.anthropic.com")).toBeInTheDocument();
    expect(anthropic.getByText("None")).toBeInTheDocument();
    expect(row("Providers", "OpenAI").getByText("Not yet")).toBeInTheDocument();
    await user.click(anthropic.getByRole("button", { name: "Take the key from the clipboard for Anthropic" }));
    expect(api.keyFromClipboard).toHaveBeenCalledWith("anthropic");
    expect(await anthropic.findByText("Kept")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("The Anthropic key is kept. The clipboard is empty again.");
    expect(within(providers).queryAllByRole("textbox")).toHaveLength(0);
  });

  test("a key is taken from its environment variable only when that is set, and forgetting it asks first", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.keys = providerKeys({ anthropic: { env_present: true } });
    await settingsPage(api);
    expect(screen.queryByRole("button", { name: /Take it from OPENAI_API_KEY/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Forget the key/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Take it from ANTHROPIC_API_KEY for Anthropic" }));
    expect(api.keyFromEnv).toHaveBeenCalledWith("anthropic");

    await user.click(await screen.findByRole("button", { name: "Forget the key for Anthropic" }));
    const dialog = within(screen.getByRole("dialog", { name: "Forget the Anthropic key?" }));
    expect(dialog.getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(api.forgetKey).not.toHaveBeenCalled();
    await user.click(dialog.getByRole("button", { name: "Forget key" }));
    expect(api.forgetKey).toHaveBeenCalledWith("anthropic");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(row("Providers", "Anthropic").getByText("None")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Providers" })).toHaveFocus();
  });

  test("when the keys cannot be read, the providers say why and the rest of the page still works", async () => {
    const api = fakeApi();
    vi.mocked(api.providerKeys).mockRejectedValue({ code: "internal", message: "The key store cannot be opened." });
    vi.mocked(api.spendToday).mockRejectedValue({ code: "internal", message: "The spend cannot be read." });
    await settingsPage(api);
    expect(screen.getByRole("alert")).toHaveTextContent("The providers cannot be read. The key store cannot be opened.");
    expect(screen.getByRole("table", { name: "Models" })).toBeInTheDocument();
    expect(row("Spend and daily caps", "Anthropic").getAllByText("Not known")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Daily cap for Anthropic: $1.00. Change it" })).toBeInTheDocument();
  });

  test("a key the core refuses says why", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    vi.mocked(api.keyFromClipboard).mockRejectedValue({ code: "bad_request", message: "That does not look like a Anthropic key. Copy the whole key, then try again." });
    await settingsPage(api);
    await user.click(screen.getByRole("button", { name: "Take the key from the clipboard for Anthropic" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Copy the whole key, then try again.");
  });
});

describe("models, caps and limits", () => {
  test("a daily cap is changed where it is shown, in dollars, and kept in micro-dollars", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await settingsPage(api);
    await user.click(screen.getByRole("button", { name: "Daily cap for Anthropic: $1.00. Change it" }));
    const field = screen.getByRole("textbox", { name: "Daily cap for Anthropic" });
    expect(field).toHaveFocus();
    expect(field).toHaveValue("1.00");
    await user.clear(field);
    await user.type(field, "two dollars{Enter}");
    expect(screen.getByText("Write an amount in dollars, such as 2.50.")).toBeInTheDocument();
    expect(api.setAgentSettings).not.toHaveBeenCalled();

    await user.clear(field);
    await user.type(field, "2.50{Enter}");
    await waitFor(() => expect(api.setAgentSettings).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.setAgentSettings).mock.calls[0]![0].daily_caps.anthropic).toBe(2_500_000);
    expect(await screen.findByRole("button", { name: "Daily cap for Anthropic: $2.50. Change it" })).toHaveFocus();
  });

  test("a cap the owner never set shows the default, and Escape leaves it as it was", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await settingsPage(api);
    await user.click(screen.getByRole("button", { name: "Daily cap for OpenAI: $1.00 (default). Change it" }));
    await user.type(screen.getByRole("textbox", { name: "Daily cap for OpenAI" }), "5{Escape}");
    expect(api.setAgentSettings).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Daily cap for OpenAI: $1.00 (default). Change it" })).toHaveFocus();
  });

  test("a role shows its default until it is set, and goes back to it", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await settingsPage(api);
    const planner = row("Models", "Planner");
    expect(planner.getByText("claude-opus-5-5")).toBeInTheDocument();
    expect(planner.getByText("Default")).toBeInTheDocument();
    expect(planner.getByRole("combobox", { name: "Effort for the planner" })).toHaveValue("high");

    await user.selectOptions(planner.getByRole("combobox", { name: "Effort for the planner" }), "max");
    await waitFor(() => expect(api.setAgentSettings).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.setAgentSettings).mock.calls[0]![0].roles.planner).toEqual({
      provider: "anthropic",
      model: "claude-opus-5-5",
      effort: "max",
      max_tokens: 16_000,
    });
    expect(await planner.findByText("Default: claude-opus-5-5, high, 16,000 tokens")).toBeInTheDocument();

    await user.click(planner.getByRole("button", { name: "Use the default for the planner" }));
    await waitFor(() => expect(api.setAgentSettings).toHaveBeenCalledTimes(2));
    expect(vi.mocked(api.setAgentSettings).mock.calls[1]![0].roles.planner).toBeUndefined();
    expect(await planner.findByText("Default")).toBeInTheDocument();
  });

  test("runs at once and model calls per run are changed in place, and must be whole numbers", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await settingsPage(api);
    await user.click(screen.getByRole("button", { name: "Runs at once: 2. Change it" }));
    const field = screen.getByRole("textbox", { name: "Runs at once" });
    await user.clear(field);
    await user.type(field, "0");
    await user.tab();
    expect(screen.getByText("Write a whole number of runs, 1 or more.")).toBeInTheDocument();
    await user.clear(field);
    await user.type(field, "3{Enter}");
    await waitFor(() => expect(api.setAgentSettings).toHaveBeenCalledTimes(1));
    expect(vi.mocked(api.setAgentSettings).mock.calls[0]![0].max_runs).toBe(3);
    expect(await screen.findByRole("button", { name: "Runs at once: 3. Change it" })).toBeInTheDocument();
  });

  test("prices are shown, read only, with the date they were read and where from", async () => {
    await settingsPage(fakeApi());
    const prices = screen.getByRole("table", { name: "Prices" });
    const section = within(prices.closest("section")!);
    expect(section.getByText(/read on 2026-12-18 from/)).toBeInTheDocument();
    expect(section.getByText("https://platform.claude.com/docs/en/about-claude/pricing")).toBeInTheDocument();
    expect(section.queryAllByRole("textbox")).toHaveLength(0);
    expect(section.queryAllByRole("button")).toHaveLength(0);
    const opus = row("Prices", "claude-opus-5-5");
    expect(opus.getByText("$4.00")).toBeInTheDocument();
    expect(opus.getByText("$20.00")).toBeInTheDocument();
    expect(row("Prices", "claude-haiku-5-5").getByText(/Over 100,000 prompt tokens/)).toBeInTheDocument();
  });
});

describe("harness memory", () => {
  test("an entry is added, edited, and deleted only after a confirmation that names it", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await settingsPage(api);
    expect(screen.getByText("No entry yet.")).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "Add an entry" })[0]!);
    const dialog = within(screen.getByRole("dialog", { name: "New memory entry" }));
    expect(dialog.getByLabelText("Title")).toHaveFocus();
    await user.type(dialog.getByLabelText("Title"), "Summary style");
    await user.type(dialog.getByLabelText("What runs are told"), "Short lines, no tables.");
    await user.selectOptions(dialog.getByLabelText("Given to"), "task_class");
    await user.type(dialog.getByLabelText("Task class"), "reports");
    await user.click(dialog.getByRole("button", { name: "Add entry" }));
    await waitFor(() =>
      expect(api.putMemory).toHaveBeenCalledWith({ scope: "task_class", scope_key: "reports", title: "Summary style", body: "Short lines, no tables." }),
    );
    const memory = within(screen.getByRole("table", { name: "Harness memory" }));
    expect(await memory.findByText("Summary style")).toBeInTheDocument();
    expect(memory.getByText("Task class reports")).toBeInTheDocument();
    const id = api.memory[0]!.id;

    await user.click(memory.getByRole("button", { name: 'Edit the entry "Summary style"' }));
    const edit = within(screen.getByRole("dialog", { name: "Edit memory entry" }));
    expect(edit.getByLabelText("Title")).toHaveValue("Summary style");
    await user.clear(edit.getByLabelText("Title"));
    await user.type(edit.getByLabelText("Title"), "How to sum up");
    await user.click(edit.getByRole("button", { name: "Save entry" }));
    await waitFor(() => expect(api.putMemory).toHaveBeenLastCalledWith(expect.objectContaining({ id, title: "How to sum up" })));
    expect(await memory.findByText("How to sum up")).toBeInTheDocument();

    await user.click(memory.getByRole("button", { name: 'Delete the entry "How to sum up"' }));
    const confirm = within(screen.getByRole("dialog", { name: 'Delete the memory entry "How to sum up"?' }));
    expect(confirm.getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(api.deleteMemory).not.toHaveBeenCalled();
    await user.click(confirm.getByRole("button", { name: "Delete entry" }));
    expect(api.deleteMemory).toHaveBeenCalledWith(id);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText("No entry yet.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Harness memory" })).toHaveFocus();
  });

  test("an entry without a title is not sent", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await settingsPage(api);
    await user.click(screen.getAllByRole("button", { name: "Add an entry" })[0]!);
    const dialog = within(screen.getByRole("dialog", { name: "New memory entry" }));
    await user.type(dialog.getByLabelText("What runs are told"), "Short lines.");
    await user.click(dialog.getByRole("button", { name: "Add entry" }));
    expect(dialog.getByText("Write a title.")).toBeInTheDocument();
    expect(dialog.getByLabelText("Title")).toHaveFocus();
    expect(api.putMemory).not.toHaveBeenCalled();
  });
});

describe("the audit log", () => {
  test("is a table, newest first, that the search narrows by any text in a row", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.audit = [
      auditEntry({ seq: 3, action: "grant.withdraw", detail: { grant_id: "76000001" } }),
      auditEntry({ seq: 2, action: "provider.key", subject: "anthropic", detail: { action: "set from the clipboard" } }),
      auditEntry({ seq: 1, action: "task.create", subject: "00000000", detail: { goal: "sum up the reports" } }),
    ];
    render(<App api={api} />);
    await screen.findByRole("region", { name: "Queued" });
    await user.keyboard("{Control>}k{/Control}");
    await user.keyboard("show the audit log{Enter}");
    const table = await screen.findByRole("table", { name: "Audit log" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(4);
    expect(rows[1]).toHaveTextContent("grant.withdraw");
    expect(rows[3]).toHaveTextContent("task.create");

    await user.keyboard("/");
    const search = screen.getByRole("searchbox", { name: "Search the audit log" });
    expect(search).toHaveFocus();
    await user.keyboard("clipboard");
    expect(within(table).getAllByRole("row")).toHaveLength(2);
    expect(within(table).getByText("provider.key")).toBeInTheDocument();
    expect(screen.getByText("1 of 3 entries")).toBeInTheDocument();

    await user.clear(search);
    await user.type(search, "nothing like it");
    expect(screen.getByText(/No entry matches/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(within(table).getAllByRole("row")).toHaveLength(4);
  });

  test("says so when nothing is recorded yet", async () => {
    window.location.hash = "#/audit";
    render(<App api={fakeApi()} />);
    expect(await screen.findByText("Nothing is recorded yet.")).toBeInTheDocument();
  });
});
