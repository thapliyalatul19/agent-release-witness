# MCP CallWitness

**Which tool calls the agent really made would an MCP tool upgrade reject?**

Give CallWitness two tool catalogs and a set of recorded requests. It checks each request against both input schemas and reports the calls that went from valid to invalid. A CI job can block the upgrade and attach a standalone HTML report. The comparison runs locally, with no model, no API key and no tool execution.

It is one of the seven tools in Agent Release Witness. You run it as `arw mcp`. The old command name `callwitness` still works and does the same.

```console
pip install agent-release-witness
arw mcp demo
arw mcp check callwitness-demo/baseline.json callwitness-demo/breaking.json callwitness-demo/calls.json
```

The last command exits 1 and names the two recorded calls that the upgrade rejects. [An example report](docs/index.html) is bundled as a single HTML file.

## The demo

`arw mcp demo` writes its inputs, reports and JSON evidence to `callwitness-demo/`. It uses synthetic incident-triage traces. Open `callwitness-demo/breaking.html`.

One provider made `region` mandatory on `lookup_incident`. Two workflows had omitted it. A third lookup already included it and still passes.

| Catalog tested | Regressions | Retained | Gate exit |
| --- | ---: | ---: | ---: |
| Original catalog | 0 | 6 | 0 |
| Upgrade requiring `region` | 2 | 4 | 1 |
| Repair with optional `region` | 0 | 6 | 0 |

The report names the incident-triage call on trace line 2 and the shift-handoff call on line 3, both at `/region`. The six requests exercised three of the four candidate tools. `get_service_owner` has no recorded calls, and the report says so.

Real output of the second command above:

```text
BLOCK | Previously valid calls now fail
6 calls | 2 regressions | 4 retained | 0 invalid in both | 0 recovered
  incident-triage / incident-triage:2 | lookup_incident | /region | A required property is missing.
  shift-handoff / shift-handoff:3 | lookup_incident | /region | A required property is missing.
Candidate tools with no recorded calls: get_service_owner
```

## Check your own upgrade

**1. Get both catalogs.** Supply complete MCP `tools/list` results as JSON files. A bare `{"tools":[...]}` object and a successful JSON-RPC result envelope are both read. If you already have exports, skip discovery.

To take snapshots from two trusted local stdio servers, install the MCP SDK with the `live` extra. Put your server launch command after `--`.

```console
pip install "agent-release-witness[live]"
arw mcp snapshot --out baseline.json -- python server_v1.py
arw mcp snapshot --out candidate.json -- python server_v2.py
```

Snapshot starts the program, opens a session, follows `tools/list` pagination, and saves tool names and input schemas. It never calls a tool. The default deadline is 15 seconds, followed by the SDK's transport shutdown grace period. Pass `--timeout 30` before `--` to change it. Capturing a remote HTTP server directly is not supported. A complete JSON catalog exported from one can be used.

**Or record once and read both from one file.** Put the shared recorder in front of the server command your agent already uses. It forwards every byte unchanged and writes `events.ndjson`: the full tool list with input schemas, each call's request and result, and a session end. The same file feeds the unused-tool check (`arw grant audit`) and the state check (`arw state ... --calls`).

```console
arw record --out rec -- python server_v1.py
```

Run your agent against that command, then read the schemas and the calls from the recording. `--from-events` replaces the server command in `snapshot`, and `import` takes the file as its trace. These are real commands and real output on a recording of two calls (`get_order`, `refund_order`) to a four-tool shop server:

```console
arw mcp snapshot --from-events rec/events.ndjson --out baseline.json
arw mcp import rec/events.ndjson --workflow refund --out refund.calls.json
arw mcp check baseline.json baseline.json refund.calls.json
```

```text
Read 4 tool schemas from rec\events.ndjson into baseline.json.
Imported 2 calls into refund.calls.json.
PASS | No regressions in the recorded calls
2 calls | 0 regressions | 2 retained | 0 invalid in both | 0 recovered
Candidate tools with no recorded calls: list_orders, send_email
```

Here the baseline and candidate are the same file, so nothing can regress. Make the candidate by editing a copy of `baseline.json`, or by snapshotting the upgraded server. The imported corpus carries a `capture` key, `{"status": "complete", "reasons": []}`. It is `incomplete` for a recording that was cut short or lost records, so you can tell a thin corpus from a complete one. The check accepts a corpus with or without that key. `import` still reads raw JSON-RPC lines as before, and it reads a recording in the shared format as well. `--from-events` needs the shared format. Give a server command or `--from-events`, not both.

**2. Import a workflow trace.** Supply newline-delimited JSON-RPC 2.0 messages, one message per line. The importer extracts `tools/call` requests and uses the workflow label plus the physical line number as each ID. Blank lines, valid responses and other protocol messages add no calls. A malformed line fails the import with its line number.

```console
arw mcp import triage.ndjson --workflow incident-triage --out triage.calls.json
arw mcp import handoff.ndjson --workflow shift-handoff --out handoff.calls.json
```

A minimal trace line:

```json
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"lookup_incident","arguments":{"incident_id":"INC-041"}}}
```

If your instrumentation already exports structured arguments, supply the version 1 corpus directly. IDs must be unique across every corpus in one comparison. Use distinct workflow labels when you import separate files with overlapping line numbers.

```json
{"version":1,"calls":[{"id":"triage-7","workflow":"incident-triage","tool":"lookup_incident","arguments":{"incident_id":"INC-041"}}]}
```

**3. Run the gate.**

```console
arw mcp check baseline.json candidate.json triage.calls.json handoff.calls.json --html impact.html --json impact.json
```

| Exit | Meaning |
| ---: | --- |
| 0 | At least one call passed the baseline and every baseline-valid call still passes. |
| 1 | At least one baseline-valid call fails the candidate. The reports give its workflow, tool, rule and field path. |
| 2 | The inputs are unusable, the command failed, or zero calls passed the baseline. A finished comparison with zero baseline-valid calls writes an inconclusive report. |

A missing tool rejects a call. Each call is classified as **retained**, **regression**, **recovered** (failed before, passes now), or **baseline_invalid** (failed both). A recovered call cannot offset a regression. The tool catalog section lists added, removed and changed input schemas, including changes with no observed impact. Schema changes are compared as JSON structure, so an edit that validates the same way can still be listed.

## Use in CI

Commit a reviewed baseline and call fixtures that are synthetic or sanitised. Export the candidate catalog from the provider revision under test. Use the same `check` command locally and in CI. This GitHub Actions sequence assumes the package is installed and the inputs are ready:

```yaml
- name: Gate MCP upgrade
  run: arw mcp check contracts/base.json contracts/candidate.json fixtures/calls.json --html evidence/impact.html --json evidence/impact.json

- name: Attach evidence
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: mcp-call-impact
    path: evidence/
    if-no-files-found: ignore
```

## Limits

- **Coverage is only what you recorded.** A pass applies to the recorded argument sets. A tool with no recorded call, or an input combination absent from the corpus, can still break. Tool selection, descriptions, outputs, authorization, remote errors and side effects need other checks.
- **Schemas are checked locally.** The supported contract is an object-root JSON Schema Draft 2020-12 input schema, including nested objects, arrays, combinators and local references. `format` is treated as an annotation. Unsupported keywords, other dialects, dynamic references, nested schema resources and external references produce an input error. Regular expressions use the Python engine.
- **Your data stays with you.** Imported corpora keep the raw arguments so later releases can be checked. HTML and JSON reports contain labels, statuses, schema keywords and field paths. They leave out argument objects, tool results and validation messages that contain input values. Choose workflow labels, call IDs and tool and field names you are willing to publish before you share a report.
- **Numbers have a limit.** File import rejects non-finite or precision-losing decimal literals. Integer length is limited to 4,300 digits or the lower interpreter limit. Live snapshots inherit the SDK's JSON decoding. Use source JSON catalogs when you audit high-precision decimal schema literals.

## Tests

From a clone of this repository:

```console
python -m pip install -e ".[dev,live]"
python tools/run_tests.py callwitness
```

The protocol tests start local FastMCP servers. One confirms that a snapshot never calls a tool. Another calls a synthetic read-only lookup on two server versions and compares the real accept and reject results with CallWitness's predictions.

Apache-2.0 for the whole repository. See [LICENSE](../../LICENSE) and [NOTICE](../../NOTICE).
