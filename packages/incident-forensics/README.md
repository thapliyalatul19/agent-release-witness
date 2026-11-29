# Agent Incident Forensics

**What exactly happened in this failed agent run, and will the fix stay fixed?**

Agent Incident Forensics reads an OpenTelemetry trace of a failed run and writes a timeline and findings you can check. It can also turn a saved Pydantic AI message history into a pytest test, so the failure stays covered in CI.

It is one of the seven tools in Agent Release Witness. You run it as `arw forensics`. The old command name `incident-forensics` still works and does the same.

```console
pip install agent-release-witness
arw forensics demo
arw forensics analyze incident-forensics-demo/duplicate.otlp.json --mapping incident-forensics-demo/mapping.json
```

The last command prints `Multiple records observed` and writes `case-review`-style output to `incident-report/` (`report.html` and `evidence.json`).

| What you have | Command | What you get |
| --- | --- | --- |
| An OpenTelemetry trace export | `arw forensics analyze` | A standalone HTML timeline and JSON findings linked to source spans, with optional service-receipt checks for retried writes |
| A saved Pydantic AI message history and a Python agent to test | `arw forensics export-test` | A reviewable JSON fixture and a pytest test that reruns your application with the recorded model replies |

The trace commands use only the Python standard library. The exported test runs in your application's test environment with pytest and Pydantic AI. The test keeps working after you remove the generator.

## Export your first regression test

The tutorial includes a Pydantic AI history in which the model asked for priority-2 routing and the application assigned the wrong queue. The test replays the two recorded model replies through the corrected routing tool and asserts which queue it picks. Use a fresh virtual environment, and run these commands from a clone of this repository:

```console
cd packages/incident-forensics/examples/regression-tutorial
python -m pip install -r requirements.txt
arw forensics export-test history.json --target alert_app:run_case --assertion alert_app:assert_p2_pages_on_call --out generated
python -m pytest -q generated/test_regression.py
```

The single test should pass. In `alert_app.py`, change the priority comparison from `<= 2` to `< 2`. The same test then fails, even though the recorded model still replies "Routing complete." See the [tutorial and capture script](examples/regression-tutorial/README.md).

For your own agent, export one sanitised message history. Point the command at a small adapter that accepts the supplied model and prompt, and say what your application should do. Your tool and validator code runs during the test. Install test doubles for external services in the adapter. The exporter reads JSON and writes files locally. See the [guide to capturing histories, writing assertions and supported inputs](docs/regression-tests.md).

## An independently reported regression

In Pydantic AI issue #161 a model issued two structured-result tool calls. The first had an invalid argument. The framework's next request accounted for only one call ID, and the provider rejected that request. The bundled example rebuilds the two reported calls and captures the retry history from the old SDK. The test checks that each original call ID gets one reply. [Original issue](https://github.com/pydantic/pydantic-ai/issues/161) · [Merged fix](https://github.com/pydantic/pydantic-ai/pull/184)

| Pydantic AI revision | Same generated pytest and fixture |
| --- | --- |
| `e993c2d8` · parent of the fix | Fails on the missing reply for `call_2` |
| `70105cbf` · merged fix | Passes |

The verifier downloads the two revisions from GitHub by commit id, regenerates the case, compares the files byte for byte, and checks the specific failure on the parent. It needs git and network access. Both test runs happen offline in a temporary environment, stop at the provider request boundary and need no live API. See [how to reproduce the comparison](examples/regression-161/README.md).

## Inspect an incident report

The incident timeline marks failed calls, retries and exception events in an OTLP export. For a retried write, it can link client attempts to committed-record receipts and count the distinct records actually observed. [Open the example report](docs/index.html).

## Bring a trace

```console
arw forensics list traces.jsonl
arw forensics analyze traces.jsonl
```

Open `incident-report/report.html`. Use `--trace-id ID` if the export holds several traces. Add `--show-labels` to see the original service and span names for a local investigation. Each finding in the HTML links to its timeline entry. The source column gives its position in the input batch.

The command reads OTLP trace JSON with `resourceSpans`, either as one document or as newline-separated batches. This includes the older `instrumentationLibrarySpans` field. The input can come from a trace backend that exports OTLP JSON, or from a Collector with the file exporter. In an existing Collector configuration, define a file exporter as below, then add `file/incidents` to the exporters of the traces pipeline you already have. Choose a path the Collector process can write. See the [Collector file exporter](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/main/exporter/fileexporter).

```yaml
exporters:
  file/incidents:
    path: /var/lib/otelcol/incident-traces.jsonl
    format: json
```

**Your agent's own transcript works too.** `list` and `analyze` also read what Claude Code and Codex write, with no conversion: a Claude Code session file (`<session-id>.jsonl`), the OpenTelemetry export Claude Code writes itself, and a Codex rollout (`rollout-*.jsonl`). The format is detected from the content. `--input-format auto|otlp|claude-code|claude-code-otel|codex` forces one. A transcript shows tool and model names by default (`--hide-labels` hides them), because the point is to read what the agent did. For OTLP exports the default is the reverse.

```console
arw forensics list rollout-2026-01-01T11-00-00-synthetic.jsonl
arw forensics analyze rollout-2026-01-01T11-00-00-synthetic.jsonl --out report-codex
```

```text
TRACE ID                          SPANS  ERROR STATUS  ELAPSED
f46c565c771d49d9e56af623e3754c85      5             0  9 s
Trace timeline
5 spans, 0 findings.
report-codex\report.html
report-codex\evidence.json
```

That output is from a synthetic rollout written for the check, not from a real session. A transcript records what the agent and its tools did, not what a downstream system committed, so a transcript report cannot confirm a write. For that, supply a receipt mapping against an OTLP export as below. A Codex rollout carries no tool success flag, so its report shows no tool errors. The [cost check](../costwitness/docs/AGENT-TRANSCRIPTS.md) reads the same files.

Span status, standard exception events, recognised timeout types, HTTP error codes, HTTP resend counts and missing parents work with ordinary telemetry. The timeline marks tool and model spans where their attributes allow it. A resend can also follow a redirect or an authentication challenge. Repeated tool names alone do not establish a retry.

### What a transcript report says

For a Claude Code session, `analyze` groups its findings instead of repeating one sentence per failed call. Each tool error is classified (blocked by a hook, permission denied, harness or validation rule, user interrupt, the tool's own failure, unknown) and the findings are one line per class and tool with the count, the first and last transcript line, the hook that blocked it when a record or the text names one, and what the agent did next. Retry chains (the same tool again, with the same or near-identical arguments, right after an error) and Stop-hook blocks are separate findings, and so is a call to a tool name the session's own tool list never contained. The first line says whether sub-agent files were read. Result text is never copied into the report; `--hook-pattern REGEX` adds a pattern for hooks that word their refusal in plain text and leave no record structure (group 1 names the hook).

```console
arw forensics analyze sess-aaaa.jsonl --out report
```

```text
8 of 10 tool calls errored: 1 blocked by a hook, 1 permission denied, 1 harness or validation rule, 2 user interrupt, 2 the tool's own failure, 1 unknown (the session file plus 1 sub-agent file)
21 spans, 10 findings.
rep1\report.html
rep1\evidence.json
```

The classification rules, the text patterns and the retry definition are in [docs/rejected-calls.md](docs/rejected-calls.md).

## Survey rejected calls across many sessions

```console
arw forensics survey ~/.claude/projects --since 2026-11-12 --until 2026-11-18 --exclude-project scratch
```

`survey` streams every session transcript under a folder (sub-agent files included, attributed to their session by folder name) and answers four questions (and, in the sections after the retry tables, what the hooks cost and how the agent reacted to a block): which tool calls were rejected and by what (a hook, the permission system, a harness rule, the user, or the tool itself), what the agent did next, which tools and hooks cause the most rejections, and what a Stop-hook block costs in follow-up model calls. Filters: `--since`, `--until` (UTC days, `--until` inclusive), `--project TEXT`, `--exclude-project TEXT`, `--no-subagents`, `--min-calls N` (the floor for the error-rate ranking, default 30), `--top N`, `--hook-pattern REGEX`, `--hooks-config FILE`, `--hook-median-s SECONDS`, `--hook-repeat-min N`. Output: the terminal text, plus `--json`, `--md` and `--html` files. A few thousand files take about a minute and tens of megabytes. Progress goes to stderr (the file count first, then a line at least every 10 seconds), so stdout and the report files are unchanged. It prints tool names, hook names and counts only; `--include-excerpts` adds short excerpts with paths, ids and numbers replaced.

The retry table is measured from the next call issued after the result came back. A second table repeats the measure as "the next call in file order", which includes parallel sibling calls from the same model message; those cannot be reactions to the error, and the report counts them. An excerpt of the report on synthetic sessions:

```text
Errored calls by class
----------------------
Unknown share: 11.1% of errors (no rule matched; reported as is, never folded into another class).
Classes come from record structure first (permission decision, hook records), then text patterns. Result text is never printed.
  class                       errors  of all calls  of errors  main  sub-agent
  --------------------------  ------  ------------  ---------  ----  ---------
  blocked by a hook                1         7.69%      11.1%     1          0
  permission denied                1         7.69%      11.1%     1          0
  harness or validation rule       1         7.69%      11.1%     1          0
  user interrupt                   2        15.38%      22.2%     1          1
  the tool's own failure           3        23.08%      33.3%     3          0
  unknown                          1         7.69%      11.1%     1          0

Retries after a rejection (the next call issued after the result came back)
---------------------------------------------------------------------------
Close variant = the same tool with arguments at least 80% similar (difflib ratio over the sorted JSON of the arguments, first 2,000 characters), not identical. Gap = result time to the next call's time. Arguments are compared in memory and never printed.
  after a ...                 errors  followed by a call  same tool  identical  close variant  different  median gap
  --------------------------  ------  ------------------  ---------  ---------  -------------  ---------  ----------
  blocked by a hook                1                   1     100.0%       0.0%         100.0%       0.0%       1.0 s
  permission denied                1                   1     100.0%     100.0%           0.0%       0.0%       1.0 s
  harness or validation rule       1                   1       0.0%       0.0%           0.0%     100.0%       1.0 s
  user interrupt                   2                   0          -          -              -          -           -
  the tool's own failure           3                   2       0.0%       0.0%           0.0%     100.0%       1.2 s
  unknown                          1                   1       0.0%       0.0%           0.0%     100.0%       1.0 s
  all classes                      9                   6      33.3%      16.7%          16.7%      66.7%       1.0 s
```

### Hook cost, hook health and guard compliance

The same pass reads the hook records a session carries and adds three things to the survey (a compact version of the hook summary and the guard wording also appears in `analyze` for one session).

**Hook cost and health.** Per hook: runs, median, p95 and max run time, cancelled runs and the seconds they lost, crashes and policy blocks, and the same per event type (session start, prompt submit, pre-tool, post-tool, stop). A hook is named by the script or program in its command. A crash is a non-blocking hook error, classed as an interpreter or launch failure (exit code 126 or 127, "could not be started", "error launching", "not enough quota"), a timeout, a script exception (a PowerShell, Python or Node error message) or other, from the exit code and the first message line; the stderr text itself is never printed. A block is a hook doing its job and is counted apart from crashes. Findings: a per-call hook (pre or post tool) whose median is over `--hook-median-s` seconds (default 1), cancelled hooks and the time they lost, a hook that crashed with the same error at least `--hook-repeat-min` times (default 3), and the total hook time beside total tool time (call to result, which includes the pre-tool hooks; calls longer than an hour are kept out and counted apart because a sleeping laptop looks like a very long call). Some records name a hook only by position (`command hook 3`) or not at all. The survey reports that share, groups those runs as `(unnamed: <event> on <tool>)` and never guesses a name. Stop-hook runs come from the `stop_hook_summary` records, which list every hook that ran; the Stop attachments exist only for hooks that produced output and are not added. **Durations are raw:** this package does not remove laptop-sleep time (the harness measures each hook's own duration, so sleep rarely inflates it, and each cancelled hook is shown with its time lost). `costwitness` has an estate-wide quiet-time rule for call durations.

**Dead matchers.** `--hooks-config FILE` takes the hooks block of a Claude Code settings file (the whole settings file works too). Only each entry's event, matcher and command basename are read; a command line, which can hold secrets, is reduced to its program or script name at once. A tool-event matcher (pre-tool, post-tool, post-tool-failure) that names no tool offered or called in the scanned sessions is flagged, and so is a configured hook with no recorded run in the window. Runs recorded by position cannot be matched to an entry, so the report says when a "never ran" hook could be among them. The configuration is today's file judged against the window's sessions.

**Guard compliance.** After a hook blocks a call, the survey reads the agent's reaction from up to three calls after the result, within 180 seconds, and classes it as the same call again, narrowed (same tool and target, smaller), changed form (another tool or form for the same aim), abandoned or unknown. An agent that changes to the form the guard demands is the guard working, so a narrowed call or a changed form that was not blocked again counts as followed the guard. The classification rules are in [docs/rejected-calls.md](docs/rejected-calls.md#what-the-agent-did-after-a-hook-block).

```text
Guard compliance after a hook block
-----------------------------------
2 hook blocks. 1 (50.0%) were followed by a narrowed call or a changed form that was not blocked again: that is the guard working. 1 (50.0%) were followed by the same call again (1 of them as the very next call; 0 then went through); 0 abandoned; 0 unreadable.

  hook        blocks  same call again  narrowed  changed form  abandoned  unknown  followed the guard  share
  ----------  ------  ---------------  --------  ------------  ---------  -------  ------------------  -----
  all blocks       2                1         1             0          0        0                   1    50%
  guard-demo       2                1         1             0          0        0                   1    50%
```

```text
  event             runs  median s  p95 s  max s  total s  cancelled  seconds lost  crashes  blocks  unnamed runs
  ----------------  ----  --------  -----  -----  -------  ---------  ------------  -------  ------  ------------
  SessionStart         2     10.00  12.00  12.00    20.00          2            20        0       0             0
  PreToolUse          12      0.25   1.60   1.60     7.40          0             0        2       2             4
  Stop                 6      0.65   0.90   0.90     2.60          0             0        3       1             2
  PostToolUse          3      0.10   0.10   0.10     0.30          0             0        0       0             0
  UserPromptSubmit     1      0.10   0.10   0.10     0.10          0             0        1       0             0

  hook                           event             runs  median s  p95 s  max s  total s  cancelled  seconds lost  crashes  blocks
  -----------------------------  ----------------  ----  --------  -----  -----  -------  ---------  ------------  -------  ------
  slow-start.ps1                 SessionStart         2     10.00  12.00  12.00    20.00          2            20        0       0
  pre-demo.ps1                   PreToolUse           4      1.45   1.60   1.60     5.80          0             0        0       0
  stop-demo.ps1                  Stop                 2      0.90   0.90   0.90     1.80          0             0        0       0
  (unnamed: PreToolUse on Bash)  PreToolUse           4      0.20   0.20   0.20     0.80          0             0        0       0
  (unnamed: Stop)                Stop                 2      0.40   0.40   0.40     0.80          0             0        0       0
  guard-demo.ps1                 PreToolUse           2      0.30   0.30   0.30     0.60          0             0        0       2

  hook              event             crashes  interpreter or launch failure  timeout  script exception  other  exit codes
  ----------------  ----------------  -------  -----------------------------  -------  ----------------  -----  ----------
  crash-repeat.ps1  Stop                    3                              0        0                 3      0  1x3
  launcher.ps1      PreToolUse              2                              2        0                 0      0  126x2
  odd.ps1           UserPromptSubmit        1                              0        0                 0      1  2x1
```

```text
Configured hooks: dead matchers and hooks that never ran
--------------------------------------------------------
6 configured hook entries (one per command) read from the hooks configuration; only event, matcher and the command's program or script name are read, never the command line.
1 entry has a tool matcher that names no tool offered or called in the scanned sessions; 2 entries have no recorded run in the window by name (2 of them could be among the 6 runs recorded by position only).

  event         matcher                  hook              tools matched  named runs in window  finding
  ------------  -----------------------  ----------------  -------------  --------------------  ----------------------------------------------
  PreToolUse    Bash                     pre-demo.ps1                  1                     4
  PreToolUse    NoSuchTool|OtherMissing  dead-matcher.ps1              0                     0  matcher names no tool offered or called in th~
  PreToolUse    Edit|Write               never-ran.ps1                 1                     0  no run recorded by name (may be among the run~
  PreToolUse                             guard-demo.ps1                2                     2
  SessionStart  startup|resume           slow-start.ps1                -                     2
  Stop                                   stop-demo.ps1                 -                     2
```

These tables are the real output of `arw forensics survey projects --hooks-config settings.json` on one synthetic session written for the check (`tests/hook_synth.py`, `tests/test_hooks.py`).

## Reproduce a lost acknowledgment

```console
arw forensics demo
```

The demo runs a ticket service against SQLite, commits a row, and deliberately drops the first acknowledgment in the in-process client. The client retries the request. The service records the ID it read back after the transaction. The command writes the raw synthetic inputs, a mapping and three HTML and JSON report pairs to `incident-forensics-demo/`.

| Export | Evidence supplied | Reported outcome |
| --- | --- | --- |
| `duplicate` | Both attempts reach the service. The two post-commit reads return different IDs. | Multiple records observed |
| `client-only` | Exactly the client spans from the first run. The service spans have been removed. | Outcome unconfirmed |
| `fixed` | A unique constraint on the logical operation key makes both attempts return the same stored row. | One record observed |

Each run generates fresh IDs and timestamps. On a repeat run an automatic output name gets a numeric suffix. If you give `--out`, choose a new directory. Reports appear at that path only after generation finishes.

## Verify a write in your application

Use a mapping for operations that should create **one record per logical request**. The logical request ID must stay the same across retries and must tell separate intended writes apart within the trace. A request ID assigned fresh to each transport attempt cannot establish this.

```json
{
  "operation_id_attribute": "ticket.request.id",
  "attempt_attribute": "ticket.request.attempt",
  "receipt_service": "ticket-store",
  "receipt_event": "ticket.persisted",
  "receipt_id_attribute": "ticket.row.id"
}
```

1. Find the application fields on the CLIENT spans that hold the stable logical ID and the one-based integer attempt number.
2. Find the SERVER span resource's `service.name` and the event the writer emits after a successful commit or durable lookup. Its ID must identify the stored record. A response ID, a queued message ID or a pre-commit insert ID means something else.
3. Save your field names in the mapping and run the same command as for ordinary traces.

```console
arw forensics analyze traces.jsonl --trace-id TRACE_ID --mapping mapping.json --out case-review
```

The service span must descend from the matching client attempt in the same trace. A missing receipt leaves the result unconfirmed. One observed ID establishes only what appears in the export. Sampling, a broken parent chain or missing instrumentation can hide more effects. One report covers one trace. Retries across traces, span links across async queues and database queries outside the trace need a separate investigation. Without the operation key or a durable receipt the timeline still works, but a business-outcome verdict needs more instrumentation.

## Checks on other people's traces

These inputs were published before this tool existed. They test whether someone else's telemetry can be read and investigated. They do not reproduce the authors' original applications.

| External input | Observed result |
| --- | --- |
| Microsoft Agent Framework issue 5804 (.NET Aspire agent run) | 10 spans over 73.547 seconds. Three model spans and one tool span. The tool call took 10.331 ms at span `1ff16399041d7c4a`. No business receipt mapping was supplied. [View the redacted report](docs/aspire-agent-run.html). The issue page could not be opened when this file was last checked, so it has no link here. |
| [Angular client error, SigNoz #3684](https://github.com/SigNoz/signoz/issues/3684) | One 2.3638 s HTTP client span, `45bcba57999d5d39`. The status and the exception are two observations about that same span. [View the redacted report](docs/signoz-error.html). |
| [OpenTelemetry protocol example](examples/upstream/README.md) | One 1 s server span. The report keeps the parent reference and flags that the parent is absent from the export. |

To try the bundled OpenTelemetry fixture, which needs no network:

```console
arw forensics analyze examples/upstream/otel-proto-trace.json --out upstream-report
```

The script `scripts/check_public_traces.py` downloads the two public issue bodies and repeats the first two checks. It is not part of the install. It checks each source on its own and names any that fail. At the last run the first issue answered HTTP 404, so that row is a record of what was measured, not something you can rerun today; the second source was checked and matched. `--from-dir examples/public-evidence` checks the saved reports in this repository against the same expected values, offline. The positive duplicate-write case is a controlled SQLite workload. The tool has not been validated on a separately operated system that emits durable write receipts.

## Share a report

By default both report formats replace service names, span names, operation IDs and stored-record IDs with aliases. They keep trace and span IDs so you can find the source. Original attributes, request and response bodies, exception messages and stack traces stay in the input. `--show-labels` shows original service and span names, which can contain user or tenant data. The demo uses named spans. Review a report for its audience before you share it, including its correlation IDs.

Input limits are 32 MiB and 20,000 spans per file. Invalid or ambiguous input gives a message and exit status 2. A finished analysis returns 0, even when it finds errors or multiple records. Read `evidence.json` for the per-operation outcome, the findings and the source references. Raw protobuf, Jaeger-native JSON and proprietary trace exports must be converted to OTLP JSON first.

## Development

From a clone of this repository:

```console
python -m pip install -e ".[dev,live]"
python tools/run_tests.py incident-forensics
```

Apache-2.0 for the whole repository. See [LICENSE](../../LICENSE) and [NOTICE](../../NOTICE). The OpenTelemetry fixture carries its [upstream licence](examples/upstream/LICENSE-Apache-2.0.txt).
