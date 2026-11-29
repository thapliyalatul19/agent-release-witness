# AgentCostWitness

**Did this change make the agent cost more: more calls, more tokens, a lost prompt cache?**

A candidate can return the right answer while making more calls or losing its prompt cache. AgentCostWitness compares existing OpenTelemetry GenAI trace exports for the same tasks, applies your dated prices and budget policy, and writes a terminal table, a standalone HTML report and a versioned JSON result.

It is one of the seven tools in Agent Release Witness. You run it as `arw cost`. The old command name `agentcostwitness` still works and does the same.

```console
pip install agent-release-witness
arw cost demo --show-labels --out demo-output
arw cost compare --baseline demo-output/inputs/baseline.json --candidate demo-output/inputs/regressed.json --prices demo-output/prices.yaml --policy demo-output/policy.yaml
```

The last command exits 1 (`OVER_BUDGET`). It needs no API key, no agent rerun, no proxy, no server, no telemetry upload and no cloud account. `python -m agent_release_witness cost ...` does the same where the `arw` program is not on `PATH`.

## The demo

Real output of `arw cost demo --show-labels --out demo-output`:

```text
Offline demo: synthetic runs and fictional prices; no API calls.
Case        Functional checks   Cost verdict     Compare exit
clean       PASS                PASS             0
regressed   PASS                OVER_BUDGET      1
single      PASS                INCONCLUSIVE     2
Demo calibration: PASS. Demo exits 0 because all expected outcomes matched.

AgentCostWitness 0.1.0 | OVER_BUDGET | exit 1
Matched tasks: 2 | Unmatched baseline/candidate: 0/0 | Runs baseline/candidate: 10/10
Prices: 2026-11-17 USD; same price file on both sides.
Values: median [observed min..max]. Repeated samples describe spread, not statistical significance.
```

Both tasks have five independent scripted runs on each side. All functional outcome assertions pass. The cost policy still finds these changes:

| Task | Baseline median | Candidate median | Observed explanation |
| --- | ---: | ---: | --- |
| `summarize-incident` | 0.016800 | 0.081600 | Input and output totals and model calls stay constant. Cache-read share falls from 90% to 0%. Cost rises 385.7%. |
| `route-ticket` | 0.009120 | 0.021280 | Model calls rise from 3 to 7. Explicitly marked retry calls rise from 0 to 8 across model and tool spans. Cost rises 133.3%. |

These amounts use **fictional USD rates** dated 2026-11-17. They are not a price claim about any provider. This is a fixed demonstration, not a live agent benchmark and not evidence that a real provider's cache broke.

The demo command exits 0 only when its three expected comparisons match. The individual `result.json` files keep exits 0, 1 and 2. Do not use the demo command as a release gate.

Open [the generated HTML report](examples/demo/regressed/report.html), [the real JSON result](examples/demo/regressed/result.json) or [the complete terminal output](examples/demo/terminal.txt).

## Compare your own runs

```console
arw cost compare --baseline baseline.json --candidate candidate.json --prices prices.yaml --policy policy.yaml --out report-output
```

Each side accepts one or more files, or directories that hold trace exports only. Directories recurse through `.json`, `.jsonl` and `.ndjson` files. Keep the output folder outside the input folders. Existing reports are kept unless you pass `--overwrite`, which replaces only `result.json` and `report.html`.

Task, model and tool labels of OTLP exports are replaced by stable hashes by default. Use `--show-labels` only for identifiers that are safe to disclose. Agent transcripts are your own local files, so their names (task, model, tool, project folder and entry point) are readable by default; add `--hash-labels` to replace them by stable hashes.

| Exit | Meaning |
| ---: | --- |
| 0 | `PASS`: every configured budget has enough evidence and is within its limit. |
| 1 | `OVER_BUDGET`: at least one budget violation with enough evidence. This takes precedence over other inconclusive evidence. |
| 2 | `INCONCLUSIVE`: no confirmed violation, but the evidence cannot establish a pass. |
| 64 | Invalid arguments, malformed data or configuration, unavailable files, or an output failure. Nothing is implied as a pass. |

A missing file is an input error. A valid but empty trace export gives an inconclusive report. A blank file or an empty input folder is an input error. An unknown token price never becomes zero cost.

## Compare agent transcripts directly

If your agent is Claude Code or Codex, it already wrote the traces. No conversion step. Point each side at a session file or a folder of them (searched recursively):

```console
arw cost compare --baseline baseline-sessions --candidate candidate-sessions --task-id refund-order --out cost-report
```

The format is detected from the content of each file:

| Format | What it is |
|---|---|
| `claude-code` | A Claude Code session transcript, `<session-id>.jsonl`, with its sub-agent files |
| `claude-code-otel` | The OpenTelemetry export Claude Code writes itself |
| `codex` | A Codex CLI session rollout, `rollout-*.jsonl` |
| `otlp` | OTLP or Console JSON, as above |

`--input-format auto|otlp|claude-code|claude-code-otel|codex` forces one format for every file. Each transcript is one run. `--task-id` names the task given to every transcript read (default `transcript-task`), so the transcripts on one side count as repetitions of one task. If a folder mixes tasks, keep them in separate folders. It is ignored for OTLP files, which carry their own task attribute.

Real output for three synthetic Claude Code sessions per side, where the candidate side reads more cache. The files are made up for this check; no real session was used. The command exits 2, because no price file or retry marker was given and an unknown value never counts as a pass. Names are readable because these are your own files (`--hash-labels` hashes them):

```text
AgentCostWitness 0.1.0 | INCONCLUSIVE | exit 2
Matched tasks: 1 | Unmatched baseline/candidate: 0/0 | Runs baseline/candidate: 3/3
Prices: none supplied; unknown cost stays unknown.
Values: median [observed min..max]. Repeated samples describe spread, not statistical significance.
baseline: 3 run(s) from 3 file(s), 3 opened
candidate: 3 run(s) from 3 file(s), 3 opened

Task: refund-order | matched | Repeated samples | runs 3/3
Metric                                       Baseline                       Candidate                      Change
-------------------------------------------  -----------------------------  -----------------------------  -------
Input tokens                                 9,568 [9,568..9,568]           10,570 [10,570..10,570]        +10.5%
Output tokens                                465 [465..465]                 465 [465..465]                 +0.0%
Cache-read tokens                            5,400 [5,400..5,400]           6,400 [6,400..6,400]           +18.5%
Cache-write tokens                           150 [150..150]                 150 [150..150]                 +0.0%
Model calls                                  6 [6..6]                       6 [6..6]                       +0.0%
Tool calls                                   4 [4..4]                       4 [4..4]                       +0.0%
Explicit retries                             unknown (known=0, missing=3)   unknown (known=0, missing=3)   unknown
Wall time (ms)                               10,000 [10,000..10,000]        10,000 [10,000..10,000]        +0.0%
Text-token cost                              unknown (known=0, missing=3)   unknown (known=0, missing=3)   unknown
Input tokens / model call                    1,594.67 [1,594.67..1,594.67]  1,761.67 [1,761.67..1,761.67]  +10.5%
Cache-read ratio                             56.44% [56.44%..56.44%]        60.55% [60.55%..60.55%]        +7.3%
Maximum same-tool calls                      3 [3..3]                       3 [3..3]                       +0.0%
Session start: first-call input-side tokens  1,102 [1,102..1,102]           2,104 [2,104..2,104]           +90.9%
Session start: plain input                   2 [2..2]                       4 [4..4]                       +100.0%
Session start: cache write                   100 [100..100]                 100 [100..100]                 +0.0%
Session start: cache read                    1,000 [1,000..1,000]           2,000 [2,000..2,000]           +100.0%
Models: anthropic/synthetic-advisor, anthropic/synthetic-model-a, anthropic/synthetic-model-b -> anthropic/synthetic-advisor, anthropic/synthetic-model-a, anthropic/synthetic-model-b
Tools: Bash, Read -> Bash, Read

Findings:
  WARNING DATA_INCOMPLETE [refund-order] An observed data gap limits the comparison; see the reason and affected metric. (reason: no_price_file; metric: cost; side: baseline and candidate; 6 run(s))
  WARNING DATA_INCOMPLETE [refund-order] An observed data gap limits the comparison; see the reason and affected metric. (reason: retry_instrumentation_missing; metric: retries; side: baseline and candidate; 6 run(s))
  WARNING DATA_INCOMPLETE [refund-order] A configured budget has missing measurements and cannot be decided. (reason: incomplete_budget_metric; metric: cost)
  INFO LONGER_PROMPTS [refund-order] Mean input tokens per call increased; call mix can also change this measure.
Signals can overlap; they do not allocate causal dollar contributions. Budgets apply to exported observations.
```

What is counted, and what a transcript cannot show (a tool result with no error flag is unknown, not success; Codex rollouts record no tool outcome; a resumed Claude Code session can copy earlier messages into a new file, so two such files are two runs and the copied messages count in both) is in [docs/AGENT-TRANSCRIPTS.md](docs/AGENT-TRANSCRIPTS.md). The same readers feed `arw forensics`.

### One folder, two date ranges

Both sides can be the same folder. Give each side its own UTC dates, so nobody has to copy files into two folders:

```console
arw cost compare --baseline sessions --candidate sessions \
  --baseline-since 2026-01-01 --baseline-until 2026-01-05 \
  --candidate-since 2026-01-08 --candidate-until 2026-01-12 \
  --policy policy.yaml --out cost-report
```

A date selects the runs whose first record falls on that UTC day or later (`--since`) or on that day or earlier (`--until`). Both ends include the whole day. A session file last modified before the start date is not opened, so a year of old sessions costs almost nothing to skip. The dates apply to agent transcripts; OTLP exports carry no run start the tool trusts.

Pick comparable runs with filters. They apply to both sides alike, because a comparison is only meaningful between like and like:

| Flag | Keeps |
| --- | --- |
| `--project TEXT` | runs whose project folder name contains TEXT (a Claude Code `projects/<name>/` folder holds one project). Repeat for several. |
| `--model TEXT` | runs whose most-used model name contains TEXT |
| `--entrypoint NAME` | runs started from one entry point, as the transcript records it (`cli`, `sdk-cli`, `claude-vscode` and so on). A transcript that does not record one is `unknown`. |
| `--min-calls N`, `--max-calls N` | runs with at least or at most N model calls (the session shape) |
| `--sample N --seed S` | a seeded random sample of N runs per side |

There is no file cap on transcripts. Files are read one at a time and reduced to a small row, so a few thousand sessions stream in minutes without being held in memory. `--sample` is the only way a side is thinned, and then it is stated: the sample size, the seed and how many eligible files were examined are printed and written to `result.json` under `selection`. The same seed over the same folder picks the same runs. (The 256-file and 100,000-span limits below apply to OTLP and Console exports, which are loaded whole.)

The result says what was read and what was left out, once per side, as counts only:

```text
baseline: 12 run(s) from 26 file(s), 12 opened; window 2026-01-01 to 2026-01-05 UTC
candidate: 12 run(s) from 26 file(s), 14 opened; window 2026-01-08 to 2026-01-12 UTC
candidate: 2 file(s) had no model call and were skipped.
```

A file with no model call, and a file that is not a readable agent transcript, are counted in one line each and skipped. They never turn the comparison inconclusive on their own, and the line is never repeated per file. A side becomes `INCONCLUSIVE` (a `DATA_INCOMPLETE` finding with reason `too_many_unusable_files`) only when more than half of the transcript files that were opened were unusable, because then the side no longer speaks for the sessions it was meant to cover. Real gaps inside a usable run (a call with no usage block, a missing price) are findings as before.

### Session start

`first_call_tokens` is the input side of the first model call of each run: plain input, cache write and cache read added, with `first_call_input`, `first_call_cache_write` and `first_call_cache_read` kept separate. The first call is the earliest call of the main conversation; a sub-agent call or an advisor call never counts as the start. The terminal and the HTML report show the median and the quartiles, and a budget can be set on any of the four:

```yaml
schema_version: "1.0"
limits:
  first_call_tokens:
    max_increase_pct: 15
```

This is what a session costs before its first word, which a per-run total hides.

### Mix shift: a change that is only a different mix of runs

Two sides can differ because the work got cheaper, or because one side holds more of a cheap kind of run. For every grouping key (project, model, entry point, and with or without sub-agents) and for the session-start, input-token and model-call metrics (and every metric you set a budget on), the tool compares the runs group by group. A `MIX_SHIFT` finding says the overall change is mostly the mix when all of these hold:

1. the largest change in any group's share of runs is at least 10 percentage points;
2. the overall median changed by at least 5%;
3. groups with at least the policy's required number of runs on both sides hold at least half of each side's runs;
4. the mix-adjusted change, which is the within-group median changes averaged with each group's baseline share as weight, is at most half the overall change in size, or has the opposite sign.

Medians do not add up across groups, so this is a heuristic, not an exact split. The finding is an evidence gap (`INCONCLUSIVE`), never a pass and never a blocking violation: select like-for-like runs and compare again. Whenever rule 1 holds the within-group table is shown anyway, so a changed mix is visible even when it explains nothing. A key whose groups never meet across the sides (two folders with different project names) is skipped. Real output (shortened) of the command above, with `--policy policy.yaml`, for a synthetic folder where the cheap kind of run went from 25% to 75% of the sessions and nothing else changed:

```text
AgentCostWitness 0.1.0 | INCONCLUSIVE | exit 2
Matched tasks: 1 | Unmatched baseline/candidate: 0/0 | Runs baseline/candidate: 12/12
Prices: none supplied; unknown cost stays unknown.
Values: median [observed min..max]. Repeated samples describe spread, not statistical significance.
baseline: 12 run(s) from 26 file(s), 12 opened; window 2026-01-01 to 2026-01-05 UTC
candidate: 12 run(s) from 26 file(s), 14 opened; window 2026-01-08 to 2026-01-12 UTC
candidate: 2 file(s) had no model call and were skipped.

Task: transcript-task | matched | Repeated samples | runs 12/12
Metric                                       Baseline                       Candidate                      Change
-------------------------------------------  -----------------------------  -----------------------------  -------
Input tokens                                 40,438 [4,438..60,443]         4,438 [4,438..60,443]          -89.0%
Session start: first-call input-side tokens  10,102 [1,102..10,102]         1,102 [1,102..10,102]          -89.1%
Mix by entrypoint for first_call_tokens: overall -89.1%, within the same entrypoint +0.0% | MOSTLY EXPLAINED BY THE MIX
  Group  Runs b/c  Share       Median            Change
  -----  --------  ----------  ----------------  ------
  cli    3/9       25% -> 75%  1,102 -> 1,102    +0.0%
  ide    9/3       75% -> 25%  10,102 -> 10,102  +0.0%
Mix by entrypoint for input_tokens: overall -89.0%, within the same entrypoint +0.0% | MOSTLY EXPLAINED BY THE MIX
  Group  Runs b/c  Share       Median            Change
  -----  --------  ----------  ----------------  ------
  cli    3/9       25% -> 75%  4,438 -> 4,438    +0.0%
  ide    9/3       75% -> 25%  40,438 -> 40,438  +0.0%
Mix by entrypoint for model_calls: overall +0.0%, within the same entrypoint +0.0% | mix moved; within-group change reported
  Group  Runs b/c  Share       Median  Change
  -----  --------  ----------  ------  ------
  cli    3/9       25% -> 75%  4 -> 4  +0.0%
  ide    9/3       75% -> 25%  4 -> 4  +0.0%

Findings:
  WARNING DATA_INCOMPLETE [transcript-task] An observed data gap limits the comparison; see the reason and affected metric. (reason: no_price_file; metric: cost; side: baseline and candidate; 24 run(s))
  WARNING DATA_INCOMPLETE [transcript-task] An observed data gap limits the comparison; see the reason and affected metric. (reason: retry_instrumentation_missing; metric: retries; side: baseline and candidate; 24 run(s))
  INFO CACHE_HIT_LOSS [transcript-task] The observed cache-read share of input tokens fell.
  WARNING MIX_SHIFT [transcript-task] The change in first_call_tokens is mostly explained by a shift in the mix of runs by entrypoint: -89.1% overall, +0.0% within the same entrypoint. Select like-for-like runs before reading it as a saving or a regression.
  WARNING MIX_SHIFT [transcript-task] The change in input_tokens is mostly explained by a shift in the mix of runs by entrypoint: -89.0% overall, +0.0% within the same entrypoint. Select like-for-like runs before reading it as a saving or a regression.
Signals can overlap; they do not allocate causal dollar contributions. Budgets apply to exported observations.
```

Adding `--entrypoint ide` to the same command makes the comparison like for like:

```text
AgentCostWitness 0.1.0 | PASS | exit 0
Matched tasks: 1 | Unmatched baseline/candidate: 0/0 | Runs baseline/candidate: 9/3
Prices: none supplied; unknown cost stays unknown.
Values: median [observed min..max]. Repeated samples describe spread, not statistical significance.
baseline: 9 run(s) from 26 file(s), 9 opened; window 2026-01-01 to 2026-01-05 UTC; entrypoints ide
candidate: 3 run(s) from 26 file(s), 3 opened; window 2026-01-08 to 2026-01-12 UTC; entrypoints ide

...
Session start: first-call input-side tokens  10,102 [10,102..10,102]        10,102 [10,102..10,102]        +0.0%
Findings:
  WARNING DATA_INCOMPLETE [transcript-task] An observed data gap limits the comparison; see the reason and affected metric. (reason: no_price_file; metric: cost; side: baseline and candidate; 12 run(s))
  WARNING DATA_INCOMPLETE [transcript-task] An observed data gap limits the comparison; see the reason and affected metric. (reason: retry_instrumentation_missing; metric: retries; side: baseline and candidate; 12 run(s))
```

### Where the tokens go

```console
arw cost summary sessions [--since DATE] [--until DATE] [--by project|model|kind|entrypoint] [--top N] [--rank-by auto|cost|tokens|cache-write|output|calls|wall-time] [--max-groups N] [--prices FILE] [--json FILE]
```

One side only, with the same filters and date range as `compare`. For each group it shows runs, model calls, tool calls, the four token kinds apart (plain input, cache write, cache read, output), the median input-side tokens per model call, the session-start median and quartiles, and the share of tokens that sit in sub-agents. `--by kind` splits main sessions from sub-agents and advisor calls; `--by model` counts each call under the model that made it. Then the top N most expensive runs, each with a one-line mechanical reason. Real output of `arw cost summary sessions --by entrypoint --top 3 --rank-by calls` for the synthetic folder above:

```text
AgentCostWitness summary | counts only, no prompt text
Runs: 24 run(s) from 26 file(s) found, 26 opened; window start to now UTC
Runs: 2 file(s) had no model call and were skipped.
Tokens: plain input, cache write, cache read and output are kept apart. Context per call = plain + cache write + cache read.

By entrypoint (largest token total first)
Group              Runs  Calls  Tools  Plain in  Cache wr  Cache rd  Output  Ctx/call med  Start med  Start p25..p75  Sub share
-----------------  ----  -----  -----  --------  --------  --------  ------  ------------  ---------  --------------  ---------
ide                  12     52     48       116     1,560    563.6k   1,152         10.1k      10.1k    10.1k..10.1k        14%
cli                  12     50     48       106     1,560     91.6k   1,092         1,112      1,102    1,102..1,102        42%
all selected runs    24    102     96       222     3,120    655.2k   2,244         10.1k      5,602    1,102..10.1k        18%

Session start, first model call of each run (median, quartiles): total 5,602 [1,102..10.1k]; plain input 2 [2..2]; cache write 100 [100..100]; cache read 5,500 [1,000..10.0k]

Top 3 runs by calls (reasons: long-lived >= 24 h, long context >= 200,000 tokens, fan-out >= 30% of tokens in sub-agents)
Session         Date     Project  Calls  Tokens  Hours                                                Why
--------  ----------  ----------  -----  ------  -----  -------------------------------------------------
00000000  2026-01-03  proj-alpha      5   60.6k    0.0  fan-out: 33% of tokens are in 1 sub-agent file(s)
00000000  2026-01-03  proj-alpha      5   60.6k    0.0  fan-out: 33% of tokens are in 1 sub-agent file(s)
00000000  2026-01-03  proj-alpha      5   60.6k    0.0  fan-out: 33% of tokens are in 1 sub-agent file(s)
```

The reasons are rules on counts, never on content: long-lived when the first-to-last record spans 24 hours or more, long context when the median input-side tokens of the main calls reach 200,000, fan-out when 30% or more of the run's tokens are in sub-agents, many calls at 300 or more model calls when none of those apply. Runs rank by cost with `--prices`, otherwise by total tokens; `--rank-by` can pick another measure. A session counts together with its sub-agent files, so the number of runs is the number of sessions, not of files. No prompt, completion, tool argument or tool result text is read into the summary, and a run is named only by the first eight characters of its session id, its project folder and its date.

`arw cost summary sessions --by kind --top 0` for the same folder:

```text
AgentCostWitness summary | counts only, no prompt text
Runs: 24 run(s) from 26 file(s) found, 26 opened; window start to now UTC
Runs: 2 file(s) had no model call and were skipped.
Tokens: plain input, cache write, cache read and output are kept apart. Context per call = plain + cache write + cache read.

By kind (largest token total first)
Group              Runs  Calls  Tools  Plain in  Cache wr  Cache rd  Output  Ctx/call med  Start med  Start p25..p75  Sub share
-----------------  ----  -----  -----  --------  --------  --------  ------  ------------  ---------  --------------  ---------
main                 24     96     96       192     3,120    535.2k   2,064         5,612      5,602    1,102..10.1k         0%
sub-agent             6      6      0        30         0    120.0k     180         20.0k      20.0k    20.0k..20.0k       100%
all selected runs    24    102     96       222     3,120    655.2k   2,244         10.1k      5,602    1,102..10.1k        18%

Session start, first model call of each run (median, quartiles): total 5,602 [1,102..10.1k]; plain input 2 [2..2]; cache write 100 [100..100]; cache read 5,500 [1,000..10.0k]
```

### Session insights

`arw cost summary` on a folder of Claude Code sessions also reads each session a second time and adds six checks below the token table, with one rule for every duration: **context pressure** (sessions that pass a context threshold and never compact), **cache lifetime** (does the long cache lifetime pay for itself, cache written and never read again, mid-session rewrites and what was recorded before them), **session-start cost** (first-call and short-session share of cache writes, the size of each always-loaded block), **sub-agent value**, **results carried as context** and **waiting inside turns**. **Quiet time** (spans in which no scanned session recorded anything, a sleeping laptop) is removed from every wall-time and wait measurement, and both raw and adjusted values are shown.

```console
arw cost summary sessions [--context-threshold TOKENS] [--wait-threshold SECONDS] [--quiet-gap MINUTES] [--cache-lifetimes SHORT,LONG] [--short-session-calls N] [--chars-per-token N] [--cost-weights LIST] [--no-insights]
```

Real output for a small synthetic folder (one session that climbs past 250,000 tokens of context without compacting, four short helper sessions on the long cache lifetime, one session with a compaction, a model switch and an asynchronous sub-agent), with the default settings and `--top 0` (the same command without `--top 0` also lists the largest sessions and sub-agent runs, at most five of each):

```console
arw cost summary projects --top 0
```

```text
SESSION INSIGHTS (Claude Code transcripts; counts and lengths only, no text)
Runs analysed: 6.
Assumptions: cost weights (documented default, not a provider fact; units of one plain input token): input 1, output
5, write 5m 1.25, write 1h 2, read 0.1. Thresholds: context 250,000 tokens, wait 300 s, cache lifetimes 300 s and 3600
s, tokens estimated from text at 3.6 characters per token.
Quiet time: 0.0 of 0.1 observed hours (0.0%) in 0 span(s) with no record from any scanned session for 20 minutes or
more; removed from tool-wait and wall-time durations (raw and adjusted are both shown). Longest 0.0 h.

Context pressure (threshold 250,000 tokens per call; context = plain input + cache write + cache read)
Unit             Threads  Reached  Compacted  Dropped >1/2  Reached, compacted  Reached, never compacted or dropped
---------------  -------  -------  ---------  ------------  ------------------  -----------------------------------
sessions (main)        6        1          1             0                   0                                    1
sub-agents             1        0          0             0                   0                                    0
all threads            7        1          1             0                   0                                    1
Compaction records: 1. Calls above the threshold: 3 of 17, carrying 957.0k of 1.4M cache-read tokens (70.7%).
Ceiling, not a measurement: those cache reads are 18.3% of weighted cost at the weights above. Drop rule: a call whose
context is under half of the previous call's, when that one was at least 120,000 tokens.
FINDING: 1 session(s) reached 250,000 tokens of context and never compacted or dropped context by more than half.
Any saving named here is a ceiling read off the recorded counters, not a measurement: it assumes the work could have
been done without that context or cache, and compaction itself costs tokens and may lose detail.

Cache lifetime (short 300 s, long 3600 s; gaps on raw clock time)
Class                              Runs  Written long  Reads in window  Premium  Benefit  Long pays?  Not read again  Of writes
---------------------------------  ----  ------------  ---------------  -------  -------  ----------  --------------  ---------
short sessions (<= 3 model calls)     5        112.2k                0    84.2k        0          NO           7,240       4.2%
entry point cli                       1         40.0k                0    30.0k        0          NO           1,000       2.3%
all selected runs                     6        152.2k                0   114.2k        0          NO           8,240       3.8%
Premium and benefit are in units of one plain input token at the weights above. Premium = (long write weight - short
write weight) x tokens written at the long lifetime. Benefit = (short write weight - read weight) x cache-read tokens
on calls that arrived after more than the short lifetime and within the long lifetime of a call that wrote at the long
lifetime. The long lifetime pays only when benefit exceeds premium.
Reads in the long-lifetime window that followed a gap containing quiet time: 0 tokens (counted as benefit, because the
cache expires on clock time). Written and not read again: 8,240 tokens, of which 8,240 were written by the last call
of a thread.
Mid-session rewrites: 1 event(s), 15.0k tokens (6.9% of cache writes); after an idle gap beyond the lifetime: 0 tokens
(0.0%).
Visible preceding cause  Events  Tokens
-----------------------  ------  ------
compaction                    1   15.0k
one event can show several causes, so cause rows add up to more than the total.

Session-start cost
First-call cache writes: 197.0k of 218.2k (90.3%); median per thread 28.0k (main 28.0k, sub-agent 5,000).
Threads of 3 or fewer model calls: 6 write 79.8% of all cache writes (5 main sessions of that size: 77.5%).
Always-loaded block           Sessions  Chars median  Chars p90  Est. tokens
----------------------------  --------  ------------  ---------  -----------
skill listing                        5         3,600      3,600        1,000
agent listing                        1         1,800      1,800          500
instruction and memory files         1           900        900          250
Blocks the main thread records before its first model call, measured as the length of the text that was rendered into
the conversation (or, for the tool and system lists, the serialised size of the request shape). Bookkeeping snapshot
records are excluded. Tokens are estimated as characters / 3.6; a rule of thumb, not a tokenizer.

Sub-agent value
1 sub-agent run(s): start at 5,002 tokens (median), 5,002 input-side tokens in all (0.3% of the total), median 5,002
per run, weighted cost median 6,277 units.
Final answer length: median 4 characters; 1 under 200, 0 with no text. Ended on a tool error: 0; on a refusal: 0.
Parent sessions with sub-agents: 1; sub-agents outspent the parent in 0 (6,277 against 76.8k weighted units).
Dispatch: 1 call(s), 0 errored (0.0%), 1 started asynchronously. An agent started asynchronously returns its text
later, so the length of the dispatch result is not the length of the answer; the final answer length here is the last
text of the sub-agent's own transcript.

Results carried as context (2 tool results, 8,060 characters)
Tool   Results  Total chars    p50    p90    p99    Max  Errors  Truncated
-----  -------  -----------  -----  -----  -----  -----  ------  ---------
Bash         1        8,000  8,000  8,000  8,000  8,000       0          0
Agent        1           60     60     60     60     60       0          0
Size bands: under 1k 1; 1k to 10k 1; 10k to 30k 0; 30k to 100k 0; 100k and over 0. Truncated by the harness: 0.
Estimated share of cache-read tokens that is tool-result text: 0.3% (4,444 tokens). For each model call, the tool-
result characters that entered the thread before the previous call and were not compacted away, divided by 3.6, capped
at that call's cache-read tokens. Images and thinking text are not counted. An estimate of the order of magnitude, not
a measurement.

Waiting inside turns (tool calls of 300 s or more)
Raw: 1 call(s), 0.1 h. After quiet time is removed: 1 call(s), 0.1 h; 0 call(s) contained quiet time (0.0 h removed).
Category             Calls  Hours (adjusted)
-------------------  -----  ----------------
sleep or poll loop       0               0.0
other shell command      1               0.1
other tool               0               0.0
By tool: Bash 1 call(s), 0.1 h.
A tool call from the tool-use record to its result, in a thread, at least the threshold long after quiet time is
removed. Shell commands started in the background and agent dispatches are not waits inside the turn and are left out.
A shell command is labelled a sleep or poll loop from its text; only the label is kept. A permission prompt or a
question to the user is also a tool call, so human waiting is included.
```

Every saving it names is a ceiling read off the recorded counters, not a measurement. The cost weights (a cache write at the long lifetime weighs 2.0, at the short lifetime 1.25, a read 0.1, output 5, in units of one plain input token) are a documented default, not a provider fact; override them with `--cost-weights`. Cache gaps are judged on raw clock time, because the cache expires while a laptop sleeps; tool waits and wall time have quiet time removed. Counts and lengths only: no prompt, argument, shell command or result text is read into the output. Rules, assumptions and the JSON (`insights.schema.json`) are in [docs/SESSION-INSIGHTS.md](docs/SESSION-INSIGHTS.md).

Nine of these measurements can carry a budget in `arw cost compare`: `peak_context_tokens`, `cache_read_above_threshold`, `cache_write_long_tokens`, `cache_write_unread_tokens`, `cache_rewrite_tokens`, `sub_agent_input_tokens`, `tool_result_chars`, `tool_wait_ms` and `active_wall_time_ms`. The second pass runs only when a policy names one of them.

## Input formats and what is measured

Supported forms:

- OTLP JSON `resourceSpans[].scopeSpans[].spans[]`, including the older `instrumentationLibrarySpans` envelope.
- Several OTLP documents separated by newlines, and arrays of documents.
- Flat span objects or arrays, and `{"spans": [...]}` envelopes.
- Python OpenTelemetry SDK Console JSON, including `context.trace_id`, `context.span_id`, `SpanKind.*` and timestamps with a time zone.

OTLP binary (protobuf), vendor dashboard exports, OpenInference token attributes and CSV are not read.

**One trace ID is one task repetition.** Put `agentcostwitness.task_id` on the root span, on another span in that trace, or on its resource. It must be the same wherever it appears within the trace. Use the same identifier across baseline and candidate, and give each repetition a fresh trace ID. Task identity is never guessed from a prompt, span name or conversation ID.

Use `--task-attribute your.task.id` for a field you already have. Several task identities in one trace make the result inconclusive. Task IDs that appear on one side only are listed apart, never mixed into medians, and make the default verdict inconclusive.

| Measurement | Source or definition |
| --- | --- |
| Input tokens | `gen_ai.usage.input_tokens`; older `gen_ai.usage.prompt_tokens` |
| Output tokens | `gen_ai.usage.output_tokens`; older `gen_ai.usage.completion_tokens` |
| Cache-read tokens | `gen_ai.usage.cache_read.input_tokens` |
| Cache-write tokens | `gen_ai.usage.cache_write.input_tokens`; older `gen_ai.usage.cache_creation.input_tokens` |
| Model identity | `gen_ai.response.model`, else `gen_ai.request.model` |
| Provider | `gen_ai.provider.name`; older `gen_ai.system` |
| Model calls | `chat`, `text_completion` or `generate_content` client, internal or unspecified spans; older spans with model or usage fields and no operation name |
| Tool calls | Client, internal or unspecified spans with `gen_ai.operation.name = execute_tool` |
| Tool identity | `gen_ai.tool.name` |
| Retries | Per-call boolean `agentcostwitness.retry`, or one-based `agentcostwitness.attempt` greater than 1 |
| Wall time | The single root span's interval in milliseconds, never the sum of overlapping child durations |

The task, retry and attempt attributes are conventions of this tool, not standard OpenTelemetry attributes. Override them with `--retry-attribute` and `--attempt-attribute`. Each counted call needs an explicit false or first-attempt marker before a zero-retry total counts as measured. Repeated names alone are not classified as retries.

Agent and workflow aggregate spans and server inference spans are left out of model totals. These stop a whole-task pass: nested model instrumentation, missing parents, conflicting task identities, dropped telemetry, unsupported model operations and inconsistent run boundaries. Nested tool spans invalidate tool and retry counts. Traces with no supported model span are inconclusive, including a cache short circuit that makes no model call.

Exact duplicate span records are counted once. Conflicting duplicates, cycles, invalid counters and disagreeing older and current attribute names are rejected. A trace ID shared by baseline and candidate cannot give independent evidence. Limits for OTLP and Console exports, which are loaded whole: 32 MiB per file, 128 MiB per side, 256 files per side and 100,000 source spans per side, duplicates included. Agent transcripts are streamed and have none of these limits; see [one folder, two date ranges](#one-folder-two-date-ranges).

## Your prices

Start from [the dated example](examples/demo/prices.yaml). Replace its fictional values with your reviewed contract rates. Prices are per **million** tokens, in one declared currency. The same file prices both sides, so a rate change is never mixed into a behaviour change.

```yaml
schema_version: "1.0"
as_of: "2026-11-17"
currency: USD
missing_cache: unknown
models:
  demo/demo-small:
    input_per_million: 2.00
    output_per_million: 8.00
    cache_read_per_million: 0.20
    cache_write_per_million: 2.50
```

Matching tries the exact `provider/model` key, then an exact model-only key that you configured. There is no prefix guessing, currency conversion, live price lookup or built-in provider price table. The report records the date, the currency, the missing-cache assumption and the SHA-256 of the price file.

Cached input is a **subset** of total input:

```text
uncached_input = input_tokens - cache_read_tokens - cache_write_tokens
cost = (uncached_input * input_rate
      + cache_read_tokens * cache_read_rate
      + cache_write_tokens * cache_write_rate
      + output_tokens * output_rate) / 1,000,000
```

Cache counters larger than total input are rejected. Output totals already include reasoning tokens. Missing token usage, an unknown model rate, or a missing rate for a cache category you observed leaves the money unknown while the token and call numbers stay visible.

Absent cache counts mean **unknown** by default. `missing_cache: zero` is your own assumption. It is recorded in the findings and lets the tool price the run, but it does not turn unknown cache metrics into measured zeros.

Money is a fixed-rate **estimate of text-token cost**. Tool charges, infrastructure, image and audio units, tiered context prices, regional discounts and invoice reconciliation are not covered. A trace cannot establish an actual invoice.

## Budgets and sample noise

[The default policy](examples/demo/policy.yaml):

```yaml
schema_version: "1.0"
minimum_samples: 3
allow_single_sample: false
unmatched_tasks: inconclusive
limits:
  cost:
    max_increase_pct: 15
  model_calls:
    max: 40
```

`max_increase_pct` compares **per-task medians**. `max` checks the **largest candidate run**, so one expensive outlier cannot hide behind a small median. Both rules need the configured sample count and complete measurements on both sides. Nothing is averaged across tasks.

Each of these metrics can have either rule or both: `input_tokens`, `output_tokens`, `cached_tokens`, `cache_write_tokens`, `model_calls`, `tool_calls`, `retries`, `wall_time_ms`, `cost`, `input_tokens_per_call`, `cache_hit_ratio` and `max_tool_repetitions`. For agent transcripts there are four more, the session-start measurements: `first_call_tokens`, `first_call_input`, `first_call_cache_write` and `first_call_cache_read`. Nine more are session-insight measurements for Claude Code transcripts: `peak_context_tokens`, `cache_read_above_threshold`, `cache_write_long_tokens`, `cache_write_unread_tokens`, `cache_rewrite_tokens`, `sub_agent_input_tokens`, `tool_result_chars`, `tool_wait_ms` and `active_wall_time_ms` (see Session insights). Ratios use units from 0 to 1. Duplicate YAML keys, aliases, anchors, unsupported fields, empty policies and non-finite or negative limits are rejected.

The report shows sample counts, medians, minimum and maximum, and interpolated quartiles. Overlapping ranges are labelled. These are descriptive statistics, **not confidence intervals or significance tests**.

With one run per side the default result is inconclusive, even for a large increase. `allow_single_sample: true` or `--allow-single-sample` lowers the required count to one and accepts that limit. A zero baseline with a positive candidate has `change_pct: null` and `change_kind: from_zero`. It exceeds any finite percentage allowance.

`unmatched_tasks: ignore` leaves unmatched tasks out of all budgets. No matched tasks still means inconclusive. A missing metric that the chosen policy needs is inconclusive. An unpriced cost does not block a policy that uses tokens only.

## Finding codes

Findings describe observed differences. They can overlap, they do not split dollars among causes, and they do not prove why the agent changed.

| Code | Meaning |
| --- | --- |
| `BUDGET_EXCEEDED` | A median increase or a per-run cap was violated. |
| `MORE_MODEL_CALLS` | Median model calls rose. |
| `LONGER_PROMPTS` | The median of per-run mean input tokens per call rose. The model or call mix may explain it. |
| `MORE_OUTPUT_TOKENS` | Median output tokens rose. |
| `CACHE_HIT_LOSS` | The observed median cache-read share fell, with complete counters. |
| `MORE_RETRIES` | Median explicitly marked model or tool retry calls rose. |
| `MODEL_SWAP` | Model identities or their share of observed model calls changed. |
| `MIX_SHIFT` | The overall change in a metric is mostly a change in the mix of runs (project, model, entry point, with or without sub-agents). Agent transcripts only. An evidence gap, never a pass. See [mix shift](#mix-shift-a-change-that-is-only-a-different-mix-of-runs). |
| `TOOL_REPETITION` | The median maximum same-tool count rose to at least three. A possible loop signal. |
| `INSUFFICIENT_SAMPLES` | The task has too few independent repetitions under the policy. |
| `UNMATCHED_TASK` | The task exists on one side only. |
| `NO_MATCHED_TASKS` | No task can be compared. |
| `SHARED_RUN_IDS` | Baseline and candidate share trace identities. |
| `DATA_INCOMPLETE` | Missing or ambiguous evidence, unsupported coverage, or an explicit pricing assumption. See `inconclusive` and `evidence.reason`. |

## The JSON result, and the release gate

Every successful analysis writes `result.json`, even when the verdict is `OVER_BUDGET` or `INCONCLUSIVE`.

| Field | Contract |
| --- | --- |
| `schema_version` | The string `"1.0"`, independent of the package version. |
| `tool` | The string `"agentcostwitness"`. |
| `tool_version` | The package version string. |
| `verdict` | `PASS`, `OVER_BUDGET` or `INCONCLUSIVE`. |
| `exit_code` | 0, 1 or 2 to match. |
| `findings` | A list, always present, possibly empty. |

Each finding has `code`, `severity` (`info`, `warning`, `error`), `task` (a string, or null for a finding about the whole comparison), `baseline`, `candidate` and `change_pct` (numbers or null). It may also have `metric`, `message`, `blocking`, `inconclusive` and `evidence`. An increase from zero has a null percentage, never NaN or Infinity.

The file also holds task and metric distributions, coverage, the effective policy, price details, source-file hashes and settings.

- [JSON Schema of the result](docs/result.schema.json)
- [A real generated example](examples/demo/regressed/result.json)
- [Gate integration note](docs/GATE-INTEGRATION.md)

[`arw gate`](../gatewitness) reads this file as it is. Run `arw gate inspect result.json` to see how. Do not gate only on whether `findings` is empty, because a passing result can carry information findings. Do not turn exit 2 into success with a shell fallback.

## Privacy and limits

No network client is used. Reports leave out prompts, completions, tool arguments and results, exception text, arbitrary attributes, raw trace and span IDs, and source paths. Parse errors do not echo source values. For OTLP exports, task, model and tool names become stable aliases by default. These are pseudonyms, and a low-entropy name can still be guessed. For agent transcripts the names are readable by default, because they come from your own files: model names, tool names, the transcript's project folder name (which can encode a path), the entry-point marker and the first eight characters of a session id. `--hash-labels` pseudonymises all of them. Only counts and these names are read from a transcript; never its text.

`--show-labels` reveals identifiers of OTLP exports. Control characters are removed, HTML is escaped, and a changed or shortened label gets a hash suffix. Raw input files stay sensitive and are your responsibility.

- The tool judges **exported observations**. A trace can look complete when an upstream sampler dropped activity.
- Task IDs must refer to the same work. The tool does not compare prompts or decide whether a changed task is still comparable.
- Treat success and failure assertions as a separate correctness check beside this cost evidence.
- Overlapping repeated samples can still breach a median budget you chose. Enough repetitions allow a policy decision. They do not prove an effect on a wider population.

## Development

From a clone of this repository:

```console
python -m pip install -e ".[dev]"
python tools/run_tests.py costwitness
```

Apache-2.0 for the whole repository. See [LICENSE](../../LICENSE) and [NOTICE](../../NOTICE).
