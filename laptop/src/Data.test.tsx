import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { App } from "./App";
import { when } from "./lib/labels";
import { type FakeApi, backupInfo, exportInfo, fakeApi, made } from "./test/fakeApi";
import type { Made } from "./types";

// Gate 7 on the screen: backup, export, restore and import, and the notice after a restore.

const BUTTONS = ["Make a backup…", "Write an export…", "Restore a backup…", "Import an export…"];

beforeEach(() => {
  window.location.hash = "";
});

/** The app on its Settings page, and the section of backup and export. */
async function dataSection(api: FakeApi) {
  window.location.hash = "#/settings";
  render(<App api={api} />);
  return within(await screen.findByRole("region", { name: "Backup and export" }));
}

describe("backup and export", () => {
  test("say what each is, in plain words", async () => {
    const section = await dataSection(fakeApi());
    expect(section.getByText(/A backup is a copy of everything the app holds, as encrypted as the app keeps it/)).toBeInTheDocument();
    expect(section.getByText(/An export is plain, readable text of every task, run, log entry, memory entry and device/)).toBeInTheDocument();
    for (const name of BUTTONS) expect(section.getByRole("button", { name })).toBeEnabled();
  });

  test("a backup is made in the folder the owner picks, and says what it holds", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Backups\\geeg";
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Make a backup…" }));
    await waitFor(() => expect(api.makeBackup).toHaveBeenCalledWith("D:\\Backups\\geeg"));
    expect(await section.findByRole("status")).toHaveTextContent("Backup made in D:\\Backups\\geeg: 12 files, 3.3 MB.");
    expect(section.getByRole("button", { name: "Make a backup…" })).toHaveFocus();
  });

  test("while an action runs, the section's buttons are off and it says what is happening", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Backups\\geeg";
    const pending = { resolve: (_made: Made) => {} };
    vi.mocked(api.makeBackup).mockImplementation(() => new Promise<Made>((resolve) => (pending.resolve = resolve)));
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Make a backup…" }));
    expect(await section.findByText("Making the backup…")).toBeInTheDocument();
    for (const name of BUTTONS) expect(section.getByRole("button", { name })).toBeDisabled();
    await act(async () => pending.resolve(made({ folder: "D:\\Backups\\geeg" })));
    expect(section.queryByText("Making the backup…")).not.toBeInTheDocument();
    for (const name of BUTTONS) expect(section.getByRole("button", { name })).toBeEnabled();
  });

  test("closing the folder picker does nothing", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = null;
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Make a backup…" }));
    await waitFor(() => expect(section.getByRole("button", { name: "Make a backup…" })).toBeEnabled());
    await user.click(section.getByRole("button", { name: "Restore a backup…" }));
    await waitFor(() => expect(section.getByRole("button", { name: "Restore a backup…" })).toBeEnabled());
    expect(api.pickFolder).toHaveBeenCalledTimes(2);
    expect(api.makeBackup).not.toHaveBeenCalled();
    expect(api.checkBackup).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(section.queryByRole("status")).not.toBeInTheDocument();
    expect(section.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("an export asks first, because anyone can read it, and then is written where the owner picks", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Exports\\geeg";
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Write an export…" }));
    const dialog = within(screen.getByRole("dialog", { name: "Write an export?" }));
    expect(dialog.getByText("An export is plain text: anyone who opens the folder can read your tasks, logs and memory. It holds no keys.")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.pickFolder).not.toHaveBeenCalled();

    await user.click(section.getByRole("button", { name: "Write an export…" }));
    await user.click(within(screen.getByRole("dialog", { name: "Write an export?" })).getByRole("button", { name: "Write the export" }));
    await waitFor(() => expect(api.writeExport).toHaveBeenCalledWith("D:\\Exports\\geeg"));
    expect(await section.findByRole("status")).toHaveTextContent("Export written in D:\\Exports\\geeg: 1,234 rows and 5 files.");
  });

  test("an action the core refuses says why in the section", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Backups\\geeg";
    vi.mocked(api.makeBackup).mockRejectedValueOnce({ code: "internal", message: "The backup could not be written: the disk is full." });
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Make a backup…" }));
    expect(await section.findByRole("alert")).toHaveTextContent("The backup could not be written: the disk is full.");
    expect(section.queryByRole("status")).not.toBeInTheDocument();
    expect(section.getByRole("button", { name: "Make a backup…" })).toBeEnabled();
  });
});

describe("restore and import", () => {
  test("a backup that fails its check says why, and offers no restore", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Elsewhere";
    vi.mocked(api.checkBackup).mockRejectedValueOnce({ code: "bad_request", message: "This backup was made under another Windows account, so this account cannot read it." });
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Restore a backup…" }));
    expect(await section.findByRole("alert")).toHaveTextContent("This backup was made under another Windows account, so this account cannot read it.");
    expect(api.checkBackup).toHaveBeenCalledWith("D:\\Elsewhere");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.restoreBackup).not.toHaveBeenCalled();
  });

  test("a restore names when the backup was made, has Cancel focused, and then starts the app again", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Backups\\geeg";
    const info = backupInfo({ folder: "D:\\Backups\\geeg", made_at: 1_800_000_000_000 });
    vi.mocked(api.checkBackup).mockResolvedValue(info);
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Restore a backup…" }));

    const title = `Restore the backup made on ${when(info.made_at)}?`;
    const dialog = within(await screen.findByRole("dialog", { name: title }));
    expect(dialog.getByRole("heading", { name: title })).toBeInTheDocument();
    expect(dialog.getByText(/What it holds now is moved to a folder named replaced-… inside its data folder, not deleted/)).toBeInTheDocument();
    expect(dialog.getByText(/Phones paired since the backup must be paired again/)).toBeInTheDocument();
    expect(dialog.getByText(/phones unpaired since the backup are trusted again: unpair them again on the Devices page/)).toBeInTheDocument();
    expect(dialog.getByText("12 files, 3.3 MB")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.restoreBackup).not.toHaveBeenCalled();

    await user.click(section.getByRole("button", { name: "Restore a backup…" }));
    const again = within(await screen.findByRole("dialog", { name: title }));
    expect(again.getByRole("button", { name: "Restore and restart" })).toHaveClass("danger");
    await user.click(again.getByRole("button", { name: "Restore and restart" }));
    expect(api.restoreBackup).toHaveBeenCalledWith("D:\\Backups\\geeg");
    expect(await section.findByText("Restarting…")).toBeInTheDocument();
    for (const name of BUTTONS) expect(section.getByRole("button", { name })).toBeDisabled();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("an import names when the export was made and what it holds, and then starts the app again", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Exports\\geeg";
    const info = exportInfo({ folder: "D:\\Exports\\geeg" });
    vi.mocked(api.checkExport).mockResolvedValue(info);
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Import an export…" }));

    const title = `Import the export made on ${when(info.made_at)}?`;
    const dialog = within(await screen.findByRole("dialog", { name: title }));
    expect(
      dialog.getByText(
        "1,234 rows and 5 files go into a new database with a new key. The app starts again; what it holds now is moved aside, not deleted.",
      ),
    ).toBeInTheDocument();
    expect(
      dialog.getByText(
        "Import only an export you made yourself. Nothing in it acts for you: tasks that had not ended are canceled, every phone must be paired again, grants are withdrawn, MCP servers are switched off and tools go back to their default classes.",
      ),
    ).toBeInTheDocument();
    expect(dialog.getByText("devices 2, log 1,100, memory 12, tasks 120")).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Cancel" })).toHaveFocus();
    expect(dialog.getByRole("button", { name: "Import and restart" })).toHaveClass("danger");
    await user.click(dialog.getByRole("button", { name: "Import and restart" }));
    expect(api.importExport).toHaveBeenCalledWith("D:\\Exports\\geeg");
    expect(await section.findByText("Restarting…")).toBeInTheDocument();
    for (const name of BUTTONS) expect(section.getByRole("button", { name })).toBeDisabled();
  });

  test("files missing from the disk are named after a backup and before a restore or an import", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Backups\\geeg";
    vi.mocked(api.makeBackup).mockResolvedValueOnce(made({ folder: "D:\\Backups\\geeg", missing_artifacts: ["a".repeat(64)] }));
    vi.mocked(api.checkBackup).mockResolvedValue(backupInfo({ folder: "D:\\Backups\\geeg", missing_artifacts: 2 }));
    vi.mocked(api.checkExport).mockResolvedValue(exportInfo({ folder: "D:\\Backups\\geeg", missing_artifacts: 1 }));
    const section = await dataSection(api);

    await user.click(section.getByRole("button", { name: "Make a backup…" }));
    expect(await section.findByRole("status")).toHaveTextContent(
      "Backup made in D:\\Backups\\geeg: 12 files, 3.3 MB. 1 file named in the database was missing from the disk when the backup was made, so it is not in it.",
    );

    await user.click(section.getByRole("button", { name: "Restore a backup…" }));
    const restore = within(await screen.findByRole("dialog"));
    expect(restore.getByText(/2 files named in the database were missing from the disk when the backup was made, so they are not in it\./)).toBeInTheDocument();
    await user.keyboard("{Escape}");

    await user.click(section.getByRole("button", { name: "Import an export…" }));
    const importing = within(await screen.findByRole("dialog"));
    expect(importing.getByText(/1 file named in the database was missing from the disk when the export was made, so it is not in it\./)).toBeInTheDocument();
  });

  test("a restore the core refuses says why, and the section is usable again", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picked = "D:\\Backups\\geeg";
    vi.mocked(api.restoreBackup).mockRejectedValueOnce({ code: "internal", message: "The backup could not be staged: the disk is full." });
    const section = await dataSection(api);
    await user.click(section.getByRole("button", { name: "Restore a backup…" }));
    await user.click(await screen.findByRole("button", { name: "Restore and restart" }));
    expect(await section.findByRole("alert")).toHaveTextContent("The backup could not be staged: the disk is full.");
    expect(section.queryByText("Restarting…")).not.toBeInTheDocument();
    for (const name of BUTTONS) expect(section.getByRole("button", { name })).toBeEnabled();
  });
});

describe("the notice after a restore or an import", () => {
  const notice = "The backup made on 2026-12-18 10:00 is restored. What the app held before is in replaced-20261218-1015 in its data folder.";

  test("is shown once at start, near the top, and goes when dismissed", async () => {
    const user = userEvent.setup();
    const api = fakeApi([], { notice });
    render(<App api={api} />);
    expect(await screen.findByRole("status")).toHaveTextContent(notice);
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(notice)).not.toBeInTheDocument();

    // Reading the status again does not bring it back.
    await user.keyboard("{Control>}k{/Control}");
    await user.keyboard("read the tasks again{Enter}");
    await waitFor(() => expect(api.status).toHaveBeenCalledTimes(2));
    await screen.findByRole("region", { name: "Queued" });
    expect(screen.queryByText(notice)).not.toBeInTheDocument();
  });

  test("is not there when the start had nothing to say", async () => {
    render(<App api={fakeApi()} />);
    await screen.findByRole("region", { name: "Queued" });
    expect(screen.queryByRole("button", { name: "Dismiss" })).not.toBeInTheDocument();
  });
});
