# Reading the traces your agent already wrote

`agentcostwitness compare` accepts agent transcripts directly. No conversion step.

| Format | What it is | How it is found |
|---|---|---|
| `claude-code-session` | A Claude Code session transcript, `<session-id>.jsonl`, with its `<session-id>/subagents/*.jsonl` files | `sessionId` on user and assistant records |
| `claude-code-otel` | The OpenTelemetry export Claude Code writes itself | spans named `claude_code.*` |
| `codex-rollout` | A Codex CLI session rollout, `rollout-*.jsonl` | a `session_meta` record with `cli_version` |

Anything else is read as OTLP or Console JSON, as before. A side is read as one or the other: a side that mixes agent transcripts with OTLP or Console exports is refused (exit 64). Every existing flag still works.

```console
agentcostwitness compare \
  --baseline  path/to/baseline-sessions \
  --candidate path/to/candidate-sessions \
  --task-id   refund-order \
  --policy    policy.yaml
```

Each side is a transcript file or a folder of them (searched recursively). A session folder's sub-agent files, their
`.meta.json` files and `tool-results` files are read with the session and are not counted as runs of their own.
Add `--input-format claude-code|claude-code-otel|codex|otlp` to force a format. Auto-detection errors name what was
detected and the version field seen, and never echo file contents.

## One task per side

Each transcript is one run. Unless you pass `--task-id`, every transcript is given the same task name, so the
transcripts on one side count as repetitions of one task. If a folder mixes different tasks, group them into separate
folders, or the comparison will mix them.

## What is measured, and what is reported as missing

* Model calls, with plain input, cache reads, cache writes and output tokens kept as separate counters. The cost tool's
  `input_tokens` is the total of plain input, cache reads and cache writes. For Claude Code the plain counter excludes
  cache traffic and the three are added; for Codex the plain counter already includes cache traffic.
* A message streamed over several lines is counted once per message id. API-error placeholder messages are excluded.
* Advisor tokens billed inside a message become their own model call (a different model).
* Tool calls with name, timestamps and, where the transcript records it, the error flag. A tool result with no
  `is_error` field is reported as unknown, not as success. Codex rollouts record no tool outcome, so none is claimed.
* Wall time is first to last user or assistant record. A session left open overnight will show a long wall time.
* A counter the transcript does not contain is missing, never zero. A model-call retry count is not in any transcript
  format, so `retries` is missing, which only matters if you set a retry budget.

Codex was checked against rollouts from CLI 0.167 and 0.169. Other versions are read with the same rules and flagged.

A resumed or forked Claude Code session can copy earlier messages into a new file. Two such files are two runs, and
the copied messages are counted in both.

## Folders of sessions at scale

A folder with thousands of sessions is read one file at a time. Each transcript is measured by the same code as an OTLP export, reduced to a small row, and released, so memory holds the rows and not the sessions. There is no file cap on transcripts. A run is a session together with its sub-agent files, so the run count is the session count, not the file count.

* `--baseline-since`, `--baseline-until`, `--candidate-since`, `--candidate-until` (and `--since`, `--until` for `arw cost summary`) are UTC dates, both ends inclusive, applied to the first timestamp of the run. A file last modified before the start date is skipped without being opened.
* `--project`, `--model`, `--entrypoint`, `--min-calls`, `--max-calls` pick like-for-like runs. They apply to both sides.
* `--sample N --seed S` keeps a seeded random sample of N runs per side. The eligible files are put in a seeded order and read until N runs are kept, so a file that turns out to be unusable never shortens the sample silently.
* A file with no model call, and a file that is not a readable agent transcript, are counted and skipped. They are named once per side in the result (`selection.skipped`) and on the terminal.

What is read from a transcript besides the reader's counters, and where it comes from:

| Label | Source |
| --- | --- |
| project | the name of the folder that holds the session file (a Claude Code `projects/<name>/` folder) |
| entry point | the `entrypoint` marker on the records, read from the first 256 KiB of the file; `unknown` when absent |
| model | the model used by most calls of the run |
| session start | the earliest call of the main conversation. Sub-agent and advisor calls never count. |

The `RunRecord` the shared reader returns carries neither the entry point nor the project folder. The cost tool reads those two itself, without reading any prompt text. A reader that exposed them would let this module drop its own file peek.

Codex rollouts have no project folder and no entry-point marker in the form used here, so both are reported as `(none)` and `unknown`, and grouping by them says nothing.

The first-call fields of a Codex rollout follow the reader: its input counter already contains cache reads, so plain input is the input counter minus cache reads and the cache-write counter the reader reports. The session-start total is the reader's total input of the first call.

## Session insights

`arw cost summary` reads each Claude Code session a second time for facts the shared reader does not carry: the 5-minute and 1-hour cache-creation split of each usage record, which calls belong to which conversation thread (main or sub-agent), compaction records, what was recorded between two calls, the size of every tool result, the duration of long tool calls, and the size of each block recorded before the first call. The reader is `agent_release_witness.traces.session_facts`. It keeps numbers only, and sub-agent files are read as their own threads. See [SESSION-INSIGHTS.md](SESSION-INSIGHTS.md) for the rules and assumptions, `insights.schema.json` for the JSON, and `--no-insights` to skip the second pass.

Two time rules apply to every duration. Estate-wide quiet time (no record from any scanned session for 20 minutes, adjustable with `--quiet-gap`) is removed from wall time and tool waits. It is not removed when a gap is compared with a cache lifetime, because the provider's cache expires on clock time.
