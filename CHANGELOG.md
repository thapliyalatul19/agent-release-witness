# Changelog

## 0.1.1

No change to what the tools do: the code under `src/` differs from 0.1.0 only in the version number. This release changes how the project is built, tested and published, and fixes one example.

### Publishing and checks

- New workflow `.github/workflows/release.yml` publishes to PyPI from a GitHub release with PyPI Trusted Publishing. No PyPI password or upload token is stored. The upload job runs only in the `pypi` environment, which needs the maintainer's approval and accepts only `v*` tags. Before it uploads, the workflow checks that the tag is on `main`, builds one source archive and one wheel, runs `twine check --strict`, checks that the version inside both files equals the tag (`tools/check_dist_version.py`), installs the wheel in an empty environment and runs `arw --version` and `arw demo` offline.
- New workflow `.github/workflows/ci.yml` runs on every push to `main` and every pull request: all eight test suites on Ubuntu with Python 3.10, 3.11, 3.12 and 3.13 and on Windows with Python 3.13, and a build with `twine check --strict`. Its first hosted run on `main` passed in all six jobs.
- New `RELEASING.md` lists the steps of a release, how to retry a failed one and how to roll one back.
- `SECURITY.md` now points to GitHub's private vulnerability reporting (the repository's Security tab) and explains how releases are published.

### Dependencies

- `packages/incident-forensics/examples/regression-161/requirements.txt` raises the pins that GitHub flagged, to the first patched release: `anyio` 4.6.2.post1 to 4.14.2, `certifi` 2024.8.30 to 2026.10.18, `h11` 0.14.0 to 0.16.0, `idna` 3.10 to 3.15 and `pytest` 8.3.3 to 9.0.3. `httpcore` goes from 1.0.7 to 1.0.9 because `h11` 0.16.0 needs it, and `pygments` 2.21.0 is added because `pytest` 9 needs it. The old Pydantic AI source that the example tests is downloaded by commit id and is unchanged. The example gives the same result as before: the parent commit fails with `Missing tool replies: ['call_2']` and the fix commit passes. `verification.json` was recorded again from that run; only `requirements_sha256` changed.

### Documentation

- Sample outputs in `packages/costwitness/README.md`, `packages/aiops-pack/README.md` and `packages/grantwitness/README.md`, and the version lines in `packages/costwitness/docs/`, now show 0.1.1, as the tools print it. Folders of recorded sample output (`*-demo`, `example-report`, `action-fixtures`) are unchanged and still say 0.1.0, the version that recorded them.

### Fixed

- `packages/incident-forensics/examples/regression-161/verify.py` failed when run from a clone as its README says, with `No module named 'agent_release_witness'`, because it put only the incident-forensics source on the import path. It now also adds the repository's `src` folder.

## 0.1.0 - first public release

Everything below ships in 0.1.0. The first section lists the work added after the first internal build; the section
"First internal build" lists that build.

### Forensics

- `arw forensics survey` prints the number of files it will read and a progress line every 10 seconds to stderr; stdout and the report files are unchanged.

### Tests

- Tests that need the MCP SDK now skip, with the reason, when it cannot be imported (a missing package or a blocked `pydantic_core` DLL) instead of failing.

### Recording

- `arw record` is one recorder for an MCP stdio server. It forwards every byte unchanged and writes `events.ndjson`: the full tool catalog with input schemas, each call's request and result, and a session end. A request is written before it is forwarded.
- Every reader says whether a recording is whole: `complete`, `incomplete` or `unknown`, with reasons. A recording is incomplete when it has no session end, a gap in its sequence numbers, lost writes or stream lines, a call with no reply or a reply with no call, or lines that are not JSON. A log in an older format has no session records, so it is `unknown`.
- `statewitness tap` and `grantwitness tap` are now thin wrappers over the recorder. Every tool reads the new and the older log formats, also mixed in one file.
- One recording feeds the state, the schema-change and the unused-tool checks: `arw record` once, then `arw state ... --calls`, `arw mcp ... --from-events` and `arw grant audit`.

### Trace readers

- Built-in readers for three agent traces, used by the cost and forensics tools and detected from the content of the file: Claude Code session files, Claude Code OpenTelemetry exports and Codex rollouts. See `packages/costwitness/docs/AGENT-TRANSCRIPTS.md`.

### Verdicts

- GrantWitness: a declared limit that cannot be checked (the value was recorded redacted, the argument is missing, or the value cannot be compared) gives `LIMIT_UNCHECKABLE` and an `INCONCLUSIVE` result, never `PASS`.
- GrantWitness: a source log that is known to be incomplete gives `CAPTURE_INCOMPLETE` (medium, never fails the gate) and an `INCONCLUSIVE` result unless a real violation makes it `FAIL`. An "unused" finding from such a log says it may be wrong. A log of an older format never triggers it, so existing evidence is unchanged. Every report format says so, and the JSON has `incomplete_sources`.
- GrantWitness: findings on a new-format log cite the real file line of the call. Logs of an older format still cite the record position.
- StateWitness: when the call log is incomplete, any cause taken from the call log says so, a warning shows in every report, and the JSON has `call_log_completeness`. The verdict is never changed by it: it comes from the state snapshots.
- StateWitness: a run that gives no answer is no longer a failure claim. A spec can say what a failure looks like with `claim.failure_regex` (the output) and `claim.failure_equals` (the file named by `claim.file`). If success does not match, a failure marker is declared and none matches, the claim is none, and so is a run that timed out. The verdict is the new `NO_CLAIM`, exit code 4, with the state facts still shown (required changes present, changes found in state). A spec with no failure marker behaves exactly as before.
- StateWitness: `statewitness check --claim none`, and `claim(None)` in the Python API, record a run with no answer.
- GateWitness reads a `NO_CLAIM` state result as inconclusive (the check is incomplete, so the gate result is `INCOMPLETE`), never as a pass.

### Fixes and cleanup

- Every tool's `--version` prints the one package version and the tool's name. Before, Agent Incident Forensics printed its own number.
- `check_public_traces.py` (Agent Incident Forensics) checks each public source on its own and names any that fail. The Microsoft Agent Framework issue now answers HTTP 404, and the check says so. `--from-dir` accepts saved reports as well as raw exports.
- The StateWitness demo prints the install line for the one package: `pip install "agent-release-witness[live]"`.
- The regression tutorial and the regression-test guide use `arw forensics`. The zipapp builder and the `.pyz` references are gone.
- Removed what could not work after the merge: the GateWitness `action.yml` (a root GitHub Action is a later job), the per-package Docker and Windows release scripts of the cost tool, a follow-up note about the old AIOps bundle, and the per-package changelogs and release notes.
- `packages/aiops-pack/VALIDATION.md` now lists only what was run again and what was not.
- The test runner no longer stops on characters the console cannot print.

### Cost check on real session folders

- `arw cost compare` reads a folder of Claude Code or Codex sessions one file at a time. The 256-file cap is gone for transcripts, and a few thousand sessions stream in minutes. OTLP and Console exports keep their limits.
- One folder can be both sides: `--baseline-since`, `--baseline-until`, `--candidate-since`, `--candidate-until` take UTC dates. Filters pick like-for-like runs on both sides: `--project`, `--model`, `--entrypoint`, `--min-calls`, `--max-calls`. `--sample N --seed S` is a stated, repeatable sample: size, seed and files examined are printed and written to `result.json` under `selection`.
- New measurements, usable in a budget: `first_call_tokens`, `first_call_input`, `first_call_cache_write`, `first_call_cache_read`, the first model call of each run with plain input, cache write and cache read kept apart.
- New finding `MIX_SHIFT`: when the overall change is mostly a different mix of runs (project, model, entry point, with or without sub-agents), the within-group comparison is shown and the result is inconclusive. The rule is in the cost README.
- Files with no model call, and files that are not readable transcripts, are counted and named once per side and no longer make the comparison inconclusive. A side is inconclusive only when more than half of the opened files were unusable.
- A side that mixes agent transcripts with OTLP or Console exports is refused (exit 64).
- Terminal findings that differ only by side are merged and carry the reason, metric and run count, so one line no longer repeats.
- Names (tool, model, project, entry point) are readable by default for agent transcripts and hashed with `--hash-labels`. OTLP exports stay hashed by default.
- New `arw cost summary DIR [--since --until] [--by project|model|kind|entrypoint] [--top N]`: calls and tokens by kind per group, main versus sub-agent, median tokens per call, session-start quartiles, and the most expensive runs with a one-line mechanical reason. Counts only.
- The result schema lists the four new metrics, `MIX_SHIFT`, and the `selection` and `mix_shift` fields. Tests changed: `test_schema` now expects the twelve documented metrics plus the four session-start ones; `test_transcripts` passes `--hash-labels` where it checks that labels are hashed; `test_compare` takes `tmp_path` and adds a `MIX_SHIFT` scenario so every declared finding code is still emitted by a real measurement.

### State: claims checked after the fact

- New `arw state verify CLAIMS [--receipt FILE]`: needs no before-snapshot. Claims are a commit in a repo, a file, a command, a SQLite value or an HTTP endpoint. Each is `TRUE`, `FALSE` or `CANNOT_CHECK` with a reason. A probe that cannot run is never a false claim.
- A commit claim can carry a run window. A real commit made outside it is `TRUE_BUT_NOT_THIS_RUN`.
- Exit codes: 0 all true, 1 any false or not made by this run, 3 none false but some could not be checked, 64 usage error. All report formats (`--json`, `--md`, `--junit`, `--html`).
- Commands in a claims file or receipt are re-run only with `--run-commands`; otherwise they are `CANNOT_CHECK`.
- New `arw state receipt`: writes the small receipt a worker leaves at the end of a run (repo, commits, files written, test command and exit code, run window). `arw state verify --receipt FILE` checks it.

### Gate

- `arw gate` reads a `statewitness verify` result as a `statewitness` check: a `FALSE` claim (`CLAIM_FALSE`) or a claim the run did not make (`CLAIM_NOT_THIS_RUN`) blocks, and a claim that could not be checked makes the check incomplete.
- `arw gate check` stays policy-only. Evidence files passed after the policy, or in place of it, now exit 64 with the exact commands to use (`arw gate init`, `arw gate inspect`) instead of an argparse message.

### Carried over from the per-package changelogs

- StateWitness: seven verdicts from a before and after snapshot of real state (`VERIFIED`, `FALSE_SUCCESS`, `SIDE_EFFECTS`, `FALSE_FAILURE`, `DIRTY_FAILURE`, `HONEST_FAILURE`, `UNVERIFIABLE`); readers for SQLite, a file, a folder, an HTTP GET and command output; expectations `changed`, `added`, `removed`, `value`, `call`, `unchanged`; a strict frame by default, with `allow`, `ignore` and `redact` lists; seven cause codes from the call log.
- GrantWitness: findings `UNGRANTED_CALL`, `UNLISTED_CALL`, `LIMIT_EXCEEDED`, `UNUSED_GRANT`, `EXPOSED_UNGRANTED`, `STALE_GRANT`; risk from MCP tool annotations; a policy with an allowlist, argument limits, risk overrides and `accept_unused`; `--suggest`, `snapshot`, `tap`, `--redact`.
- GateWitness: `PASS`, `BLOCKED` or `INCOMPLETE` from a policy file and evidence files; missing, unreadable, stale, wrong-kind and inconclusive evidence never pass; waivers need a check, a code, a reason, an owner and an expiry date.
- AgentCostWitness: OTLP JSON and Python SDK console import, explicit task matching, fixed-rate token pricing from a dated user-owned file, budgets with inconclusive and single-sample handling, and terminal, HTML and JSON reports.

### Transcript checks: unused tools and rejected calls

- `arw grant audit` reads Claude Code session transcripts (a file or a folder, searched recursively) with `--since`, `--until`, `--project`, `--exclude-project` and `--no-subagents`. Each session is judged on the tools it was offered (the request's tool list and the deferred-tools attachments), so a worker that held 15 tools is no longer charged with 250. The report gives the share of sessions that held MCP tools and called none of them, a per-server rollup with a whole-server-zero-calls flag, per-tool detail grouped by server, and a context-cost estimate with its rule (characters divided by 4; unknown sizes are never zero). Sub-agent files are attributed to their parent session by folder name. Text, Markdown, HTML and JSON.
- `arw forensics survey` streams a folder of Claude Code transcripts and classifies every errored tool result: blocked by a hook, permission denied, harness or validation rule, user interrupt, the tool's own failure, unknown. Classification uses the record structure first (the permission decision the harness writes next to a result) and text patterns second; the rules and patterns are in `packages/incident-forensics/docs/rejected-calls.md`. It reports the error rate by class, retries after a rejection (identical, close variant at a stated similarity of 0.8, different; median gap) split by class, the top tools by error count and by error rate with a minimum-calls floor, the top blocking hooks, Stop-hook blocks and the size of the follow-up model calls they force, main sessions against sub-agents, and calls to tool names that were never offered. Retries are measured from the next call issued after the result came back, and the same measure taken as the next call in file order is shown beside it, with the parallel sibling calls it contains counted. `--hook-pattern REGEX` finds and names hooks that refuse in plain text. Result text is never printed; `--include-excerpts` adds redacted excerpts.
- `arw forensics analyze` on a Claude Code session now groups its findings by class and tool (count, first and last transcript line, hook name, retry chains, Stop-hook blocks, calls to tools that were never offered) instead of repeating one sentence per failed span, and its summary line says whether sub-agent files were read. Other inputs are unchanged.
- The trace readers gain a streaming scanner (`agent_release_witness.traces.session_scan`) and the error classifier (`error_classes`). A few thousand transcripts take about a minute and under 150 MB.

### Session insights in the cost tool

- `arw cost summary` on Claude Code session folders adds six checks below the token table (`--no-insights` skips them): context pressure (sessions that pass a context threshold, default 250,000 tokens, and never compact or drop context by half, with the share of cache-read tokens on those calls, stated as a ceiling and not a measurement); cache lifetime (cache written at the 1-hour lifetime against the benefit of reads that arrived after more than 5 minutes and within the hour, whether the premium exceeded the benefit, cache written and never read again, and mid-session rewrites with the compaction, model switch, queued input or idle gap the transcript shows before them); session-start cost (first-call and short-session share of cache writes, and the characters and estimated tokens of each always-loaded block); sub-agent value (starting context, input-side tokens, weighted cost, answer length, ended on a tool error or refusal, sessions where sub-agents outspent the parent, dispatch error rate); results carried as context (tool-result sizes by tool, harness truncation, estimated share of cache reads that is tool-result text); and waiting inside turns (tool calls of 300 s or more, sleep and poll loops told apart by a category label only).
- Estate-wide quiet time, spans of 20 minutes or more in which no scanned session recorded anything, is removed from tool-wait and wall-time measurements, with raw and adjusted both shown. It is not removed from cache gaps, because the cache expires on clock time. `--quiet-gap 0` turns it off.
- The cost weights used to compare cache choices are a documented default (input 1, output 5, 5-minute write 1.25, 1-hour write 2.0, read 0.1), not a provider fact, and are printed in every output. `--cost-weights` overrides them.
- New flags on `summary` and `compare`: `--context-threshold`, `--wait-threshold`, `--quiet-gap`, `--cache-lifetimes`, `--short-session-calls`, `--chars-per-token`, `--cost-weights`.
- `arw cost compare` can budget nine new per-run measurements for Claude Code transcripts: `peak_context_tokens`, `cache_read_above_threshold`, `cache_write_long_tokens`, `cache_write_unread_tokens`, `cache_rewrite_tokens`, `sub_agent_input_tokens`, `tool_result_chars`, `tool_wait_ms` and `active_wall_time_ms`. The second pass over each session runs only when a policy names one. `result.schema.json` lists them; `insights.schema.json` describes the summary's `insights` object.
- New reader `agent_release_witness.traces.session_facts`: per-session facts the neutral run record does not carry (cache-lifetime split, per-thread calls, compaction records, tool-result sizes, long tool calls, start blocks). It keeps numbers only.
- Rules and assumptions: `packages/costwitness/docs/SESSION-INSIGHTS.md`.

### State: a run's claims against its own session files

- New `arw state claims PATH`: reads Claude Code session files (sub-agents too) and Codex rollouts, finds each run's final answer, detects claims that can be checked (tests, build or checks pass; a commit was made; a file was written or changed at a named path) and judges each against the commands and calls in the same transcript. Verdicts: `SUPPORTED`, `CONTRADICTED`, `NO_EVIDENCE`, `UNCLASSIFIABLE` (a command that might be the evidence is not recognised, or its exit status is hidden by a pipe), and for commits `CITES_EXISTING` (a hash that no commit command of the run produced).
- Detection is rule-based and conservative: a denial, a hedge or a reported failure in the same sentence ("tests do not pass", "I did not commit", "should pass once", "2 tests fail") is not a claim. Users add test and commit wrappers with `--test-command`, `--commit-command` or a config file, and extra phrases with `--claim-pattern`.
- Reports in text, JSON, Markdown, JUnit and HTML give counts per claim kind and verdict, main sessions against sub-agents, per project, and the contradicted claims with `file:line` references to the claim and to the evidence. They never print a command, a path or a sentence; `--excerpts` adds short redacted excerpts and `--show-wrappers` the script names behind unclassifiable claims.
- Exit codes follow `arw state verify`: 0 all supported, 1 contradicted or cites a hash the run did not make, 3 only missing or unclassifiable evidence, 4 no claim, 64 usage.
- GateWitness reads the JSON: contradicted claims and cited hashes block; `NO_EVIDENCE`, `UNCLASSIFIABLE` and `NO_CLAIM` are incomplete evidence.
- A streaming scanner (`traces/claim_scan.py`) reads a 15 GB folder of 14,000 session files in minutes.

### Transcript checks: skills, agent types, hooks and guards

- `arw grant audit` on Claude Code sessions now also judges, per session, the skills and the agent types the session was offered: listed in N sessions, invoked in M, never invoked; the share of sessions that invoked any skill (also among sessions with at least 5 tool calls, and by entry point); agent types never dispatched; and a listed agent type whose dispatches were refused at a high rate (`--refused-rate`, default 0.9, with `--refused-min` dispatches, default 5) as its own finding. A slash command for a listed skill counts as a use and is reported apart from the agent's own `Skill` calls. The size of each listing is reported in characters and estimated tokens (characters / 3.6), with the unused part. `--exempt-skill` and `--exempt-file` mark skills that are rare on purpose.
- `arw forensics survey` has a hook section: per hook and per event, runs, median, p95 and max run time, cancelled runs and the seconds they lost, crashes classed as launch failure, timeout, script exception or other, and policy blocks counted apart; findings for a slow per-call hook (`--hook-median-s`), cancelled hooks, a crash repeated with the same error (`--hook-repeat-min`) and total hook time against tool time. Records that name a hook only by position are reported as a share and grouped by event and tool; no name is guessed. Durations are raw (no quiet-time removal). `arw forensics analyze` adds a compact hook finding for one session.
- `arw forensics survey --hooks-config FILE` reads only event, matcher and command basename from a hooks configuration (never a command line) and flags a tool matcher that names no tool offered or called in the scanned sessions and configured hooks with no recorded run.
- After a hook block, the survey classifies the agent's next call (within 3 calls and 180 s after the result, siblings excluded) as the same call again, narrowed, changed form, abandoned or unknown, per hook and overall. Narrowing or changing to the form the guard asks for is reported as the guard working, not as waste; the old "wasted retries" wording is gone.
- The session scanner (`traces/session_scan.py`) collects hook runs, listings, slash commands and guard follow-ups on request (`collect_hooks`, `collect_listings`, `collect_guard`; off by default). New helpers: `traces/hook_records.py` and `traces/guard_follow.py`.

### Documentation

- The README has a "What it found on a real setup" section (the session checks run on the author's own agent sessions), the Study 1 result, and the new known limits.

### First internal build

First version of the single repository.

- One package, `agent-release-witness`, holds the seven tools. One command, `arw`, opens each of them.
- `arw demo` replays ten recorded real-agent runs offline and runs every check on them again. It writes one HTML report and the list of commands it ran.
- The demo evidence holds no session id and no machine path. `tools/build_demo_evidence.py` builds it from the raw run folders and stops if a private string survives.
- The release gate no longer counts a finding as blocking when the tool that wrote it marked it `blocking: false`. Before, a "no price file" note from the cost check was counted as a blocker.
- The cost check in the demo uses budgets on tokens and model calls. No price file is used.
- The AIOps pack imports StateWitness and PyYAML the normal way. The bundled copies are gone.
- Licence changed from MIT to Apache-2.0 before the first release.
