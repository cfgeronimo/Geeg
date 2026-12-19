import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import { App } from "./App";
import { type FakeApi, fakeApi, grant, mcpServer, tool } from "./test/fakeApi";

// Gate 5 on the screen: the tool registry, the standing grants, and the MCP servers.

beforeEach(() => {
  window.location.hash = "";
});

/** The app on its Tools page, asking the core again every few milliseconds. */
async function toolsPage(api: FakeApi) {
  render(<App api={api} pollMs={15} />);
  await userEvent.click(await screen.findByRole("link", { name: "Tools" }));
  await screen.findByRole("heading", { name: "Tools", level: 2 });
  await screen.findByRole("table", { name: "Tools" });
}

/** The row of a table that holds a text. */
function row(table: string, text: string) {
  const cell = within(screen.getByRole("table", { name: table })).getByText(text);
  return within(cell.closest("tr")!);
}

describe("the tool registry", () => {
  test("lists each tool with where it comes from and its class", async () => {
    const api = fakeApi();
    api.tools = [
      tool({ name: "shell_run" }),
      tool({ name: "mcp__files__read", description: "Reads a file.", class: "side_effect", source: "files", server_says_read_only: true }),
    ];
    await toolsPage(api);
    expect(row("Tools", "shell_run").getByText("Built in")).toBeInTheDocument();
    expect(row("Tools", "shell_run").getByText("Runs a command in the run's workspace.")).toBeInTheDocument();
    const files = row("Tools", "mcp__files__read");
    expect(files.getByText("files")).toBeInTheDocument();
    expect(files.getByText("Its server says it only reads")).toBeInTheDocument();
    expect(files.getByRole("combobox", { name: "Class of mcp__files__read" })).toHaveValue("side_effect");
  });

  test("making a tool that changes things read-only asks first and names it; Escape changes nothing", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tools = [tool({ name: "shell_run" })];
    await toolsPage(api);
    const select = screen.getByRole("combobox", { name: "Class of shell_run" });
    expect(select).toHaveValue("side_effect");

    await user.selectOptions(select, "read_only");
    const dialog = within(screen.getByRole("dialog", { name: "Make shell_run read-only?" }));
    expect(dialog.getByRole("heading", { name: "Make shell_run read-only?" })).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.setToolClass).not.toHaveBeenCalled();
    expect(select).toHaveValue("side_effect");

    await user.selectOptions(select, "read_only");
    await user.click(within(screen.getByRole("dialog", { name: "Make shell_run read-only?" })).getByRole("button", { name: "Make read-only" }));
    expect(api.setToolClass).toHaveBeenCalledWith("shell_run", "read_only");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("combobox", { name: "Class of shell_run" })).toHaveValue("read_only");
    expect(row("Tools", "shell_run").getByText("Set by you")).toBeInTheDocument();
  });

  test("a read-only tool is made one that changes things without a question, and a tool can be turned off", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tools = [tool({ name: "memory_search", class: "read_only", description: "Searches the harness memory." })];
    await toolsPage(api);
    await user.selectOptions(screen.getByRole("combobox", { name: "Class of memory_search" }), "side_effect");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(api.setToolClass).toHaveBeenCalledWith("memory_search", "side_effect"));

    await user.click(screen.getByRole("checkbox", { name: "Enable memory_search" }));
    await waitFor(() => expect(api.setToolEnabled).toHaveBeenCalledWith("memory_search", false));
    expect(await screen.findByText("memory_search is off. Agent tasks cannot use it.")).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Enable memory_search" })).not.toBeChecked();
  });

  test("says so when the tools cannot be read", async () => {
    const api = fakeApi();
    api.listTools = async () => {
      throw { code: "stopped", message: "Geeg Harness stopped taking work after an error." };
    };
    render(<App api={api} pollMs={15} />);
    await userEvent.click(await screen.findByRole("link", { name: "Tools" }));
    expect(await screen.findByText("The tools cannot be shown.")).toBeInTheDocument();
    expect(screen.getByText(/stopped taking work/)).toBeInTheDocument();
  });
});

describe("grants", () => {
  test("withdrawing a grant asks first and names it", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    const standing = grant({ tool: "shell_run", scope: "task_class", scope_key: "reports" });
    api.grants = [standing];
    await toolsPage(api);
    const grants = within(screen.getByRole("table", { name: "Grants" }));
    expect(grants.getByText("Task class reports")).toBeInTheDocument();
    expect(grants.getByText("In force")).toBeInTheDocument();

    await user.click(grants.getByRole("button", { name: "Withdraw the grant for shell_run in task class reports" }));
    const dialog = within(screen.getByRole("dialog", { name: "Withdraw the grant for shell_run in task class reports?" }));
    expect(dialog.getByRole("heading", { name: "Withdraw the grant for shell_run in task class reports?" })).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(api.withdrawGrant).not.toHaveBeenCalled();

    await user.click(dialog.getByRole("button", { name: "Withdraw grant" }));
    expect(api.withdrawGrant).toHaveBeenCalledWith(standing.id);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(grants.getByText(/^Withdrawn/)).toBeInTheDocument();
    expect(grants.queryByRole("button", { name: /Withdraw the grant/ })).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("The grant for shell_run in task class reports is withdrawn.");
    // The button that opened the question is gone: the keyboard starts again at the section.
    expect(screen.getByRole("heading", { name: "Grants" })).toHaveFocus();
  });

  test("Escape in the confirmation withdraws nothing, and a grant for one run names the run", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    const forRun = grant({ tool: "memory_write", scope: "session", scope_key: "7a000123-0000-4000-8000-000000000123" });
    api.grants = [forRun];
    await toolsPage(api);
    await user.click(screen.getByRole("button", { name: "Withdraw the grant for memory_write in run 7a000123" }));
    expect(screen.getByRole("dialog", { name: "Withdraw the grant for memory_write in run 7a000123?" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.withdrawGrant).not.toHaveBeenCalled();
    expect(within(screen.getByRole("table", { name: "Grants" })).getByText("In force")).toBeInTheDocument();
  });
});

describe("MCP servers", () => {
  test("a server refused for its version says why", async () => {
    const api = fakeApi();
    api.mcp = [mcpServer({ name: "files", state: "refused", detail: "the server reports version 1.5.0, and its pin is 1.4.2; it was not started", tools: [] })];
    await toolsPage(api);
    const files = row("MCP servers", "files");
    expect(files.getByText("Refused")).toBeInTheDocument();
    expect(files.getByText("The server reports version 1.5.0, and its pin is 1.4.2; it was not started.")).toBeInTheDocument();
    expect(files.getByText("1.4.2")).toBeInTheDocument();
    expect(files.getByText("npx -y @example/files-server")).toBeInTheDocument();
  });

  test("a server is added with its command, its arguments one to a line, and its exact version", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await toolsPage(api);
    expect(screen.getByText("No MCP server is added.")).toBeInTheDocument();
    const form = within(screen.getByRole("form", { name: "Add a server" }));
    await user.type(form.getByLabelText("Name"), "files server");
    await user.tab();
    expect(form.getByText("A name is up to 64 letters, digits, _ and -, with no spaces.")).toBeInTheDocument();
    await user.clear(form.getByLabelText("Name"));
    expect(form.queryByText("A name is up to 64 letters, digits, _ and -, with no spaces.")).not.toBeInTheDocument();
    await user.type(form.getByLabelText("Name"), "files");
    await user.type(form.getByLabelText("Exact version"), "1.4.2");
    await user.type(form.getByLabelText("Command"), "npx");
    await user.type(form.getByLabelText("Arguments"), "-y{Enter}@example/files-server{Enter}D:\\My Files");
    await user.click(form.getByRole("button", { name: "Add server" }));
    await waitFor(() =>
      expect(api.addMcpServer).toHaveBeenCalledWith({ name: "files", command: "npx", args: ["-y", "@example/files-server", "D:\\My Files"], pinned_version: "1.4.2" }),
    );
    const files = within(await screen.findByRole("row", { name: /files/ }));
    expect(await files.findByText("Starting")).toBeInTheDocument();
    expect(files.getByText('npx -y @example/files-server "D:\\My Files"')).toBeInTheDocument();
    expect(form.getByLabelText("Name")).toHaveValue("");
  });

  test("a server without its version is not sent, and says what is missing", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    await toolsPage(api);
    const form = within(screen.getByRole("form", { name: "Add a server" }));
    await user.type(form.getByLabelText("Name"), "files");
    await user.type(form.getByLabelText("Command"), "npx");
    await user.click(form.getByRole("button", { name: "Add server" }));
    expect(form.getByText("Write the exact version the server must report, such as 1.4.2.")).toBeInTheDocument();
    expect(form.getByLabelText("Exact version")).toHaveFocus();
    expect(api.addMcpServer).not.toHaveBeenCalled();
  });

  test("removing a server asks first and names it", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.mcp = [mcpServer({ name: "files" })];
    api.tools = [tool({ name: "mcp__files__read", source: "files" }), tool({ name: "shell_run" })];
    await toolsPage(api);
    await user.click(screen.getByRole("button", { name: "Remove the MCP server files" }));
    const dialog = within(screen.getByRole("dialog", { name: 'Remove the MCP server "files"?' }));
    expect(dialog.getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(dialog.getByText(/its 2 tools leave the registry/)).toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Remove server" }));
    expect(api.removeMcpServer).toHaveBeenCalledWith("files");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText("No MCP server is added.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "MCP servers" })).toHaveFocus();
    await waitFor(() => expect(screen.queryByText("mcp__files__read")).not.toBeInTheDocument());
  });
});
