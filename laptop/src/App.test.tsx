import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { App } from "./App";
import { fakeApi, task } from "./test/fakeApi";
import { STATES } from "./types";

const LABELS = ["Created", "Queued", "Assigned", "Running", "Blocked", "Needs approval", "Succeeded", "Failed", "Canceled", "Expired"];

async function ready() {
  await screen.findByRole("region", { name: "Queued" });
}

function column(name: string) {
  return within(screen.getByRole("region", { name }));
}

describe("the shell", () => {
  test("shows the application name", async () => {
    render(<App api={fakeApi()} />);
    expect(screen.getByRole("heading", { name: "Geeg Harness", level: 1 })).toBeInTheDocument();
    await ready();
  });

  test("says that the fake device is on in a debug build", async () => {
    render(<App api={fakeApi([], { fake_device: true })} />);
    expect(await screen.findByText(/fake device is on/i)).toBeInTheDocument();
  });
});

describe("the board", () => {
  test("shows a loading state and then one column for every state", async () => {
    render(<App api={fakeApi()} />);
    expect(screen.getByText("Loading tasks…")).toBeInTheDocument();
    await ready();
    expect(screen.queryByText("Loading tasks…")).not.toBeInTheDocument();
    expect(STATES).toHaveLength(10);
    for (const label of LABELS) {
      expect(screen.getByRole("region", { name: label })).toBeInTheDocument();
    }
  });

  test("with no tasks keeps every column and says how to make the first task", async () => {
    render(<App api={fakeApi()} />);
    await ready();
    expect(screen.getByText(/No tasks yet/)).toBeInTheDocument();
    expect(screen.getAllByRole("region")).toHaveLength(10);
    expect(column("Queued").getByText("0")).toBeInTheDocument();
  });

  test("puts each task in the column of its state, with a count", async () => {
    const api = fakeApi([task({ goal: "first", state: "queued" }), task({ goal: "second", state: "queued" }), task({ goal: "third", state: "running" })]);
    render(<App api={api} />);
    await ready();
    expect(column("Queued").getAllByRole("button")).toHaveLength(2);
    expect(column("Queued").getByText("2")).toBeInTheDocument();
    expect(column("Running").getByRole("button", { name: /third/ })).toBeInTheDocument();
    expect(column("Failed").queryAllByRole("button")).toHaveLength(0);
  });

  test("moves a card when the session log says its task changed", async () => {
    const moving = task({ goal: "moves along", state: "queued" });
    const api = fakeApi([moving]);
    render(<App api={api} />);
    await ready();
    expect(api.followedFrom).toBe(100);
    act(() => api.change(moving.id, { state: "running", attempt: 1 }));
    expect(await column("Running").findByRole("button", { name: /moves along/ })).toBeInTheDocument();
    expect(column("Queued").queryAllByRole("button")).toHaveLength(0);
  });

  test("shows the reason when the core could not start, and tries again on request", async () => {
    const user = userEvent.setup();
    const api = fakeApi([], { ready: false, message: "The database cannot be read with this key." });
    render(<App api={api} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The database cannot be read with this key.");
    expect(screen.queryByText(/No tasks yet/)).not.toBeInTheDocument();
    vi.mocked(api.status).mockResolvedValue({ ready: true, message: null, version: "0.1.0", fake_device: false, last_seq: 100 });
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await ready();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("shows an error when the tasks cannot be read", async () => {
    const api = fakeApi();
    vi.mocked(api.listTasks).mockRejectedValue({ code: "internal", message: "The database failed." });
    render(<App api={api} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The database failed.");
  });

  test("the arrow keys move between cards and columns", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi([task({ goal: "a", state: "queued" }), task({ goal: "b", state: "queued" }), task({ goal: "c", state: "running" })])} />);
    await ready();
    const a = screen.getByRole("button", { name: /^a\b/ });
    a.focus();
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("button", { name: /^b\b/ })).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("button", { name: /^c\b/ })).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(a).toHaveFocus();
  });
});

describe("creating a task", () => {
  test("from the command palette, by keyboard alone", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.keyboard("{Control>}k{/Control}");
    const palette = screen.getByRole("dialog", { name: "Commands" });
    expect(within(palette).getByRole("combobox")).toHaveFocus();
    await user.keyboard("new{Enter}");
    const dialog = screen.getByRole("dialog", { name: "New task" });
    expect(within(dialog).getByLabelText("Goal")).toHaveFocus();
    await user.keyboard("say hello{Enter}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(api.createTask).toHaveBeenCalledTimes(1);
    const request = vi.mocked(api.createTask).mock.calls[0]![0];
    expect(request.goal).toBe("say hello");
    expect(request.idempotency_key.length).toBeGreaterThan(8);
    expect(await column("Queued").findByRole("button", { name: /say hello/ })).toBeInTheDocument();
  });

  test("the N key opens the dialog, but not while typing", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi()} />);
    await ready();
    await user.keyboard("n");
    const goal = within(screen.getByRole("dialog", { name: "New task" })).getByLabelText("Goal");
    await user.keyboard("new name");
    expect(goal).toHaveValue("new name");
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  test("an empty goal is not sent and says what is missing", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /New task/ }));
    await user.keyboard("   {Enter}");
    expect(screen.getByText("Write what the task should do.")).toBeInTheDocument();
    expect(api.createTask).not.toHaveBeenCalled();
  });

  test("a refusal from the core is shown and the words are kept", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    vi.mocked(api.createTask).mockRejectedValue({ code: "bad_request", message: "The task is not valid." });
    render(<App api={api} />);
    await ready();
    await user.keyboard("n");
    await user.keyboard("keep these words{Enter}");
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    expect(within(dialog).getByRole("alert")).toHaveTextContent("The task is not valid.");
    expect(within(dialog).getByLabelText("Goal")).toHaveValue("keep these words");
  });

  test("a task that must not run twice is sent as not idempotent", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    render(<App api={api} />);
    await ready();
    await user.keyboard("n");
    await user.keyboard("pay the invoice");
    await user.click(screen.getByLabelText(/must not run twice/i));
    await user.click(screen.getByRole("button", { name: "Create task" }));
    await waitFor(() => expect(api.createTask).toHaveBeenCalled());
    expect(vi.mocked(api.createTask).mock.calls[0]![0].idempotent).toBe(false);
  });

  test("Escape closes the dialog and gives the focus back", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi()} />);
    await ready();
    const opener = screen.getByRole("button", { name: /New task/ });
    await user.click(opener);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });
});

describe("the command palette", () => {
  test("filters as the owner types and runs the chosen command", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi([task({ goal: "only one" })])} />);
    await ready();
    await user.keyboard("{Control>}k{/Control}");
    const palette = screen.getByRole("dialog", { name: "Commands" });
    expect(within(palette).getAllByRole("option").length).toBeGreaterThan(2);
    await user.keyboard("list");
    expect(within(palette).getAllByRole("option")).toHaveLength(1);
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Tasks" })).toBeInTheDocument();
  });

  test("says when nothing matches, and Escape closes it", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi()} />);
    await ready();
    await user.keyboard("{Control>}k{/Control}zzz");
    expect(screen.getByText("No command matches.")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("the arrow keys choose among the commands", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi()} />);
    await ready();
    await user.keyboard("{Control>}k{/Control}");
    const options = within(screen.getByRole("dialog", { name: "Commands" })).getAllByRole("option");
    expect(options[0]).toHaveAttribute("aria-selected", "true");
    await user.keyboard("{ArrowDown}");
    expect(options[1]).toHaveAttribute("aria-selected", "true");
    await user.keyboard("{ArrowUp}{ArrowUp}");
    expect(options[options.length - 1]).toHaveAttribute("aria-selected", "true");
  });
});

describe("one task", () => {
  test("Enter on a card opens its details, and Escape gives the focus back to the card", async () => {
    const user = userEvent.setup();
    const failed = task({ goal: "broke", state: "failed", attempt: 3, tries: 3, error: { code: "lease_expired", message: "The lease ran out." } });
    render(<App api={fakeApi([failed])} />);
    await ready();
    const card = screen.getByRole("button", { name: /broke/ });
    card.focus();
    await user.keyboard("{Enter}");
    const panel = screen.getByRole("dialog", { name: "Task" });
    expect(within(panel).getByText("broke")).toBeInTheDocument();
    expect(within(panel).getByText("The lease ran out.")).toBeInTheDocument();
    expect(within(panel).getByText("lease_expired")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Cancel task" })).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(card).toHaveFocus();
  });

  test("the details name the kind, the class and the sensitivity each on its own line", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi([task({ goal: "plain", state: "queued" })])} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /plain/ }));
    const panel = within(screen.getByRole("dialog", { name: "Task" }));
    for (const [label, value] of [["Kind", "work"], ["Class", "manual"], ["Sensitivity", "work"]] as const) {
      expect(panel.getByText(label).nextElementSibling).toHaveTextContent(new RegExp(`^${value}$`));
    }
  });

  test("a running task can be canceled from its details", async () => {
    const user = userEvent.setup();
    const running = task({ goal: "long job", state: "running", attempt: 1, tries: 1 });
    const api = fakeApi([running]);
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /long job/ }));
    await user.click(within(screen.getByRole("dialog", { name: "Task" })).getByRole("button", { name: "Cancel task" }));
    expect(api.cancelTask).toHaveBeenCalledWith(running.id);
    expect(await column("Canceled").findByRole("button", { name: /long job/ })).toBeInTheDocument();
  });

  test("a blocked task offers to run again, and to accept a late result only when one came", async () => {
    const user = userEvent.setup();
    const blocked = task({ goal: "pay once", state: "blocked", idempotent: false, attempt: 1, tries: 1 });
    const api = fakeApi([blocked]);
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /pay once/ }));
    const panel = screen.getByRole("dialog", { name: "Task" });
    expect(within(panel).queryByRole("button", { name: "Accept late result" })).not.toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Run again" }));
    expect(api.decide).toHaveBeenCalledWith(blocked.id, "run_again");
  });

  test("a refused action is shown in the details", async () => {
    const user = userEvent.setup();
    const running = task({ goal: "long job", state: "running" });
    const api = fakeApi([running]);
    vi.mocked(api.cancelTask).mockRejectedValue({ code: "bad_message", message: "The task has already ended." });
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /long job/ }));
    const panel = screen.getByRole("dialog", { name: "Task" });
    await user.click(within(panel).getByRole("button", { name: "Cancel task" }));
    expect(await within(panel).findByRole("alert")).toHaveTextContent("The task has already ended.");
  });
});

describe("search and the list view", () => {
  test("the slash key goes to the search, and the search narrows the cards but keeps every column", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi([task({ goal: "write the report" }), task({ goal: "feed the cat" })])} />);
    await ready();
    await user.keyboard("/");
    expect(screen.getByRole("searchbox", { name: "Search tasks" })).toHaveFocus();
    await user.keyboard("cat");
    expect(screen.getByRole("button", { name: /feed the cat/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /write the report/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole("region")).toHaveLength(10);
  });

  test("a search that finds nothing says so and offers to clear it", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi([task({ goal: "write the report" })])} />);
    await ready();
    await user.type(screen.getByRole("searchbox", { name: "Search tasks" }), "zzz");
    expect(screen.getByText(/No task matches/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByRole("button", { name: /write the report/ })).toBeInTheDocument();
  });

  test("the list view shows the same tasks in a table, newest first", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi([task({ goal: "older", state: "succeeded" }), task({ goal: "newer", state: "running" })])} />);
    await ready();
    await user.click(screen.getByRole("radio", { name: "List" }));
    const rows = within(screen.getByRole("table", { name: "Tasks" })).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent("newer");
    expect(rows[1]).toHaveTextContent("Running");
    expect(rows[2]).toHaveTextContent("older");
    await user.click(within(rows[1]!).getByRole("button", { name: /newer/ }));
    expect(screen.getByRole("dialog", { name: "Task" })).toBeInTheDocument();
  });
});

test("stops following the log when the screen goes away", async () => {
  const api = fakeApi();
  const view = render(<App api={api} />);
  await ready();
  view.unmount();
  expect(api.stopped).toBe(true);
});

describe("findings of the Gate 2 review", () => {
  test("after an action in the task panel the keyboard still works: the focus goes to Close", async () => {
    const user = userEvent.setup();
    const running = task({ goal: "long job", state: "running" });
    render(<App api={fakeApi([running])} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /long job/ }));
    const panel = screen.getByRole("dialog", { name: "Task" });
    within(panel).getByRole("button", { name: "Cancel task" }).focus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(within(panel).getByRole("button", { name: /Close/ })).toHaveFocus());
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("a blocked task's panel opens with the focus on Close, not on Run again", async () => {
    const user = userEvent.setup();
    const api = fakeApi([task({ goal: "pay once", state: "blocked", idempotent: false })]);
    render(<App api={api} />);
    await ready();
    screen.getByRole("button", { name: /pay once/ }).focus();
    await user.keyboard("{Enter}");
    const panel = screen.getByRole("dialog", { name: "Task" });
    expect(within(panel).getByRole("button", { name: /Close/ })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(api.decide).not.toHaveBeenCalled();
  });

  test("a late result is shown with its outcome and summary before the owner accepts it", async () => {
    const user = userEvent.setup();
    const blocked = task({ goal: "pay once", state: "blocked", idempotent: false, late_result: { outcome: "succeeded", summary: "Paid, receipt 4411." } });
    const api = fakeApi([blocked]);
    render(<App api={api} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /pay once/ }));
    const panel = within(screen.getByRole("dialog", { name: "Task" }));
    expect(panel.getByText(/A result came in late/)).toBeInTheDocument();
    expect(panel.getByText("Paid, receipt 4411.")).toBeInTheDocument();
    expect(panel.getByText(/It says the task succeeded/)).toBeInTheDocument();
    await user.click(panel.getByRole("button", { name: "Accept late result" }));
    expect(api.decide).toHaveBeenCalledWith(blocked.id, "accept_late_result");
  });

  test("a command chosen in a palette that was opened with the mouse still gets the focus it asks for", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi()} />);
    await ready();
    await user.click(screen.getByRole("button", { name: /Commands/ }));
    await user.keyboard("search{Enter}");
    expect(screen.getByRole("searchbox", { name: "Search tasks" })).toHaveFocus();
  });

  test("an answer about a task that arrives late does not replace a newer one", async () => {
    const moving = task({ goal: "moves along", state: "queued" });
    const api = fakeApi([moving]);
    const answers: Array<() => void> = [];
    vi.mocked(api.getTask).mockImplementation(
      (id) =>
        new Promise((resolve) => {
          const snapshot = { ...moving, id, state: answers.length === 0 ? ("running" as const) : ("succeeded" as const), updated_at: moving.updated_at + 1 + answers.length };
          answers.push(() => resolve(snapshot));
        }),
    );
    render(<App api={api} />);
    await ready();
    act(() => api.change(moving.id, { state: "running" }));
    act(() => api.change(moving.id, { state: "succeeded" }));
    expect(answers).toHaveLength(2);
    // The answer to the second question comes first.
    await act(async () => answers[1]!());
    await act(async () => answers[0]!());
    expect(column("Succeeded").getByRole("button", { name: /moves along/ })).toBeInTheDocument();
    expect(column("Running").queryAllByRole("button")).toHaveLength(0);
  });

  test("when the core has stopped after an error, the page says so instead of showing stale tasks", async () => {
    const user = userEvent.setup();
    const api = fakeApi([task({ goal: "old" })]);
    const why = "Geeg Harness stopped taking work after an error and must be started again.";
    vi.mocked(api.createTask).mockRejectedValue({ code: "stopped", message: why });
    render(<App api={api} />);
    await ready();
    vi.mocked(api.status).mockResolvedValue({ ready: false, message: why, version: "0.1.0", fake_device: false, last_seq: 100 });
    await user.keyboard("n");
    await user.keyboard("one more{Enter}");
    await waitFor(() => expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument());
    expect(screen.queryByRole("region", { name: "Queued" })).not.toBeInTheDocument();
  });
});
