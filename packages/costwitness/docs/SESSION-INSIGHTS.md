# Session insights

`arw cost summary` on a folder of Claude Code sessions adds a second report below the token table: six checks on how a
session spends its context, its cache, its start and its time, plus one rule that applies to every duration. They read
the same files as the rest of the tool, one session at a time, and keep **numbers only**. No prompt, completion, tool
argument, shell command or tool result text is read into a result, and none is printed. Codex rollouts and OpenTelemetry
exports carry none of these records, so they are not analysed; the summary says how many runs were left out.

```console
arw cost summary ~/.claude/projects --since 2026-11-05 --until 2026-11-18
arw cost summary ~/.claude/projects --context-threshold 300000 --short-session-calls 6 --json summary.json
arw cost summary ~/.claude/projects --no-insights            # the token table only, one pass
```

## Settings

| Flag | Default | Meaning |
|---|---|---|
| `--context-threshold TOKENS` | 250000 | Context per model call that counts as long |
| `--wait-threshold SECONDS` | 300 | A tool call this long, after quiet time is removed, is waiting inside a turn |
| `--quiet-gap MINUTES` | 20 | Spans this long with no record from any scanned session are quiet time; `0` turns removal off |
| `--cache-lifetimes SHORT,LONG` | 300,3600 | The two cache lifetimes in seconds |
| `--short-session-calls N` | 3 | Sessions of at most N model calls count as short |
| `--chars-per-token N` | 3.6 | Characters per token, used where a token count is estimated from text length |
| `--cost-weights LIST` | see below | Override the weights, for example `write_1h=2,write_5m=1.25,read=0.1,input=1,output=5` |
| `--no-insights` | off | Skip all of this |
| `--top N` | 10 | The same flag as the top-runs table; it also limits the listed sessions and sub-agent runs here (at most 5; `0` lists none) |

The cost weights are **a documented default, not a provider fact**. They are the price of each token kind in units of one
plain input token: input 1, output 5, cache write at the short lifetime 1.25, cache write at the long lifetime 2.0, cache
read 0.1. Prices, lifetimes and which of them can be chosen differ by provider, plan and date. The assumption is printed
in every output (`assumptions.cost_weights` in the JSON). The dated price file given with `--prices` is separate and only
ranks runs by money.

## The unit: a thread

A *thread* is one conversation context: the main thread of a session, or one sub-agent (its own file in
`<session>/subagents/`, or its own `agentId` in an older inline layout). Context, cache and rewrite checks are made per
thread. A sub-agent call placed between two main calls would otherwise look like a context drop, and a gap measured across
two unrelated cache prefixes means nothing. A *session* in a count is a main thread. A model call is counted once per
message id, from the usage line with the most output, as the rest of the tool does; synthetic and API-error messages and
advisor calls are left out of these checks.

## 1. Context pressure

Context of a call = plain input + cache write + cache read. Per thread: the peak, the calls at or above the threshold, whether
it ever compacted (a compaction boundary record, or a compaction summary record), and whether context ever dropped to under half of
the previous call's when that call was at least 120,000 tokens (a clear, or a compaction that left no record). The table gives
sessions, sub-agents and all threads side by side, and the share of all cache-read tokens carried by calls above the threshold.

**Finding:** *N session(s) reached the threshold and never compacted or dropped context by more than half.* The five largest are
listed with their peak and the cache-read tokens they carried above the threshold.

**A ceiling, not a measurement.** The output states the share of weighted cost those cache reads make up at the weights above. It
assumes the work could have been done without that context; compaction itself costs tokens and can lose detail, and this tool
cannot test either. Deliberate long context is a false positive.

## 2. Cache lifetime

From the cache-creation split in each usage record (`ephemeral_5m` and `ephemeral_1h` tokens), grouped by *short sessions*
(at most `--short-session-calls` model calls) and by entry point:

* **Written at the long lifetime**, and **premium** = (long write weight − short write weight) × those tokens (0.75 × tokens at the default).
* **Reads in the long-lifetime window** = cache-read tokens on calls that arrived more than the short lifetime and at most the long
  lifetime after the end of the previous call in the same thread, when that previous call wrote at the long lifetime. **Benefit** =
  (short write weight − read weight) × those tokens (1.15 × tokens at the default): what the same reads would have cost as fresh short-lifetime writes.
* The long lifetime **pays** when benefit exceeds premium; the table says `NO` otherwise.
* **Written and not read again**: tokens written by a call whose next call in the thread came after the lifetime of that write, and
  tokens written by the last call of a thread (reported separately, since the session simply ended). A write recorded without a
  lifetime split is counted apart (`written_without_split`) and treated as short, never guessed.
* **Mid-session rewrites**: a call that writes at least 10,000 tokens of a prefix the previous call had already cached, arriving
  within the lifetime of that call's write. Each event lists what the transcript shows between the two calls: a compaction record,
  a model switch, a queued input record, a record that drops earlier thinking or advisor blocks, a tool or listing change, a
  credential or session change, or a gap past the short lifetime; `none recorded` otherwise. A cause is a visible preceding record,
  not proof that it broke the cache. Rewrites of the same size after a gap longer than the lifetime are reported separately as idle.

**Quiet time is deliberately not removed here.** The provider's cache expires on clock time whether or not the machine slept, so gaps
are classified on raw time. The tokens that arrived after a gap that contained quiet time are reported beside the benefit
(`of_which_after_a_gap_containing_quiet_time`) so a reader can discount them.

## 3. Session-start cost

First-call cache writes as a share of all cache writes; the share written by threads of at most N model calls (all threads, and main
sessions alone); and the size of each always-loaded block the main thread records before its first model call: skill listing,
agent listing, instruction and memory files, MCP server instructions, deferred tool list, output style instructions, hook output at
start, other start context, and from the recorded request shape the tool schemas and the system prompt. Size is the length of the
text rendered into the conversation (the serialised size for the request shape), in characters and in estimated tokens
(characters ÷ `--chars-per-token`, a rule of thumb, not a tokenizer). Bookkeeping snapshot records (`file-history-snapshot`,
`prompt_snapshot`, request blobs) are excluded. Blocks added after the first call are not start blocks.

## 4. Sub-agent value

Per sub-agent run (a thread other than the main one): the context of its first call, its input-side tokens in all, its weighted cost,
the length in characters of its last text, whether its last tool result was an error, whether its last call stopped on a refusal.
The most expensive runs are listed with those six numbers. Per parent session: the weighted cost of all its sub-agents against its own, and the number of sessions where sub-agents outspent the
parent. Dispatch (`Agent` or `Task` tool) calls, how many returned an error, and how many were started asynchronously. An agent started
asynchronously returns its text later, so the length of the dispatch result is not the length of the answer; the answer length here is the last
text of the sub-agent's own transcript.

## 5. Results carried as context

The size in characters of every tool result, by tool: count, total, median, 90th and 99th percentile, maximum, errors, and results the
harness truncated (a result that starts with its persisted-output marker or a "N lines truncated" marker; the full text is stored elsewhere
and only a preview is in the conversation). Size bands overall.

**Share of cache-read tokens that is tool-result text** is an estimate: for each model call, the tool-result characters that entered
its thread before the previous call (so they are in the cached prefix) and were not compacted away, divided by `--chars-per-token`, capped
at that call's cache-read tokens. Images and thinking text are not counted, and the harness may clear old results itself, so read it as an
order of magnitude.

## 6. Waiting inside turns

Tool calls, from the tool-use record to its result, of at least `--wait-threshold` seconds **after quiet time is removed**. Raw and adjusted
counts and hours are both shown. Shell commands started in the background and agent dispatches are not waits inside the turn and are
left out. A shell command is labelled `sleep or poll loop` when its text mentions `sleep`, `until`, `while`, `wait-process`,
`timeout /t`, `watch` or `poll`, otherwise `other shell command`; only that label is kept, never the command. A permission prompt or a
question to the user is also a tool call, so human waiting is included under `other tool`.

## 7. Quiet time

A laptop that sleeps with a session open turns one tool call into a 146-hour call. The tool therefore finds the spans in which **no
scanned session has any record**:

* Every record time of every transcript file that was opened (including files a filter later dropped, and sub-agent files) is marked in a
  10-second bucket.
* A quiet span is a gap between two marked buckets of at least `--quiet-gap` minutes (default 20). `--quiet-gap 0` turns removal off.
* An adjusted duration is the raw duration minus its overlap with quiet spans. Adjusted values apply to tool waits (check 6), to wall
  time (`active_wall_time_ms`, and the `Hours (n active)` column of the top-runs table), and to the long-lived rule of the top runs.
* The report counts quiet hours inside the selected date window.

What the rule cannot tell: a machine that slept and a person who walked away look the same, and one tool call that recorded nothing for longer
than the gap while no other session was active looks like sleep too and is cut. Files rejected by `--project` or `--entrypoint`, and a `--sample`, hide
their activity, so quiet time is then overstated; the report says so.

## Budgets on these measurements

`arw cost compare` can budget a per-run number from these checks. They exist only for Claude Code transcripts, and the second pass over each
session runs only when a policy names one of them:

| Metric | What it counts |
|---|---|
| `peak_context_tokens` | Peak context of the main thread |
| `cache_read_above_threshold` | Cache-read tokens on calls at or above `--context-threshold`, all threads |
| `cache_write_long_tokens` | Cache-write tokens at the long lifetime (missing when no usage record carries the split) |
| `cache_write_unread_tokens` | Cache-write tokens not read again, including the last call of each thread |
| `cache_rewrite_tokens` | Mid-session rewrite tokens (inside the lifetime) |
| `sub_agent_input_tokens` | Input-side tokens of all sub-agent calls |
| `tool_result_chars` | Characters of all tool results |
| `tool_wait_ms` | Milliseconds in tool calls of at least `--wait-threshold`, quiet time removed |
| `active_wall_time_ms` | First-to-last record time with quiet time removed (`wall_time_ms` is unchanged) |

```yaml
schema_version: "1.0"
limits:
  peak_context_tokens:
    max_increase_pct: 10
  tool_wait_ms:
    max: 600000
```

## The JSON

`arw cost summary --json FILE` adds an `insights` object to the summary: `scope`, `assumptions`, `quiet_time`, `context_pressure`,
`cache_lifetime`, `session_start`, `sub_agents`, `tool_results`, `tool_waits`. Its shape is described in `insights.schema.json`. The compare
result keeps its schema (`result.schema.json`); only the metric name list grew by the nine measurements above.
