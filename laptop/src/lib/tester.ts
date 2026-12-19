// The tester writes summary.json; the screen reads it as another program's output. Every field may
// be missing or of another type, so each is checked here, once, and the screen shows only what
// this file gives it. Nothing in a summary is ever HTML: it reaches the page as text.

import { when } from "./labels";
import { usd, usdExact } from "./money";

export interface ScenarioRow {
  id: string;
  title: string;
  runs: number | null;
  passed: number | null;
  failedChecks: string[];
}

export interface Proposal {
  title: string;
  reason: string;
  risk: string;
  diff: string;
  /** What the paired comparison decided: recommended, rejected or refused. */
  verdict: string | null;
  reasons: string[];
}

/** A summary as the screen can use it. Null means the summary did not say, or said it wrongly. */
export interface RunSummary {
  runId: string | null;
  kind: string | null;
  /** UTC epoch milliseconds. */
  startedAt: number | null;
  endedAt: number | null;
  setName: string | null;
  setVersion: string | null;
  configHash: string | null;
  seeds: number[];
  spent: number | null;
  cap: number | null;
  refused: boolean;
  /** Metric names in the summary's order, with their values. A value that is not a number is null. */
  metrics: [string, number | null][] | null;
  scenarios: ScenarioRow[] | null;
  baseline: Map<string, number | null> | null;
  proposals: Proposal[];
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value : null;
}

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function time(value: unknown): number | null {
  if (typeof value !== "string") return null;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

function texts(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function numbers(value: unknown): [string, number | null][] | null {
  const found = record(value);
  return found ? Object.entries(found).map(([name, item]) => [name, finite(item)]) : null;
}

/** Reads a summary whatever it holds. It never throws. */
export function readSummary(raw: unknown): RunSummary {
  const summary = record(raw) ?? {};
  const set = record(summary.scenario_set);
  const version = set ? (finite(set.version) ?? text(set.version)) : null;
  const baseline = numbers(summary.baseline);
  return {
    runId: text(summary.run_id),
    kind: text(summary.kind),
    startedAt: time(summary.started_at),
    endedAt: time(summary.ended_at),
    setName: set ? text(set.name) : null,
    setVersion: version === null ? null : String(version),
    configHash: text(summary.config_hash),
    seeds: Array.isArray(summary.seeds) ? summary.seeds.filter((seed): seed is number => finite(seed) !== null) : [],
    spent: finite(summary.spent_micros),
    cap: finite(summary.cap_micros),
    refused: summary.refused === true,
    metrics: numbers(summary.metrics),
    scenarios: Array.isArray(summary.scenarios)
      ? summary.scenarios.flatMap((item) => {
          const row = record(item);
          if (!row) return [];
          return [{ id: text(row.id) ?? "", title: text(row.title) ?? "", runs: finite(row.runs), passed: finite(row.passed), failedChecks: texts(row.failed_checks) }];
        })
      : null,
    baseline: baseline ? new Map(baseline) : null,
    proposals: Array.isArray(summary.proposals)
      ? summary.proposals.flatMap((item) => {
          const proposal = record(item);
          if (!proposal) return [];
          return [
            {
              title: text(proposal.title) ?? "A proposal without a title",
              reason: text(proposal.reason) ?? "",
              risk: text(proposal.risk) ?? "",
              diff: typeof proposal.diff === "string" ? proposal.diff : "",
              verdict: text(proposal.verdict),
              reasons: texts(proposal.reasons),
            },
          ];
        })
      : [],
  };
}

const NOT_RECORDED = "Not recorded";

const KINDS: Record<string, string> = { deterministic: "Deterministic", graded: "Graded", optimize: "Optimize" };

/** "Deterministic run", or the kind as the tester wrote it. */
export function runTitle(summary: RunSummary): string {
  if (!summary.kind) return "Run of no recorded kind";
  return `${KINDS[summary.kind] ?? summary.kind} run`;
}

export function kindText(summary: RunSummary): string {
  return summary.kind ? (KINDS[summary.kind] ?? summary.kind) : NOT_RECORDED;
}

/** A time from the summary in the laptop's local time. */
export function timeText(ms: number | null): string {
  return ms === null ? NOT_RECORDED : when(ms);
}

export function setText(summary: RunSummary): string {
  if (!summary.setName) return summary.setVersion ? `Version ${summary.setVersion}` : NOT_RECORDED;
  return summary.setVersion ? `${summary.setName}, version ${summary.setVersion}` : summary.setName;
}

/** Scenario runs that held every check, over all scenario runs: "18 of 20". */
export function passedText(summary: RunSummary): string {
  if (!summary.scenarios) return NOT_RECORDED;
  const passed = summary.scenarios.reduce((sum, row) => sum + (row.passed ?? 0), 0);
  const runs = summary.scenarios.reduce((sum, row) => sum + (row.runs ?? 0), 0);
  return `${passed} of ${runs}`;
}

/** "$0.012345 of $1.00", and why it stopped when the cap stopped it. */
export function costText(summary: RunSummary): string {
  if (summary.spent === null) return summary.refused ? "Not recorded, stopped by the cap" : NOT_RECORDED;
  const cap = summary.cap === null ? "a cap not recorded" : usd(summary.cap);
  return `${usdExact(summary.spent)} of ${cap}${summary.refused ? ", stopped by the cap" : ""}`;
}

/** A metric that is a share: its name ends in _rate. */
export function isRate(name: string): boolean {
  return name.endsWith("_rate");
}

/** A metric's value: a share as a percentage with one decimal, any other number as it is. */
export function metricText(name: string, value: number | null | undefined): string {
  if (value === null || value === undefined) return "Not counted";
  return isRate(name) ? `${(value * 100).toFixed(1)}%` : String(value);
}

/** How a metric moved from the baseline to this run, or "" when either is not a number. */
export function changeText(name: string, now: number | null | undefined, before: number | null | undefined): string {
  if (now === null || now === undefined || before === null || before === undefined) return "";
  if (isRate(name)) {
    const points = Math.round((now - before) * 1000) / 10;
    return `${points > 0 ? "+" : points < 0 ? "-" : ""}${Math.abs(points).toFixed(1)} points`;
  }
  // The tester rounds its numbers; a difference of two of them is shown without the float's noise.
  const change = Math.round((now - before) * 1_000_000) / 1_000_000;
  return change > 0 ? `+${change}` : String(change === 0 ? 0 : change);
}

/** What today's runs spent: the plan has no daily cap, and shows the day's total as information. */
export function spentToday(summaries: RunSummary[], now: Date): { micros: number; runs: number } {
  const today = now.toDateString();
  let micros = 0;
  let runs = 0;
  for (const summary of summaries) {
    if (summary.startedAt === null || new Date(summary.startedAt).toDateString() !== today) continue;
    runs += 1;
    micros += summary.spent ?? 0;
  }
  return { micros, runs };
}
