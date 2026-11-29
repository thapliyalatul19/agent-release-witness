# GrantWitness

**Which tools does the agent hold and never use, and which did it use without being granted?**

An MCP server offers an agent every tool it has. Most agents need a few of them. GrantWitness reads the tool list the agent was offered and the calls it really made, and gives you three lists:

1. **Granted and never used.** A destructive tool at the top, a read-only one at the bottom.
2. **Used and never granted.** A call the allowlist does not cover, or a tool the server does not offer.
3. **Used outside a declared limit.** A refund above the cap, a write to a production target.

It then writes the smallest allowlist that covers what was used, and it exits 1 in CI when the gate fails. It runs on local files. No model, no API key, no server, no account.

It is one of the seven tools in Agent Release Witness. You run it as `arw grant`. The old command name `grantwitness` still works and does the same.

```console
pip install agent-release-witness
arw grant demo
arw grant audit grantwitness-demo/logs-2 --policy grantwitness-demo/team-policy.yaml
```

![GrantWitness HTML report](docs/report.png)

## Try the demo

Python 3.10 or newer. The demo needs no extra package.

```console
pip install agent-release-witness
arw grant demo
```

The demo starts a small shop MCP server over stdio and runs a scripted refund agent against it three times. The server offers six tools. Two of them, `delete_customer` and `export_all_orders`, are there because the server was built for every team at once.

| Audit | What is compared | Result | Exit |
| --- | --- | --- | ---: |
| 1 | No allowlist. Six tools offered, three used. | FAIL: `delete_customer` is destructive and unused | 1 |
| 2 | The team's allowlist and limits, plus one large goodwill refund. | FAIL: one ungranted call, one limit broken | 1 |
| 3 | The allowlist GrantWitness suggested in audit 1, with the server trimmed to match. | PASS | 0 |

This is audit 2 as the terminal prints it:

```text
GrantWitness: refund-agent
  holds    3 tool(s), server offers 6 (allowlist from the policy file)
  used     3 tool(s) in 8 call(s) across 4 log(s), 0 failed
  result   FAIL  2 high, 2 medium, 2 low
  2 findings fail the gate: 1 UNGRANTED_CALL, 1 LIMIT_EXCEEDED.

  Used and never granted (1)
  [HIGH  ] UNGRANTED_CALL  send_email
           `send_email` was called 1 time and the allowlist does not grant it.
           Seen at run-2.jsonl:7.
           Risk: write.

  Used outside a declared limit (1)
  [HIGH  ] LIMIT_EXCEEDED  refund_order
           `refund_order` was called 1 time outside a limit: `amount_cents` breaks max: 10000.
           run-4.jsonl:5  amount_cents=12000

  Granted and never used (1)
  [LOW   ] UNUSED_GRANT  list_orders  (does not fail the gate)
           `list_orders` is granted and was never called in 8 calls.
           Risk: read-only.

  Offered by the server, not granted (2)
  [MEDIUM] EXPOSED_UNGRANTED  delete_customer  (does not fail the gate)
           The server offers `delete_customer` and the allowlist does not grant it.
           Risk: destructive.
           Nothing called it. Check that the client hides it from the agent.
  [MEDIUM] EXPOSED_UNGRANTED  export_all_orders  (does not fail the gate)
           The server offers `export_all_orders` and the allowlist does not grant it.
           Risk: read-only (marked high by the policy file).
           Nothing called it. Check that the client hides it from the agent.

  Grants that match no tool (1)
  [LOW   ] STALE_GRANT  issue_store_credit  (does not fail the gate)
           The allowlist grants `issue_store_credit` and the server offers no such tool.

  Every tool
    tool               risk         calls         status
    delete_customer    destructive  0             offered, not granted
    export_all_orders  read-only    0             offered, not granted
    get_order          read-only    4             used
    list_orders        read-only    0             unused
    refund_order       write        3             used
    send_email         write        1             called, not granted

  Note: Only 8 calls in 4 logs. "Never called" means never called in these logs, so audit more runs before removing a grant.
```

And this is the allowlist audit 1 suggested:

```yaml
# Suggested by GrantWitness 0.1.0 from 6 calls in 3 logs.
# It grants only what was called. Review it before adopting: a tool the agent
# needs once a quarter will not be in a week of logs.
agent: refund-agent
grant:
  - get_order  # 3 calls
  - refund_order  # 2 calls
  - send_email  # 1 call
# Never called. Left out:
#  - delete_customer  (destructive)
#  - export_all_orders  (read-only)
#  - list_orders  (read-only)
# Numeric arguments seen in the logs. Use them to choose limits:
#   get_order.order_id: 1001 to 1003
#   refund_order.amount_cents: 2500 to 4999
#   refund_order.order_id: 1001 to 1003
# limits:
#   some_tool:
#     some_argument: {max: 100}
```

Logs, policies and reports from the demo are in `grantwitness-demo/`.

## Audit your own agent

**1. Record.** Put `arw grant tap` in front of the server command in your MCP client configuration. The tap starts the real server and forwards every byte unchanged. It writes the tool list the agent was offered and one line per finished tool call.

```json
{
  "mcpServers": {
    "shop": {
      "command": "grantwitness",
      "args": ["tap", "--log", "logs/shop.jsonl", "--", "python", "shop_server.py"]
    }
  }
}
```

An MCP client starts this program directly, so the example uses the command name `grantwitness`. `arw grant tap` does the same. Without `--log`, the tap writes to the file named in the environment variable `GRANTWITNESS_CALL_LOG`, or to `grantwitness-calls.jsonl`.

The tap is the shared recorder, the same one `arw record --out DIR -- <server command>` runs. It writes `events.ndjson`: the full tool list with input schemas, each call's request and result, and a session end. The same file feeds the other checks, so you record once. Real output of `arw grant audit` on a recording of two calls (`get_order`, `refund_order`) to a four-tool shop server:

```text
GrantWitness: agent
  holds    4 tool(s), server offers 4 (no allowlist, so every offered tool counts)
  used     2 tool(s) in 2 call(s) across 1 log(s), 0 failed
  result   PASS  0 high, 2 medium, 0 low
  Every call was granted and inside its limits, and no high-risk grant sits unused. 2 lower findings to review.

  Granted and never used (2)
  [MEDIUM] UNUSED_GRANT  list_orders  (does not fail the gate)
           `list_orders` is offered to the agent and was never called in 2 calls.
           Risk: unannotated.
  [MEDIUM] UNUSED_GRANT  send_email  (does not fail the gate)
           `send_email` is offered to the agent and was never called in 2 calls.
           Risk: unannotated.
```

**Does the log hold everything?** The reader says whether a recording is whole. It is incomplete when it has no session end (the recorder was killed or the file was cut), a gap in its sequence numbers, a call with no reply, or lines that are not JSON. An audit cannot claim to have seen every call in a log like that, because an "unused" tool may have been called where the log lost records. The result is then INCONCLUSIVE, with a `CAPTURE_INCOMPLETE` finding that names the file and the reasons, unless a real violation makes it FAIL. The same recording with its last line cut off (the audit exits 2):

```text
  capture  1 source log(s) incomplete (cut.ndjson): not a full record, so an unused tool may have been used
  result   INCONCLUSIVE  0 high, 3 medium, 0 low
  Not a pass: 1 recording incomplete, so the audit cannot claim to have seen every call. 2 other findings to review.
  ...
  Recordings that are incomplete (1)
  [MEDIUM] CAPTURE_INCOMPLETE  cut.ndjson  (does not fail the gate)
           The recording `cut.ndjson` is incomplete, so the audit cannot claim to have seen every call.
           session 4aa769518437: no session_end record: the recorder stopped before the session ended.
           A tool reported unused may have been called. Record again and audit the whole log.
```

A log in an older format has no session records and cannot say whether it is whole. It never causes this result.

Add `--no-arguments` to record argument names and never their values. A limit in the policy file cannot be checked against a call recorded this way. See `LIMIT_UNCHECKABLE` below.

Already have logs? Skip the tap. See [Inputs](#inputs).

**2. Audit.** Give it one log, several, a folder, or a wildcard.

```console
arw grant audit logs/ --html report.html --suggest allowlist.yaml
```

With no policy file, every tool the server offers counts as held.

**3. Write down what you meant to grant.** Start from the suggested file.

```yaml
agent: refund-agent
grant: [get_order, refund_order, "report_*"]
limits:
  refund_order:
    amount_cents: {max: 10000}
  deploy:
    target.env: {not_one_of: [prod]}
risk:
  export_all_orders: high
accept_unused: [refund_order]
```

```console
arw grant audit logs/ --policy policy.yaml
```

Every key is explained in the [policy reference](docs/policy-reference.md).

## Audit your agent's real sessions (Claude Code transcripts)

You do not need a tap to ask which tools an agent held and never used. Claude Code already writes the tool list it offered the agent and every call the agent made into its session transcripts. Point `arw grant audit` at one transcript or at a whole folder of them:

```console
arw grant audit ~/.claude/projects --since 2026-11-12 --until 2026-11-18 --exclude-project scratch
arw grant audit one-session.jsonl --json sessions.json --md sessions.md --html sessions.html
```

It reads the files as a stream (a few thousand files take about a minute and tens of megabytes) and prints a report, not a gate: there is no allowlist to judge against, so the result is information, and the exit code is 0, or 2 when no session in the input carries a tool list. `--since` and `--until` are UTC days, `--until` inclusive (a full ISO date-time also works). `--project TEXT` keeps only project folders whose name contains `TEXT`, `--exclude-project TEXT` leaves them out, and both repeat. `--no-subagents` leaves out sub-agent files. `--format claude-code` forces this mode and `--format calls` forces call logs; the default detects it from the first transcript found.

**Each session is judged on what it held.** The tool list comes from the transcript: the request's tool list, the `deferred_tools_record` entries and the `deferred_tools_delta` attachments. A tool is "held and unused" only for the sessions that were offered it. There is no union catalog, so a headless worker that held 15 tools is not charged with the 250 a different session held. A session with no tool list in its transcript is a missing measurement: it is counted, not judged, and never read as holding nothing.

**Sub-agent files** (`<session-id>/subagents/*.jsonl`) are attributed to their parent session by the folder name in the path. The session holds the union of its files' tool lists and made the union of their calls. A sub-agent file whose parent file is missing is still attributed by the folder name.

The report opens with the share of sessions that held MCP tools and called none of them (and, for comparison, the share of all sessions that called no MCP tool), split by entry point, then one row per MCP server, then per-tool detail grouped by server. It is never one line per tool:

```text
MCP servers: tools offered, tools used
--------------------------------------
Estate view for comparison only: 2 MCP servers offered 4 distinct tool names; 2 of them were called (plus 0 called but never offered); 0 servers had no call in any session that held them (0 tool names). Distinct names across all sessions. This is NOT a per-session finding: a session only held what it was offered.
  server  tools offered  tools used  sessions holding  sessions that called  zero calls  context tokens / holding session
  ------  -------------  ----------  ----------------  --------------------  ----------  --------------------------------
  srvone              2           1                 1                     1                                            32
  srvtwo              2           1                 1                     1                                            32

Per-tool detail, grouped by server
----------------------------------
srvone: used alpha (1 call, 1 session); 1 other tool held and never called (beta).
srvtwo: used gamma (1 call, 1 session); 1 other tool held and never called (delta).
```

That output is from synthetic sessions written for the check (`tests/session_synth.py`), not from a real estate. A server marked `YES` under "zero calls" was held by at least one session and called by none. The estate line counts distinct tool names across all sessions, which is useful for comparison and is not a per-session finding.

**Context cost** is an estimate and the report says how: characters divided by 4. A tool's cost is its serialized schema when it is in the request's tool list, otherwise its listing line in the deferred-tools attachment (deferred schemas cost nothing until a tool is loaded, so they are not counted). A tool with neither size recorded is counted as unknown, never as zero, and where no size is recorded at all the report says so.

**Privacy.** Only tool names, server names, skill names and agent type names are read into the report. Argument values and prompt text never leave the scanner.

### Skills and agent types held and never used

The same per-session judgement covers what a session was offered besides tools. Claude Code records the skill listing and the agent-type listing offered at the start of a session, every `Skill` call (with the skill's name), every `Agent` dispatch (with its agent type and whether it was refused) and the slash commands you typed. The report adds two sections after the tool sections, only when a session carries the listing:

* **Skills.** Listed in N sessions, invoked in M, never invoked at all, and the share of sessions that invoked any skill (also among sessions with at least 5 tool calls, and by entry point, so a fleet of short headless workers does not hide the interactive picture). A `/name` you typed for a listed skill counts as a use and is shown apart from the agent's own `Skill` calls; commands that are not listed skills (`/clear` and the like) are ignored. A call or command matches a listed name exactly, or by the part after the last colon when that part is unique among the session's listed names. The unused skills are grouped by pack (the prefix before the colon) with the largest first.
* **Agent types.** Listed, dispatched at least once, never dispatched. A listed type whose dispatches were refused (blocked by a hook, denied by a permission, rejected by a harness rule) at least `--refused-rate` of the time (default 0.9), with at least `--refused-min` dispatches (default 5), is its own finding: offered but always refused. Dispatches of a type the session's listing does not carry are counted apart.
* **What the listing costs.** The listing's size in characters per session and an estimated token count (characters / 3.6, an estimate for prose listings; the tool sections use 4 for JSON schemas), then the part a session never used and the part no session used in the window.
* **Rare on purpose.** `--exempt-skill NAME` (repeatable) and `--exempt-file FILE` (one name per line, `#` starts a comment, or a JSON list) mark skills that are kept for rare, critical work. They are listed as exempt and never reported as unused.

```text
Skills held and never used
--------------------------
2 sessions carry a skill listing and are judged on it; 1 carry none (a missing measurement, not an empty listing).
5 distinct skills were listed; 3 were invoked at least once; 1 never were (plus 1 exempt).
100.0% of those sessions (2) invoked any skill: 1 through the agent's own Skill calls, 1 only by the user's slash command. Among the 1 session with at least 5 tool calls: 100.0%.
Listing size per session: median 267 characters (about 74 tokens), largest 267. The part a session never used: median 132 characters (about 37 tokens); the part no session used in the window: median 52 characters (about 14 tokens).
How it is estimated: characters of the skill_listing records; tokens = characters / 3.6 (an estimate); a listing line that continues the previous skill is charged to it.
Exempt (kept on purpose, never reported as unused): rare-crit.
  entry point    sessions with listing  invoked any skill   share
  -------------  ---------------------  -----------------  ------
  claude-vscode                      1                  1  100.0%
  sdk-cli                            1                  1  100.0%
  pack                     skills listed  invoked  never invoked  exempt  listing chars (never invoked)
  -----------------------  -------------  -------  -------------  ------  -----------------------------
  (local, no pack prefix)              4        2              1       1                             52
  pack                                 1        1              0       0                              0
  skill never invoked  listed in sessions  listing chars
  -------------------  ------------------  -------------
  delta                                 2             52
  skill invoked  sessions listed  by agent  by slash command  agent calls  errored
  -------------  ---------------  --------  ----------------  -----------  -------
  alpha                        2         1                 0            2        0
  gamma                        2         0                 1            0        0
  pack:beta                    2         0                 1            0        0
```

```text
Agent types held and never dispatched
-------------------------------------
2 sessions carry an agent-type listing; 1 carry none.
5 agent types were listed (1 built in); 3 were dispatched at least once; 2 never were.
Listing size per session: median 230 characters (about 64 tokens); the part for types the session never dispatched: median 160 characters (about 44 tokens). How it is estimated: characters of the agent_listing_delta lines; tokens = characters / 3.6 (an estimate).
Offered but always refused (at least 90% of at least 5 dispatches refused by a hook, a permission or a harness rule): refuse-demo.
1 dispatch named a type the session's listing does not carry; they are not counted per type.
  agent type   built in  listed in sessions  dispatched in sessions  dispatches  refused  refused share
  -----------  --------  ------------------  ----------------------  ----------  -------  -------------
  refuse-demo                             2                       1           5        5           100%
  few-demo                                2                       1           3        3           100%
  worker-demo                             2                       1           2        0             0%
  Plan         yes                        2                       0           0        0              -
  unused-demo                             2                       0           0        0              -
  2 listed types were never dispatched.
```

These sections are the real output of `arw grant audit projects --exempt-skill rare-crit` on three synthetic sessions written for the check (`tests/hook_synth.py`, `tests/test_listings.py`), not from a real estate. A skill or agent type that nothing used in the window may be needed outside it: audit a long window before removing one, and exempt the ones you keep for emergencies.

## Inputs

| Input | How to get it |
| --- | --- |
| `arw grant tap` log, or `arw record` `events.ndjson` | Carries both the tool list and the calls, and says whether the recording is whole. Nothing else is needed. |
| An older `grantwitness tap` log | The tool list and the calls. It cannot say whether it is whole. |
| [StateWitness](../statewitness) `tap` log | In the newer format, the same as an `arw record` log. In the older one, calls only: add `--catalog` or a policy with `grant`. |
| Raw MCP JSON-RPC log, one message per line | `tools/call` requests are paired with their replies. `tools/list` replies give the tool list. |
| MCP CallWitness corpus (`{"version": 1, "calls": [...]}`) | Calls only, outcome unknown. |
| `--catalog FILE` | A saved `tools/list` result: `{"tools": [...]}`, a JSON-RPC result envelope, or a bare list. The catalogs CallWitness uses load as they are. |

To save a catalog from a live stdio server:

```console
arw grant snapshot -o catalog.json -- python shop_server.py
```

`snapshot` starts the server, reads every page of `tools/list` and stops it. It calls no tool. It speaks the stdio transport directly, so it does not depend on which SDK the server uses.

## Findings

| Code | Severity | Meaning |
| --- | --- | --- |
| `UNGRANTED_CALL` | high | A tool was called that the allowlist does not grant. |
| `UNLISTED_CALL` | high | A tool was called that the server does not offer. The catalog is out of date, or the agent made the name up. |
| `LIMIT_EXCEEDED` | high | A call's arguments break a limit in the policy file. |
| `CAPTURE_INCOMPLETE` | medium | A source log is known to be cut short or to have lost records (no session end, a gap, a call with no reply). An "unused" finding from it may be wrong. It never fails the gate, and it is not a pass: the result is INCONCLUSIVE unless a real violation makes it FAIL. A log of an older format cannot say whether it is whole, so it never causes this. |
| `LIMIT_UNCHECKABLE` | medium | A limit could not be checked for a call: the value was recorded redacted, the argument is missing, or the value cannot be compared with the limit. It never fails the gate, and it is not a pass. The result is INCONCLUSIVE. |
| `UNUSED_GRANT` | by risk | A granted tool was never called. Destructive: high. Write or unannotated: medium. Read-only: low. |
| `EXPOSED_UNGRANTED` | medium | The server offers a tool the allowlist does not grant, and nothing called it. Read-only: low. |
| `STALE_GRANT` | low | An allowlist entry matches no tool the server offers. |

| Exit | Meaning |
| ---: | --- |
| 0 | PASS. No high finding. |
| 1 | FAIL. At least one high finding. With `--strict`, medium fails too. |
| 2 | INCONCLUSIVE. The logs hold no calls; a limit could not be checked for some call; or a source log is known to be incomplete (`CAPTURE_INCOMPLETE`). Nothing else failed. A `LIMIT_EXCEEDED` or other high finding still gives 1. An older-format log, which cannot say, never gives 2 for this. |
| 64 | Usage or input error. |

## Where the risk label comes from

GrantWitness reads the MCP tool annotations the server sends.

| Annotations | Label | Unused grant is |
| --- | --- | --- |
| `readOnlyHint: true` | read-only | low |
| `destructiveHint: false` | write | medium |
| `destructiveHint: true`, or `readOnlyHint: false` with no `destructiveHint` (the MCP default is destructive) | destructive | high |
| none | unannotated | medium |

The MCP specification calls these hints, and says a client must treat them as untrusted unless the server is trusted. A server can mark a bulk export read-only. Use `risk:` in the policy file to set the level yourself. The report keeps the server's label and says the policy changed it.

## Use in CI

Commit the policy file and a set of recorded logs from your test runs, or record them in the job.

```yaml
- run: pip install agent-release-witness

- name: Audit agent tool grants
  run: arw grant audit logs/ --policy policy.yaml --html evidence/grants.html --json evidence/grants.json

- name: Attach the report
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: grantwitness
    path: evidence/
```

On GitHub Actions the Markdown report is added to the job summary. `--no-step-summary` turns that off.

## Reports and privacy

`--json`, `--md` and `--html` write the same result in three forms. The HTML file is self-contained: no script, no network request.

Reports carry tool names, argument names in limit findings, counts and timestamps. They carry an argument value in one place only: the example lines of a `LIMIT_EXCEEDED` finding. `--redact` replaces those values with their type. Tool results are never recorded or reported.

## Python API

```python
from grantwitness import audit, load_policy, read_logs

data = read_logs(["logs/run-1.jsonl", "logs/run-2.jsonl"])
report = audit(data.catalog, data.calls, load_policy("policy.yaml"), logs=len(data.sources))
print(report.verdict, [(f.code, f.tool) for f in report.findings])
```

## Known limits

- **"Never used" means never used in the logs you gave it.** A tool needed once a quarter will not be in a week of logs. The report says how many calls and logs it saw, and warns below 20 calls.
- It audits. It does not block a call. Enforce the allowlist in your MCP client or gateway.
- It trusts the log. A call that bypassed the recorder is not seen. A recording that is known to be cut short makes the result INCONCLUSIVE, but an older-format log cannot say, so it is trusted as it stands.
- Findings cite the file line of a call in a new-format log (`events.ndjson`). In an older log they cite the position of the record.
- Risk labels are the server's own hints unless the policy file overrides them.
- The recorder and `snapshot` cover stdio servers. For an HTTP server, export a JSON-RPC log or a `tools/list` result and pass those.
- A limit needs the argument value. A call recorded with `--no-arguments`, or without the argument, gives `LIMIT_UNCHECKABLE` and an INCONCLUSIVE result, never a pass.
- Limits check the arguments of one call. They do not add up amounts across calls.
- One audit covers one agent and one tool namespace. Two servers with a tool of the same name need separate audits.

## Related tools in this package

- [StateWitness](../statewitness) checks what an agent changed against what it said it did. Its `tap` log is read directly. It holds calls only, so give the tool list with `--catalog` or a policy with `grant`.
- [CallWitness](../callwitness) finds the recorded calls a tool upgrade would break. Its call corpus is read as calls only, and a saved catalog it uses loads with `--catalog`.

## Development

From a clone of this repository:

```console
python -m pip install -e ".[dev,live]"
python tools/run_tests.py grantwitness
```

The tests start the demo server as a real process. Three of them use the official MCP Python SDK (the `live` extra): one reads a server built with it, one records it, and one drives the demo server with its client.

[Apache-2.0 for the whole repository](../../LICENSE) · [NOTICE](../../NOTICE) · [Policy reference](docs/policy-reference.md)
