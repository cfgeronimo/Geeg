import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { App } from "./App";
import { approval, fakeApi, memoryEntry, run, task, toolCall } from "./test/fakeApi";
import type { TaskView, Usage } from "./types";

// Gate 5 on the screen: agent tasks, their runs, and answers that reach past one call.

beforeEach(() => {
  window.location.hash = "";
});

async function ready() {
  await screen.findByRole("region", { name: "Queued" });
}

const usage: Usage = { input_tokens: 1_200, output_tokens: 300, cache_read_tokens: 0, cache_write_tokens: 0 };

function agentTask(overrides: Partial<TaskView> = {}) {
  return task({ goal: "sum up the reports", kind: "agent", task_class: "reports", state: "running", ...overrides });
}

/** The run section of the open task panel. */
async function runOf(goal: RegExp) {
  await userEvent.click(await screen.findByRole("button", { name: goal }));
  const panel = within(screen.getByRole("dialog", { name: "Task" }));
  return within(await panel.findByRole("region", { name: "Agent run" }));
}

describe("a new agent task", () => {
  test("is sent as kind agent, with a goal, its class, its budget and its most model calls, and nothing to run", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.keyboard("n");
    const dialog = within(screen.getByRole("dialog", { name: "New task" }));
    await user.click(dialog.getByRole("radio", { name: "An agent task" }));
    expect(dialog.queryByLabelText("Command")).not.toBeInTheDocument();
    expect(dialog.queryByLabelText("Files to bring back")).not.toBeInTheDocument();
    await user.type(dialog.getByLabelText("Goal"), "sum up this week's reports");
    await user.type(dialog.getByLabelText("Task class"), "reports");
    await user.type(dialog.getByLabelText("Budget in US dollars"), "2.50");
    await user.type(dialog.getByLabelText("Most model calls"), "12");
    await user.click(dialog.getByRole("button", { name: "Create task" }));
    await waitFor(() => expect(api.created).toHaveLength(1));
    expect(api.created[0]).toEqual({
      goal: "sum up this week's reports",
      idempotency_key: expect.any(String),
      kind: "agent",
      task_class: "reports",
      budget_usd: 2.5,
      max_turns: 12,
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  test("leaves out what the owner left empty", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.keyboard("n");
    const dialog = within(screen.getByRole("dialog", { name: "New task" }));
    await user.click(dialog.getByRole("radio", { name: "An agent task" }));
    await user.type(dialog.getByLabelText("Goal"), "tidy my notes{Enter}");
    await waitFor(() => expect(api.created).toHaveLength(1));
    expect(api.created[0]).toEqual({ goal: "tidy my notes", idempotency_key: expect.any(String), kind: "agent" });
  });

  test("the kind is chosen by keyboard, and a wrong field says so when the owner leaves it", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.keyboard("n");
    const dialog = within(screen.getByRole("dialog", { name: "New task" }));
    expect(dialog.getByLabelText("Goal")).toHaveFocus();
    await user.keyboard("{Shift>}{Tab}{/Shift}");
    expect(dialog.getByRole("radio", { name: "A command for a device" })).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(dialog.getByRole("radio", { name: "An agent task" })).toBeChecked();
    expect(dialog.getByLabelText("Task class")).toBeInTheDocument();

    await user.type(dialog.getByLabelText("Goal"), "tidy my notes");
    await user.type(dialog.getByLabelText("Task class"), "my notes");
    await user.tab();
    expect(dialog.getByText(/A task class is up to 64 letters/)).toBeInTheDocument();
    expect(dialog.getByLabelText("Task class")).toHaveAttribute("aria-invalid", "true");
    await user.type(dialog.getByLabelText("Budget in US dollars"), "lots");
    await user.tab();
    expect(dialog.getByText("Write an amount in dollars above zero, such as 2.50.")).toBeInTheDocument();

    await user.click(dialog.getByRole("button", { name: "Create task" }));
    expect(api.createTask).not.toHaveBeenCalled();
    expect(dialog.getByLabelText("Task class")).toHaveFocus();
    // The message goes as soon as the field changes.
    await user.clear(dialog.getByLabelText("Task class"));
    expect(dialog.queryByText(/A task class is up to 64 letters/)).not.toBeInTheDocument();
  });
});

describe("the run of an agent task", () => {
  test("shows its model, what it cost, the todo list, every tool call, the steps and the memory it was given", async () => {
    const done = agentTask({ state: "succeeded" });
    const api = fakeApi([done]);
    api.runs[done.id] = run(done.id, {
      status: { state: "done", summary: "Three reports, summed up in summary.md." },
      turns: 3,
      max_turns: 40,
      input_tokens: 12_345,
      output_tokens: 2_345,
      cost_micros: 123_400,
      budget_micros: 2_000_000,
      ended_at: 1_800_000_090_000,
      todo: [
        { text: "List the reports", done: true },
        { text: "Write the summary", done: false },
      ],
      tool_calls: [
        toolCall({
          tool: "shell_run",
          class: "side_effect",
          state: "done",
          arguments: { command: "ls reports" },
          warnings: ["The command names a path outside the workspace."],
          result: "monday.txt\ntuesday.txt",
        }),
        toolCall({ tool: "memory_search", class: "read_only", state: "failed", arguments: { query: "summary style" }, result: "The memory could not be read.", is_error: true }),
      ],
      steps: [
        { step: 1, at: 1_800_000_000_500, kind: "plan", body: { model: "claude-opus-5-5", default: true, todo: [{ text: "List the reports", done: false }], usage } },
        {
          step: 2,
          at: 1_800_000_001_000,
          kind: "model",
          body: {
            turn: 1,
            model: "claude-sonnet-5-5",
            text: "I will list the reports first.",
            thinking: [],
            tool_calls: [{ id: "toolu_1", name: "shell_run", input: { command: "ls reports" } }],
            stop: { kind: "tool_use" },
            usage,
          },
        },
        { step: 3, at: 1_800_000_002_000, kind: "tool", body: { call_id: "toolu_1", tool: "shell_run", is_error: false, result: "monday.txt" } },
        { step: 4, at: 1_800_000_003_000, kind: "compaction", body: { model: "claude-haiku-5-5", default: true, replaced_messages: 12, summary: "The reports were listed.", usage } },
        { step: 5, at: 1_800_000_004_000, kind: "end", body: { status: { state: "done", summary: "Three reports." } } },
      ],
      memory: [memoryEntry({ title: "Summary style", body: "Short lines, no tables.", scope: "task_class", scope_key: "reports" })],
    });
    render(<App api={api} />);
    await ready();
    const view = await runOf(/sum up the reports/);
    await view.findByRole("list", { name: "Todo" });

    const fact = (name: string) => view.getByText(name, { selector: "dt" }).nextElementSibling;
    expect(fact("Model")).toHaveTextContent("claude-sonnet-5-5 (default), Anthropic");
    expect(fact("Effort")).toHaveTextContent("Medium");
    expect(fact("Model calls")).toHaveTextContent("3 of 40");
    expect(fact("Tokens")).toHaveTextContent("12,345 in, 2,345 out");
    expect(fact("Cost")).toHaveTextContent("$0.1234 of $2.00");
    expect(view.getByText("Three reports, summed up in summary.md.")).toBeInTheDocument();

    const todo = within(view.getByRole("list", { name: "Todo" })).getAllByRole("listitem");
    expect(todo).toHaveLength(2);
    expect(todo[0]).toHaveTextContent("Done: List the reports");
    expect(todo[1]).toHaveTextContent("To do: Write the summary");

    const calls = [...view.getByRole("list", { name: "Tool calls" }).children] as HTMLElement[];
    expect(calls).toHaveLength(2);
    const shell = within(calls[0]!);
    expect(shell.getByText("shell_run")).toBeInTheDocument();
    expect(shell.getByText("Changes things")).toBeInTheDocument();
    expect(shell.getByText("Done")).toBeInTheDocument();
    expect(shell.getByText(/"command": "ls reports"/)).toBeInTheDocument();
    expect(shell.getByText("The command names a path outside the workspace.")).toBeInTheDocument();
    expect(shell.getByText(/monday\.txt/)).toBeInTheDocument();
    const search = within(calls[1]!);
    expect(search.getByText("Reads only")).toBeInTheDocument();
    expect(search.getByText("Failed")).toBeInTheDocument();
    expect(search.getByText("Error")).toBeInTheDocument();
    expect(search.getByText("The memory could not be read.")).toBeInTheDocument();

    const steps = within(view.getByRole("list", { name: "Steps" }));
    expect(steps.getByText("Plan")).toBeInTheDocument();
    expect(steps.getByText("I will list the reports first.")).toBeInTheDocument();
    expect(steps.getByText("The reports were listed.")).toBeInTheDocument();
    expect(steps.getByText(/It replaced 12 messages/)).toBeInTheDocument();

    const memory = within(view.getByRole("list", { name: "Memory it was given" }));
    expect(memory.getByText("Summary style")).toBeInTheDocument();
    expect(memory.getByText("Task class reports")).toBeInTheDocument();
  });

  test("a failed run says why", async () => {
    const failed = agentTask({ state: "failed" });
    const api = fakeApi([failed]);
    api.runs[failed.id] = run(failed.id, {
      status: { state: "failed", code: "budget_exceeded", message: "The owner did not allow spending past the cap.", retryable: false },
      ended_at: 1_800_000_100_000,
    });
    render(<App api={api} />);
    await ready();
    const view = await runOf(/sum up the reports/);
    expect(await view.findByText("The run failed: The owner did not allow spending past the cap.")).toBeInTheDocument();
    expect(view.getByText("budget_exceeded")).toBeInTheDocument();
    expect(view.getByText("Failed")).toBeInTheDocument();
  });

  test("while the run goes on, the panel shows the reply as it arrives, asking again on its own", async () => {
    const going = agentTask();
    const api = fakeApi([going]);
    api.runs[going.id] = run(going.id, { live_text: "Reading monday.txt" });
    render(<App api={api} pollMs={15} />);
    await ready();
    const view = await runOf(/sum up the reports/);
    expect(await view.findByText("Reading monday.txt")).toBeInTheDocument();
    expect(view.getByText("Running")).toBeInTheDocument();
    api.runs[going.id] = { ...api.runs[going.id]!, live_text: "Reading monday.txt and tuesday.txt", turns: 2 };
    expect(await view.findByText("Reading monday.txt and tuesday.txt")).toBeInTheDocument();
    expect(vi.mocked(api.getRun).mock.calls.length).toBeGreaterThan(1);
  });

  test("before the run starts, the panel says so", async () => {
    const queued = agentTask({ state: "queued" });
    render(<App api={fakeApi([queued])} />);
    await ready();
    const view = await runOf(/sum up the reports/);
    expect(await view.findByText("The run has not started yet.")).toBeInTheDocument();
  });
});

describe("answers that reach past one call", () => {
  test("in the task panel, an agent task's request can be approved for its whole task class", async () => {
    const user = userEvent.setup();
    const waiting = agentTask({ state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.approvals = [approval(waiting.id, { tool: "shell_run", arguments: { command: "rm draft.md" } })];
    api.runs[waiting.id] = run(waiting.id, { tool_calls: [toolCall({ state: "asked", arguments: { command: "rm draft.md" } })] });
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /sum up the reports/ }));
    const card = within(await screen.findByRole("region", { name: "Approval request" }));
    expect(card.getByRole("button", { name: "Approve once" })).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Approve for this run" })).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Deny" })).toBeInTheDocument();
    expect(card.getByText(/every run of class reports may run it without asking/)).toBeInTheDocument();

    await user.click(card.getByRole("button", { name: "Approve for this task class" }));
    expect(api.answerApproval).toHaveBeenCalledWith(api.approvals[0]!.id, "approve", "task_class");
    expect(api.grants).toEqual([expect.objectContaining({ tool: "shell_run", scope: "task_class", scope_key: "reports" })]);
    const panel = within(screen.getByRole("dialog", { name: "Task" }));
    expect(await panel.findByText(/Approved shell_run for task class reports/)).toBeInTheDocument();
  });

  test("a device's request is answered once or denied: a grant covers only an agent's tool calls", async () => {
    const waiting = task({ goal: "tidy the logs", state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.approvals = [approval(waiting.id)];
    render(<App api={api} />);
    await ready();
    await userEvent.click(screen.getByRole("button", { name: /tidy the logs/ }));
    const card = within(await screen.findByRole("region", { name: "Approval request" }));
    expect(card.getByRole("button", { name: "Approve once" })).toBeInTheDocument();
    expect(card.queryByRole("button", { name: "Approve for this run" })).not.toBeInTheDocument();
    expect(card.queryByRole("button", { name: "Approve for this task class" })).not.toBeInTheDocument();
  });

  test("the queue shows each request with its task, and an answer for the run sends that scope", async () => {
    const user = userEvent.setup();
    const waiting = agentTask({ state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.runs[waiting.id] = run(waiting.id);
    api.approvals = [approval(waiting.id, { tool: "shell_run", arguments: { command: "rm draft.md" }, warnings: ["It deletes a file."] })];
    render(<App api={api} pollMs={15} />);
    await ready();
    expect(screen.getByRole("link", { name: /Approvals/ })).toHaveTextContent("1 waiting");
    await user.keyboard("{Control>}k{/Control}");
    await user.keyboard("show the approvals{Enter}");
    expect(await screen.findByRole("heading", { name: "Approvals", level: 2 })).toBeInTheDocument();

    const request = within(await screen.findByRole("region", { name: "shell_run: sum up the reports" }));
    expect(request.getByText("This task asks to run a tool that changes things.")).toBeInTheDocument();
    expect(request.getByText("Changes things")).toBeInTheDocument();
    expect(request.getByText(/rm draft\.md/)).toBeInTheDocument();
    expect(request.getByText("It deletes a file.")).toBeInTheDocument();
    expect(request.getByRole("button", { name: "sum up the reports" })).toBeInTheDocument();
    expect(request.getByText("reports")).toBeInTheDocument();
    expect(request.getByText(/After that it counts as denied/)).toBeInTheDocument();

    await user.click(request.getByRole("button", { name: "Approve for this run" }));
    expect(api.answerApproval).toHaveBeenCalledWith(api.approvals[0]!.id, "approve", "session");
    expect(await screen.findByText(/Approved shell_run for this run/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "shell_run: sum up the reports" })).not.toBeInTheDocument();
    expect(screen.getByText("No request waits for an answer.")).toBeInTheDocument();
    // The keyboard starts again at the top of the queue, never on another request's Approve.
    expect(screen.getByRole("heading", { name: "Approvals", level: 2 })).toHaveFocus();
  });

  test("a request to spend past a cap is worded as such, with the amounts", async () => {
    const waiting = agentTask({ state: "needs_approval" });
    const api = fakeApi([waiting]);
    api.approvals = [
      approval(waiting.id, {
        tool: "spend_anthropic",
        arguments: {
          provider: "anthropic",
          model: "claude-sonnet-5-5",
          role: "agent",
          estimate_micros: 420_000,
          spent_today_micros: 980_000,
          daily_cap_micros: 1_000_000,
          run_cost_micros: 300_000,
          budget_micros: null,
        },
        warnings: ["It may pass the daily cap of $1.000000 for Anthropic: $0.980000 spent today, this call up to $0.420000."],
      }),
    ];
    window.location.hash = "#/approvals";
    render(<App api={api} pollMs={15} />);
    const request = within(await screen.findByRole("region", { name: "Spending past a cap: sum up the reports" }));
    expect(request.getByText("This task asks to spend past a cap.")).toBeInTheDocument();
    expect(request.getByText("May cost up to $0.42")).toBeInTheDocument();
    expect(request.getByText("Today on Anthropic")).toBeInTheDocument();
    expect(request.getByText("$0.98 spent of the $1.00 daily cap")).toBeInTheDocument();
    expect(request.getByText("$0.30 spent, with no budget")).toBeInTheDocument();
    expect(request.getByText(/It may pass the daily cap/)).toBeInTheDocument();
    expect(request.queryByText("spend_anthropic")).not.toBeInTheDocument();
  });

  test("the queue says so when nothing waits", async () => {
    window.location.hash = "#/approvals";
    render(<App api={fakeApi()} pollMs={15} />);
    expect(await screen.findByText("No request waits for an answer.")).toBeInTheDocument();
  });
});

test("the palette reaches the approvals, the tools, the audit log and the settings", async () => {
  render(<App api={fakeApi()} pollMs={15} />);
  await ready();
  for (const [command, heading] of [
    ["Show the approvals", "Approvals"],
    ["Show the tools", "Tools"],
    ["Show the audit log", "Audit log"],
    ["Show the settings", "Settings"],
  ] as const) {
    await userEvent.keyboard("{Control>}k{/Control}");
    await userEvent.keyboard(`${command}{Enter}`);
    expect(await screen.findByRole("heading", { name: heading, level: 2 })).toBeInTheDocument();
  }
});
