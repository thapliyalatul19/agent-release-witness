# 3. GrantWitness: which tools does the assistant hold, and which may it use?

This is part 3 of a seven-part guide. Part 2 checked that a new version of the
ticket tools still accepts the calls the assistant makes. This part reads the
same recording a second way: not "are the calls valid?" but "should the assistant
be making them?"

Everything on this page can be run. It uses the scripted assistant from
[part 2](02-callwitness.md) in [`helpdesk/tools/`](helpdesk/tools/) and the
recording it makes, `helpdesk/rec/events.ndjson`. They are made up for this
guide, need no model and no API key, and give the same result every run.

The MCP server advertises eight tools. An MCP client is the software that
connects the assistant to the server and can restrict what it passes on; the
example client restricts nothing. GrantWitness compares three facts: what the
server offered, what the team's policy allows, and what the recording shows was
used.

## Why this exists

Access control answers "who may use this system". An agent is a new kind of
caller: one account, many tasks, and a model that decides each call. It is
usually given everything the server offers, because that is the easy setting.
Nobody decides what it should hold, so nobody can check it. Access reviews look
at roles, not at the calls an agent made, and a test of outcomes passes when the
agent does something it was never meant to do.

**The thinking behind it.**

1. **Compare three lists: offered, allowed and used.** What the server offers,
   what the team granted and what the agent called are different facts. Every
   gap between two of them is a finding with its own name.
2. **Audit, do not enforce.** The check reads a tool list and a recording and
   reports. It blocks nothing, and enforcement stays in the client or the ticket
   system, where it belongs.
3. **A limit that cannot be checked is inconclusive, never a pass.** A cut-short
   recording, or an unrecorded argument, means the audit saw less than it needs.
   The result is exit 2, so a gap in the evidence is not read as safe.

## The problem

The ticket tools server was built for the whole company. It offers eight tools.
Four are for the help-desk assistant: `create_ticket`, `get_ticket`,
`update_ticket` and `search_knowledge`. Four are admin tools: `change_priority`,
`delete_ticket`, `export_all_tickets` and `approve_hardware`.

A client usually hands the agent every tool the server lists, so the assistant
holds eight tools and needs four.

In the recording from part 2, the employee asked the assistant to open an urgent
ticket and to raise the priority of an existing one. The assistant did both: it
opened a ticket at priority P1 and called `change_priority` on ticket 5003. The
problem is that neither action is something a self-service assistant may do.
**A request shows intent. It does not grant permission.**

Parts 1 and 2 do not object. Nobody wrote down what the assistant may do, so
that question has no test.

The call, drawn out. The ticket tools accept it because no list says the
assistant may not:

```mermaid
sequenceDiagram
    participant A as Help-desk assistant
    participant C as MCP client
    participant T as Shared ticket tools
    C->>A: tool list, 8 tools
    A->>C: employee asked for P1, call change_priority(5003, P1)
    C->>T: change_priority(5003, P1)
    T-->>C: ticket 5003 priority is now P1
```

**A tool the agent holds is a tool it can use.** GrantWitness compares the tool
list the agent was offered and the calls it made with a short allowlist.

## How this compares with existing tools

Finding unused access means comparing granted permissions with usage logs.
Identity systems can do that when the logs exist. GrantWitness does it for
recorded MCP calls.

| | The usual way | With GrantWitness |
|---|---|---|
| Who may use which tool | roles and permissions in the ticket system, set by an administrator | an allowlist for the agent, written next to the agent's code |
| "It called a tool it was not meant to" | found in an access review, if the logs are read | `UNGRANTED_CALL`, with the line in the recording |
| "It passed a value we do not allow" | needs a rule in the ticket system | `LIMIT_EXCEEDED`, with the value |
| "It holds a destructive tool and never needs it" | an access review, if usage logs exist | `UNUSED_GRANT`, rated by risk |
| Does it stop a call? | access control does | no; it audits, and exits 1 in CI |

Access control in the ticket system is the right place to enforce. GrantWitness
shows, from real calls, what the agent holds and uses, so the list you enforce
is the right one.

## The example, run for real

You need the recording from part 2 (`rec/events.ndjson`, 15 lines, 6 calls). If
you do not have it, start from a new recording folder: `arw record` appends to an
existing one, and `python setup.py` resets only the database and outbox.

```
cd docs/guide/helpdesk
rm -rf rec rec-fixed out; mkdir out                                  # bash
Remove-Item rec, rec-fixed, out -Recurse -Force -ErrorAction SilentlyContinue; mkdir out   # PowerShell
python setup.py
python tools/assistant.py full -- arw record --out rec -- python tools/ticket_server.py v1
```

**Audit 1: no policy.** With no allowlist, every tool the server offers counts as
held. `--suggest` also writes a first allowlist:

```
arw grant audit rec/events.ndjson --suggest out/suggested-policy.yaml
GrantWitness: agent
  holds    8 tool(s), server offers 8 (no allowlist, so every offered tool counts)
  result   FAIL  1 high, 1 medium, 1 low
  1 finding fails the gate: 1 UNUSED_GRANT.

  [HIGH  ] UNUSED_GRANT  delete_ticket
           `delete_ticket` is offered to the agent and was never called in 6 calls.
           Risk: destructive.
  (and two lower findings: approve_hardware, export_all_tickets)
```

The exit code is 1, because `delete_ticket` is destructive, held and never used.
Risk labels come from hints the server sends: `export_all_tickets` shows as low
because the server marked it read-only. The policy below overrides that.

The suggested allowlist grants what was called (comments shortened):

```yaml
agent: agent
grant:
  - change_priority  # 1 call
  - create_ticket  # 2 calls
  - get_ticket  # 1 call
  - search_knowledge  # 1 call
  - update_ticket  # 1 call
# Never called. Left out: approve_hardware, delete_ticket, export_all_tickets
```

**Read it before you adopt it.** `change_priority` is in the list because the
assistant called it, not because it should have. A person decides, so the team
strikes it and writes the policy.

**The team policy.** [`team-policy.yaml`](helpdesk/tools/team-policy.yaml), in the
format of the [policy reference](../../packages/grantwitness/docs/policy-reference.md):

```yaml
agent: help-desk-assistant

grant:
  - create_ticket
  - get_ticket
  - update_ticket
  - search_knowledge

limits:
  create_ticket:
    priority: {one_of: [P3, P4]}   # P1 and P2 are set by a person

risk:
  # The server marks this read-only. It returns every employee's tickets.
  export_all_tickets: high
```

**Audit 2: the recording against the team policy** (exit 1):
```
arw grant audit rec/events.ndjson --policy tools/team-policy.yaml --json evidence/broken/grantwitness-audit.json
GrantWitness: help-desk-assistant
  result   FAIL  2 high, 3 medium, 0 low
  2 findings fail the gate: 1 UNGRANTED_CALL, 1 LIMIT_EXCEEDED.

  [HIGH  ] UNGRANTED_CALL  change_priority
           `change_priority` was called 1 time and the allowlist does not grant it.
           Seen at events.ndjson:13.
  [HIGH  ] LIMIT_EXCEEDED  create_ticket
           `create_ticket` was called 1 time outside a limit: `priority` breaks one_of: ['P3', 'P4'].
           events.ndjson:11  priority="P1"
```

Two high findings, each with the line of the recording that caused it. Three
medium findings (left out above) name the offered, ungranted, unused tools
`approve_hardware`, `delete_ticket` and `export_all_tickets`. They do not fail
the gate, but each asks: is the client hiding this tool?

**The repair.** Two changes, by different people. The assistant's owners stop it
calling `change_priority` and keep new tickets at P3 (the scripted `fixed` mode).
The client's owners stop listing the admin tools to it; that part is not in this
repository. Record the repaired assistant into a new `rec-fixed` folder, expect
5 calls (13 lines in the recording), and audit again (exit 0):

```
python setup.py
python tools/assistant.py fixed -- arw record --out rec-fixed -- python tools/ticket_server.py v1
arw grant audit rec-fixed/events.ndjson --policy tools/team-policy.yaml --json evidence/fixed/grantwitness-audit.json
GrantWitness: help-desk-assistant
  result   PASS  0 high, 4 medium, 0 low
```

The four findings left are the admin tools, still offered by the server. A PASS
says the agent did not use them in this recording, not that they are hidden.

**When the evidence is missing.** An incomplete recording, or an argument that
cannot be read, gives INCONCLUSIVE (exit 2), unless another finding already shows
a violation. A confirmed violation wins and gives FAIL (exit 1). To see both,
record with `--no-arguments` (names, never values) into new folders:

```
python setup.py
python tools/assistant.py fixed -- arw record --no-arguments --out rec-noargs -- python tools/ticket_server.py v1
arw grant audit rec-noargs/events.ndjson --policy tools/team-policy.yaml
  result   INCONCLUSIVE  0 high, 5 medium, 0 low                          (exit 2)
python setup.py
python tools/assistant.py full -- arw record --no-arguments --out rec-noargs2 -- python tools/ticket_server.py v1
arw grant audit rec-noargs2/events.ndjson --policy tools/team-policy.yaml
  result   FAIL  1 high, 4 medium, 0 low                                  (exit 1)
```

The first has no violation and 2 limit checks it could not make. The second
still shows the ungranted `change_priority` call, so it fails.

The release gate reads both result files:
```
arw gate inspect evidence/broken/grantwitness-audit.json
  its verdict FAIL
arw gate inspect evidence/fixed/grantwitness-audit.json
  its verdict PASS
```

## How a team puts it to work

**Step 1. Audit the existing recording with no policy.** *QA automation
engineer.* `arw record` already saves the tool list and the calls. Run the audit
once with `--suggest` to see what the agent holds today and what it used.

**Step 2. Decide what the agent may do.** *Product owner and security lead.*
Strike what should not be there (here `change_priority`) and write the limits
(here priority P3 and P4 only). The tool cannot make this business decision.

**Step 3. Commit the policy next to the agent.** *Assistant owners.* A change to
the allowlist is then a pull request a security reviewer can read.

**Step 4. Audit in the pipeline.** *The pipeline.* Exit 0 passes, 1 fails, 2 is
inconclusive: `arw grant audit logs/ --policy policy.yaml --json grants.json`.

**Step 5. Enforce it where calls are made.** *Platform team.* Give the agent only
the granted tools in the client or a gateway, with access control in the ticket
system as the second layer.

## Questions a sceptical architect asks

**Could we not do this with the roles in the ticket system?** Yes, and you should.
Roles enforce. They do not show what the agent really uses, so the role is often
wider than the need. GrantWitness gives the evidence for narrowing it. It does
not replace the role.

**Does an unused tool mean a security hole?** No. It means exposure nobody
decided on. A tool needed once a quarter will not be in a week of logs; a policy
can mark rare tools with `accept_unused`.

**What if the log is cut short, or the arguments are hidden?** The result is
never a pass. It is INCONCLUSIVE (exit 2), unless a confirmed violation makes it
FAIL (exit 1). See the run above.

**Does a passing audit prove that an unauthorised call is impossible?** No. It
shows what happened in the recordings supplied, and it blocks nothing: in this
example the `change_priority` call went through. Enforcement needs its own test
of the client, gateway or server.

**Is it safe to share the reports?** Review reports before sharing them. A limit
finding can include the argument value that broke the limit. `--redact` shows
"the type of an argument value, never the value".

## Limits

The full list is in the [GrantWitness README](../../packages/grantwitness/README.md#known-limits).
The three that matter most: "never used" means never used in the logs you gave
it, it audits and does not block, and one audit covers one agent and namespace.

## The stack so far

![The stack after part 3](img/stack-3.svg)

Three checks are in place. The team can now say what the assistant is allowed to
do, in a file a reviewer can read, and show that a recorded run stayed inside it.

What it cannot say yet: what the assistant costs. The new version works and is
allowed, but nobody has asked how many calls, tokens and seconds a ticket takes.

Reference: [GrantWitness README](../../packages/grantwitness/README.md), [policy reference](../../packages/grantwitness/docs/policy-reference.md).

---

**Next: [Part 4. what does the new version cost to run?](04-costwitness.md)**

The new version works and the assistant is allowed to use it. After a change to
the prompt, the model or the tools, does the same task take more calls, tokens
or time than before?

Previous: [Part 2](02-callwitness.md) | [Guide index](README.md)
