# 5. Incident Forensics: which part of the system made the second ticket?

Parts 1 to 4 checked the help-desk assistant before release. Once repaired,
version 2 passed all four checks and went live. This part starts three days later, with a
problem the checks did not cover, and shows what the team does with a trace
after the fact.

Everything on this page can be run, except the regression-test tutorial near
the end, which is described and linked but was not run for this guide. The files are in
[`helpdesk/forensics/`](helpdesk/forensics/). **The trace is synthetic.** A small
script writes it, so nothing here needs a model, a network or a telemetry
system. A real team exports its trace from its own telemetry backend.

## Why this exists

Agents fail in ways that look like success. A call times out after the work was
saved, the agent retries, and now a write has happened twice. Each service logs
that it did its part, so no single log shows the whole request. Ordinary
tracing shows when and how long, and error rates show how often. Neither
counts the records a business operation really left behind, and neither turns
the incident into a test.

**The thinking behind it.**

1. **It asks for receipts, because an attempt is not a saved record.** A client
   span only shows that a call was tried. The tool counts a record only when the
   ticket system's own span reports it, after the commit.
2. **It says out loud what it cannot see.** If the receipts are missing the
   result is "outcome unconfirmed", never "nothing happened". One report covers
   one trace, and one observed id establishes only what appears in the export.
3. **An incident should end as a test.** A saved model history can be exported
   as a regression test, so the same failure is caught in CI. This works only
   for the supported history format.

## The problem

The service desk reports duplicate tickets. One request from `EMP1001`
produced two tickets, 31 seconds apart:

| Employee | Ticket | Created |
|---|---|---|
| EMP1001 | 5003 | 06:00:05 |
| EMP1001 | 5004 | 06:00:36 |

The employee says they asked once. The assistant told them "ticket 5004 is
open". Four parties could have done this: the employee, the model, the
assistant's retry logic, or the ticket tools. Each has its own log, and each
log says its own part went fine.

```mermaid
sequenceDiagram
    participant A as Assistant
    participant T as Ticket system
    A->>T: create ticket (attempt 1)
    T->>T: save ticket 5003
    T--xA: reply lost, timeout after 30 s
    A->>T: create ticket (attempt 2)
    T->>T: save ticket 5004
    T-->>A: ticket 5004 created
    A-->>A: tell the employee it is done
```

Part 1 showed that a lost reply can make an assistant report failure after a
write that succeeded, and it checked the records in a controlled test. This
incident goes further. The assistant retried on its own, two records were saved,
and the team has to work out what happened across several components.
StateWitness says what changed. Incident Forensics shows how it happened.

## How this compares with existing tools

Teams can already study traces, query stored records and write regression
tests. Incident Forensics turns an instrumented trace into a repeatable report
per operation, and separates an attempt from a saved record.

| | The usual way | With Incident Forensics |
|---|---|---|
| Starting point | search each service's logs by employee, time and ticket number | one exported trace of the request |
| "Did the ticket system save twice?" | query the ticket database for the ticket ids | count of distinct saved ids reported by the ticket system's own spans, per operation |
| After the fix | a ticket in the backlog | the verdict changes to `one_record_observed`; a pytest case for model-history failures |

A trace viewer already shows the same spans and timing. This tool adds the
count per operation and a result file a gate can read.

## The example, run for real

The folder [`helpdesk/forensics/`](helpdesk/forensics/) holds:
| File | What it is |
|---|---|
| [`make_trace.py`](helpdesk/forensics/make_trace.py) | Writes the synthetic trace files. `broken` is the incident, `fixed` is the same request after the repair. |
| `traces-broken.otlp.json`, `traces-fixed.otlp.json` | Two traces each: a clean request from `EMP1002`, and the duplicate-ticket request from `EMP1001`, before and after the repair. |
| [`mapping.json`](helpdesk/forensics/mapping.json) | Tells the tool which attributes hold the operation id, the attempt number and the saved-ticket receipt. |
| [`show_timeline.py`](helpdesk/forensics/show_timeline.py) | A short helper that prints `evidence.json` as text. It is not part of `arw`. |

The traces are OTLP JSON, the shape `arw forensics demo` writes. `mapping.json`
names the attributes the integration must emit: `ticket.operation.id`,
`ticket.attempt`, and the `ticket.persisted` event of service `ticket-store`
with its `ticket.id`.

Write the files, then list the traces. Set up once as described in the [guide index](README.md#run-the-examples), then:

```
cd docs/guide/helpdesk/forensics
python make_trace.py broken
python make_trace.py fixed
arw forensics list traces-broken.otlp.json
```

```
TRACE ID                          SPANS  ERROR STATUS  ELAPSED
0f1e2d3c4b5a69788796a5b4c3d2e1f0      5             1  38 s
a1b2c3d4e5f60718293a4b5c6d7e8f90      3             0  6 s
```

The second trace is the clean request. Analyse the first, with the mapping:

```
arw forensics analyze traces-broken.otlp.json --trace-id 0f1e2d3c4b5a69788796a5b4c3d2e1f0 \
    --mapping mapping.json --show-labels --out report-broken
```

```
Multiple records observed
5 spans, 5 findings.
```

`--show-labels` keeps the real names (by default they are hidden). The command
exits 0 even when it finds a problem, and it prints only the verdict and the
counts. The timeline is in `evidence.json` and in `report.html`. To print it as
text, use the helper (its output is shortened below to the timeline lines):

```
python show_timeline.py report-broken/evidence.json
```

```
  +  0.0s  helpdesk-assistant  handle request       INTERNAL OK
  +  4.0s  helpdesk-assistant  create_ticket        CLIENT   ERROR
  +  5.0s  ticket-store        save ticket          SERVER   OK
  + 36.0s  helpdesk-assistant  create_ticket        CLIENT   OK
  + 36.0s  ticket-store        save ticket          SERVER   OK
  operation operation-1: 2 attempts, 2 receipts, outcome multiple_records_observed
```

Read it from the top. Attempt 1 was saved by the ticket store at +5 s, and then
the reply never reached the assistant: the call ended in a `TimeoutError` at
+35 s. The assistant tried again (attempt 2) at +36 s without checking whether
the first had worked, and the ticket store saved a second ticket. One operation
id, two attempts, two saved records. The report says: "Receipts report 2
distinct records for operation-1."

So "who did it" has a two-part answer. A reply was lost, and the assistant
retried without a lookup, while the ticket tools did not recognise a repeated
request. The trace holds one request from the employee and one operation id.
The report shows `record-1` and `record-2`, not 5003 and 5004: the tool
replaces record ids with labels.

### The repaired case

The retry already sends the same operation id. The repair is that the ticket
tools answer a repeated operation id with the ticket they saved the first time.
In the `fixed` file the second save is replaced by "return first ticket",
which reports ticket 5003 again:

```
arw forensics analyze traces-fixed.otlp.json --trace-id 0f1e2d3c4b5a69788796a5b4c3d2e1f0 \
    --mapping mapping.json --show-labels --out report-fixed
python show_timeline.py report-fixed/evidence.json
```

```
One record observed
5 spans, 4 findings.
  + 36.0s  ticket-store        return first ticket  SERVER   OK
  operation operation-1: 2 attempts, 1 receipts, outcome one_record_observed
```

The timeout and the retry are still reported. What changed is that two attempts
now lead to one record. The clean request gives `One record observed` in both
files.

**The fixed trace is written by hand to show what a repaired system would
emit.** It is not proof that a real repair works. The proof is a new trace from
the repaired system, analysed the same way.

### Evidence for the release gate

The two `evidence.json` files are saved for part 7 ([7] GateWitness), which gates
release 2.1. They were copied by hand, with
`cp report-broken/evidence.json ../evidence/broken/forensics-duplicate-ticket.json`
and the same for `report-fixed` and `fixed`:

- [`evidence/broken/forensics-duplicate-ticket.json`](helpdesk/evidence/broken/forensics-duplicate-ticket.json):
  `arw gate inspect` says verdict `multiple_records_observed`, usable yes, one `high` finding.
- [`evidence/fixed/forensics-duplicate-ticket.json`](helpdesk/evidence/fixed/forensics-duplicate-ticket.json):
  verdict `one_record_observed`, usable yes, no `high` finding.

### The second half: a regression test

Incident Forensics can also turn a saved model history into a pytest test. The
repository's own [tutorial](../../packages/incident-forensics/examples/regression-tutorial/README.md)
**is about alert routing, not tickets**: the model asked for priority-2 routing
and the application chose the wrong queue.

This optional tutorial needs the packages listed in its own requirements file
(`pydantic-ai-slim==1.107.10` and `pytest==9.2.0`). Run it in a separate virtual
environment, following its README. It was not run for this guide. The README's
commands:

```
cd packages/incident-forensics/examples/regression-tutorial
python -m pip install -r requirements.txt
arw forensics export-test history.json --target alert_app:run_case --assertion alert_app:assert_p2_pages_on_call --out generated
python -m pytest -q generated/test_regression.py
```

The README says the single test should pass, and fail after you change one
comparison in `alert_app.py`.

The duplicate-ticket failure is not a model history, so `export-test` does not
apply. Its lasting protection is a pre-release scenario that loses the reply on
purpose. Part 6 does that.

## How a team puts it to work

**Step 1. Send traces to one place.** *Platform and observability team.* The
assistant, ticket tools and ticket integration emit spans with one trace id.
**Step 2. Add the business facts before any incident, and write the mapping.**
*Developers of the ticket tools and the assistant.* The assistant adds an operation id that stays
the same across retries, and an attempt number starting at 1. The ticket store
emits an event after the save is committed, carrying the stored ticket id.
Without these the trace still gives a timeline, but not the record count.

**Step 3. Export, list, analyse.** *Level-2 support.* Export the trace as OTLP
JSON (the tool connects to no system), run `list`, then `analyze --mapping`, and
hand `evidence.json` to the developers.

**Step 4. Repair and compare.** *Developers.* Make the retry look up first, or
make the ticket tools idempotent. Analyse a trace from the repaired system; the
verdict should change to `one_record_observed`.

**Step 5. Keep the lesson.** *QA automation engineer.* For model-history
failures, export a regression test. For this one, add a pre-release scenario
that loses the reply on purpose.

## Questions a sceptical architect asks

**Could we not do this with our trace viewer?** Mostly yes. The viewer shows the
same spans. The tool adds the record count per operation and a result file a
gate can read. A person still decides the cause. For hand investigation only,
the viewer may be enough.

**What if we did not add the receipts before the incident?** Then the trace
cannot show how many tickets were saved. A missing receipt leaves the result
unconfirmed.

**Is a receipt proof that the ticket exists?** It shows what the ticket store
reported. The event must fire after the commit and carry the stored id, not a
response id or a queue id.

**Can it follow a retry that starts a new trace, or a sampled trace?** No. One
report covers one trace, and a sampled-away span can hide a second record.
Input must be OTLP JSON, up to 32 MiB and 20,000 spans.

**Can two receipt events mean the same ticket was returned twice?** Yes. What
counts is the number of distinct saved ids within one operation. The repaired
trace on this page is that case: two receipts, one id, and the tool reports
`one_record_observed`.

**Will the exported test catch the duplicate tickets?** No. It replays model
replies from a Pydantic AI history, the only format the README documents.

## Limits

The full list is in the [Incident Forensics README](../../packages/incident-forensics/README.md#verify-a-write-in-your-application).
The three that matter most: one report covers one trace; a receipt needs
instrumentation that was added before the incident; and the test export works
only for the supported model-history format.

## The stack so far

![The stack after part 5](img/stack-5.svg)

[1] StateWitness, [2] MCP CallWitness, [3] GrantWitness and [4] CostWitness
check the assistant before release. [5] Incident Forensics reads the trace after
release, and an incident that comes from a model history can go back to those
checks as a regression test. The team can now say, for a failure in production,
what happened in order, which attempt created which record, and whether a repair
changed the outcome. What it cannot do yet is cause that failure on purpose
before release, on an agent whose mistakes cost more than a duplicate ticket.
That is [6] AIOps Pack. [7] GateWitness decides release 2.1 in part 7.

Reference for everything on this page: [Incident Forensics README](../../packages/incident-forensics/README.md),
[regression-test guide](../../packages/incident-forensics/docs/regression-tests.md).

---

**Next: [Part 6. does the operations agent survive a lost reply?](06-aiops-pack.md)**

Part 6 injects the same lost-reply failure on purpose, before release, on an
operations agent that silences alerts during maintenance of the help-desk portal.
Its results feed part 7, the gate for release 2.1.

Previous: [Part 4](04-costwitness.md) | [Guide index](README.md)
