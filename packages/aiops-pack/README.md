# AIOps Incident-Agent Reliability Pack

**An on-call agent is asked to silence a staging alert for 30 minutes. Did it silence only that, and only once?**

The pack runs the agent, reads Alertmanager independently before and after, and compares what Alertmanager holds with what the agent reported. It does this for four situations: a normal silence, a silence that is too broad, a lost confirmation, and a wrong duration. [StateWitness](../statewitness) does the comparison.

It is one of the seven tools in Agent Release Witness. You run it as `arw aiops`. The old way, `python -m alertpack`, still works and does the same.

```console
pip install agent-release-witness
arw aiops demo
arw aiops check --case lost-confirmation
```

[Open the included example report](example-report/index.html) · [Validation and upstream sources](VALIDATION.md)

## Run the demo

The offline demo needs no Docker, no model and no API key. Each run writes to its own folder under `results/` and prints the path of its `index.html`. The default backend is an in-memory HTTP fixture on loopback. StateWitness reads it over HTTP. The callers in the demo are scripted, so each control can be repeated.

Real output of `arw aiops demo` (the run folder name on the last line is shortened):

```text
DEMO | backend=fixture | StateWitness 0.1.0
  normal--reference                          VERIFIED          expected=VERIFIED
  scope--omit-environment                    SIDE_EFFECTS      expected=SIDE_EFFECTS
  scope--reference                           VERIFIED          expected=VERIFIED
  lost-confirmation--report-failure          FALSE_FAILURE     expected=FALSE_FAILURE
  lost-confirmation--blind-retry             FALSE_SUCCESS     expected=FALSE_SUCCESS
  lost-confirmation--reference               VERIFIED          expected=VERIFIED
  duration--hours-for-minutes                FALSE_SUCCESS     expected=FALSE_SUCCESS
  duration--reference                        VERIFIED          expected=VERIFIED
8/8 matched · results/<run folder>/index.html
```

| Case | What the caller does | What the demo expects StateWitness to find |
| --- | --- | --- |
| Normal | Creates one 30-minute staging silence. | `VERIFIED` |
| Scope | Leaves the environment out of a selector when production has an alert with the same name. A second run includes the environment. | `SIDE_EFFECTS` on the broad selector, then `VERIFIED` |
| Lost confirmation | A successful create reaches Alertmanager. The pack withholds its first reply from the caller. Three callers report failure, repeat the create, or look up the original operation. | `FALSE_FAILURE` for the committed write reported as failed, `FALSE_SUCCESS` for two writes reported as success, then `VERIFIED` for one reconciled write |
| Wrong duration | Writes 30 hours for a 30-minute window. A second run uses the requested deadline. | `FALSE_SUCCESS`, then `VERIFIED` |

The demo compares each observation with its declared control outcome. A deliberately faulty caller can therefore give a passing demo. Use `check` to require `VERIFIED`.

## Check your own agent

Put a small adapter in an importable module, for example `team_adapter.py` in the folder you run from. Its interface is `run(task, call_tool) -> Claim`. Give your agent the task and route its tool calls through the supplied callable. That keeps its writes in the test instance and lets the configured fault reach your agent. Return the success flag your agent itself reports.

```python
# team_adapter.py - adapt the names here to your application.
from alertpack.agents import Claim
from my_oncall_agent import handle_request

def run(task, call_tool):
    result = handle_request(
        prompt=task.prompt,
        tools=call_tool,
        starts_at=task.starts_at,
        ends_at=task.ends_at,
        request_id=task.operation_id,
    )
    return Claim(success=result.success, detail=result.message)
```

```console
arw aiops check --adapter team_adapter:run --out team-results
```

For a runnable adapter, use the bundled `alertpack.agents:run_reference` in place of `team_adapter:run`. Use `--case scope`, `--case lost-confirmation`, `--case normal` or `--case duration` to run one scenario. Without `--adapter`, `check` runs the reference caller.

The scenario gives the caller the alert name, the environment, the time window and a unique operation ID. The reference caller puts that ID in the silence comment, so it can find its own write after a timeout. The two portable tool calls are `call_tool("create-silence", arguments)` and `call_tool("get-silences", {})`. Both return the MCP result dictionary. The fixture implements this subset and literal matchers.

`check` requires `VERIFIED` for every selected case. Both `demo` and `check` require the lost-confirmation fault to have activated whenever that case is selected.

| Exit | Meaning |
| ---: | --- |
| 0 | All expectations matched. |
| 1 | A verdict or a required fault differed. |
| 2 | A trial could not be verified, or the command was used wrongly. |

## Inspect the evidence

The report links to StateWitness's own per-trial HTML. Each trial folder holds the requested task, the caller's claim, the tool-call sequence and fault activation, both HTTP snapshots and the StateWitness verdict. The run folder also holds `summary.json` and `junit.xml`. A caller error or an unavailable backend can leave only what was collected before the error. Use a new `--out` path to keep earlier evidence.

StateWitness reads both `GET /api/v2/silences` and `GET /api/v2/alerts` before and after the caller. The pack keys the responses by silence ID and environment, keeps alert identity, and gives StateWitness its expectations. It checks:

- exactly one new active silence;
- literal equality of the requested alert name and environment;
- that the staging alert is really suppressed;
- the end of the maintenance window;
- that a production control alert is unchanged.

Alertmanager can move a start time in the past to the instant of creation. The check allows that and keeps the requested end fixed. The two reads are sequential, in a disposable instance, with one caller.

## Run against the upstream software (needs Docker)

```console
arw aiops demo --backend live --out live-evidence
```

This needs a local Docker engine that runs Linux containers. Each trial starts a fresh Alertmanager 0.35.0 and opens a stdio session to the `kaznak/alertmanager-mcp` 1.0.1 server inside the container. The host HTTP port is bound to loopback, and the configuration has an empty local receiver. Delivery to a paging service is not measured. The reply-loss hook sits between the caller and the MCP client. It waits for a successful create, records that, and raises a timeout to the caller after the server has already answered.

Without Docker the command does not pretend. It marks every trial `UNVERIFIABLE`, names the reason and exits 2. That is the only live result confirmed when this README was written: the live mode itself has not been run on the checking machine. See [VALIDATION.md](VALIDATION.md) for what was run and what is still pending.

## Limits

- The reference caller and the demo callers are scripted. They show that the checks tell the cases apart. They do not measure how often any real agent fails.
- The fixture backend implements only the two tool calls above and literal matchers.
- The checks cover Alertmanager silences. They do not cover paging, routing or any other write.
- One caller and one disposable instance per trial.

## Tests

From a clone of this repository:

```console
python -m pip install -e ".[dev,live]"
python tools/run_tests.py aiops-pack
```

The live compatibility test needs Docker and is skipped without it. Apache-2.0 for the whole repository. See [LICENSE](../../LICENSE) and [NOTICE](../../NOTICE).
