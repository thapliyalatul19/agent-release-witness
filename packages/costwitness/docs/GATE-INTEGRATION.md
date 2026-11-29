# AgentCostWitness result contract for the release gate

Tool identifier: **`agentcostwitness`**. Package version: **0.1.0**.
Result schema version: **`1.0`**. The name differs from the provisional
`costwitness` name in the handoff because an unrelated software product uses it.

The comparison command writes `result.json`. A real generated example is
`examples/demo/regressed/result.json`; the complete schema is
`docs/result.schema.json` (JSON Schema Draft 2020-12).

## Reader behavior

1. Require a readable JSON object. Validate `tool == "agentcostwitness"` and
   `schema_version == "1.0"` before interpreting fields. Reject unknown versions
   until their migration is explicitly supported.
2. Require a recognized `verdict`, its matching `exit_code`, and a `findings`
   list. Schema validation is preferred and detects contradictory exit codes.
3. Map `PASS` / 0 to within this tool's configured budgets.
4. Map `OVER_BUDGET` / 1 to blocking cost evidence. A supported violation takes
   precedence even when other evidence is incomplete.
5. Map `INCONCLUSIVE` / 2 to insufficient evidence, never a passing required
   input. A missing/malformed result or a usage exit 64 cannot establish PASS.

Every finding has `code`, `severity`, `task`, `baseline`, `candidate`, and
`change_pct`. Severity is lowercase `info`, `warning`, or `error`. `task` is null
for comparison-wide evidence; otherwise it is a task label. Baseline, candidate,
and percentage are numbers or null. A null percentage is expected for a positive
candidate with zero baseline and for nonnumeric/missing measurements.

Additional fields include `metric`, `message`, `blocking`, `inconclusive`, and
`evidence`. Follow the verdict and these flags; the presence of a warning alone
does not necessarily block a token-only policy. `DATA_INCOMPLETE` can also
record an explicitly accepted missing-cache pricing assumption.

## Matching, provenance, and display

Task labels of OTLP exports are stable pseudonyms by default, calculated consistently across
both cohorts. `--show-labels` reveals explicitly opted-in task/model/tool names. Agent transcripts
are local files of the person running the check, so their names are readable by default and
`--hash-labels` pseudonymises them. A `MIX_SHIFT` finding is `inconclusive`, never `blocking`.
Source and price files are identified by SHA-256, not local paths. Result files
contain no creation timestamp, so identical inputs/configuration give identical
bytes. `policy.sha256` identifies the supplied file; the effective policy object
also records any explicit single-sample CLI override.

The result describes configured budgets over recorded observations. It is not a
proof that the exporter captured every call or that functional tests passed.
Keep correctness, authority, incident evidence, and cost checks as separate
gate inputs.

## Real example observations

The generated regression example contains two matched tasks and five runs per
task per side, with `verdict: OVER_BUDGET` and `exit_code: 1`.

- `summarize-incident`: median synthetic cost 0.0168 to 0.0816; cache ratio 0.9
  to 0; `BUDGET_EXCEEDED` and `CACHE_HIT_LOSS`.
- `route-ticket`: median synthetic cost 0.00912 to 0.02128; model calls 3 to 7;
  explicit model/tool retry calls 0 to 8; additional observed call/output/tool
  repetition findings.

`examples/demo/clean/result.json` supplies a real PASS example.
`examples/demo/single/result.json` supplies a real INCONCLUSIVE example.
The `demo` command's own exit 0 means these expected cases were reproduced; it
does not change any comparison's verdict.

