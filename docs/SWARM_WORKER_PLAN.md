# Swarm workers: reasoning and coding only (plan, cfg Dec 16 19:22Z)

cfg: "focus on improving its reasoning and coding only as it's just a worker ... tune for the best output every time ...
give it more freedom and access to research the internet on its own ... eventually run its own test and diagnostics to
train itself and report directly to a better model for diagnoses and adjustments to testing."

Built after the bake-off. Nothing here touches the phones or the laptop until then.

## What already exists (reuse, don't rebuild)
- Worker agent in Termux (`worker-agent/agent.py`): research (web_search via DuckDuckGo, Wikipedia fallback,
  read_page, cite), coding (write-test-fix, run_python, shell in `~/work/<task>`), a per-phone work memory.
- Coordinator scorecard (`agent_hub.py`): picks the best template per phone × task type × model, tries another 1 in 10.
- Teacher (`teacher.py`): a stronger model reads failed or slow jobs and writes lessons into the shared pool (Claude by
  default, capped per day). Phones never call Claude themselves.
- Eval loop (evalbrain + grading thread): bank, code checks, Claude verdicts, picks.

## 1. Worker profile: no persona, best output
- Drop Geeg's persona and chat rules on workers. One system line per job kind (code, reason, research), each with a
  strict output contract (code block + tests; final answer on the last line; sources listed).
- Temperature 0 for code; for reasoning, 3 short samples and a majority vote on the final answer (fast models only).
- Thinking on only for level 3+ reasoning, within the 180 s limit.
- Models per phone from the bake-off picks (coding and reasoning columns only).
- Score workers only on coding and reasoning (complexity) plus tasks; chat, personality and memory are dropped
  from worker runs.

## 2. Coding environment with more freedom
- Each job gets a clean workspace with Python, pytest, ruff and git. The worker writes tests first, runs them, and fixes
  until green (up to N tries). Best-of-2 for code: keep the version that passes the most tests.
- Packages come from a wheel cache on the laptop, so they're downloaded once (saves hotspot data).
- Offline docs on each phone (Python stdlib and the top libraries) are read before going to the web.
- Limits per job: time, memory, disk and process count. No access to the laptop's private ports, other phones, the N30
  or personal memory (unchanged rule).

## 3. Internet research (a switch, off by default, written up in docs/COMMANDS.md)
- `worker_web`: when on, a worker can search and read pages on its own during a job.
- All worker web traffic goes through one small proxy on the laptop that blocks home-network addresses (LAN, the N30,
  the laptop's own ports), logs every URL per phone, and keeps a daily data cap (lower on the hotspot).
- Search: the existing DuckDuckGo + Wikipedia route first; a local SearXNG instance on the laptop later if the
  free routes keep failing (no API key, free).
- What a worker learns from the web is saved as a cited lesson in its work memory, never as a weight change.

## 4. Self-test and self-diagnosis
- When idle (charge and heat rules hold), each phone runs a short self-test from a worker bank: coding and
  reasoning cases at levels 1–5, made-up only, checked by code on the phone (tests and exact answers).
- Failures become work packets (task, attempt, error, test output: nothing personal, privacy gate on every one) and go
  through the coordinator to the stronger model.
- The stronger model diagnoses each failure type and answers with: a lesson for the pool, a prompt or template
  change for the scorecard to A/B, or a new test case. Its report also goes into the batch report.
- Held-out cases stay on the laptop and are never shown to the teacher; they are the honest check that a lesson helped.
- "Train itself" means lessons, templates, examples and test changes. Fine-tuning or any weight change stays a separate
  proposal that needs cfg's own yes; the self-test logs would be its dataset.

## 5. Measure
- Per phone: coding pass on the first try, reasoning by level, median seconds, tokens, and the gain per lesson
  (before and after, on held-out cases).
- Stable = 3 self-test rounds in a row with no drop on held-out cases.

## Build order (after the bake-off)
1. Worker profile and prompts, and worker-only scoring.
2. Coding workspace, test-first loop, wheel cache, offline docs.
3. The web switch through the laptop proxy, with a data cap.
4. Idle self-test, teacher reports and new cases.
5. Tune loop: the scorecard keeps what helps; a weekly summary to cfg.

## cfg's answers (Dec 16 19:25Z)
1. Web goes through the laptop proxy: free, and "always secured and have no room for error misclicking or redirecting
   to the wrong page". The proxy design:
   - read-only GET over https only; no POST, forms, cookies, logins or scripts; no file types that run (apk, exe, sh,
     scripts, archives): text, html, json and pdf only, size-capped;
   - a worker may fetch only a URL that the search step returned or one on a docs allowlist (python.org, docs of the
     libraries in the wheel cache, wikipedia, MDN, readthedocs, pypi, github raw/docs); no URLs the model makes up;
   - every redirect hop is checked again against the same rules, and a redirect to another site is refused unless that
     site is also allowed; at most 3 hops;
   - the host's resolved address is checked each time, so nothing reaches the home network, the laptop's own ports, the
     N30 or another phone;
   - every request is logged per phone (URL, status, bytes, why allowed); refusals are logged too.
2. Reports go to Opus through the capped teacher route.
3. No data cap at home. On the hotspot, 50 MB a day per phone until cfg says otherwise.

## Questions for cfg (answered above)
1. Web route for workers: (a) through a laptop proxy with logging and a daily data cap (recommended); (b) straight from
   each phone's Wi-Fi.
2. Stronger model that gets the reports: (a) Claude Opus through the existing capped teacher route (recommended);
   (b) the API-key loop's model, which costs money per call.
3. Daily web data cap per phone: (a) 50 MB on the hotspot and 500 MB at home (recommended); (b) no cap at home.

Prior work this follows in shape: Reflexion (verbal lessons, no weight change), a self-improving coding agent
(arXiv 2504.15228), accumulated behavioural rules (closed-loop rule lists), SearXNG as a free self-hosted search API.
