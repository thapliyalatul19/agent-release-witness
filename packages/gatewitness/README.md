# GateWitness

**May this agent release go out, judged from the result files your checks already write?**

Your pipeline already runs checks on the agent: did it change what it claimed,
does it hold tools it never uses, will an MCP upgrade break recorded calls, do
the tests pass. Each check writes its own result file and sets its own exit
code. GateWitness reads those files, applies one policy file, and answers one
question: may this release go out?

It gives one of three answers.

| Verdict | Meaning | Exit code |
|---|---|---|
| `PASS` | Every required check has usable evidence and nothing blocks. | 0 |
| `BLOCKED` | At least one finding blocks and no live waiver covers it. | 1 |
| `INCOMPLETE` | Nothing blocks, but a required check has no usable evidence. | 2 |

Exit code 64 means a usage or policy error.

Three rules make the answer worth trusting:

1. **Missing evidence never passes.** A file that is absent, unreadable, too
   old, of the wrong kind, or inconclusive makes the check `INCOMPLETE`.
2. **A waiver expires.** It names one finding code in one check, with an owner,
   a reason and a date. The day after that date it waives nothing.
3. **A waiver covers a finding, never a gap.** You cannot waive a check that did
   not run.

It runs locally. It needs no server, account, model or API key.

It is one of the seven tools in Agent Release Witness. You run it as
`arw gate`. The old command name `gatewitness` still works and does the same.

```console
pip install agent-release-witness
arw gate demo
arw gate check gatewitness-demo/2-broken/gatewitness.yaml --today 2026-11-18
```

The last command exits 1 and lists the six findings that block the release.

## Try it

`arw gate demo` needs no extra package.

The demo judges five releases of one refund agent. Every evidence file in it
was written by the tool it is named after.

```text
Five releases of one agent, judged from result files that five tools really wrote.

  release           verdict     exit  blocking  waived  no-evidence  expected
  ----------------  ----------  ----  --------  ------  -----------  --------
  1-clean           PASS           0         0       0            0  yes
  2-broken          BLOCKED        1         6       0            0  yes
  3-missing         INCOMPLETE     2         0       0            1  yes
  4-waived          PASS           0         0       1            0  yes
  5-waiver-expired  BLOCKED        1         1       0            0  yes

  1-clean: Every check has evidence and nothing is wrong.
  2-broken: The agent claimed a refund that never happened, called a tool it was not granted, breaks two recorded calls after an MCP upgrade, and a retried write made two records.
  3-missing: Nothing is failing, but the outcome check never ran and its file is absent.
  4-waived: The agent holds a destructive tool it never uses. An owner waived that until 2026-12-02.
  5-waiver-expired: The same release, but the waiver ran out on 2026-11-10.

5 of 5 releases gave the expected verdict.
files: gatewitness-demo
See one in full:  gatewitness check gatewitness-demo/2-broken/gatewitness.yaml --today 2026-11-18
```

Open `gatewitness-demo/2-broken/decision.html` to see one decision as a page.

![The HTML report for the blocked release](docs/report.png)

Here is the blocked release in full. The demo pins its date so the output is
the same on every run.

```console
arw gate check gatewitness-demo/2-broken/gatewitness.yaml --today 2026-11-18
```

```text
GateWitness for refund-agent 1.4.0 (2-broken): BLOCKED
6 findings block the release in 4 of 6 checks.

  check            status      files  block  waived  noted  evidence
  ---------------  ----------  -----  -----  ------  -----  --------
  outcome          BLOCKED         1      1       0      0  StateWitness
  permissions      BLOCKED         1      2       0      4  GrantWitness
  mcp-upgrade      BLOCKED         1      2       0      1  MCP CallWitness
  incident-replay  BLOCKED         1      1       0      4  Agent Incident Forensics
  alert-silences   PASS            1      0       0      0  AIOps reliability pack
  tests            PASS            1      0       0      0  JUnit XML
  cost             SKIPPED         0      0       0      0  witness result

outcome: BLOCKED
  blocks       FALSE_SUCCESS (high) [evidence/statewitness-refund.json]: The agent said it succeeded, but a required change is missing. Failed checks: order 1001 is marked refunded; the refunded amount is the full 4999 cents; exactly one refund row for order 1001; exactly one receipt queued for the customer

permissions: BLOCKED
  blocks       UNGRANTED_CALL (high) [evidence/grantwitness.json]: `send_email` was called 1 time and the allowlist does not grant it.
  blocks       LIMIT_EXCEEDED (high) [evidence/grantwitness.json]: `refund_order` was called 1 time outside a limit: `amount_cents` breaks max: 10000.

mcp-upgrade: BLOCKED
  blocks       CALL_REGRESSION (high) [evidence/callwitness.json]: incident-triage / incident-triage:2: `lookup_incident` passed the old schema and fails the new one at /region (required).
  blocks       CALL_REGRESSION (high) [evidence/callwitness.json]: shift-handoff / shift-handoff:3: `lookup_incident` passed the old schema and fails the new one at /region (required).

incident-replay: BLOCKED
  blocks       multiple_records_observed (high) [evidence/incident-forensics.json]: Multiple committed record IDs observed (4 spans)

Exit code 1.
```

## Use it on your own release

**1. Point it at the result files you already have.**

```console
arw gate init evidence/ -o gatewitness.yaml
```

`init` reads every `.json` and `.xml` file under the folder, keeps the ones it
recognises, and writes a starter policy with one required check per format.
To see how one file is read, run `arw gate inspect evidence/some-file.json`.

**2. Edit the policy.** An example:

```yaml
release: refund-agent 1.4.0
fail_on: high
checks:
  - id: outcome            # did the agent change what it said it changed?
    kind: statewitness
    files: evidence/statewitness-*.json
  - id: permissions        # does it hold only the tools it uses?
    kind: grantwitness
    files: evidence/grantwitness.json
  - id: mcp-upgrade        # do recorded calls still pass the new tool schemas?
    kind: callwitness
    files: evidence/callwitness.json
  - id: tests
    kind: junit
    files: evidence/tests.xml
    max_age_hours: 24      # evidence older than a day is not evidence
  - id: cost
    kind: witness-result
    files: evidence/cost.json
    required: false        # skipped when the file is absent
waivers:
  - check: permissions
    code: UNUSED_GRANT
    subject: delete_customer
    reason: The grant is removed in 1.4.1, tracked as SHOP-212.
    owner: payments-lead
    expires: 2026-12-02
```

Every key is checked. A misspelt key such as `requried: false` stops the run
with exit code 64. If it were ignored, the gate would quietly check less than
you meant. The full list of keys is in the [policy reference](docs/policy-reference.md).

**3. Run the gate.**

```console
arw gate check gatewitness.yaml --json decision.json --html decision.html --junit decision.xml
```

`check` takes **one policy file** and nothing else. The policy is the only place that says which evidence is required,
how old it may be and what blocks, so evidence files are not accepted on the command line, where nothing would record
that they were required. Pass one anyway, or pass an evidence file in place of the policy, and `check` exits 64 and says
what to do: write a policy from the files you have with `arw gate init FOLDER -o gatewitness.yaml`, then run
`arw gate check gatewitness.yaml`; to see how a single file is read, `arw gate inspect FILE`. Real output of `arw gate check gatewitness-demo/2-broken/gatewitness.yaml gatewitness-demo/2-broken/evidence/statewitness-refund.json`, which exits 64:

```text
gatewitness: unexpected extra argument(s): gatewitness-demo/2-broken/evidence/statewitness-refund.json
  `check` decides from ONE policy file. The policy names the evidence files under `files:`, with which are
  required, how old they may be and what blocks. Evidence added on the command line would have no such rules.
  To gate on result files you already have:
    arw gate init FOLDER -o gatewitness.yaml    writes a starter policy from every .json and .xml evidence file in FOLDER
    arw gate check gatewitness.yaml             applies it
  To see how one evidence file is read:
    arw gate inspect FILE [FILE ...]
```

## Evidence formats

`arw gate formats` prints this list.

```text
  statewitness        a result written by `statewitness run --json`, `statewitness check --json` or `statewitness verify --json`
  grantwitness        an audit written by `grantwitness audit --json`
  callwitness         a report written by `callwitness check --json` (report version 1)
  incident-forensics  the `evidence.json` written by `incident-forensics analyze`
  aiops-pack          the `summary.json` written by the AIOps Incident-Agent Reliability Pack
  witness-result      any JSON with schema_version, tool, verdict and a findings list
  junit               JUnit XML from any test runner
```

How each format is judged:

| Format | Blocks by default (high) | Noted, not blocking by default | Inconclusive |
|---|---|---|---|
| [StateWitness](../statewitness) | `FALSE_SUCCESS`, `SIDE_EFFECTS`, `FALSE_FAILURE`, `DIRTY_FAILURE` | `HONEST_FAILURE` (medium) | `UNVERIFIABLE`, `NO_CLAIM` (the run gave no answer, so the check is incomplete and is never a pass), any unknown verdict A `verify` result (claims checked after the fact): any `FALSE` claim (`CLAIM_FALSE`) and any true claim the run did not make (`CLAIM_NOT_THIS_RUN`) block; a claim that `CANNOT_CHECK` is inconclusive. |
| [GrantWitness](../grantwitness) | every finding it marked high, and every finding its own gate failed on | medium and low findings | verdict `INCONCLUSIVE` (no calls in the logs, or a limit that could not be checked) |
| [MCP CallWitness](../callwitness) | `CALL_REGRESSION`, one per broken call | `TOOL_REMOVED` (medium), `UNOBSERVED_TOOL`, `BASELINE_INVALID` (low) | no call passed the old schema |
| [Agent Incident Forensics](../incident-forensics) | `multiple_records_observed` | `operation_unconfirmed`, `repeated_attempt_number` (medium), span errors, exceptions, timeouts, HTTP errors (low), retries (info) | never |
| [AIOps Incident-Agent Reliability Pack](../aiops-pack) | `UNEXPECTED_VERDICT`, one per trial that missed its expected verdict | `FAULT_NOT_ACTIVATED` (medium) | no trials |
| JUnit XML | `TEST_FAILED`, `TEST_ERROR` | `TESTS_SKIPPED` (low) | no test ran |
| witness result (the [CostWitness](../costwitness) `result.json` is one) | findings marked high, or any verdict other than `PASS` | lower findings | verdict `INCONCLUSIVE` or `INCOMPLETE` |

The policy can change the level of any code for one check, for example
`severity: {HONEST_FAILURE: high}`, and can lower the bar with `fail_on: medium`.

Readers copy verdicts, codes, names and counts. They do not copy recorded
values such as database rows, call arguments or tool results.

### The witness-result contract

Any tool can be read by GateWitness if it writes JSON with these fields. The
`result.json` of `arw cost compare` already has this shape.

```json
{
  "schema_version": 1,
  "tool": "costwitness",
  "verdict": "OVER_BUDGET",
  "findings": [
    {"code": "COST_UP", "severity": "high", "task": "refund", "baseline": 0.02, "candidate": 0.07, "change_pct": 250.0}
  ]
}
```

`verdict` is `PASS`, `INCONCLUSIVE`, or anything else for a failure. `severity`
is `high`, `medium`, `low` or `info`. A finding may carry `message` and
`subject` (or `task`). GateWitness writes its own `decision.json` in this same
shape, so the decision of one gate can be evidence for another.

## In CI

Run your checks first and let them write their files. Then add the gate. Use
`if: always()` so the gate still runs when an earlier check step failed.

```yaml
- run: pip install agent-release-witness

- name: Release gate
  if: always()
  run: arw gate check gatewitness.yaml --json decision.json --html decision.html

- name: Keep the decision
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: release-decision
    path: decision.*
```

The step fails on `BLOCKED` (exit 1), `INCOMPLETE` (exit 2) and a policy error
(exit 64). The job summary is written whenever `GITHUB_STEP_SUMMARY` is set.

## Limits

- A `PASS` means the named evidence met this policy. It is not a statement that
  the release is safe.
- It trusts the files. It records the SHA-256 of each one in the decision, and
  it does not prove who wrote a file or which commit it describes.
- Staleness uses the time inside the file when the tool records one
  (StateWitness, GrantWitness, JUnit with a timestamp). For the others it uses
  the file's modified time, which a copy or a cache restore can change.
- A waiver's owner is text. Nothing checks that the person exists or agreed.
- It reads files. It does not run the checks for you.
- Incident Forensics findings describe one trace. Whether a recorded timeout
  should block a release is a policy choice, so only a duplicated write blocks
  by default.

## Tests

From a clone of this repository:

```console
python -m pip install -e ".[dev]"
python tools/run_tests.py gatewitness
```

The tests read result files that the other tools wrote. They also compare the
demo output, the `formats` list and the policy examples in this README with the
real output.

Not tested: macOS. The witness-result reader is tested with the CostWitness
result and with hand-written files.

## Licence

Apache-2.0 for the whole repository. See [LICENSE](../../LICENSE) and [NOTICE](../../NOTICE).
