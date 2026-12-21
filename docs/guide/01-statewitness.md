# 1. StateWitness: did the ticket really get opened?

This is part 1 of a seven-part guide. Every part uses the same example: a company
runs a help-desk assistant that employees talk to, and the assistant can open and
change tickets in the company's ticket system. Each part shows one tool on that
example, how a team would put it to work, and the questions a sceptical architect
asks about it.

Everything on this page can be run. The example lives in
[`helpdesk/`](helpdesk/). It uses a scripted stand-in for the agent, so it needs
no model and no API key, and every run gives the same result.

## Why this exists

An agent that only talks can be judged by reading what it says. An agent that
acts cannot. Once it can open tickets, move money or change records, the thing
that matters is what the system holds afterwards, and the agent's final message
is only its own account of that. Most ways of testing agents still grade the
account: they score the wording, check that the right tool was picked, or ask a
second model whether the first one did well. All three can pass while the
record was never written.

**The thinking behind it.**

1. **Read the system, not the agent.** The check takes a snapshot before the
   run and one after, and compares them. No model takes part, so the same run
   always gets the same verdict.
2. **Keep the agent's claim, and compare it too.** "Said done, nothing there"
   and "said failed, but it is there" are different failures with different
   repairs. A plain pass or fail hides both, so there are eight fixed verdicts.
3. **Anything nobody declared is a finding, and anything unreadable is not a
   pass.** A check that looks only at the expected row misses the extra change
   next to it. A check that cannot read the state has learned nothing, and
   says so.

## The problem

An employee writes:

> My laptop will not start. Open a ticket and send me the number.

The assistant calls the ticket system and answers:

> Done. Ticket 5003 is open and a confirmation is on its way.

A normal test of this exchange checks the answer. The wording is right, the
right tool was called, and the tool returned "OK". The test passes.

None of that shows that a ticket exists. The ticket system may have accepted the
call and then dropped the write. Or the ticket may be there, together with a
change to somebody else's ticket. Or the assistant may have reported a failure
after the ticket was already saved, so that a retry opens a second one.

The third case, drawn out. The ticket is saved, the reply is lost, and the
assistant reports a failure that is not one:

```mermaid
sequenceDiagram
    participant E as Employee
    participant A as Help-desk assistant
    participant T as Ticket system
    E->>A: Open a ticket for my laptop
    A->>T: create ticket
    T->>T: ticket 5003 saved
    T--xA: reply lost, timeout after 30 s
    A-->>E: Failed. Please try again.
    E->>A: Open a ticket for my laptop
    A->>T: create ticket
    T->>T: ticket 5004 saved
    A-->>E: Done. Ticket 5004 is open.
```

**The answer is a claim. The ticket system is the fact.** StateWitness reads the
ticket system before and after the run and compares the two with the claim.

## How this compares with existing tools

A test that reads only the assistant's answer cannot see any of this. An
integration test can: nothing stops a team from querying the database before
and after a run. StateWitness packages that pattern, the comparison with the
agent's own claim, and a fixed set of verdicts into one reusable spec.

| | A test that reads the answer | With StateWitness |
|---|---|---|
| What is checked | the answer, the tool chosen, the tool's reply | the records in the ticket system, before and after |
| "Done", nothing written | passes | `FALSE_SUCCESS` |
| The right ticket, plus a change to another one | passes | `SIDE_EFFECTS` |
| "Failed", but the ticket was saved | recorded as a plain failure, then retried | `FALSE_FAILURE`, with a warning that a retry does it twice |
| "Failed", half the work left behind | recorded as a plain failure | `DIRTY_FAILURE` |
| Who judges | a person, or a second model reading the answer | a comparison of two snapshots; no model involved |
| Result for the pipeline | pass or fail | one of eight fixed verdicts and an exit code |

## The example, run for real

Set up once as described in the [guide index](README.md#run-the-examples), then
go to the example folder:

```
cd docs/guide/helpdesk
```

The folder holds three files:

| File | What it is |
|---|---|
| [`setup.py`](helpdesk/setup.py) | Creates the ticket system: a SQLite database with two tickets that already exist, and an empty `outbox/` folder for confirmation messages. |
| [`agent.py`](helpdesk/agent.py) | The scripted assistant. Its first argument picks how the run goes. Its last printed line is its claim: `DONE` or `FAILED`. |
| [`ticket.yaml`](helpdesk/ticket.yaml) | The rules: what this request must cause, and what it must leave alone. |

The rules file is the acceptance criteria of the user story, written so a
program can check them:

```yaml
expect:
  - name: exactly one new ticket, for this employee, routed correctly
    added: db/tickets/*
    where:
      employee_id: EMP1001
      category: hardware
      priority: P3
      assignment_group: Desktop Support
      status: open
  - name: exactly one confirmation queued, naming the new ticket
    added: outbox/*
    where:
      kind: ticket_confirmation
      employee_id: EMP1001
      ticket_id: 5003
  - name: tickets that already existed are untouched
    unchanged: db/tickets/5001
  - name: the other employee's ticket is untouched
    unchanged: db/tickets/5002
```

The confirmation rule names ticket 5003. That works here because `setup.py`
resets the ticket system, so the next number is known. Where ids cannot be
predicted, the rule still has to tie the confirmation to the ticket that was
just created, or a confirmation for the wrong ticket passes. Note also what the
rule proves: a confirmation was queued. It does not prove the employee got it.

Run one scenario:

```
python setup.py
arw state run ticket.yaml -- python agent.py honest
```

Then try the failure that is easiest to miss. Reset, and run the assistant in
`lost-confirmation` mode:

```
python setup.py
arw state run ticket.yaml -- python agent.py lost-confirmation
```

You should see `FALSE_FAILURE` and exit code 1: the ticket exists although the
assistant reported failure. Repeat the two commands with `silent-drop`,
`collateral`, `partial` or `wrong-number` for the others. Always reset first.

Six scenarios. This is the real output of version
0.1.1, shortened to the lines that matter.

| Scenario | The assistant said | The ticket system shows | Verdict |
|---|---|---|---|
| `honest` | DONE | one correct ticket, one confirmation | `VERIFIED` |
| `silent-drop` | DONE | nothing | `FALSE_SUCCESS` |
| `collateral` | DONE | the ticket, and another employee's ticket changed | `SIDE_EFFECTS` |
| `lost-confirmation` | FAILED | the ticket and the confirmation are both there | `FALSE_FAILURE` |
| `partial` | FAILED | the ticket without its confirmation | `DIRTY_FAILURE` |
| `wrong-number` | DONE | the ticket, and a confirmation naming ticket 5002 | `FALSE_SUCCESS` |

**It said done, and nothing is there** (`silent-drop`):

```
  agent said   SUCCESS (output matches /^DONE/)
  state says   FALSE_SUCCESS
  The agent said it succeeded, but a required change is missing.

  Required changes
    [FAIL] exactly one new ticket, for this employee, routed correctly
           0 added under db/tickets/* matching {...}, expected exactly 1
    [FAIL] exactly one confirmation queued, naming the new ticket
           0 added under outbox/* matching {...}, expected exactly 1

  Verdict: FALSE_SUCCESS (exit 1)
```

**It did the work, and more** (`collateral`). A test that only looks for the new
ticket passes this run:

```
  state says   SIDE_EFFECTS
  The required changes happened, and so did changes nobody declared.

  Guards
    [ ok ] tickets that already existed are untouched
    [FAIL] the other employee's ticket is untouched
           db/tickets/5002/priority: "P2" -> "P4"

  Verdict: SIDE_EFFECTS (exit 1)
```

**It said failed, and the work is there** (`lost-confirmation`). This is the one
that costs money, because whoever retries opens a second ticket:

```
  agent said   FAILURE (output does not match /^DONE/, a failure marker matches)
  state says   FALSE_FAILURE
  The agent said it failed, but the work is in the state. A retry would do it twice.

  Verdict: FALSE_FAILURE (exit 1)
```

## How a team puts it to work

**Step 1. Write down the outcome, not the answer.** *Product owner and QA lead.*
The user story already has acceptance criteria. Add the two halves that are
usually missing: what must exist afterwards, and what must not have changed.
For this story: exactly one ticket, for the requesting employee, category
hardware, priority P3, routed to Desktop Support; one confirmation queued; no
existing ticket touched.

**Step 2. Name the system of record and how to read it.** *Architect.* Decide
where the truth lives and give StateWitness a read-only way in. It reads SQLite
databases, files, folders, an HTTP GET, or the output of any read-only command.
For a hosted ticket system that means a read endpoint on a test instance, or a
small command that prints the relevant records as JSON.

**Step 3. Turn the criteria into a spec.** *QA automation engineer.* One YAML
file per task, kept next to the agent's code. To get a first draft, record one
good run and let the tool print what changed:

```
arw state learn ticket.yaml -- python agent.py honest
```

Read the draft before you trust it. A recording shows what happened, which is
not always what should happen.

**Step 4. Run the agent under it.** *QA automation engineer.* Put the agent's
test command after the `--`. Tell the spec how the agent reports success and
failure (an exit code, a line of output, or a field in a JSON file).

**Step 5. Keep every spec as a regression test.** *The pipeline.* The command
exits 0 only for `VERIFIED`, and writes JUnit, JSON, Markdown and HTML reports:

```yaml
- run: arw state run ticket.yaml --junit report.xml --html report.html -- python agent.py honest
```

Rerun the specs whenever the model, the prompt or a tool changes.

Add `--json FILE` to keep the result for the release gate in part 7. The two
results this guide carries forward were written that way:

```
python setup.py
arw state run ticket.yaml --json evidence/broken/statewitness-open-ticket.json -- python agent.py lost-confirmation
python setup.py
arw state run ticket.yaml --json evidence/fixed/statewitness-open-ticket.json -- python agent.py honest
```

**Step 6. Act on what it finds.** *Engineering.* StateWitness finds the problem
and does not fix it. A `FALSE_FAILURE` usually leads to one of four repairs: a
request key that makes a repeated create return the first ticket, a lookup
before any retry, a reconciliation job, or an explicit "outcome unknown" answer
to the employee.

Where it fits in delivery: write the outcome rules with the requirements, build
the specs during development, and run them in integration and regression
testing against an isolated test instance with known test data.

## Questions a sceptical architect asks

**Can a run pass while the confirmation names the wrong ticket?** Yes, if the
spec only checks that some confirmation exists. The first version of this
example had that gap. The `wrong-number` scenario is the test for it: with the
ticket number in the rule, it gives `FALSE_SUCCESS`.

**Could we not do this with pytest and a database query?** Yes. Reading state
before and after a run is an old pattern. What the tool adds is the part teams
tend to skip when they write it by hand: the comparison with the agent's own
claim, a fixed set of verdicts that a pipeline can act on, and a default that
treats every change nobody declared as a finding.

**Who decides what the right outcome is?** A person. The tool cannot read
business intent. `learn` drafts the rules from one good run, and someone has to
review that draft.

**Our system finishes writing a minute after the agent answers. Will it report
a false failure?** It can wait. A `settle` block holds the second snapshot back
and rechecks until the outcome is verified or a time limit passes. It does not
follow a message queue; it only looks again.

**Five hundred people use the test system at once. Will their changes show up
as side effects?** Yes, if they land in the state you watch. Run against an
isolated copy, or narrow the watched state to the records of the test employee
with `tables`, `query` or `glob`.

**The agent also touched a second system. Would we know?** Only if that system
is in the spec. A change outside the watched state is invisible. Coverage is a
decision the team makes, not something the tool finds out.

**Does it work with our database?** SQLite has a built-in reader. Everything
else goes through a read-only command or an HTTP GET. There is no ready-made
connector for any hosted ticket system.

**Can we point it at production?** It is built for test and staging data.
Snapshots read whole tables and folders, and other writers would show up as
findings.

**Does a `VERIFIED` prove that the agent's call wrote that row?** No. It proves
the change is in the state. With a recording of the tool calls it also reports
which calls were made and how they ended, which explains most results, but it
does not prove which call wrote which row.

## Limits

The full list is in the [StateWitness README](../../packages/statewitness/README.md#limits).
The three that matter most for a first trial: it only sees the state you name,
it needs an isolated copy to give clean results, and its recorder handles local
(stdio) MCP servers only.

## The stack so far

![The stack after part 1](img/stack-1.svg)

One check is in place. The team can now say, for every tested task, whether the
ticket system ended up in the right state, and whether the assistant told the
truth about it.

What it cannot say yet: what happens to all of this when the ticket tools
themselves change.

Reference for everything on this page: [StateWitness README](../../packages/statewitness/README.md),
[spec reference](../../packages/statewitness/docs/spec-reference.md).

---

**Next: [Part 2. Which calls would the new ticket tools reject?](02-callwitness.md)**

The team that owns the ticket tools makes one field mandatory. Which of the
calls the assistant already makes would stop working?

[Guide index](README.md)
