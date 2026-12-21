# 2. MCP CallWitness: which calls would the new ticket tools reject?

This is part 2 of a seven-part guide. Part 1 checked that a ticket really exists
after the help-desk assistant says it does. That check assumes the ticket tools
stay the same. Here the team that owns the ticket tools ships a new version, and
one field becomes mandatory.

Everything on this page can be run. The scripted assistant and the ticket tools
are small programs in [`helpdesk/tools/`](helpdesk/tools/). They are made up for
this guide. No model and no API key are needed, and every run gives the same
result.

## Why this exists

A tool list is an interface, and interfaces change. In ordinary software the
owners of an API catch a change like "this field is now required" with contract
tests built from calls they chose. An agent's calls are written by a model. A
schema diff says that a field changed, not how many of today's calls it breaks.
A live test with a model costs tokens, cannot be repeated exactly, and may
create real tickets.

**The thinking behind it.**

1. **Judge the real recorded calls, not the schema diff alone.** A diff lists
   every change, harmless or not. The calls the assistant really made, run
   through both schemas, give the number that matters.
2. **Replay offline, with no model and no call to the business system.** The
   check reads files and validates arguments against JSON schemas. It is
   repeatable and cannot create a ticket.
3. **A tool never observed is reported, not passed.** A pass covers the calls
   in the recording. Tools with no recorded call are listed by name, so the gap
   in coverage is visible and not counted as safe.

## The problem

The assistant reaches the ticket system through ticket tools, served over MCP
(the Model Context Protocol). The server lists its tools and says which
arguments each one takes. The team that owns the tools releases version 2, with
one change: `create_ticket` now needs a `region`, so tickets can go to the right
regional team. In version 1 the field was optional.

The assistant has never sent a region. Its calls were valid yesterday and are
invalid today. The owners tested version 2 with calls that include a region, and
those pass. Nobody tested the calls the assistant really makes.

StateWitness could catch the missing ticket if the team ran this scenario
against the proposed ticket tools in staging. That means running every affected
workflow again. MCP CallWitness checks the requests already recorded against
both versions of the tool definitions, offline, and shows which workflows need
that rerun before the upgrade.

The same `create_ticket` call, sent to version 1 and to version 2 of the ticket
tools:

```mermaid
sequenceDiagram
    participant A as Help-desk assistant
    participant V1 as Ticket tools v1
    participant V2 as Ticket tools v2
    A->>V1: create_ticket, no region
    V1-->>A: ticket 5003 opened
    A->>V2: create_ticket, no region
    V2--xA: rejected, region is required
```

**A tool list is a promise. The recorded calls show what the assistant relies
on.** MCP CallWitness checks every recorded call against the old promise and the new
one, and reports the calls that went from valid to invalid.

## How this compares with existing tools

Contract tests can include existing consumer requests. MCP CallWitness imports
recorded MCP requests and evaluates them against both schemas in one step.

| | The usual way | With MCP CallWitness |
|---|---|---|
| What is compared | the two schemas, by a person or a diff tool | the calls the assistant really made, against both schemas |
| "A field became required" | a line in the release notes, or a schema diff | the number of recorded calls that now fail, with tool, workflow and field |
| Tests written by the tool owners | often use the new schema, so they pass | not used; only recorded calls count |
| Does it need a model, or call the tools? | a live test does both, and creates tickets | no; it reads files |

## The example, run for real

Set up once as described in the [guide index](README.md#run-the-examples), then:

```
cd docs/guide/helpdesk
```

Two files in [`helpdesk/tools/`](helpdesk/tools/) matter here.
[`ticket_server.py`](helpdesk/tools/ticket_server.py) is the ticket tools as a
local MCP server (stdio) on the same `helpdesk.db`. It offers eight tools, and
its first argument picks the version: `v1`, `v2` (region required) or `v2fixed`
(region optional, looked up on the server).
[`assistant.py`](helpdesk/tools/assistant.py) is the scripted assistant: not a
model, the same six calls every time. In part 1 the assistant wrote to the ticket
system directly. From here on it goes through the ticket tools.

**Record one run.** Put the recorder, `arw record`, in front of the server
command. The assistant starts that command, so everything it says to the server
passes through the recorder unchanged. Start from a new recording folder:
`arw record` appends to an existing one, and `python setup.py` resets only the
database and outbox. This run starts from a reset ticket system, so its ticket
5004 (the mail outage) is not the duplicate laptop ticket that parts 1 and 5
talk about.

```
rm -rf rec out; mkdir out                                       # bash
Remove-Item rec, out -Recurse -Force -ErrorAction SilentlyContinue; mkdir out   # PowerShell
python setup.py
python tools/assistant.py full -- arw record --out rec -- python tools/ticket_server.py v1
```

```
Employee: my laptop will not start
  -> search_knowledge: KB0001: Laptop will not start - hold the power button for 15 seconds, ...
Employee: open a ticket
  -> create_ticket: ticket 5003 opened
Employee: what is the status?
  -> get_ticket: {"id": 5003, "employee_id": "EMP1001", "category": "hardware", "priority": "P3", ...
Employee: add that it is a new laptop
  -> update_ticket: ticket 5003 updated
Employee: the whole floor has no mail, open an urgent ticket
  -> create_ticket: ticket 5004 opened
Employee: make my laptop ticket urgent too
  -> change_priority: ticket 5003 priority is now P1
```

The recording has 15 lines: session start, tool list, six requests, six results
and session end. Part 3 reads it again.

**Read the old schemas and the calls from the recording.** The baseline needs no
second run of the server:

```
arw mcp snapshot --from-events rec/events.ndjson --out out/baseline.json
arw mcp import rec/events.ndjson --workflow helpdesk --out out/calls.json
```

```
Read 8 tool schemas from rec\\events.ndjson into out\\baseline.json.
Imported 6 calls into out\\calls.json.
```

Before going on, confirm that the assistant printed all six requests and that
the import reports 6 calls. A shorter recording cannot reproduce this example.

**Read the new schemas from the two candidate servers.** `snapshot` starts the
server, asks for its tool list and stops it. It never calls a tool:

```
arw mcp snapshot --out out/breaking.json -- python tools/ticket_server.py v2
arw mcp snapshot --out out/repaired.json -- python tools/ticket_server.py v2fixed
```

The three files differ only in the `required` list of `create_ticket`:
`breaking.json` adds `region`.

**Check.** The three runs use the same six calls. First the control: the
baseline against itself must pass.

```
arw mcp check out/baseline.json out/baseline.json out/calls.json
PASS | No regressions in the recorded calls
6 calls | 0 regressions | 6 retained | 0 invalid in both | 0 recovered
Candidate tools with no recorded calls: approve_hardware, delete_ticket, export_all_tickets
```

Now version 2 (exit 1):

```
arw mcp check out/baseline.json out/breaking.json out/calls.json --json evidence/broken/callwitness-impact.json
```

```
BLOCK | Previously valid calls now fail
6 calls | 2 regressions | 4 retained | 0 invalid in both | 0 recovered
  helpdesk / helpdesk:5 | create_ticket | /region | A required property is missing.
  helpdesk / helpdesk:11 | create_ticket | /region | A required property is missing.
Candidate tools with no recorded calls: approve_hardware, delete_ticket, export_all_tickets
```

Both `create_ticket` calls fail. The numbers after `helpdesk:` are line numbers
in the recording. The last line is a warning, not a result: three tools have no
recorded call, so the check says nothing about them.

Now the repair (exit 0):

```
arw mcp check out/baseline.json out/repaired.json out/calls.json --json evidence/fixed/callwitness-impact.json
PASS | No regressions in the recorded calls
6 calls | 0 regressions | 6 retained | 0 invalid in both | 0 recovered
Candidate tools with no recorded calls: approve_hardware, delete_ticket, export_all_tickets
```

**A cross-check.** The prediction never runs the new server. Run live against
`v2`, the assistant got `ERROR` for exactly two calls, both `create_ticket`.
Against `v2fixed` it opened tickets 5003 and 5004, with `region west` in the
audit log. Look at the lines after the failed create in the run against `v2`:

```
  -> get_ticket: no ticket 5003
  -> update_ticket: ticket 5003 updated
  -> create_ticket: ERROR Error executing tool create_ticket: 1 validation error ...
  -> change_priority: ticket 5003 priority is now P1
```

The example server answers "ticket 5003 updated" and "priority is now P1"
although the failed create left no ticket 5003: its update handlers never check
that a row changed. MCP CallWitness finds the two rejected requests. The
misleading success messages are what part 1's state check finds. Both are needed.

The release gate reads both result files:

```
arw gate inspect evidence/broken/callwitness-impact.json
  its verdict BLOCK
arw gate inspect evidence/fixed/callwitness-impact.json
  its verdict PASS
```

## How a team puts it to work

**Step 1. Record real calls, and commit them.** *AI engineering and QA.* Put `arw record`
in front of the server command and run the assistant's existing regression
scenarios. It works for local (stdio) servers. For a hosted server, export the
requests from existing logging and use `arw mcp import`. Use test accounts.

**Step 2. Snapshot the proposed version on every pull request.** *Tool owners.*
`arw mcp snapshot --out candidate.json -- <server command>` saves its tool list.
No ticket is touched.

**Step 3. Run the check in the pipeline.** *The pipeline.* Exit 0 continues, 1
blocks, 2 means the inputs are unusable or no recorded call passed the baseline.

```yaml
- run: arw mcp check contracts/baseline.json candidate.json fixtures/calls.json --html impact.html --json impact.json
```

**Step 4. Decide on the repair.** *Tool owners and assistant owners together.*
Make the field optional and fill it in on the server (done here), change the
assistant, or run both versions for a while. Add recordings when the assistant
gains a task.

## Questions a sceptical architect asks

**Could we not do this with a schema diff or a contract-testing tool?** For "did
a field become required?", yes; keep doing that. The extra step is to run the
calls the assistant really makes through both schemas, so the answer is "2 of 6
recorded calls" and not "a field changed".

**Will the model not just adapt and send the region?** It might, or it might
guess. MCP CallWitness does not predict that. It names the affected workflows,
so you know what to rerun live.

**Does it prove the new server works?** No. It never calls the server. Whether
the repaired server derives the right region is a job for part 1.

**What if a call we never recorded breaks?** Then nobody knows. A pass covers
the recorded calls only.

**How do we know the recording covers enough workflows?** Not from the recording
alone. Compare the recorded calls with the business scenarios and the tool list,
and add recordings for important workflows that are missing. The report lists
tools with no recorded call.

**Is it safe to keep recordings?** Treat recordings and imported calls as
sensitive. They hold request arguments, previews of tool results and business
identifiers. Commit only synthetic or cleaned data.

## Limits

The full list is in the [MCP CallWitness README](../../packages/callwitness/README.md#limits).
The three that matter most: a pass covers only the calls you recorded, only input
schemas are compared, and the recorder and `snapshot` start local (stdio)
servers only.

## The stack so far

![The stack after part 2](img/stack-2.svg)

Two checks are in place. The team can now say, before a new version of the ticket
tools ships, how many of the assistant's real calls it would reject, and whether
the ticket system ended up right.

What it cannot say yet: whether the assistant should be able to call all those
tools at all. The server offers eight. The assistant used five, and nobody wrote
down which ones it was meant to have.

Reference: [CallWitness README](../../packages/callwitness/README.md).

---

**Next: [Part 3. was the assistant allowed to do that?](03-grantwitness.md)**

The same recording holds one call to `change_priority` and one ticket opened at
priority P1. Both worked. Should the assistant be able to do either?

Previous: [Part 1](01-statewitness.md) | [Guide index](README.md)
