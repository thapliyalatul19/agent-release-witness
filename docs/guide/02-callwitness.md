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

A tool list is an interface, and interfaces change. In ordinary software a
change like "this field is now required" is caught by contract tests written by
the people who own the API, using calls they chose. With an agent, the callers
are an assistant whose calls nobody wrote by hand. A schema diff says that a
field changed, and not how many of the calls that exist today it breaks. A live
test with a model costs tokens, is not repeatable, and may create real tickets.

**The thinking behind it.**

1. **Judge the real recorded calls, not the schema diff alone.** A diff lists
   every change, harmless or not. Running the calls the assistant really made
   through both schemas gives the number that matters: how many of them fail.
2. **Replay offline, with no model and no call to the business system.** The
   check reads files and validates arguments against JSON schemas. It is
   repeatable, costs nothing to run on every pull request, and cannot create a
   ticket.
3. **A tool never observed is reported, not passed.** A pass covers the calls
   in the recording. Tools with no recorded call are listed by name, so the gap
   in coverage is visible and not counted as safe.

## The problem

The assistant reaches the ticket system through ticket tools, served over MCP
(the Model Context Protocol). The server lists its tools and says which
arguments each one takes. The assistant fills those arguments in.

The team that owns the ticket tools releases version 2. One change: `create_ticket`
now needs a `region`, so tickets can go to the right regional team. In version 1
the field was optional.

The assistant has never sent a region. Its calls were valid yesterday and are
invalid today. The owners of the tools tested version 2 with calls that include
a region, and those pass. Nobody tested the calls the assistant really makes.

Part 1 does not catch this. It runs the assistant and looks at the ticket system,
so it can only see the effect after a release, and it does not say that the cause
is a schema change. It is better to find out before.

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

## The old way and the new way

| | The usual way | With MCP CallWitness |
|---|---|---|
| What is compared | the two schemas, by a person or a diff tool | the calls the assistant really made, against both schemas |
| "A field became required" | a line in the release notes, or a schema diff | the number of recorded calls that now fail, with tool, workflow and field |
| Tests written by the tool owners | use the new schema, so they pass | not used; only recorded calls count |
| Does it need a model, or call the tools? | a live test does both, and creates tickets | no; it reads files |

A schema diff tells you that `region` became required, not how many real calls
are hit. That number comes from the recording.

## The example, run for real

Install the tool with the extra that can start a local MCP server, and go to the
example folder:

```
pip install "agent-release-witness[live]"
cd docs/guide/helpdesk
```

Two files matter here, both in [`helpdesk/tools/`](helpdesk/tools/). The recording is made in the next step and is not kept, because it holds timestamps.

| File | What it is |
|---|---|
| [`ticket_server.py`](helpdesk/tools/ticket_server.py) | The ticket tools as a local MCP server (stdio), backed by the same `helpdesk.db` that `setup.py` creates. It offers eight tools. The first argument picks the version: `v1`, `v2` (region required) or `v2fixed` (region optional again, looked up on the server). |
| [`assistant.py`](helpdesk/tools/assistant.py) | The scripted assistant. It plays six requests through MCP. It is not a model: it makes the same six calls every time. |

The assistant in part 1 was a script that wrote to the ticket system directly.
From here on it goes through the ticket tools, as a real agent would. Part 3
explains why four of the eight tools matter less to this assistant.

**Record one run.** Put the recorder, `arw record`, in front of the server
command. The assistant starts that command, so everything it says to the server
passes through the recorder unchanged:

```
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

The recording has 15 lines: a session start, the tool list with every input
schema, six requests, six results and a session end. Part 3 reads it again.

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

**Read the new schemas from the two candidate servers.** `snapshot` starts the
server, asks for its tool list and stops it. It never calls a tool:

```
arw mcp snapshot --out out/breaking.json -- python tools/ticket_server.py v2
arw mcp snapshot --out out/repaired.json -- python tools/ticket_server.py v2fixed
```

Each prints `Captured 8 tool schemas`.

The only difference between the three files is the `required` list of
`create_ticket`. `breaking.json` adds `region` to the four fields in
`baseline.json`. `repaired.json` has the same four.

**Check.** The three runs below use the same six calls. First the control: the
baseline against itself must pass.

```
arw mcp check out/baseline.json out/baseline.json out/calls.json
```

```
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
```

```
PASS | No regressions in the recorded calls
6 calls | 0 regressions | 6 retained | 0 invalid in both | 0 recovered
Candidate tools with no recorded calls: approve_hardware, delete_ticket, export_all_tickets
```

**A cross-check.** The prediction never runs the new server. Run live against
`v2`, the scripted assistant got `ERROR` for exactly two calls, both
`create_ticket`, naming `region`. Against `v2fixed` it opened tickets 5003 and
5004, with `region west` in the audit log.

The release gate reads both result files:

```
arw gate inspect evidence/broken/callwitness-impact.json
  its verdict BLOCK
  summary     6 calls, 2 regressions, 4 retained, 0 invalid in both.
arw gate inspect evidence/fixed/callwitness-impact.json
  its verdict PASS
  summary     6 calls, 0 regressions, 6 retained, 0 invalid in both.
```

Part 7 reads these files.

## How a team puts it to work

**Step 1. Record real calls, once.** *AI engineering and QA.* Put `arw record`
in front of the server command and run the regression scenarios the assistant
already has: open a ticket, check one, update one, search. The recorder works for
servers that run as a local process (stdio). For a hosted server, export the
requests from existing logging and use `arw mcp import` on them. Use test
accounts or sanitised data: the recording keeps the real arguments.

**Step 2. Commit the baseline and the calls.** *QA lead.* So a reviewer can see
when they change.

**Step 3. Snapshot the proposed version on every pull request.** *Tool owners.*
`arw mcp snapshot --out candidate.json -- <server command>` saves its tool list.
No ticket is touched.

**Step 4. Run the check in the pipeline.** *The pipeline.* Exit 0 continues, 1
blocks, 2 means the inputs are unusable or no recorded call passed the baseline.

```yaml
- run: arw mcp check contracts/baseline.json candidate.json fixtures/calls.json --html impact.html --json impact.json
```

**Step 5. Decide on the repair.** *Tool owners and assistant owners together.*
Keep the field optional and fill it in on the server (done here), change the
assistant to send it, or run both versions for a while. Do not rely on "the
model will work it out" without a live test.

**Step 6. Add calls when the assistant gains a task.** *QA.* Tools with no
recorded calls are the to-do list.

## Questions a sceptical architect asks

**Could we not do this with a schema diff or a contract-testing tool?** For the
question "did a field become required?", yes, and you should keep doing that. The
extra step here is to run the calls the assistant really makes through both
schemas, so the answer is "2 of 6 recorded calls" and not "a field changed".

**Will the model not just adapt and send the region?** It might, or it might
guess or pick another tool. MCP CallWitness does not predict that. It names the
affected workflows, so you know what to rerun live.

**Does it prove the new server works?** No. It checks the recorded arguments
against the new input schema and never calls the server. Whether the repaired
server derives the right region is a job for part 1.

**What if a call we never recorded breaks?** Then nobody knows. A pass covers
the recorded calls only. The report lists tools with no calls (here three of
eight).

**What kinds of change does it see?** Anything that makes a recorded call
invalid under the new input schema, and a tool that was renamed or removed (a
call to a missing tool is rejected). Only a new required field was run here. It does not see
changes to descriptions, outputs, authorization or behaviour.

**Do the recordings contain employee data?** Yes, the arguments are kept. Record
against test accounts. The reports leave out argument values.

## Limits

The full list is in the [CallWitness README](../../packages/callwitness/README.md#limits).
The three that matter most for a first trial: a pass covers only the calls you
recorded, only input schemas are compared, and the recorder and `snapshot` start
local (stdio) servers only.

## The stack so far

![The stack after part 2](img/stack-2.svg)

Two checks are in place. The team can now say, before a new version of the ticket
tools ships, how many of the calls the assistant really makes it would reject.
It also still says, for each task, whether the ticket system ended up right.

What it cannot say yet: whether the assistant should be able to call all those
tools at all. The server offers eight. The assistant used five, and nobody wrote
down which ones it was meant to have.

## Next

Part 3, GrantWitness. The same recording holds one call to `change_priority` and
one ticket opened at priority P1. Both worked. Should the assistant be able to
do either?

Reference for everything on this page: [CallWitness README](../../packages/callwitness/README.md).
