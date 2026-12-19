"""The Python half of Geeg Harness's built-in tester (Gate 6).

The plan is `docs/HARNESS_PLAN.md`; the budget and isolation rules are ADR 0012. The package
drives `geeg-simhost` (the real orchestrator under a virtual clock), plays the N30 and the
worker phones in a discrete-event simulation, writes redacted JSON Lines traces and grades them.

Run it from `tester/` as `py -3.12 -E -s -m geeg_tester run ...` with `GEEG_EVAL=1`.

Only `geeg_tester.model` may import the Anthropic SDK, and only inside the function that makes a
real call. Nothing here opens the app's production database.
"""

TESTER_VERSION = "0.1.0"
GRADER_VERSION = "graders-1"
TRACE_FORMAT = 1
