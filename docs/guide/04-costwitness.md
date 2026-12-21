# 4. CostWitness: what does the new version cost to run?

Parts 1 to 3 (StateWitness, MCP CallWitness and GrantWitness) check that version 2 of the help-desk assistant opens the right
ticket, calls the ticket tools correctly and uses only the permissions it
needs. Version 2 got one new instruction: "search the knowledge base and check
for an existing ticket before opening a new one". With the repairs from parts 1
to 3 in, every check so far passes.
This part asks a question none of them asks: does the same work now cost more?

Everything on this page can be run. The traces are **synthetic**: a small
Python script writes them with a fixed seed, no model and no API key are
involved, and the prices are **fictional**. A real team exports traces from its
own telemetry and uses the rates of its own contract.

## Why this exists

An agent's cost is set by things a functional test never looks at: how many
model calls it makes, how much text goes into each call, and whether the
provider can reuse a cached part of the prompt. A change to a prompt or a tool
can move all three while every answer stays correct. Dashboards and invoices
show spend for the whole system, so a rise in one task is mixed with all the
others and appears weeks later. Tracing tools show the numbers per call, but
leave the comparison, the prices and the limits to whoever reads them.

**The thinking behind it.**

1. **Compare the same task on both versions, never a total.** The tool matches
   runs by task id and compares per-task medians; nothing is averaged across
   tasks. A rise in one task cannot hide inside a cheap one.
2. **Use one price file for both sides.** The report records its date, currency
   and hash. A change in rates is then never mixed into a change in behaviour.
3. **Too little evidence is "inconclusive", never a pass.** With fewer runs than
   the policy asks for, or an unknown price, the tool exits 2 and does not
   treat the missing number as zero.

## The problem

Two tasks matter here: `open-ticket` ("My laptop will not start. Open a
ticket.") and `check-ticket` ("What is the status of ticket 5003?").

After the change, `open-ticket` makes more model calls, because the assistant
now searches and looks for a duplicate first. It sends more tokens to the model
on each call. `check-ticket` is different: its answer, its tool calls and its
call count are the same, but the instruction was added in front of the part of
the prompt the provider used to cache, so the cached prompt is no longer
reused.

No functional test sees this: the answers and tickets are right. A token total
hides the second case, because `check-ticket` sends as many tokens as before,
now billed at the full rate.

```mermaid
sequenceDiagram
    participant E as Employee
    participant A as Assistant
    participant T as Ticket tools
    E->>A: Open a ticket
    A->>T: V1 create_ticket (3 model calls, 2 tool calls in all)
    T-->>A: ticket 5003
    A-->>E: Done
    E->>A: Open a ticket again on version 2
    A->>T: V2 search_knowledge and get_ticket first
    T-->>A: long results go back into the prompt
    A->>T: V2 create_ticket (5 model calls, 4 tool calls in all)
    A-->>E: Done
```

**The answer can be right and the price still wrong.** CostWitness reads the
traces of two versions, prices them with a dated price file, and compares each
task against a budget.

## The old way and the new way

| | The usual way | With CostWitness |
|---|---|---|
| Where cost shows up | the provider's invoice or dashboard, weeks later | in the release check, before release |
| What is compared | a monthly total, mixed over all tasks | the same task id on both versions, run by run |
| A lost prompt cache | visible only in the cache lines of the invoice | `CACHE_HIT_LOSS`, with the cache-read share per task |
| Budget | an alert on monthly spend | a per-task limit in a file, with an exit code |
| Few runs | one run is shown as if it were a result | `INCONCLUSIVE` until the policy's minimum number of runs exists |

Observability tools already show tokens and spend per call. A release needs a
comparison fixed in advance: same tasks, same prices, same limits.

## The example, run for real

```
pip install agent-release-witness
cd docs/guide/helpdesk/cost
```

| File | What it is |
|---|---|
| [`make_traces.py`](helpdesk/cost/make_traces.py) | Writes the synthetic traces. Seed fixed; running it twice gives the same bytes. |
| [`traces/baseline.json`](helpdesk/cost/traces/baseline.json) | Version 1: 8 runs of each task. |
| [`traces/candidate.json`](helpdesk/cost/traces/candidate.json) | Version 2: 8 runs of each task. |
| [`traces/repaired.json`](helpdesk/cost/traces/repaired.json) | Version 2 after a repair: 8 runs of each task. |
| [`traces/candidate-few.json`](helpdesk/cost/traces/candidate-few.json) | Version 2 again, but only 2 runs of each task. |
| [`prices.yaml`](helpdesk/cost/prices.yaml) | Fictional price per million tokens, dated. |
| [`policy.yaml`](helpdesk/cost/policy.yaml) | The budget. |

The traces are OpenTelemetry JSON. One trace is one run. The root span carries
`agentcostwitness.task_id`; each model call is a `chat` span with its token
counts (`gen_ai.usage.*`); each tool call is an `execute_tool` span.

In these made-up traces `open-ticket` goes from 3 to 5 model calls, and
`check-ticket` keeps 2 calls but loses its cached 3,600 input tokens. The repaired
version has neither change. The budget says: a task's median cost may rise by at most 15%, no single
candidate run may make more than 5 model calls, and a verdict needs at least 5
runs per task:

```yaml
minimum_samples: 5
limits:
  cost:
    max_increase_pct: 15
  model_calls:
    max: 5
```

`python make_traces.py` regenerates the traces; the bytes are identical each time.

**Version 1 against version 2.** The command exits 1.

```
arw cost compare --baseline traces/baseline.json --candidate traces/candidate.json \
  --prices prices.yaml --policy policy.yaml --show-labels --out out-broken
```

`--show-labels` prints task names; otherwise they are hashed. Real output, shortened:

```
AgentCostWitness 0.1.1 | OVER_BUDGET | exit 1
Prices: 2026-12-21 USD; same price file on both sides.

Task: check-ticket | matched | Repeated samples | runs 8/8
Text-token cost            USD 0.004006 [0.003537..0.004203]  USD 0.013661 [0.013287..0.013836]  +241.0%
Cache-read ratio           89.31% [87.61%..92.33%]            0.00% [0.00%..0.00%]               -100.0%

Task: open-ticket | matched | Repeated samples | runs 8/8
Model calls                3 [3..3]                           5 [5..6]                           +66.7%
Text-token cost            USD 0.009276 [0.008688..0.009666]  USD 0.026826 [0.025575..0.031617]  +189.2%
Cache-read ratio           78.56% [77.21%..80.69%]            59.81% [58.63%..61.49%]            -23.9%

Findings:
  ERROR BUDGET_EXCEEDED [check-ticket] The candidate median exceeds the permitted increase over the baseline median.
  ERROR BUDGET_EXCEEDED [open-ticket] The candidate median exceeds the permitted increase over the baseline median.
  ERROR BUDGET_EXCEEDED [open-ticket] A candidate run exceeds the absolute cap.
  (more INFO lines: MORE_MODEL_CALLS, LONGER_PROMPTS, CACHE_HIT_LOSS and others)
```

Read it per task. `open-ticket` costs 189.2% more per run, because it makes 5
calls where it made 3 and each call carries more input. One of its eight runs
made 6 calls, which is why the cap of 5 also fired: the cap looks at the
largest run, so one bad run cannot hide behind a good median. `check-ticket`
costs 241.0% more with the same number of calls. The only change is the cache
reading, from 89.31% of the input to 0.00%. This is the case a token total
misses. These are numbers from made-up traces and made-up prices, not a
prediction for any real system.

**Version 1 against the repaired version 2.** The same command with
`traces/repaired.json`, `--out out-fixed`, exits 0:

```
AgentCostWitness 0.1.1 | PASS | exit 0

Task: check-ticket | matched | Repeated samples | runs 8/8
Text-token cost            USD 0.004006 [0.003537..0.004203]  USD 0.004000 [0.003579..0.004206]  -0.1%
Cache-read ratio           89.31% [87.61%..92.33%]            89.98% [87.76%..92.38%]            +0.7%

Task: open-ticket | matched | Repeated samples | runs 8/8
Model calls                3 [3..3]                           3 [3..3]                           +0.0%
Tool calls                 2 [2..2]                           4 [4..4]                           +100.0%
Text-token cost            USD 0.009276 [0.008688..0.009666]  USD 0.010266 [0.009939..0.010647]  +10.7%
```

In this made-up repair the new instruction moved to the end of the prompt, so
the cache works again. The search and the duplicate check are issued in the
first turn, so `open-ticket` is back to 3 model calls, and only short excerpts
go back into the prompt. Tool calls doubled (2 to 4), which this budget does not
limit. The cost is 10.7% over version 1, inside the 15% allowed: the new checks
stayed, and the team paid for them knowingly.

**Too few runs.** Two runs per task is not enough for the policy's minimum of
5. The command with `traces/candidate-few.json` exits 2:

```
AgentCostWitness 0.1.1 | INCONCLUSIVE | exit 2
Runs baseline/candidate: 16/4

Task: open-ticket | matched | Insufficient repetitions | runs 8/2
Text-token cost            USD 0.009276 [0.008688..0.009666]  USD 0.026622 [0.026580..0.026664]  +187.0%

Findings:
  WARNING INSUFFICIENT_SAMPLES [open-ticket] Too few independent runs for the configured budget decision.
```

The increase is large, and the tool still refuses to rule on it: neither
"pass" nor "over budget". Exit 2 is not success, so a pipeline that treats it
as a pass has a bug.

Each run also wrote `result.json` and a standalone `report.html` to the `--out`
folder. The two `result.json` files are saved for part 7 as
[`evidence/broken/costwitness-compare.json`](helpdesk/evidence/broken/costwitness-compare.json)
and
[`evidence/fixed/costwitness-compare.json`](helpdesk/evidence/fixed/costwitness-compare.json).
`arw gate inspect` recognises both as a witness result: the first as
`its verdict OVER_BUDGET`, three high findings (two `BUDGET_EXCEEDED` on
`open-ticket` and `check-ticket`, one cap), the second as `its verdict PASS`
with only info findings.

The repository's recorded result: one sentence added to a prompt raised median
input tokens by 77.7% while every functional check still passed
([What the recorded runs show](../../README.md#what-the-recorded-runs-show)).
It is one experiment, not a forecast for your agent.

## How a team puts it to work

**Step 1. Pick the tasks and give each a stable id.** *Product owner and QA
lead.* Start with the tasks that run most or cost most. The id must mean the
same work on both versions.

**Step 2. Export traces from your telemetry.** *Platform engineer.* The agent
writes OpenTelemetry spans with token counts and the task id on the root span.
`--task-attribute` names a task field you already have. Nothing is guessed from
the prompt.

**Step 3. Record a baseline and a candidate.** *QA automation engineer.* Run
each version on the same fixed requests, several times each, with the same test
data, knowledge-base content and model settings. Each run gets a fresh trace id.

**Step 4. Put the prices in a file.** *FinOps or the commercial owner.* Rates
per million tokens, a date and a currency, one file for both sides. The tool has
no price table of its own, and an unknown rate leaves the money unknown; it is
never treated as zero.

**Step 5. Write the budget.** *Product owner, FinOps and architect.* A maximum
rise per task, optional caps, and the minimum number of runs. Decide it before
the comparison, not after.

**Step 6. Compare and keep the result.** *The pipeline.* `arw cost compare`
exits 0, 1 or 2 and writes `result.json` and `report.html`. Exit 64 means bad input.

**Step 7. Read the findings, then decide.** *Engineering lead and product
owner.* A finding says what changed (calls, prompt size, cache share), not why;
an engineer opens the traces for the cause. Sometimes the extra cost is the
point, as with the duplicate check.

Where it fits: set the budget when the feature is planned; run it in regression
testing for any change to prompt, tools or model.

## Questions a sceptical architect asks

**Could we not do this with our observability dashboard?** Partly, yes. It
shows tokens and spend per call or per day. It does not by itself compare two
versions for the same task, apply a fixed budget and fail a pipeline. If you
already export traces, this tool only adds that comparison step.

**Are the dollar amounts real?** No. They are an estimate of text-token cost at
the rates you supply, not an invoice. Use the percentages and call counts first.

**How many runs do we need?** The policy sets a minimum, and the tool will not
pass or fail a task with fewer. The statistics are descriptive (medians and
ranges); there is no significance test.

**Can a change in the mix of runs fool us?** Yes. The repository records a 19.6%
drop in session-start cost on its author's own sessions that was almost entirely
a change in how sessions were started
([What it found on a real setup](../../README.md#what-it-found-on-a-real-setup)).
Compare like with like. Agent transcripts get a `MIX_SHIFT` finding; for traces
the safeguard is the stable task id and the same test set on both sides.

**Does a PASS mean the agent is correct?** No. It means the budget was met with
enough runs. Correctness is the job of parts 1 to 3.

## Limits

The full list is in the [CostWitness README](../../packages/costwitness/README.md#privacy-and-limits).
The three that matter most for a first trial: it judges only the traces it is
given, money is a fixed-rate estimate of text tokens and not an invoice, and it
does not decide whether two tasks with one id are really the same work.

## The stack so far

![The stack after part 4](img/stack-4.svg)

The team can now say, per task, whether the new version stays inside an agreed
cost, which tasks cost more and by how much, and whether enough runs back the
answer. It could not say that before the invoice.

What it cannot say yet: what to do when something goes wrong after release
despite all of this: [5] Incident Forensics.

## Next

Part 5, Incident Forensics. Three days after the release, employees report
duplicate tickets. Every check passed, and the cost was within budget. Where do
you look first?

Reference for everything on this page: [CostWitness README](../../packages/costwitness/README.md),
[gate integration note](../../packages/costwitness/docs/GATE-INTEGRATION.md).
