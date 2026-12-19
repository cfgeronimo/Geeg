// Money crosses as whole micro-dollars: 1_000_000 is one US dollar. The screen shows dollars and
// rounds nothing away, so a cost of $0.000123 is shown as that.

const MICROS = 1_000_000;

/** Micro-dollars as dollars: 1_000_000 is "$1.00", 1_234_567 is "$1.234567", 12_300 is "$0.0123". */
export function usd(micros: number): string {
  const sign = micros < 0 ? "-" : "";
  const whole = Math.trunc(Math.abs(micros));
  return `${sign}$${plain(whole)}`;
}

/** Micro-dollars with all six places, as the tester's ledger counts them: "$0.012300". */
export function usdExact(micros: number): string {
  const sign = micros < 0 ? "-" : "";
  const whole = Math.trunc(Math.abs(micros));
  return `${sign}$${Math.floor(whole / MICROS).toLocaleString("en-US")}.${String(whole % MICROS).padStart(6, "0")}`;
}

/** The same amount without the dollar sign, for a field that edits it: "2.50". */
export function dollarsText(micros: number): string {
  return plain(Math.trunc(Math.abs(micros))).replace(/,/g, "");
}

function plain(micros: number): string {
  const dollars = Math.floor(micros / MICROS);
  let cents = String(micros % MICROS)
    .padStart(6, "0")
    .replace(/0+$/, "");
  if (cents.length < 2) cents = cents.padEnd(2, "0");
  return `${dollars.toLocaleString("en-US")}.${cents}`;
}

/**
 * Dollars as the owner types them, "2.50", "$2.50" or "3", as micro-dollars. Null when the text
 * is not an amount, or has more than six places after the point.
 */
export function microsOf(text: string): number | null {
  const match = /^\$?\s*(\d{0,9})(?:\.(\d{0,6}))?$/.exec(text.trim().replace(/,/g, ""));
  if (!match) return null;
  const [, whole = "", cents = ""] = match;
  if (whole === "" && cents === "") return null;
  return Number(whole || "0") * MICROS + Number(cents.padEnd(6, "0"));
}

/** Dollars as a number, for the core's budget_usd. Null when the text is not an amount. */
export function dollarsOf(text: string): number | null {
  const micros = microsOf(text);
  return micros === null ? null : micros / MICROS;
}
