# Development contract

AgentCostWitness is an offline file comparison CLI, version 0.1.0.
The only runtime dependency is PyYAML. Python 3.10 is the minimum.

## Modules

- `ingest.py`: `load_dataset(paths: Sequence[Path]) -> Dataset`. Read OTLP JSON,
  legacy OTLP envelopes, batches/NDJSON and Python SDK console span JSON.
  Preserve scalar attributes only. Keep resource attributes separate. Canonical
  IDs are lowercase hex without `0x`. Exact duplicate spans are deduplicated;
  conflicting duplicates and parent cycles raise a payload-free `InputError`.
  Bound input size and span count. Record SHA-256 digests, never file paths.
- `config.py`: safe, strict YAML prices/policies; Decimal prices; no live lookups.
- `measure.py`: one trace is one repetition of an explicitly identified task.
  No task identity inferred from prompts, names, or conversation IDs. A root
  task attribute may label the trace; ambiguous identities are inconclusive.
- `compare.py`: medians and observed spread, per-task matching, explicit data
  coverage, policy evaluation, contributing signals, versioned result.
- `report.py`: `render_terminal(result: dict) -> str` and
  `render_html(result: dict) -> str`. Escape all strings; no external assets,
  JavaScript, or network dependencies. Tables must handle narrow screens.
- `cli.py`: compare/demo commands, exits 0/1/2/64, atomic known-file writes.

## Result shape (schema version 1.0)

`tool` is `agentcostwitness`; `tool_version` is `0.1.0`. `verdict` is `PASS`,
`OVER_BUDGET`, or `INCONCLUSIVE`; `exit_code` is 0, 1, or 2.

Each finding has `code`, `severity` (info/warning/error), `task` (label or null),
`baseline`, `candidate`, `change_pct` (number or null), `metric` (name or null),
`message`, `blocking` (bool), `inconclusive` (bool), and `evidence` (object).
Baseline/candidate are numbers or null. Evidence contains only vetted labels,
counts, and generic reason strings. Labels are aliases unless explicitly shown.

`summary` contains matched_tasks, unmatched_baseline, unmatched_candidate,
baseline_runs, candidate_runs, blocking_findings, inconclusive_findings.

`tasks` is a list of objects containing `task`, `status` (matched,
baseline_only, candidate_only), `baseline_samples`, `candidate_samples`,
`sample_quality` (single_sample, insufficient, repeated, unmatched), `metrics`,
and `models` / `tools` (each with baseline and candidate lists of labels).

Each `metrics[metric]` has `baseline` and `candidate` summary objects with
`n`, `missing`, `median`, `min`, `max`, `p25`, `p75`, plus `change_pct`,
`change_kind` (relative, from_zero, equal_zero, unknown), and `ranges_overlap`.
`prices` is null or {as_of, currency, sha256, missing_cache}; `policy` contains
the effective policy, and `sources` contains hashes/counts for each cohort.

## Honesty constraints

Unknown data is null, never zero. Cached input is a subset of total input.
Explicit retry markers are necessary. Repeated tools are a potential loop
signal, not proof. Contributing signals overlap and are not dollar allocations.
Descriptive medians/IQR are not confidence intervals. Hard caps examine the
maximum candidate run; percent limits compare medians. Single samples do not
fail a budget by default. Unmatched tasks make the result inconclusive by
default and are never pooled with matched tasks. Confirmed budget violations
take verdict precedence over incomplete evidence elsewhere.

