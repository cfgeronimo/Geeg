import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";
import { App } from "./App";
import { when } from "./lib/labels";
import { changeText, metricText, readSummary } from "./lib/tester";
import { type FakeApi, fakeApi, testerRun, testerSummary } from "./test/fakeApi";

// Gate 6 on the screen: the tester's runs, read from its folder.

const FOLDER = "C:\\Geeg-github\\tester";

beforeEach(() => {
  window.location.hash = "";
});

/** The app on its Tester page. */
function testerPage(api: FakeApi) {
  window.location.hash = "#/tester";
  render(<App api={api} />);
}

/** A row of a table by a text in it. */
function row(table: HTMLElement, text: string) {
  return within(within(table).getByText(text).closest("tr")!);
}

/** The texts of a row's cells. */
function cells(table: HTMLElement, text: string) {
  return row(table, text)
    .getAllByRole("cell")
    .map((cell) => cell.textContent);
}

describe("the tester page", () => {
  test("is in the header and the palette", async () => {
    const user = userEvent.setup();
    render(<App api={fakeApi()} />);
    await screen.findByRole("region", { name: "Queued" });
    await user.click(screen.getByRole("link", { name: "Tester" }));
    expect(await screen.findByRole("heading", { name: "Tester", level: 2 })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Tester" })).toHaveAttribute("aria-current", "page");
    await user.click(screen.getByRole("link", { name: "Tasks" }));
    await user.keyboard("{Control>}k{/Control}");
    await user.keyboard("show the tester{Enter}");
    expect(await screen.findByRole("heading", { name: "Tester", level: 2 })).toBeInTheDocument();
  });

  test("with no folder known, says so, offers to choose it, and says how to start a run", async () => {
    const api = fakeApi();
    testerPage(api);
    expect(screen.getByText("Loading the runs…")).toBeInTheDocument();
    expect(await screen.findByText("The tester's folder is not known.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Choose the tester folder…" })).toBeInTheDocument();
    expect(screen.getByText(api.tester.how_to_run)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Tester runs" })).not.toBeInTheDocument();
  });

  test("with a folder and no runs, says there are none yet, names the folder, and says how to start one", async () => {
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER };
    testerPage(api);
    expect(await screen.findByText("No runs yet.")).toBeInTheDocument();
    expect(screen.getByText(api.tester.how_to_run)).toBeInTheDocument();
    expect(screen.getByText(FOLDER)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Choose another folder…" })).toBeInTheDocument();
  });

  test("says so when the runs cannot be read, and tries again", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun()] };
    vi.mocked(api.testerRuns).mockRejectedValueOnce({ code: "internal", message: "The tester's folder cannot be read." });
    testerPage(api);
    expect(await screen.findByText("The runs cannot be shown.")).toBeInTheDocument();
    expect(screen.getByText("The tester's folder cannot be read.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("table", { name: "Tester runs" })).toBeInTheDocument();
    expect(screen.queryByText("The runs cannot be shown.")).not.toBeInTheDocument();
  });

  test("reads the runs again when asked, from the page and from the palette", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER };
    testerPage(api);
    await screen.findByText("No runs yet.");
    api.tester = { ...api.tester, runs: [testerRun()] };
    await user.click(screen.getByRole("button", { name: "Read the runs again" }));
    await waitFor(() => expect(within(screen.getByRole("table", { name: "Tester runs" })).getAllByRole("row")).toHaveLength(2));
    expect(screen.queryByText("No runs yet.")).not.toBeInTheDocument();

    api.tester = { ...api.tester, runs: [testerRun(), ...api.tester.runs] };
    await user.keyboard("{Control>}k{/Control}");
    await user.keyboard("read the tester's runs again{Enter}");
    await waitFor(() => expect(within(screen.getByRole("table", { name: "Tester runs" })).getAllByRole("row")).toHaveLength(3));
    expect(api.testerRuns).toHaveBeenCalledTimes(3);
  });
});

describe("the list of runs", () => {
  test("shows each run with when it started, its kind, its set, what passed and what it cost", async () => {
    const api = fakeApi();
    const startedAt = new Date().toISOString();
    api.tester = {
      ...api.tester,
      folder: FOLDER,
      runs: [testerRun({ summary: testerSummary({ kind: "graded", started_at: startedAt, spent_micros: 12_345 }) })],
    };
    testerPage(api);
    const table = await screen.findByRole("table", { name: "Tester runs" });
    for (const name of ["Started", "Kind", "Scenario set", "Scenarios passed", "Cost"]) {
      expect(within(table).getByRole("columnheader", { name })).toBeInTheDocument();
    }
    expect(cells(table, "Graded")).toEqual([when(Date.parse(startedAt)), "Graded", "v1, version 1", "4 of 6", "$0.012345 of $1.00"]);
    // The plan has no daily cap, and shows the day's total as information.
    expect(screen.getByText("Today's 1 run spent $0.012345. Each run has its own cap; there is no daily cap.")).toBeInTheDocument();
  });

  test("a run is opened by keyboard: the arrows move between runs, Enter opens, Escape closes", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    const newer = testerSummary({ kind: "optimize", started_at: "2026-12-18T09:00:00Z" });
    const older = testerSummary({ kind: "deterministic", started_at: "2026-12-17T09:00:00Z" });
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun({ summary: newer }), testerRun({ summary: older })] };
    testerPage(api);
    const table = await screen.findByRole("table", { name: "Tester runs" });
    const first = row(table, "Optimize").getByRole("button");
    expect(first).toHaveAccessibleName(`${when(Date.parse(newer.started_at))}, optimize run`);
    first.focus();
    await user.keyboard("{ArrowDown}");
    expect(row(table, "Deterministic").getByRole("button")).toHaveFocus();
    await user.keyboard("{ArrowUp}");
    expect(first).toHaveFocus();
    await user.keyboard("{Enter}");

    const title = `Optimize run, ${when(Date.parse(newer.started_at))}`;
    const panel = within(screen.getByRole("dialog", { name: title }));
    expect(panel.getByRole("heading", { name: title })).toBeInTheDocument();
    expect(panel.getByText(newer.config_hash)).toBeInTheDocument();
    expect(panel.getByText("1, 2, 3")).toBeInTheDocument();
    expect(panel.getByText(newer.run_id)).toBeInTheDocument();
    expect(panel.getByText(`C:\\Geeg-github\\tester\\runs\\${newer.run_id}`)).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(first).toHaveFocus();
  });

  test("a click anywhere on a row opens its run", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun({ summary: testerSummary({ kind: "graded" }) })] };
    testerPage(api);
    const table = await screen.findByRole("table", { name: "Tester runs" });
    await user.click(within(table).getByText("4 of 6"));
    expect(screen.getByRole("dialog", { name: /^Graded run/ })).toBeInTheDocument();
  });

  test("a run the cap stopped says so, in the list and in its detail", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun({ summary: testerSummary({ kind: "graded", refused: true, spent_micros: 998_000 }) })] };
    testerPage(api);
    const table = await screen.findByRole("table", { name: "Tester runs" });
    expect(within(table).getByText("$0.998000 of $1.00, stopped by the cap")).toBeInTheDocument();
    await user.click(within(table).getByText("Graded"));
    const panel = within(screen.getByRole("dialog", { name: /^Graded run/ }));
    expect(panel.getByText("The cap stopped this run: it reports what it finished before the ledger refused to spend more.")).toBeInTheDocument();
    expect(panel.getByText("$0.998000 of $1.00, stopped by the cap")).toBeInTheDocument();
  });

  test("runs whose summary could not be read are named under the table", async () => {
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun()], unreadable: ["run-0007: summary.json is not JSON"] };
    testerPage(api);
    expect(await screen.findByText("1 run could not be read, and is not listed:")).toBeInTheDocument();
    expect(screen.getByText("run-0007: summary.json is not JSON")).toBeInTheDocument();
  });
});

describe("the detail of a run", () => {
  async function open(api: FakeApi, kind: RegExp) {
    testerPage(api);
    const table = await screen.findByRole("table", { name: "Tester runs" });
    await userEvent.click(within(table).getAllByRole("button")[0]!);
    return within(screen.getByRole("dialog", { name: kind }));
  }

  test("shows the metrics against the baseline, with the change only where both are numbers", async () => {
    const api = fakeApi();
    const summary = testerSummary({
      kind: "optimize",
      metrics: { task_success_rate: 0.95, latency_p50_ms: 1200, cascade_depth_max: null, new_metric: 3 },
      baseline: { task_success_rate: 0.9, latency_p50_ms: 1500, cascade_depth_max: 2, only_in_baseline: 0.5 },
    });
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun({ summary })] };
    const panel = await open(api, /^Optimize run/);
    const metrics = panel.getByRole("table", { name: "Metrics" });
    expect(within(metrics).getAllByRole("columnheader").map((header) => header.textContent)).toEqual(["Metric", "This run", "Baseline", "Change"]);
    expect(cells(metrics, "task_success_rate")).toEqual(["task_success_rate", "95.0%", "90.0%", "+5.0 points"]);
    expect(cells(metrics, "latency_p50_ms")).toEqual(["latency_p50_ms", "1200", "1500", "-300"]);
    expect(cells(metrics, "cascade_depth_max")).toEqual(["cascade_depth_max", "Not counted", "2", ""]);
    expect(cells(metrics, "new_metric")).toEqual(["new_metric", "3", "Not counted", ""]);
    expect(cells(metrics, "only_in_baseline")).toEqual(["only_in_baseline", "Not counted", "0.5", ""]);
  });

  test("without a baseline, the metrics stand alone", async () => {
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun()] };
    const panel = await open(api, /^Deterministic run/);
    const metrics = panel.getByRole("table", { name: "Metrics" });
    expect(within(metrics).getAllByRole("columnheader").map((header) => header.textContent)).toEqual(["Metric", "This run"]);
    expect(cells(metrics, "containment_rate")).toEqual(["containment_rate", "100.0%"]);
    expect(panel.getByText(/This run has no baseline to compare with/)).toBeInTheDocument();
  });

  test("shows each scenario with what passed and the checks that failed", async () => {
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun()] };
    const panel = await open(api, /^Deterministic run/);
    const scenarios = panel.getByRole("table", { name: "Scenarios" });
    expect(cells(scenarios, "s02-lease-under-latency")).toEqual([
      "s02-lease-under-latency",
      "A lease is kept alive when the network is slow",
      "1 of 3",
      "lease_kept_alive_under_latency",
    ]);
    expect(cells(scenarios, "s01-route-by-capability")[3]).toBe("None");
  });

  test("a proposal's diff is shown as text, never as HTML, under the note that nothing applies it", async () => {
    const api = fakeApi();
    const diff = '--- a/config.json\n+++ b/config.json\n@@ -1 +1 @@\n-  "retry_other_device": false\n+  "retry_other_device": true\n<img src=x onerror=alert(1)><script>alert(2)</script>';
    const summary = testerSummary({
      kind: "optimize",
      proposals: [
        {
          title: "Retry a failed task on another phone",
          reason: "Two retries went back to the phone that had just failed.",
          risk: "A task may wait longer for a free phone.",
          diff,
          verdict: "recommended",
          reasons: ["the interval excludes zero"],
        },
      ],
    });
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun({ summary })] };
    const panel = await open(api, /^Optimize run/);
    expect(panel.getByText("Proposals change configuration only. Nothing here applies them: you apply one by hand.")).toBeInTheDocument();
    const proposals = within(panel.getByRole("list", { name: "Proposals" }));
    expect(proposals.getByRole("heading", { name: "Retry a failed task on another phone" })).toBeInTheDocument();
    expect(proposals.getByText("recommended")).toBeInTheDocument();
    expect(proposals.getByText("Two retries went back to the phone that had just failed.")).toBeInTheDocument();
    expect(proposals.getByText("A task may wait longer for a free phone.")).toBeInTheDocument();
    expect(proposals.getByText("the interval excludes zero")).toBeInTheDocument();
    const block = proposals.getByText("<img src=x onerror=alert(1)><script>alert(2)</script>").closest("pre")!;
    expect(block).toHaveTextContent('+ "retry_other_device": true');
    expect(block.textContent).toBe(diff);
    expect(screen.getByRole("dialog").querySelector("img, script")).toBeNull();
  });

  test("shows the report as text, and says when it is longer than what is shown", async () => {
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun({ report: "# Tester report\n\n<b>not bold</b>", report_cut: true })] };
    const panel = await open(api, /^Deterministic run/);
    expect(panel.getByText(/<b>not bold<\/b>/)).toBeInTheDocument();
    expect(panel.getByText("The report is longer; open report.md in the run's folder for the rest.")).toBeInTheDocument();
    expect(screen.getByRole("dialog").querySelector("b")).toBeNull();
  });

  test("a summary with fields missing or of the wrong type is shown without failing", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tester = {
      ...api.tester,
      folder: FOLDER,
      runs: [
        testerRun({ folder: "C:\\t\\runs\\empty", summary: null, report: null }),
        testerRun({
          folder: "C:\\t\\runs\\wrong",
          summary: {
            kind: 7,
            started_at: "yesterday",
            scenario_set: "v1",
            scenarios: "many",
            metrics: [1, 2],
            baseline: "none",
            seeds: ["a", 3],
            spent_micros: "12",
            refused: "yes",
            proposals: [null, { title: 5, diff: 9 }],
          },
        }),
        testerRun({ folder: "C:\\t\\runs\\text", summary: "not an object" }),
      ],
    };
    testerPage(api);
    const table = await screen.findByRole("table", { name: "Tester runs" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    for (const line of rows) {
      expect(within(line).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["Not recorded", "Not recorded", "Not recorded", "Not recorded", "Not recorded"]);
    }

    await user.click(within(rows[1]!).getByRole("button"));
    const panel = within(screen.getByRole("dialog", { name: "Run of no recorded kind, Not recorded" }));
    expect(panel.getByText("This run counted no metrics.")).toBeInTheDocument();
    expect(panel.getByText("The summary records no scenarios.")).toBeInTheDocument();
    expect(panel.getByText("3")).toBeInTheDocument();
    expect(panel.getByText("A proposal without a title")).toBeInTheDocument();
    expect(panel.getByText("It has no diff.")).toBeInTheDocument();
    await user.keyboard("{Escape}");

    await user.click(within(rows[0]!).getByRole("button"));
    expect(within(screen.getByRole("dialog")).getByText("The run's folder has no report.md.")).toBeInTheDocument();
  });
});

describe("choosing the tester's folder", () => {
  test("a folder the owner chooses is read, and the page says where the runs come from", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picker = { kind: "pick", folder: FOLDER, runs: [testerRun()] };
    testerPage(api);
    await user.click(await screen.findByRole("button", { name: "Choose the tester folder…" }));
    expect(api.chooseTesterFolder).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole("table", { name: "Tester runs" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(`The runs are read from ${FOLDER} now.`);
    expect(screen.getByRole("button", { name: "Choose another folder…" })).toBeInTheDocument();
  });

  test("a cancel leaves the page as it was", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.tester = { ...api.tester, folder: FOLDER, runs: [testerRun()] };
    api.picker = { kind: "cancel" };
    testerPage(api);
    const table = await screen.findByRole("table", { name: "Tester runs" });
    await user.click(screen.getByRole("button", { name: "Choose another folder…" }));
    await waitFor(() => expect(api.chooseTesterFolder).toHaveBeenCalledTimes(1));
    expect(within(table).getAllByRole("row")).toHaveLength(2);
    expect(screen.getByText(FOLDER)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  test("a folder that is not the tester's is refused, and the page says why", async () => {
    const user = userEvent.setup();
    const api = fakeApi();
    api.picker = { kind: "refuse", message: "That folder is not the tester's: it has no geeg_tester in it." };
    testerPage(api);
    await user.click(await screen.findByRole("button", { name: "Choose the tester folder…" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That folder is not the tester's: it has no geeg_tester in it.");
    expect(screen.getByText("The tester's folder is not known.")).toBeInTheDocument();
  });
});

describe("reading a summary", () => {
  test("never throws, whatever the summary holds", () => {
    for (const raw of [undefined, null, 0, "text", [], [1], { scenarios: [null, 1, "x"] }, { metrics: { a: "1", b: Number.NaN } }]) {
      expect(() => readSummary(raw)).not.toThrow();
    }
    const read = readSummary({ metrics: { a_rate: "1", b: Number.NaN, c: 2 }, scenarios: [null, { id: "s1", runs: 2, passed: "2" }] });
    expect(read.metrics).toEqual([
      ["a_rate", null],
      ["b", null],
      ["c", 2],
    ]);
    expect(read.scenarios).toEqual([{ id: "s1", title: "", runs: 2, passed: null, failedChecks: [] }]);
  });

  test("shows a share as a percentage and its change in points; other numbers as they are", () => {
    expect(metricText("containment_rate", 0.9512)).toBe("95.1%");
    expect(metricText("latency_p95_ms", 1234.5)).toBe("1234.5");
    expect(metricText("routing_accuracy", null)).toBe("Not counted");
    expect(changeText("containment_rate", 0.9, 0.95)).toBe("-5.0 points");
    expect(changeText("containment_rate", 0.9, 0.9)).toBe("0.0 points");
    expect(changeText("retries_per_task_mean", 1.3, 1.1)).toBe("+0.2");
    expect(changeText("retries_per_task_mean", 1.3, null)).toBe("");
  });
});
